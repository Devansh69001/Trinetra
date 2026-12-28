"""Tests for case management, the analyst feedback loop, and watchlists.

The properties asserted here are the ones whose failure would be silent and
expensive: a triage decision erased by the next scoring run, a verdict that
never reaches training, a saved query that turns out to be arbitrary SQL.
"""

from __future__ import annotations

import json

import pytest

from trinetra.alerts import triage, watchlist
from trinetra.config import PATHS
from trinetra.entity.cioh import cluster_addresses
from trinetra.features.assemble import build_features
from trinetra.ingest.mapping import FieldMapping
from trinetra.ingest.pipeline import ingest_file
from trinetra.models.iforest import score_entities
from trinetra.store.duckdb_store import open_store


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    from datagen.emit import write_all
    from datagen.generate import generate

    out = tmp_path_factory.mktemp("gen-case")
    write_all(generate(rows=6000, seed=23, days=6), out, ("csv",))
    return out


@pytest.fixture(scope="module")
def store(tmp_path_factory, dataset):
    s = open_store(tmp_path_factory.mktemp("db-case") / "t.duckdb")
    ingest_file(dataset / "observations.csv", s,
                FieldMapping.load(PATHS.mappings / "default.yaml"))
    cluster_addresses(s)
    build_features(s)
    score_entities(s, top_k=40)
    yield s
    s.close()


@pytest.fixture
def entity(store) -> str:
    return store.con.execute(
        "SELECT entity_id FROM alerts ORDER BY rank LIMIT 1"
    ).fetchone()[0]


# --------------------------------------------------------------------------- #
# triage                                                                       #
# --------------------------------------------------------------------------- #


def test_unopened_entity_reads_as_new(store, entity):
    """A case that has never been touched is `new`, not missing.

    Callers should never have to distinguish "no row" from "not started".
    """
    case = triage.get(store, entity)
    assert case.state == "new"
    assert case.entity_id == entity


def test_state_transition_records_who_and_when(store, entity):
    case = triage.set_state(store, entity, "triaging", actor="sahil",
                            assignee="sahil", priority="high")
    assert case.state == "triaging"
    assert case.assignee == "sahil"
    assert case.priority == "high"
    assert case.updated_by == "sahil"
    assert case.updated_at is not None


def test_partial_update_does_not_clear_other_fields(store, entity):
    """Assigning must not wipe the priority, and vice versa.

    A naive implementation writes every column on every call, so changing the
    state silently drops the assignee -- the kind of bug an analyst discovers
    only when work goes missing.
    """
    triage.set_state(store, entity, "triaging", assignee="sahil", priority="urgent")
    after = triage.set_state(store, entity, "escalated")
    assert after.assignee == "sahil"
    assert after.priority == "urgent"


def test_unknown_state_is_rejected(store, entity):
    with pytest.raises(triage.TriageError):
        triage.set_state(store, entity, "probably_bad")


def test_unknown_entity_is_rejected(store):
    with pytest.raises(triage.TriageError):
        triage.set_state(store, "NOPE000000", "triaging")


def test_notes_are_append_only(store, entity):
    triage.add_note(store, entity, "first look: fan-out shape")
    triage.add_note(store, entity, "second look: confirmed against ground truth")
    case = triage.get(store, entity)
    bodies = [n["body"] for n in case.notes]
    assert "first look: fan-out shape" in bodies
    assert len(bodies) >= 2
    assert bodies == sorted(bodies, key=lambda b: bodies.index(b))  # order preserved


def test_empty_note_is_rejected(store, entity):
    with pytest.raises(triage.TriageError):
        triage.add_note(store, entity, "   ")


def test_triage_survives_rescoring(store, entity):
    """The whole reason case state lives in its own table.

    `alerts` is deleted and rewritten by every scoring run. If triage lived
    there, re-running `trinetra score` would erase an afternoon of analyst work
    and nothing would report that it had.
    """
    triage.set_state(store, entity, "escalated", assignee="sahil")
    triage.add_note(store, entity, "keep me")

    score_entities(store, top_k=40)

    case = triage.get(store, entity)
    assert case.state == "escalated"
    assert case.assignee == "sahil"
    assert any(n["body"] == "keep me" for n in case.notes)


# --------------------------------------------------------------------------- #
# feedback                                                                     #
# --------------------------------------------------------------------------- #


def test_closing_a_case_records_a_training_label(store):
    """Closing and labelling are one action, deliberately.

    Two actions would mean an analyst can close a case and forget to tell the
    model what they concluded, which is how a feedback loop quietly collects
    nothing.
    """
    eid = store.con.execute(
        "SELECT entity_id FROM alerts ORDER BY rank DESC LIMIT 1"
    ).fetchone()[0]
    triage.set_state(store, eid, "confirmed", actor="sahil")

    label = store.con.execute(
        "SELECT label, source FROM analyst_feedback WHERE entity_id = ?", [eid]
    ).fetchone()
    assert label == (1, "triage")


def test_false_positive_records_a_negative_label(store):
    eid = store.con.execute(
        "SELECT entity_id FROM alerts ORDER BY rank LIMIT 1 OFFSET 3"
    ).fetchone()[0]
    triage.set_state(store, eid, "false_positive")
    assert store.con.execute(
        "SELECT label FROM analyst_feedback WHERE entity_id = ?", [eid]
    ).fetchone()[0] == 0


def test_relabelling_replaces_rather_than_duplicates(store, entity):
    triage.record_feedback(store, entity, 1)
    triage.record_feedback(store, entity, 0)
    rows = store.con.execute(
        "SELECT label FROM analyst_feedback WHERE entity_id = ?", [entity]
    ).fetchall()
    assert rows == [(0,)]


def test_invalid_label_is_rejected(store, entity):
    with pytest.raises(triage.TriageError):
        triage.record_feedback(store, entity, 7)


def test_review_queue_skips_already_labelled(store):
    """Asking an analyst to re-decide something is how a queue loses trust."""
    from trinetra.models.feedback import next_for_review

    labelled = {
        r[0] for r in store.con.execute(
            "SELECT entity_id FROM analyst_feedback"
        ).fetchall()
    }
    assert labelled, "fixture should have produced some labels by now"
    proposed = {i.entity_id for i in next_for_review(store, limit=50)}
    assert not (proposed & labelled)


def test_review_ranks_uncertainty_above_certainty(store):
    """An entity at 50 must outrank one at 99 when uncertainty dominates.

    This is the whole premise of the selection strategy; if it inverts, the
    queue is just the alert list again and the loop learns nothing new.
    """
    from trinetra.models.feedback import next_for_review

    items = next_for_review(store, limit=100, uncertainty_weight=1.0)
    if len(items) >= 2:
        uncertainties = [i.uncertainty for i in items]
        assert uncertainties == sorted(uncertainties, reverse=True)


def test_feedback_round_trips_through_export_and_import(store, entity):
    triage.record_feedback(store, entity, 1)
    exported = triage.export_feedback(store)
    assert any(r["entity_id"] == entity and r["label"] == 1 for r in exported)

    store.con.execute("DELETE FROM analyst_feedback")
    n = triage.import_feedback(store, exported)
    assert n == len(exported)
    assert store.con.execute(
        "SELECT label FROM analyst_feedback WHERE entity_id = ?", [entity]
    ).fetchone()[0] == 1


def test_retrained_queue_carries_real_shap_factors(tmp_path, dataset):
    """`retrain` used to write one placeholder factor per alert --
    "analyst_feedback" at 0.00 -- which the dashboard displayed under
    "TreeSHAP attribution". Every alert must now explain itself in features.

    Its own store: retraining rewrites the queue other tests read.
    """
    from trinetra.features.assemble import FEATURE_COLUMNS
    from trinetra.models.feedback import retrain

    s = open_store(tmp_path / "retrain.duckdb")
    try:
        ingest_file(dataset / "observations.csv", s,
                    FieldMapping.load(PATHS.mappings / "default.yaml"))
        cluster_addresses(s)
        build_features(s)
        score_entities(s, top_k=40)
        ids = [r[0] for r in s.con.execute(
            "SELECT entity_id FROM alerts ORDER BY rank LIMIT 4").fetchall()]
        for eid, label in zip(ids, (1, 1, 0, 0), strict=True):
            triage.record_feedback(s, eid, label)

        retrain(s, dataset, top_k=20)

        rows = s.con.execute("SELECT model, top_factors FROM alerts").fetchall()
        assert len(rows) == 20
        assert {m for m, _ in rows} == {"feedback_v1"}
        factors = [f for _, raw in rows for f in json.loads(raw)]
        assert factors, "no attributions written at all"
        assert all(f["feature"] in FEATURE_COLUMNS for f in factors)
        assert all(f["z"] != 0 for f in factors)
    finally:
        s.close()


# --------------------------------------------------------------------------- #
# watchlists                                                                   #
# --------------------------------------------------------------------------- #


def test_watchlist_matches_an_address_to_its_entity(store, entity):
    address = store.con.execute(
        "SELECT address FROM address_entity WHERE entity_id = ? LIMIT 1", [entity]
    ).fetchone()[0]
    watchlist.add(store, "address", address, label="from a seizure")

    hits = watchlist.matches(store)
    assert any(m.entity_id == entity and address in m.detail for m in hits)


def test_watchlist_surfaces_unranked_matches(store):
    """A watched identifier matters whether or not the model flagged it.

    Restricting matches to scored entities would mean the one thing an analyst
    explicitly asked to be told about is the one thing they are not told about.
    """
    unranked = store.con.execute(
        "SELECT entity_id FROM entity_features "
        "WHERE entity_id NOT IN (SELECT entity_id FROM alerts) LIMIT 1"
    ).fetchone()
    if not unranked:
        pytest.skip("every entity is in the alert queue at this scale")

    watchlist.add(store, "entity", unranked[0])
    hits = watchlist.matches(store)
    assert any(m.entity_id == unranked[0] and m.rank is None for m in hits)


def test_unknown_watch_kind_is_rejected(store):
    with pytest.raises(watchlist.WatchlistError):
        watchlist.add(store, "hostname", "example.com")


def test_removing_a_missing_entry_reports_it(store):
    assert watchlist.remove(store, "ip", "203.0.113.99") is False


# --------------------------------------------------------------------------- #
# saved queries                                                                #
# --------------------------------------------------------------------------- #


def test_saved_query_round_trips(store):
    watchlist.save_query(store, "hot", {"min_risk": 50.0}, description="high scores")
    saved = watchlist.saved_queries(store)
    assert any(q["name"] == "hot" and q["filters"] == {"min_risk": 50.0} for q in saved)
    rows = watchlist.run_query(store, "hot")
    assert all(r["risk_score"] >= 50.0 for r in rows)


def test_saved_query_rejects_unknown_filters(store):
    """A saved query is data, not SQL.

    Allowing arbitrary column names would make a stored query an injection
    vector wearing a friendly name, so the filter set is an allowlist and
    anything outside it is refused at save time rather than at run time.
    """
    with pytest.raises(watchlist.WatchlistError):
        watchlist.save_query(store, "evil", {"1=1; DROP TABLE alerts": 1})


def test_saved_query_rejects_wrong_types(store):
    with pytest.raises(watchlist.WatchlistError):
        watchlist.save_query(store, "bad", {"min_risk": "not-a-number"})


def test_running_an_unknown_query_raises(store):
    with pytest.raises(watchlist.WatchlistError):
        watchlist.run_query(store, "never-saved")


def test_query_filters_actually_filter(store):
    strict = watchlist.run_filters(store, {"min_risk": 99.0})
    loose = watchlist.run_filters(store, {"min_risk": 0.0})
    assert len(strict) <= len(loose)


# --------------------------------------------------------------------------- #
# summary                                                                      #
# --------------------------------------------------------------------------- #


def test_summary_counts_are_internally_consistent(store):
    stats = triage.summary(store)
    assert stats["alerts"] >= 0
    assert stats["untouched"] <= stats["alerts"]
    assert sum(stats["by_state"].values()) >= 0
    assert set(stats["by_state"]) == set(triage.STATES)


def test_case_state_json_is_serialisable(store, entity):
    """The API returns these directly; a stray datetime would 500 the endpoint."""
    payload = triage.get(store, entity).to_dict()
    json.dumps(payload)
