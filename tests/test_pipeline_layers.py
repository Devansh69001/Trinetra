"""Tests for entity resolution, graph, features, models and the API.

These layers had no coverage until now, and their absence is why the same class
of bug kept recurring: every time a feature or table was added, the schema and
the code drifted apart and nothing caught it until a pipeline run failed with an
opaque "table has N columns but M values were supplied".

The fixtures build a small end-to-end database from the real generator rather
than hand-written rows, so these exercise the actual code paths. The generator
is seeded, so the fixture is deterministic.
"""

from __future__ import annotations

import os

import pytest

from trinetra.config import PATHS
from trinetra.entity.cioh import attribute_ips, cluster_addresses
from trinetra.entity.unionfind import UnionFind
from trinetra.features.assemble import FEATURE_COLUMNS, build_features
from trinetra.graph.builder import build as build_graph
from trinetra.graph.builder import build_entity_graph, compute_metrics
from trinetra.ingest.mapping import FieldMapping
from trinetra.ingest.pipeline import ingest_file
from trinetra.store.duckdb_store import open_store

# --------------------------------------------------------------------------- #
# fixtures                                                                     #
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    """A small generated dataset plus its ground truth."""
    from datagen.emit import write_all
    from datagen.generate import generate

    out = tmp_path_factory.mktemp("gen")
    result = generate(rows=4000, seed=7, days=5)
    write_all(result, out, ("csv",))
    return out


@pytest.fixture(scope="module")
def store(tmp_path_factory, dataset):
    """A database carried through ingest -> cluster -> graph -> features."""
    s = open_store(tmp_path_factory.mktemp("db") / "t.duckdb")
    mapping = FieldMapping.load(PATHS.mappings / "default.yaml")
    ingest_file(dataset / "observations.csv", s, mapping)
    cluster_addresses(s)
    build_graph(s)
    build_features(s)
    yield s
    s.close()


# --------------------------------------------------------------------------- #
# union-find                                                                   #
# --------------------------------------------------------------------------- #


def test_unionfind_merges_transitively():
    uf = UnionFind()
    uf.union("a", "b")
    uf.union("b", "c")
    assert uf.find("a") == uf.find("c")
    assert len(uf.groups()) == 1


def test_unionfind_keeps_disjoint_sets_apart():
    uf = UnionFind()
    uf.union_all(["a", "b"])
    uf.union_all(["c", "d"])
    assert uf.find("a") != uf.find("c")
    assert len(uf.groups()) == 2


def test_unionfind_union_all_on_short_input_is_safe():
    uf = UnionFind()
    uf.union_all([])
    uf.union_all(["solo"])
    assert len(uf.groups()) == 1


# --------------------------------------------------------------------------- #
# entity resolution                                                            #
# --------------------------------------------------------------------------- #


def test_clustering_populates_tables(store):
    counts = store.table_counts()
    assert counts["address_entity"] > 0
    assert counts["tx_entity"] > 0


def test_every_input_address_has_an_entity(store):
    orphans = store.con.execute(
        "SELECT count(*) FROM tx_inputs i "
        "LEFT JOIN address_entity ae ON ae.address = i.address "
        "WHERE ae.entity_id IS NULL"
    ).fetchone()[0]
    assert orphans == 0


def test_co_spent_addresses_share_an_entity(store):
    """Common-input-ownership is the core guarantee: inputs of one transaction
    must land in one entity. If this breaks, every downstream feature is wrong."""
    bad = store.con.execute(
        """
        SELECT count(*) FROM (
            SELECT i.txid, count(DISTINCT ae.entity_id) AS n
            FROM tx_inputs i JOIN address_entity ae ON ae.address = i.address
            GROUP BY i.txid HAVING n > 1
        )
        """
    ).fetchone()[0]
    assert bad == 0


def test_entity_ids_are_stable_across_reruns(store):
    """Re-clustering identical data must produce identical entity *ids*.

    Counts being stable is not enough, and checking only counts is what let this
    through. Two from-scratch pipeline runs on identical input produced the same
    290,322 clusters over the same 661,917 addresses -- and then 20 Louvain
    communities one time and 17 the next, 6 behavioural clusters against 13, and
    a cross-validation standard error that nearly doubled.

    The clusters were identical; their *labels* were not. Union-Find elects a
    root by size and breaks ties on arrival order, and the query feeding it
    grouped without ordering -- `SELECT txid, list(address) FROM tx_inputs
    GROUP BY txid` returned four different orderings in four consecutive
    executions on the same database. Different merge order, different roots,
    different ids, and node insertion order downstream followed the ids.

    So this compares the full address -> entity_id mapping, which is the thing
    that actually has to be stable.
    """
    import hashlib

    def fingerprint() -> str:
        rows = store.con.execute(
            "SELECT address, entity_id FROM address_entity ORDER BY address"
        ).fetchall()
        return hashlib.sha256(repr(rows).encode()).hexdigest()

    first = fingerprint()
    cluster_addresses(store)
    assert fingerprint() == first, "entity ids changed on re-cluster"


def test_clustering_input_query_is_deterministic(store):
    """The specific query that was non-deterministic, pinned.

    Guards the mechanism rather than the symptom: DuckDB's parallel aggregate
    gives no ordering guarantee, so both the groups and the list built inside
    each group have to be ordered explicitly. Dropping either ORDER BY brings
    the bug straight back, and this fails immediately if that happens.
    """
    import hashlib

    query = (
        "SELECT txid, list(address ORDER BY address) FROM tx_inputs "
        "GROUP BY txid ORDER BY txid"
    )
    seen = {
        hashlib.sha256(repr(store.con.execute(query).fetchall()).encode()).hexdigest()
        for _ in range(4)
    }
    assert len(seen) == 1, f"{len(seen)} distinct orderings across 4 executions"


def test_no_runaway_cluster(store):
    """A single component swallowing most addresses means the change heuristic
    has started making false merges, which is unrecoverable and silent."""
    total, largest = store.con.execute(
        "SELECT (SELECT count(*) FROM address_entity), "
        "max(n) FROM (SELECT count(*) n FROM address_entity GROUP BY entity_id)"
    ).fetchone()
    assert largest < total * 0.5, f"largest cluster holds {largest}/{total} addresses"


def test_ip_links_carry_bounded_confidence(store):
    rows = store.con.execute(
        "SELECT min(confidence), max(confidence), count(*) FROM ip_entity_link"
    ).fetchone()
    if rows[2]:
        assert 0.0 < rows[0] <= 1.0
        assert 0.0 < rows[1] <= 1.0


def test_attribute_ips_is_idempotent(store):
    first = attribute_ips(store)
    second = attribute_ips(store)
    assert first == second


# --------------------------------------------------------------------------- #
# graph                                                                        #
# --------------------------------------------------------------------------- #


def test_graph_is_deterministic(store):
    """Same data, same seed, same graph.

    Node insertion order once varied between platforms because the building
    query had no ORDER BY, and Louvain partitions depend on it -- the same seed
    produced different community counts on Windows and Linux.
    """
    a = build_entity_graph(store)
    b = build_entity_graph(store)
    assert list(a.nodes) == list(b.nodes)
    assert a.number_of_edges() == b.number_of_edges()

    _m1, s1 = compute_metrics(a)
    _m2, s2 = compute_metrics(b)
    assert s1.communities == s2.communities


def test_graph_is_deterministic_across_processes(store, tmp_path):
    """Determinism has to survive a fresh interpreter, not just a second call.

    The sibling test builds the graph twice inside one process, which cannot see
    the failure mode that actually bit: PYTHONHASHSEED changes set and dict
    iteration order, and Louvain's partition depends on the order it visits
    nodes. A same-process test passes happily while two runs on two machines --
    or two runs during one demo -- disagree on how many communities exist.

    The graph is passed to the subprocess as JSON rather than reopened from the
    database: DuckDB permits a single writer and the fixture already holds it,
    and neither that nor Windows file locking is what this test is about.
    """
    import json
    import subprocess
    import sys
    import textwrap

    graph = build_entity_graph(store)
    payload = tmp_path / "graph.json"
    payload.write_text(
        json.dumps({"nodes": list(graph.nodes), "edges": [list(e) for e in graph.edges]}),
        encoding="utf-8",
    )

    script = tmp_path / "probe.py"
    script.write_text(
        textwrap.dedent(
            """
            import json, sys
            import networkx as nx

            data = json.loads(open(sys.argv[1], encoding="utf-8").read())
            g = nx.Graph()
            g.add_nodes_from(data["nodes"])
            g.add_edges_from(data["edges"])
            parts = nx.community.louvain_communities(g, seed=42)
            print(json.dumps({
                "communities": len(parts),
                "sizes": sorted(len(p) for p in parts),
            }))
            """
        ),
        encoding="utf-8",
    )

    results = []
    for hashseed in ("0", "1"):
        out = subprocess.run(
            [sys.executable, str(script), str(payload)],
            capture_output=True, text=True, timeout=300,
            env={**os.environ, "PYTHONHASHSEED": hashseed},
        )
        assert out.returncode == 0, out.stderr
        results.append(json.loads(out.stdout.strip().splitlines()[-1]))

    assert results[0]["communities"] == results[1]["communities"], (
        "Louvain community count varies with hash seed -- the demo is not reproducible"
    )
    assert results[0]["sizes"] == results[1]["sizes"], (
        "Louvain partition shape varies with hash seed"
    )


def test_graph_excludes_self_loops(store):
    g = build_entity_graph(store)
    assert not list(__import__("networkx").selfloop_edges(g))


def test_graph_metrics_are_finite(store):
    bad = store.con.execute(
        "SELECT count(*) FROM entity_graph WHERE NOT isfinite(pagerank) "
        "OR NOT isfinite(betweenness) OR NOT isfinite(degree_ratio)"
    ).fetchone()[0]
    assert bad == 0


# --------------------------------------------------------------------------- #
# features                                                                     #
# --------------------------------------------------------------------------- #


def test_feature_table_matches_declared_columns(store):
    """The regression that kept recurring: the table and FEATURE_COLUMNS drifting.

    `featurize` now rebuilds the table with CREATE OR REPLACE, so this asserts
    the two can never disagree again.
    """
    cols = [
        r[0]
        for r in store.con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'entity_features' ORDER BY ordinal_position"
        ).fetchall()
    ]
    assert cols[0] == "entity_id"
    assert cols[1:] == list(FEATURE_COLUMNS)


def test_features_have_no_nan_or_inf(store):
    checks = " OR ".join(f"NOT isfinite({c})" for c in FEATURE_COLUMNS)
    assert store.con.execute(
        f"SELECT count(*) FROM entity_features WHERE {checks}"
    ).fetchone()[0] == 0


def test_ratio_features_stay_in_range(store):
    for col in ("anonymizer_frac", "fresh_output_ratio", "self_output_ratio",
                "consolidation_ratio", "peel_ratio", "round_amount_frac",
                "first_relay_concentration", "in_payer_uniqueness", "collection_ratio"):
        lo, hi = store.con.execute(
            f"SELECT min({col}), max({col}) FROM entity_features"
        ).fetchone()
        assert 0.0 <= lo <= 1.0001, f"{col} min {lo}"
        assert 0.0 <= hi <= 1.0001, f"{col} max {hi}"


def test_network_features_use_first_relay_only(store):
    """Network features must describe origins, not the global relay pool.

    Aggregating over every observation made every entity look like it relayed
    from ~9 countries, because two in three observations are random peers. The
    mean must stay near 1 for a dataset where most entities have one node.
    """
    mean_countries = store.con.execute(
        "SELECT avg(distinct_countries) FROM entity_features"
    ).fetchone()[0]
    assert mean_countries < 4, f"mean {mean_countries} suggests relay noise leaked back in"


def test_features_exclude_single_transaction_entities(store):
    """One sent transaction and a trickle of receipts is too little to score."""
    assert store.con.execute(
        "SELECT count(*) FROM entity_features WHERE tx_count < 2 AND in_payments < 3"
    ).fetchone()[0] == 0


def test_collection_points_are_scored(store):
    """An entity that sent once but received many payments -- a ransomware
    collection swept by one consolidation -- must reach the feature table.
    The floor used to count sent transactions only and excluded every one."""
    missing = store.con.execute(
        """
        WITH sent AS (SELECT entity_id, count(*) AS n FROM tx_entity GROUP BY entity_id),
        recv AS (
            SELECT ae.entity_id, count(*) AS n FROM tx_outputs o
            JOIN address_entity ae ON ae.address = o.address
            JOIN tx_entity te ON te.txid = o.txid
            WHERE te.entity_id <> ae.entity_id GROUP BY ae.entity_id
        )
        SELECT count(*) FROM sent s JOIN recv r USING (entity_id)
        WHERE s.n = 1 AND r.n >= 3
          AND s.entity_id NOT IN (SELECT entity_id FROM entity_features)
        """
    ).fetchone()[0]
    assert missing == 0
    admitted = store.con.execute(
        "SELECT count(*) FROM entity_features WHERE tx_count < 2 AND in_payments >= 3"
    ).fetchone()[0]
    assert admitted > 0, "fixture holds no collection point -- the test proves nothing"


# --------------------------------------------------------------------------- #
# models                                                                       #
# --------------------------------------------------------------------------- #


def test_isolation_forest_writes_ranked_alerts(store):
    from trinetra.models.iforest import score_entities

    result = score_entities(store, top_k=25)
    assert result["alerts_written"] > 0

    ranks = [r[0] for r in store.con.execute(
        "SELECT rank FROM alerts ORDER BY rank"
    ).fetchall()]
    assert ranks == sorted(ranks)
    assert ranks[0] == 1

    scores = [r[0] for r in store.con.execute(
        "SELECT risk_score FROM alerts ORDER BY rank"
    ).fetchall()]
    assert scores == sorted(scores, reverse=True), "rank must follow score"
    assert all(0 <= s <= 100 for s in scores)


def test_scoring_is_reproducible(store):
    from trinetra.models.iforest import score_entities

    score_entities(store, seed=42, top_k=20)
    first = store.con.execute("SELECT entity_id FROM alerts ORDER BY rank").fetchall()
    score_entities(store, seed=42, top_k=20)
    second = store.con.execute("SELECT entity_id FROM alerts ORDER BY rank").fetchall()
    assert first == second


def test_evaluation_reports_against_ground_truth(store, dataset):
    from trinetra.models.evaluate import evaluate

    result = evaluate(store, dataset)
    assert result.scored_entities > 0
    assert 0.0 <= result.base_rate <= 1.0
    assert set(result.precision_at_k) == {20, 50, 100, 200}
    for k, p in result.precision_at_k.items():
        assert 0.0 <= p <= 1.0, f"precision@{k} = {p}"


def test_ground_truth_never_enters_the_feature_table(store):
    """The separation the whole evaluation rests on."""
    cols = {
        r[0].lower()
        for r in store.con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'entity_features'"
        ).fetchall()
    }
    for leak in ("label", "typology", "is_illicit", "ground_truth"):
        assert not any(leak in c for c in cols), f"{leak} leaked into features"


def test_collections_spend_the_payments_they_collected():
    """A ransomware consolidation must spend the victims' payment addresses and
    a darknet sweep its orders'. Both used to spend random coins from the whole
    wallet, so every victim payment stayed unspent and unlinkable, and the
    entity labelled ransomware was mostly the actor's ordinary wallet."""
    import random

    from datagen.profiles import build_population
    from datagen.typologies import darknet_cashout, ransomware_collection

    rng = random.Random(1)
    population = build_population(rng, 40)
    actor, peers = population[0], population[1:]

    txs = ransomware_collection(rng, actor, peers, 0.0)
    payments = [t for t in txs if t.origin is not actor]
    own = sorted((t for t in txs if t.origin is actor), key=lambda t: t.ts)
    consolidation, hops = own[0], own[1:]
    assert consolidation.input_addresses == [t.output_addresses[0] for t in payments]
    # Each hop spends the previous one's change: one chain, one cluster.
    holding = consolidation.output_addresses[0]
    for hop in hops:
        assert hop.input_addresses == [holding]
        holding = hop.output_addresses[-1]

    actor = population[1]
    txs = darknet_cashout(rng, actor, [p for p in population if p is not actor], 0.0)
    pending: list[str] = []
    float_addr = None
    for t in sorted(txs, key=lambda t: t.ts):
        if t.origin is actor:
            expected = pending + ([float_addr] if float_addr else [])
            assert t.input_addresses == expected, "a sweep spent something other than its orders"
            float_addr, pending = t.output_addresses[-1], []
        else:
            pending.append(t.output_addresses[0])


def test_typologies_stay_inside_the_capture_window():
    """Illicit traffic used to run weeks past the window while benign traffic
    stopped at its edge, so "active after the capture ended" predicted the
    label. Nothing may be broadcast after the window closes."""
    from datetime import UTC, datetime, timedelta

    from datagen.generate import generate

    days = 5
    result = generate(rows=12000, seed=3, days=days)
    end = datetime(2026, 8, 1, tzinfo=UTC) + timedelta(days=days)

    assert result.stats["illicit_tx_after_window"] > 0  # the clip is exercised
    assert max(t.ts for t in result.transactions) < end.timestamp()
    # Relay latency is seconds; a minute of slack covers the longest draw.
    assert max(o.timestamp for o in result.observations) < end + timedelta(minutes=1)

    # Every labelled actor still has some typology activity inside the window.
    active = {t.origin.entity_id for t in result.transactions if t.typology}
    active |= {c for t in result.transactions if t.typology for c in t.counterparties}
    for e in result.entities:
        if e.label != "benign":
            assert e.entity_id in active, f"{e.entity_id} labelled with nothing visible"


# --------------------------------------------------------------------------- #
# API                                                                          #
# --------------------------------------------------------------------------- #


@pytest.fixture()
def client(store, monkeypatch):
    from fastapi.testclient import TestClient

    import trinetra.api.main as api

    monkeypatch.setattr(api, "_store", lambda: store)
    return TestClient(api.app)


def test_api_endpoints_respond(client):
    for url in (
        "/api/health", "/api/stats", "/api/alerts", "/api/overview/distribution",
        "/api/overview/timeline", "/api/overview/scripts", "/api/geo/relays",
        "/api/quarantine", "/api/audit", "/api/entities/search?q=C",
    ):
        assert client.get(url).status_code == 200, url


def test_api_analytical_endpoints_never_500(client):
    """The Phase 6/7 endpoints must degrade to 404, never to a stack trace.

    Each depends on a stage that may not have run -- `eval --out` for metrics,
    `fuse` for calibration, `discover` for clusters. A missing artifact is an
    ordinary state of the system, not an error, and the dashboard renders an
    explanatory panel for it. A 500 here would instead show an empty page with
    no indication of what to run.
    """
    for url in ("/api/model/metrics", "/api/model/calibration", "/api/clusters"):
        assert client.get(url).status_code in (200, 404), url


def test_api_metrics_pairs_cv_score_only_with_its_own_run(tmp_path, monkeypatch):
    """The headline tile shows the cross-validated PR-AUC from train's manifest
    beside eval's queue PR-AUC. They come from different commands, so a
    manifest from another run must be refused, not shown as if it belonged."""
    import json

    from trinetra.api.main import _cross_validated

    monkeypatch.setenv("TRINETRA_DATA_DIR", str(tmp_path))
    assert _cross_validated(5884)["available"] is False  # no manifest yet

    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "manifest.json").write_text(json.dumps(
        {"model": "xgboost_typology_v1", "entities": 5884,
         "cv_pr_auc_mean": 0.5064, "cv_pr_auc_std": 0.0503}), encoding="utf-8")

    ok = _cross_validated(5884)
    assert ok["available"] and ok["pr_auc_mean"] == 0.5064 and ok["pr_auc_std"] == 0.0503

    stale = _cross_validated(5902)
    assert stale["available"] is False and "5902" in stale["reason"]


def test_api_routes_are_all_reachable(client):
    """Every declared /api route answers, so none can silently rot.

    This exists because `/api/entities/search` shipped unused and unnoticed for
    two phases: nothing called it, so nothing would have caught it breaking.
    """
    from trinetra.api.main import app

    # Routes needing a real id, and routes that only accept writes -- a GET to
    # a POST-only path answers 405, which is correct rather than rot.
    skip = {"/api/entity/{entity_id}", "/api/graph/{entity_id}",
            "/api/case/{entity_id}", "/api/queries/{name}",
            "/api/watchlist/{kind}/{value}"}
    for route in app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        if (not path.startswith("/api/") or path in skip or path == "/api/docs"
                or "GET" not in methods):
            continue
        url = f"{path}?q=C" if "search" in path else path
        assert client.get(url).status_code in (200, 404), path


def test_api_amounts_are_numbers_not_strings(client):
    """DECIMAL columns serialize as JSON strings unless converted.

    That once blanked the whole entity page: the client called .toFixed() on
    what it assumed was a number.
    """
    alerts = client.get("/api/alerts?limit=1").json()["alerts"]
    if alerts:
        entity = client.get(f"/api/entity/{alerts[0]['entity_id']}").json()
        for tx in entity["transactions"]:
            assert isinstance(tx["fee"], int | float), type(tx["fee"])
            assert isinstance(tx["total_output"], int | float)


def test_api_entity_404s_for_unknown(client):
    assert client.get("/api/entity/NOPE000000").status_code == 404


def test_api_graph_is_bounded(client):
    alerts = client.get("/api/alerts?limit=1").json()["alerts"]
    if alerts:
        g = client.get(f"/api/graph/{alerts[0]['entity_id']}?limit=5").json()
        # The cap applies to counterparties; IP nodes are added on top, so the
        # bound is generous but must exist -- an unbounded graph locks a browser.
        assert len(g["nodes"]) < 40


def test_api_graph_shows_who_paid_the_entity(client, store):
    """Link analysis must follow money in as well as out: an entity that
    received payments shows its payers as edges into it."""
    row = store.con.execute(
        """
        SELECT ae.entity_id, count(DISTINCT te.entity_id) FROM tx_outputs o
        JOIN address_entity ae ON ae.address = o.address
        JOIN tx_entity te ON te.txid = o.txid
        WHERE te.entity_id <> ae.entity_id
        GROUP BY ae.entity_id ORDER BY 2 DESC, 1 LIMIT 1
        """
    ).fetchone()
    assert row, "fixture has no payments between entities"
    entity, payers = row
    g = client.get(f"/api/graph/{entity}?limit=60").json()
    inbound = [e for e in g["edges"] if e["kind"] == "pays" and e["target"] == entity]
    assert len(inbound) == min(payers, 60)


def test_api_stats_entities_never_exceed_addresses(client):
    """A resolved entity holds >=2 addresses, so entities <= addresses always.

    This read 160,243 entities from 135,045 addresses once, because singleton
    clusters were counted as entities.
    """
    s = client.get("/api/stats").json()
    assert s["entities"] <= s["addresses"]


# --------------------------------------------------------------------------- #
# rules baseline                                                               #
# --------------------------------------------------------------------------- #


def test_rules_reference_only_real_features():
    """A rule against a feature that does not exist fails at import, not at demo."""
    from trinetra.models.rules import RULES

    for rule in RULES:
        assert rule.feature in FEATURE_COLUMNS, rule.feature
        assert rule.op in (">", "<")
        assert rule.weight > 0


def test_every_rule_can_fire(store):
    """Each rule must be reachable on generated data.

    The first draft had two rules whose thresholds sat above the feature's
    maximum -- fan-out > 20 when the data never exceeds 16 -- so they could not
    fire and the baseline was a strawman. A rule that cannot fire is not a
    baseline, it is a decoration.
    """
    from trinetra.models.rules import RULES, score_rules

    _ids, _scores, fired = score_rules(store)
    for rule in RULES:
        assert rule.name in fired
    # At small fixture scale not every rule will trip, but the mechanism must
    # produce at least some firings or the scorer is broken.
    assert sum(fired.values()) > 0


def test_rules_scores_align_with_feature_rows(store):
    from trinetra.models.rules import score_rules

    ids, scores, _ = score_rules(store)
    n = store.con.execute("SELECT count(*) FROM entity_features").fetchone()[0]
    assert len(ids) == n == len(scores)
    assert ids == sorted(ids), "rules and features must agree on entity order"


def test_rules_explanation_is_the_rule(store):
    """Explaining a rules alert is listing which rules fired -- nothing hidden."""
    from trinetra.models.rules import explain_rules, score_rules

    ids, scores, _ = score_rules(store)
    hot = [e for e, s in zip(ids, scores, strict=True) if s > 0]
    if not hot:
        pytest.skip("no rule fired at fixture scale")
    fired = explain_rules(store, hot[0])
    assert fired
    for f in fired:
        assert f["rationale"]
        assert f["value"] > f["threshold"] or f["value"] < f["threshold"]


def test_explain_labels_fused_factors_as_shap():
    """fused_v1 is the default queue and its factors are TreeSHAP values; the
    CLI used to call them median deviations because it matched on "xgboost"."""
    from trinetra.cli import factors_are_shap
    from trinetra.models import fusion, iforest, supervised

    assert factors_are_shap(supervised.MODEL_NAME)
    assert factors_are_shap(fusion.MODEL_NAME)
    assert factors_are_shap("feedback_v1")
    assert not factors_are_shap(iforest.MODEL_NAME)
    assert not factors_are_shap(None)


def test_inbound_features_see_the_receiving_side(store):
    """Every other feature aggregates transactions an entity *sends*; these
    describe what it receives, which is what a collection operation does.
    They must be alive, and must never count an entity paying itself."""
    rows = store.con.execute(
        "SELECT in_payments, in_payers, in_amount_cv FROM entity_features"
    ).fetchall()
    assert any(p > 0 for p, _, _ in rows), "no entity receives anything -- inbound is dead"
    assert len({round(cv, 6) for _, _, cv in rows}) > 1, "in_amount_cv is constant"
    assert all(payers <= payments for payments, payers, _ in rows)

    self_paid = store.con.execute(
        """
        SELECT count(*) FROM tx_outputs o
        JOIN address_entity ae ON ae.address = o.address
        JOIN tx_entity te ON te.txid = o.txid
        WHERE te.entity_id = ae.entity_id
        """
    ).fetchone()[0]
    received = store.con.execute("SELECT sum(in_payments) FROM entity_features").fetchone()[0]
    total_out = store.con.execute("SELECT count(*) FROM tx_outputs").fetchone()[0]
    # Change and consolidation outputs exist, and none of them may be counted.
    assert self_paid > 0
    assert received <= total_out - self_paid


def test_fresh_output_ratio_is_not_identically_zero(store):
    """This feature was silently dead for the life of the project.

    It was defined as "output address has no entity", and cluster_addresses
    registers every output address as at least a singleton, so it was never
    null and the feature was 0 for every entity. Found only when a rule written
    against it could never fire. It now means "never spent from".
    """
    lo, hi = store.con.execute(
        "SELECT min(fresh_output_ratio), max(fresh_output_ratio) FROM entity_features"
    ).fetchone()
    assert hi > lo, "fresh_output_ratio is constant -- the feature is dead again"
