"""Isolation Forest baseline and alert generation.

Unsupervised on purpose. The ground-truth labels exist, but a detector that
needs them is useless on real traffic where nobody has labelled anything. This
model sees only the feature table and asks a single question: which entities sit
in sparse regions of behaviour space?

Scope, stated plainly: this is the *baseline* leg of the planned ensemble, not
the finished system. There is no autoencoder, no graph embedding, no supervised
classifier and no calibration here yet. The 0-100 risk score is a rank
percentile, which makes it comparable and orderable but **not** a probability --
so it must never be quoted as a confidence.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
import pyarrow as pa

from trinetra.config import DEFAULT_SEED
from trinetra.features.assemble import FEATURE_COLUMNS
from trinetra.store.duckdb_store import Store

MODEL_NAME = "isolation_forest_v1"

#: Features spanning orders of magnitude, log-compressed before scaling.
_LOG_FEATURES = (
    "tx_count", "n_addresses", "total_out", "mean_out", "std_out", "max_out",
    "max_n_outputs", "distinct_ips", "tx_per_active_day", "mean_interarrival_h",
    "g_in_degree", "g_out_degree", "g_community_size", "g_value_throughput",
    "min_cross_country_gap_s",
)


def _load_matrix(store: Store) -> tuple[list[str], np.ndarray]:
    cols = ", ".join(FEATURE_COLUMNS)
    rows = store.con.execute(
        f"SELECT entity_id, {cols} FROM entity_features ORDER BY entity_id"
    ).fetchall()
    if not rows:
        return [], np.empty((0, len(FEATURE_COLUMNS)))
    entity_ids = [r[0] for r in rows]
    matrix = np.array([[float(v) for v in r[1:]] for r in rows], dtype=np.float64)
    return entity_ids, matrix


def score_entities(
    store: Store,
    *,
    seed: int = DEFAULT_SEED,
    contamination: float = 0.03,
    top_k: int = 200,
) -> dict:
    """Fit an Isolation Forest and write a ranked alert list."""
    from sklearn.ensemble import IsolationForest
    from sklearn.preprocessing import RobustScaler

    entity_ids, matrix = _load_matrix(store)
    if not entity_ids:
        raise RuntimeError("entity_features is empty -- run 'trinetra featurize' first")

    # Heavy-tailed magnitude features are log-compressed before scaling.
    # Without this the model simply ranks entities by size: the first run put
    # ten exchanges at the top on "total_out high, tx_count high" and scored at
    # chance (lift 1.02x). Volume is a scale, not a suspicion.
    matrix = matrix.copy()
    for name in _LOG_FEATURES:
        col = FEATURE_COLUMNS.index(name)
        matrix[:, col] = np.log1p(np.clip(matrix[:, col], 0, None))

    # RobustScaler rather than StandardScaler: even after log compression the
    # tails are long, and median/IQR centring is far less sensitive to them.
    scaled = RobustScaler().fit_transform(matrix)

    model = IsolationForest(
        n_estimators=300,
        contamination=contamination,
        random_state=seed,
        n_jobs=-1,
    )
    model.fit(scaled)

    # Lower decision_function means more anomalous; negate so higher = riskier.
    raw = -model.decision_function(scaled)

    # Rank percentile, not a probability. Isolation Forest scores have no
    # calibrated meaning, and presenting one as a confidence would be a
    # misrepresentation. Calibration arrives with the supervised model.
    order = raw.argsort()
    percentile = np.empty_like(raw)
    percentile[order] = np.linspace(0, 100, len(raw))

    contributions = _feature_contributions(entity_ids, scaled)

    ranked = sorted(zip(entity_ids, raw, percentile, strict=True), key=lambda t: -t[1])
    top = ranked[:top_k]

    now = datetime.now(UTC)
    alert_rows = [
        (
            entity_id,
            round(float(pct), 2),
            round(float(score), 6),
            MODEL_NAME,
            rank,
            json.dumps(contributions[entity_id]),
            now,
        )
        for rank, (entity_id, score, pct) in enumerate(top, start=1)
    ]

    store.con.execute("DELETE FROM alerts")
    table = pa.table(
        {
            "entity_id": pa.array([r[0] for r in alert_rows], pa.string()),
            "risk_score": pa.array([r[1] for r in alert_rows], pa.float64()),
            "raw_score": pa.array([r[2] for r in alert_rows], pa.float64()),
            "model": pa.array([r[3] for r in alert_rows], pa.string()),
            "rank": pa.array([r[4] for r in alert_rows], pa.int32()),
            "top_factors": pa.array([r[5] for r in alert_rows], pa.string()),
            "created_at": pa.array([r[6] for r in alert_rows], pa.timestamp("us", tz="UTC")),
        }
    )
    with store.transaction() as c:
        c.register("_batch_alerts", table)
        c.execute(
            "INSERT INTO alerts (entity_id, risk_score, raw_score, model, rank, "
            "top_factors, created_at) SELECT * FROM _batch_alerts"
        )
    store.con.unregister("_batch_alerts")

    store.audit(
        "cli", "score", target="alerts",
        model=MODEL_NAME, scored=len(entity_ids), alerts=len(alert_rows), seed=seed,
    )
    return {
        "entities_scored": len(entity_ids),
        "alerts_written": len(alert_rows),
        "model": MODEL_NAME,
        "contamination": contamination,
        "seed": seed,
    }


def _feature_contributions(entity_ids: list[str], scaled: np.ndarray) -> dict[str, list]:
    """Attribute each entity's score to the features that stand out most.

    A deliberately simple stand-in for SHAP: report the features whose scaled
    value deviates furthest from the population median. It is directionally
    informative and cheap, but it is **not** a true attribution -- it does not
    know what the model actually used. TreeSHAP on the supervised model in
    Phase 4 replaces it, and the dashboard labels these as indicators rather
    than explanations.
    """
    median = np.median(scaled, axis=0)
    deviation = scaled - median

    out: dict[str, list] = {}
    for i, entity_id in enumerate(entity_ids):
        top = np.abs(deviation[i]).argsort()[::-1][:5]
        out[entity_id] = [
            {
                "feature": FEATURE_COLUMNS[j],
                "z": round(float(deviation[i][j]), 3),
                "direction": "high" if deviation[i][j] > 0 else "low",
            }
            for j in top
            if abs(deviation[i][j]) > 0.1
        ]
    return out


def top_factors_by_entity(store: Store) -> dict[str, list]:
    rows = store.con.execute("SELECT entity_id, top_factors FROM alerts").fetchall()
    return {eid: json.loads(factors or "[]") for eid, factors in rows}
