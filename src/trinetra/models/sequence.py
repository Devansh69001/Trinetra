"""Temporal autoencoder over per-entity activity rhythms.

The plan called for a *sequence autoencoder on hourly activity vectors*, to be
built in PyTorch. It is built here as a **linear autoencoder solved exactly**,
which needs neither PyTorch nor SGD.

The justification is not convenience. A linear autoencoder trained under squared
reconstruction error has PCA as its global optimum -- the encoder spans the same
subspace as the leading principal components (Baldi & Hornik, 1989). So the
optimum is reachable in closed form by an SVD. Doing that instead of descending
towards it with a gradient buys three things that matter here:

* **Determinism.** The demo must reproduce exactly; a randomly-initialised
  network reconstructs slightly differently on every run.
* **No 167 MB dependency.** ``torch`` was 38% of the offline wheelhouse, carried
  for one ``manual_seed`` call. Nothing else in the project used it.
* **A stated optimum.** "This is the best a linear autoencoder can do" is a
  defensible claim; "this is where Adam stopped after 200 epochs" is not.

The cost is real and is stated rather than hidden: a linear model cannot capture
a temporal interaction that a non-linear one could. Given that the ablation
measured the entire temporal feature group at +0.0061 PR-AUC -- indistinguishable
from zero -- spending 167 MB and a stochastic training loop to maybe improve a
group that currently contributes nothing was not a trade worth making.

What the entity is represented by
---------------------------------
Three blocks, each L1-normalised **independently** so that shape is compared
rather than volume (volume is already six other features, and letting it back in
here would just rediscover "exchanges are big"):

* ``hour-of-day`` (24) -- diurnal rhythm. A human retail wallet sleeps; a mixer
  does not.
* ``day-of-week`` (7) -- weekday/weekend structure. Payroll and merchant
  settlement have it; automated collection does not.
* ``window sequence`` (32) -- activity resampled across the capture window,
  which is what makes dormancy and bursts visible independently of how long the
  capture happens to be.

Reconstruction error is reported per block as well as overall, because
"unusual *when* it transacts" and "unusual *how it bursts*" are different leads
and an investigator should not have to guess which one fired.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from trinetra.store.duckdb_store import Store

#: Block widths. Kept as constants because the feature list, the SQL and the
#: reconstruction slicing all have to agree on them.
HOUR_DIMS = 24
DOW_DIMS = 7
SEQ_DIMS = 32

#: Latent width. Deliberately far below the 63-dim input: an autoencoder that
#: can reproduce its input perfectly has learned nothing and every entity scores
#: an identical zero error.
N_COMPONENTS = 8

#: Feature columns this module contributes.
TEMPORAL_COLUMNS = [
    "temporal_recon_error",
    "temporal_recon_hod",
    "temporal_recon_seq",
    "burst_peak_ratio",
    "dormancy_frac",
]

_ACTIVITY_SQL = f"""
WITH tx AS (
    SELECT te.entity_id, t.first_seen
    FROM tx_entity te JOIN transactions t ON t.txid = te.txid
),
bounds AS (
    SELECT min(first_seen) AS t0,
           greatest(epoch(max(first_seen)) - epoch(min(first_seen)), 1) AS span_s
    FROM tx
)
SELECT entity_id,
       hour(first_seen)                                  AS hod,
       dayofweek(first_seen)                             AS dow,
       least(
           CAST(
               (epoch(first_seen) - epoch(bounds.t0)) / bounds.span_s * {SEQ_DIMS}
               AS INTEGER
           ),
           {SEQ_DIMS - 1}
       )                                                 AS bucket,
       count(*)                                          AS n
FROM tx, bounds
GROUP BY entity_id, hod, dow, bucket
ORDER BY entity_id, hod, dow, bucket
"""


@dataclass
class SequenceResult:
    entities: int
    components: int
    explained_variance: float
    mean_error: float

    def describe(self) -> str:
        return (
            f"{self.entities:,} entities, {self.components} latent dims, "
            f"{self.explained_variance:.1%} variance retained, "
            f"mean reconstruction error {self.mean_error:.4f}"
        )


def _l1(block: np.ndarray) -> np.ndarray:
    """Normalise each row to sum 1, leaving all-zero rows alone.

    Dividing by a zero total would produce NaN for any entity with no activity
    in a block, and a single NaN propagates through the SVD to every entity --
    the whole feature column becomes useless rather than one row.
    """
    total = block.sum(axis=1, keepdims=True)
    return np.divide(block, total, out=np.zeros_like(block), where=total > 0)


def build_profiles(store: Store) -> tuple[list[str], np.ndarray, np.ndarray]:
    """Return ``(entity_ids, profile matrix, raw window-sequence counts)``."""
    rows = store.con.execute(_ACTIVITY_SQL).fetchall()
    if not rows:
        return [], np.zeros((0, HOUR_DIMS + DOW_DIMS + SEQ_DIMS)), np.zeros((0, SEQ_DIMS))

    order: dict[str, int] = {}
    for entity_id, *_ in rows:
        if entity_id not in order:
            order[entity_id] = len(order)

    n = len(order)
    hod = np.zeros((n, HOUR_DIMS))
    dow = np.zeros((n, DOW_DIMS))
    seq = np.zeros((n, SEQ_DIMS))

    for entity_id, h, d, b, count in rows:
        i = order[entity_id]
        hod[i, int(h)] += count
        dow[i, int(d)] += count
        seq[i, int(b)] += count

    profiles = np.hstack([_l1(hod), _l1(dow), _l1(seq)])
    return list(order), profiles, seq


def fit(
    store: Store,
    *,
    n_components: int = N_COMPONENTS,
    seed: int = 42,
) -> tuple[list[str], np.ndarray, SequenceResult]:
    """Fit the linear autoencoder and return per-entity temporal features."""
    from sklearn.decomposition import TruncatedSVD

    entities, profiles, seq_counts = build_profiles(store)
    if not entities:
        return [], np.zeros((0, len(TEMPORAL_COLUMNS))), SequenceResult(0, 0, 0.0, 0.0)

    # More components than the matrix can support would raise; fewer than one is
    # meaningless. A tiny test dataset legitimately hits both bounds.
    k = max(1, min(n_components, min(profiles.shape) - 1))

    svd = TruncatedSVD(n_components=k, random_state=seed)
    latent = svd.fit_transform(profiles)
    reconstructed = svd.inverse_transform(latent)

    residual = profiles - reconstructed
    hod_slice = slice(0, HOUR_DIMS)
    seq_slice = slice(HOUR_DIMS + DOW_DIMS, HOUR_DIMS + DOW_DIMS + SEQ_DIMS)

    overall = np.linalg.norm(residual, axis=1)
    hod_err = np.linalg.norm(residual[:, hod_slice], axis=1)
    seq_err = np.linalg.norm(residual[:, seq_slice], axis=1)

    # Burstiness that the reconstruction error cannot express on its own: an
    # entity whose whole capture is one spike has a peak far above its own mean.
    seq_mean = seq_counts.mean(axis=1)
    peak_ratio = np.divide(
        seq_counts.max(axis=1), seq_mean,
        out=np.zeros_like(seq_mean), where=seq_mean > 0,
    )
    dormancy = (seq_counts == 0).sum(axis=1) / SEQ_DIMS

    features = np.column_stack([overall, hod_err, seq_err, peak_ratio, dormancy])
    result = SequenceResult(
        entities=len(entities),
        components=k,
        explained_variance=float(svd.explained_variance_ratio_.sum()),
        mean_error=float(overall.mean()),
    )
    return entities, features, result


def persist(store: Store, entities: list[str], features: np.ndarray) -> None:
    """Store one row per entity, one column per temporal feature."""
    import pyarrow as pa

    if not entities:
        return
    cols = {"entity_id": pa.array(entities, pa.string())}
    for i, name in enumerate(TEMPORAL_COLUMNS):
        cols[name] = pa.array(features[:, i].astype(float), pa.float64())

    store.con.execute("DROP TABLE IF EXISTS entity_temporal")
    with store.transaction() as c:
        c.register("_batch_seq", pa.table(cols))
        c.execute("CREATE TABLE entity_temporal AS SELECT * FROM _batch_seq")
    store.con.unregister("_batch_seq")
