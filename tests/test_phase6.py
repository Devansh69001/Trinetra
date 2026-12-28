"""Tests for graph embeddings, calibration, behavioural clustering and export.

These cover the Phase 6/7 modules. The properties asserted here are the ones
whose failure would be silent: an embedding that is not reproducible, a
"calibrated" probability that is not calibrated, an evidence bundle that omits
its own provenance.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from trinetra.config import PATHS
from trinetra.entity.cioh import cluster_addresses
from trinetra.features.assemble import build_features
from trinetra.graph.builder import build as build_graph
from trinetra.ingest.mapping import FieldMapping
from trinetra.ingest.pipeline import ingest_file
from trinetra.models.node2vec import build_embeddings, persist
from trinetra.store.duckdb_store import open_store


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    from datagen.emit import write_all
    from datagen.generate import generate

    out = tmp_path_factory.mktemp("gen6")
    write_all(generate(rows=6000, seed=11, days=6), out, ("csv",))
    return out


@pytest.fixture(scope="module")
def store(tmp_path_factory, dataset):
    s = open_store(tmp_path_factory.mktemp("db6") / "t.duckdb")
    ingest_file(dataset / "observations.csv", s, FieldMapping.load(PATHS.mappings / "default.yaml"))
    cluster_addresses(s)
    build_graph(s)
    nodes, emb, _r = build_embeddings(s, walks_per_node=3, length=15)
    if nodes:
        persist(s, nodes, emb)
    build_features(s)
    yield s
    s.close()


# --------------------------------------------------------------------------- #
# embeddings                                                                   #
# --------------------------------------------------------------------------- #


def test_embeddings_are_reproducible(store):
    """Same seed, same vectors.

    The whole pipeline promises a demo that can be re-run identically. A
    stochastic embedding would break that quietly -- the numbers would simply
    differ a little each run and nobody would notice until a screenshot
    disagreed with a live demo.
    """
    n1, e1, _ = build_embeddings(store, seed=42, walks_per_node=3, length=15)
    n2, e2, _ = build_embeddings(store, seed=42, walks_per_node=3, length=15)
    assert n1 == n2
    np.testing.assert_allclose(e1, e2)


def test_different_seeds_give_different_embeddings(store):
    """Guards the opposite error: a seed that is silently ignored."""
    _n1, e1, _ = build_embeddings(store, seed=1, walks_per_node=3, length=15)
    _n2, e2, _ = build_embeddings(store, seed=2, walks_per_node=3, length=15)
    if e1.size and e2.size:
        assert not np.allclose(e1, e2)


def test_embeddings_are_finite(store):
    _n, e, _ = build_embeddings(store, walks_per_node=3, length=15)
    assert np.isfinite(e).all()


def test_embedding_columns_reach_the_feature_table(store):
    cols = {
        r[0]
        for r in store.con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'entity_features'"
        ).fetchall()
    }
    assert {f"emb_{d:02d}" for d in range(16)} <= cols


def test_featurize_works_without_embeddings(tmp_path_factory, dataset):
    """`featurize` must not require `embed` to have run.

    The feature query LEFT JOINs the embedding table, so a fresh database with
    no embeddings would otherwise fail on a missing relation rather than simply
    producing zeros.
    """
    s = open_store(tmp_path_factory.mktemp("db-noemb") / "t.duckdb")
    try:
        ingest_file(
            dataset / "observations.csv", s,
            FieldMapping.load(PATHS.mappings / "default.yaml"),
        )
        cluster_addresses(s)
        build_graph(s)
        result = build_features(s)  # no embed step
        assert result["entities"] > 0
        zeros = s.con.execute(
            "SELECT count(*) FROM entity_features WHERE emb_00 <> 0"
        ).fetchone()[0]
        assert zeros == 0
    finally:
        s.close()


# --------------------------------------------------------------------------- #
# calibration and fusion                                                       #
# --------------------------------------------------------------------------- #


def test_fusion_produces_calibrated_probabilities(store, dataset, tmp_path):
    from trinetra.models.fusion import fuse

    result = fuse(store, truth_dir=dataset, top_k=50, models_dir=tmp_path)
    assert result.calibrated
    assert result.alerts_written > 0

    scores = [
        r[0] for r in store.con.execute("SELECT risk_score FROM alerts").fetchall()
    ]
    assert all(0.0 <= s <= 100.0 for s in scores)


def test_calibration_produces_valid_probabilities(store, dataset, tmp_path):
    """What calibration guarantees at *any* sample size.

    This test used to assert `brier_after <= brier_before`, and that assertion
    was wrong -- not loosely wrong, but asserting something isotonic regression
    does not promise. This fixture contains **four** illicit entities, so the
    cross-fitted calibrator trains on three positives and predicts on one. At
    that size whether calibration improves Brier is close to a coin flip; the
    test passed on Windows and failed on Linux for no better reason than
    floating-point ordering, which is exactly what a coin flip looks like from
    the outside.

    On the real 500k dataset, with 221 positives, calibration does improve Brier
    (0.0343 -> 0.0306) and reliably so. That is a claim about having enough data,
    not a property of the algorithm, and the test now says which is which.
    """
    from trinetra.models.fusion import fuse

    result = fuse(store, truth_dir=dataset, top_k=50, models_dir=tmp_path)

    assert result.calibrated
    assert 0.0 <= result.brier_after <= 1.0
    assert 0.0 <= result.brier_before <= 1.0

    for b in result.calibration_bins:
        assert 0.0 <= b["predicted"] <= 1.0
        assert 0.0 <= b["observed"] <= 1.0
        assert b["n"] >= 0

    # Only meaningful once each calibration fold holds more than a single
    # positive. Below that the estimate carries no information and asserting on
    # it produces a test that fails for reasons unrelated to the code.
    positives = sum(b["n"] * b["observed"] for b in result.calibration_bins)
    if positives >= 25:
        assert result.brier_after <= result.brier_before + 1e-6


def test_reliability_is_out_of_sample(store, dataset, tmp_path):
    """Predicted must not equal observed to machine precision in every bin.

    That was the symptom of fitting isotonic on the same predictions it was
    measured against: a flawless-looking table that carried no information.
    """
    from trinetra.models.fusion import fuse

    result = fuse(store, truth_dir=dataset, top_k=50, models_dir=tmp_path)
    populated = [b for b in result.calibration_bins if b["n"] >= 5]
    if len(populated) >= 2:
        gaps = [abs(b["predicted"] - b["observed"]) for b in populated]
        assert max(gaps) > 1e-9, "reliability looks fitted in-sample"


def test_fused_alerts_name_the_typology_they_resemble(store, dataset, tmp_path):
    """The supervised leg is multi-class, so every alert says which injected
    pattern the entity most resembles, with a probability, and is explained
    by SHAP for that typology."""
    from trinetra.models.evaluate import BENIGN
    from trinetra.models.fusion import fuse

    fuse(store, truth_dir=dataset, top_k=50, models_dir=tmp_path)
    rows = store.con.execute(
        "SELECT typology, typology_prob, top_factors FROM alerts"
    ).fetchall()
    assert rows
    for typology, prob, factors in rows:
        assert typology and typology != BENIGN
        assert 0.0 <= prob <= 1.0
        assert json.loads(factors), "alert carries no attribution"


def test_multiclass_folds_survive_a_missing_typology():
    """A training fold of a small dataset can lack a rare typology entirely;
    its probability must come back as zero, not crash the fit or shift every
    other class by one column. Two classes fall back to the binary objective,
    which XGBoost's multi-class objective refuses."""
    from trinetra.models.supervised import fit_classes, predict_classes

    rng = np.random.default_rng(0)
    x = rng.normal(size=(60, 4))
    cls = np.array([0] * 40 + [1] * 10 + [3] * 10)  # class 2 absent
    x[cls == 1, 0] += 4
    x[cls == 3, 1] += 4

    model, present = fit_classes(x, cls, seed=1)
    assert list(present) == [0, 1, 3]
    p = predict_classes(model, present, x, n_classes=4)
    assert p.shape == (60, 4)
    assert np.allclose(p[:, 2], 0.0)
    assert np.allclose(p.sum(axis=1), 1.0)

    two = cls[cls != 3]
    model2, present2 = fit_classes(x[cls != 3], two, seed=1)
    assert model2.objective == "binary:logistic" and list(present2) == [0, 1]


def test_unsupervised_score_only_breaks_ties():
    """The queue used to rank by 0.75 x supervised rank + 0.25 x isolation
    forest rank. With the forest at chance, its term was wider than the band
    the top alerts occupy, and precision@20 fell from 100% to 70%. A higher
    supervised probability must now always win; the forest decides ties only."""
    from trinetra.models.fusion import queue_order

    supervised = np.array([0.90, 0.20, 0.90, 0.50])
    unsupervised = np.array([0.10, 1.00, 0.80, 0.00])
    assert list(queue_order(supervised, unsupervised, top_k=4)) == [2, 0, 3, 1]
    assert list(queue_order(supervised, unsupervised, top_k=2)) == [2, 0]


def test_rank_normalize_is_order_preserving():
    from trinetra.models.fusion import _rank_normalize

    values = np.array([5.0, 1.0, 3.0, 9.0])
    ranked = _rank_normalize(values)
    assert list(np.argsort(values)) == list(np.argsort(ranked))
    assert ranked.min() == 0.0
    assert ranked.max() == 1.0


# --------------------------------------------------------------------------- #
# behavioural clustering                                                       #
# --------------------------------------------------------------------------- #


def test_clustering_assigns_every_entity(store, dataset):
    from trinetra.models.clustering import discover

    result = discover(store, truth_dir=dataset, min_cluster_size=10)
    assert result.entities > 0

    scored = store.con.execute("SELECT count(*) FROM entity_features").fetchone()[0]
    assigned = store.con.execute("SELECT count(*) FROM entity_cluster").fetchone()[0]
    assert assigned == scored


def test_clustering_labels_noise_rather_than_forcing_membership(store, dataset):
    """HDBSCAN is chosen partly because it can say "this belongs nowhere"."""
    from trinetra.models.clustering import discover

    discover(store, truth_dir=dataset, min_cluster_size=10)
    labels = [
        r[0] for r in store.con.execute(
            "SELECT behaviour_cluster FROM entity_cluster"
        ).fetchall()
    ]
    assert min(labels) >= -1  # -1 is noise, never anything lower


def test_cluster_profiles_describe_themselves(store, dataset):
    from trinetra.models.clustering import discover

    result = discover(store, truth_dir=dataset, min_cluster_size=10)
    for profile in result.profiles:
        assert profile.size > 0
        assert isinstance(profile.describe(), str)
        if profile.dominant_profile:
            assert 0.0 <= profile.profile_purity <= 1.0


# --------------------------------------------------------------------------- #
# evidence export                                                              #
# --------------------------------------------------------------------------- #


def test_evidence_bundle_carries_provenance(store, tmp_path):
    from trinetra.alerts.export import export

    entity = store.con.execute("SELECT entity_id FROM alerts ORDER BY rank LIMIT 1").fetchone()
    if not entity:
        pytest.skip("no alerts to export")

    written = export(store, entity[0], tmp_path)
    payload = json.loads(written["json"].read_text(encoding="utf-8"))

    # A case file that cannot say where its facts came from is not much use
    # months later, so provenance is asserted rather than assumed.
    assert payload["provenance"]["source_files"], "no chain of custody"
    assert all(len(f["sha256"]) == 64 for f in payload["provenance"]["source_files"])
    assert payload["provenance"]["model"]
    assert payload["caveats"], "evidence must ship with its limitations"


def test_evidence_html_is_self_contained(store, tmp_path):
    from trinetra.alerts.export import export

    entity = store.con.execute("SELECT entity_id FROM alerts ORDER BY rank LIMIT 1").fetchone()
    if not entity:
        pytest.skip("no alerts to export")

    written = export(store, entity[0], tmp_path)
    html = written["html"].read_text(encoding="utf-8")

    # No external fetches: the bundle has to open on an air-gapped machine.
    for forbidden in ("<script", "src=\"http", "href=\"http://", "@import"):
        assert forbidden not in html, f"external dependency: {forbidden}"
    assert "<style>" in html
    assert entity[0] in html
    assert "NAT, VPN and Tor" in html, "caveats missing from the human-readable file"


def test_export_rejects_unknown_entity(store, tmp_path):
    from trinetra.alerts.export import export

    with pytest.raises(LookupError):
        export(store, "NOPE000000", tmp_path)


def test_fuse_does_not_write_into_the_shipped_models_directory(store, dataset, tmp_path):
    """A test run must not overwrite the artifact the dashboard serves.

    It did. `fuse` wrote to PATHS.models unconditionally, so running the suite
    replaced models/fused_v1.json -- computed over 5,882 entities -- with one
    computed over the 124-entity fixture, and the dashboard's calibration panel
    then displayed the fixture's reliability curve as though it were the
    model's. It was committed that way before a screenshot caught the entity
    count.
    """
    from trinetra.config import PATHS
    from trinetra.models.fusion import MODEL_NAME, fuse

    shipped = PATHS.models / f"{MODEL_NAME}.json"
    before = shipped.read_bytes() if shipped.is_file() else None

    fuse(store, truth_dir=dataset, top_k=50, models_dir=tmp_path)

    assert (tmp_path / f"{MODEL_NAME}.json").is_file(), "artifact not written where asked"
    after = shipped.read_bytes() if shipped.is_file() else None
    assert after == before, "fuse() modified the shipped models/ directory"


# --------------------------------------------------------------------------- #
# PDF evidence bundle                                                          #
# --------------------------------------------------------------------------- #


def test_pdf_bundle_is_written_and_paginated(store, tmp_path):
    """The filing copy: fixed layout, and more than a blank page."""
    from trinetra.alerts.export import export

    entity = store.con.execute(
        "SELECT entity_id FROM alerts ORDER BY rank LIMIT 1"
    ).fetchone()
    if not entity:
        pytest.skip("no alerts to export")

    written = export(store, entity[0], tmp_path)
    assert "pdf" in written, "PDF not produced -- is reportlab installed?"

    raw = written["pdf"].read_bytes()
    assert raw.startswith(b"%PDF-"), "not a PDF"
    assert raw.rstrip().endswith(b"%%EOF"), "PDF truncated"
    # A bundle that renders to a single near-empty page usually means the
    # flowables were built but never appended.
    assert len(raw) > 3000, f"suspiciously small PDF ({len(raw)} bytes)"


def test_pdf_is_optional_not_fatal(store, tmp_path, monkeypatch):
    """A partial offline install must still produce HTML and JSON.

    PDF generation is wrapped rather than imported at module scope precisely so
    that a missing reportlab degrades the bundle instead of failing the export.
    """
    import builtins

    real_import = builtins.__import__

    def no_reportlab(name, *args, **kwargs):
        if name.startswith("trinetra.alerts.export_pdf") or name == "reportlab":
            raise ImportError("simulated missing reportlab")
        return real_import(name, *args, **kwargs)

    entity = store.con.execute(
        "SELECT entity_id FROM alerts ORDER BY rank LIMIT 1"
    ).fetchone()
    if not entity:
        pytest.skip("no alerts to export")

    from trinetra.alerts.export import export

    monkeypatch.setattr(builtins, "__import__", no_reportlab)
    written = export(store, entity[0], tmp_path)
    assert "html" in written and "json" in written
    assert "pdf" not in written


def test_pdf_carries_the_caveats(store, tmp_path):
    """Limitations travel with the document, not in a separate README."""
    from trinetra.alerts.export import export

    entity = store.con.execute(
        "SELECT entity_id FROM alerts ORDER BY rank LIMIT 1"
    ).fetchone()
    if not entity:
        pytest.skip("no alerts to export")

    pdf = export(store, entity[0], tmp_path)["pdf"]
    try:
        import pypdfium2 as pdfium
    except ImportError:
        pytest.skip("pypdfium2 not installed (dev-only reader)")

    text = "".join(
        page.get_textpage().get_text_range() for page in pdfium.PdfDocument(pdf)
    )
    assert "does not establish" in text
    assert "CoinJoin" in text
    assert "Provenance" in text
    assert entity[0] in text
