"""Tests for the temporal autoencoder.

The properties asserted here are the ones whose failure would be silent. A
reconstruction error that is identically zero, an L1 normalisation that emits
NaN for an inactive entity, or a feature table that quietly loses its temporal
columns would all still "work" -- the pipeline would run, the dashboard would
render, and the numbers would simply be meaningless.
"""

from __future__ import annotations

import numpy as np
import pytest

from trinetra.config import PATHS
from trinetra.entity.cioh import cluster_addresses
from trinetra.features.assemble import build_features
from trinetra.ingest.mapping import FieldMapping
from trinetra.ingest.pipeline import ingest_file
from trinetra.models.sequence import (
    DOW_DIMS,
    HOUR_DIMS,
    SEQ_DIMS,
    TEMPORAL_COLUMNS,
    _l1,
    build_profiles,
    fit,
    persist,
)
from trinetra.store.duckdb_store import open_store


@pytest.fixture(scope="module")
def dataset(tmp_path_factory):
    from datagen.emit import write_all
    from datagen.generate import generate

    out = tmp_path_factory.mktemp("gen-seq")
    write_all(generate(rows=6000, seed=17, days=7), out, ("csv",))
    return out


@pytest.fixture(scope="module")
def store(tmp_path_factory, dataset):
    s = open_store(tmp_path_factory.mktemp("db-seq") / "t.duckdb")
    ingest_file(dataset / "observations.csv", s, FieldMapping.load(PATHS.mappings / "default.yaml"))
    cluster_addresses(s)
    yield s
    s.close()


# --------------------------------------------------------------------------- #
# normalisation                                                                #
# --------------------------------------------------------------------------- #


def test_l1_leaves_empty_rows_as_zero_not_nan():
    """An entity with no activity in a block must not poison the whole matrix.

    Dividing by a zero row total yields NaN, and a single NaN propagates through
    the SVD into *every* entity's reconstruction -- so one silent row would
    destroy the feature for all 5,882 of them, not just its own.
    """
    block = np.array([[1.0, 3.0], [0.0, 0.0]])
    out = _l1(block)
    assert np.isfinite(out).all()
    assert out[1].tolist() == [0.0, 0.0]
    assert out[0].sum() == pytest.approx(1.0)


def test_l1_normalises_shape_not_volume():
    """Two entities with the same rhythm at different volumes must coincide.

    Volume is already six other features. If it leaked in here the autoencoder
    would spend its capacity rediscovering "exchanges are big", which is exactly
    what the temporal block is supposed to be blind to.
    """
    quiet = np.array([[1.0, 2.0, 1.0]])
    loud = np.array([[100.0, 200.0, 100.0]])
    np.testing.assert_allclose(_l1(quiet), _l1(loud))


# --------------------------------------------------------------------------- #
# profiles                                                                     #
# --------------------------------------------------------------------------- #


def test_profile_width_matches_the_three_blocks(store):
    entities, profiles, seq = build_profiles(store)
    assert entities
    assert profiles.shape[1] == HOUR_DIMS + DOW_DIMS + SEQ_DIMS
    assert seq.shape[1] == SEQ_DIMS
    assert profiles.shape[0] == len(entities) == seq.shape[0]


def test_window_bucket_never_overflows(store):
    """The last transaction lands exactly at the window end.

    Without the `least(..., SEQ_DIMS - 1)` clamp it would index one past the end
    of the sequence block -- a bug that only ever fires on the single latest
    transaction in the capture, so it would survive any small-sample test.
    """
    _entities, _profiles, seq = build_profiles(store)
    assert seq.shape[1] == SEQ_DIMS
    assert seq.sum() > 0


def test_profiles_are_finite(store):
    _entities, profiles, _seq = build_profiles(store)
    assert np.isfinite(profiles).all()


# --------------------------------------------------------------------------- #
# the autoencoder                                                              #
# --------------------------------------------------------------------------- #


def test_reconstruction_is_lossy(store):
    """An autoencoder that reproduces its input perfectly has learned nothing.

    If the latent width ever creeps up to the input width the error collapses to
    zero for every entity and the feature silently becomes a constant column --
    which no model complains about and no dashboard makes visible.
    """
    entities, features, result = fit(store)
    assert entities
    assert result.mean_error > 0
    errors = features[:, TEMPORAL_COLUMNS.index("temporal_recon_error")]
    assert errors.std() > 0, "every entity reconstructs identically"


def test_fit_is_deterministic(store):
    """Same seed, same features -- the demo has to reproduce exactly."""
    _e1, f1, _r1 = fit(store, seed=42)
    _e2, f2, _r2 = fit(store, seed=42)
    np.testing.assert_allclose(f1, f2)


def test_features_are_finite(store):
    _entities, features, _r = fit(store)
    assert np.isfinite(features).all()


def test_dormancy_is_a_fraction(store):
    _entities, features, _r = fit(store)
    dormancy = features[:, TEMPORAL_COLUMNS.index("dormancy_frac")]
    assert dormancy.min() >= 0.0
    assert dormancy.max() <= 1.0


def test_burst_ratio_is_at_least_one_for_active_entities(store):
    """max >= mean is arithmetic, so anything below 1 means a division bug."""
    _entities, features, _r = fit(store)
    peak = features[:, TEMPORAL_COLUMNS.index("burst_peak_ratio")]
    active = peak[peak > 0]
    assert (active >= 1.0 - 1e-9).all()


def test_latent_width_is_clamped_on_tiny_inputs(store):
    """A dataset with fewer entities than components must not raise.

    TruncatedSVD rejects n_components >= n_features, and the smallest test
    fixtures legitimately hit that bound.
    """
    _entities, _features, result = fit(store, n_components=10_000)
    assert result.components >= 1


# --------------------------------------------------------------------------- #
# persistence and the feature table                                            #
# --------------------------------------------------------------------------- #


def test_temporal_columns_reach_the_feature_table(store):
    entities, features, _r = fit(store)
    persist(store, entities, features)
    build_features(store)

    cols = {
        r[0]
        for r in store.con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'entity_features'"
        ).fetchall()
    }
    assert set(TEMPORAL_COLUMNS) <= cols

    # A column of zeros would mean the join silently missed every entity.
    nonzero = store.con.execute(
        "SELECT count(*) FROM entity_features WHERE temporal_recon_error <> 0"
    ).fetchone()[0]
    assert nonzero > 0, "temporal features joined as all-zero"


def test_featurize_works_without_the_sequence_stage(tmp_path_factory, dataset):
    """`featurize` must not require `sequence` to have run first.

    Same contract as the embedding table: the feature query LEFT JOINs
    entity_temporal, so a database where the stage never ran would otherwise
    fail on a missing relation rather than producing zeros.
    """
    s = open_store(tmp_path_factory.mktemp("db-noseq") / "t.duckdb")
    try:
        ingest_file(
            dataset / "observations.csv", s,
            FieldMapping.load(PATHS.mappings / "default.yaml"),
        )
        cluster_addresses(s)
        result = build_features(s)  # no sequence step
        assert result["entities"] > 0
        nonzero = s.con.execute(
            "SELECT count(*) FROM entity_features WHERE temporal_recon_error <> 0"
        ).fetchone()[0]
        assert nonzero == 0
    finally:
        s.close()


def test_persist_is_idempotent(store):
    """Re-running the stage replaces rows rather than duplicating them."""
    entities, features, _r = fit(store)
    persist(store, entities, features)
    first = store.con.execute("SELECT count(*) FROM entity_temporal").fetchone()[0]
    persist(store, entities, features)
    second = store.con.execute("SELECT count(*) FROM entity_temporal").fetchone()[0]
    assert first == second == len(entities)
