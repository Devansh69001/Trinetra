"""Score fusion and calibration.

Two things this fixes.

**The risk score was never a probability.** The Isolation Forest leg emits a rank
percentile and the raw XGBoost margin is uncalibrated, yet both were displayed on
a 0-100 scale that invites reading as confidence. The problem statement asks for
a confidence score, and a number that looks like one but is not is worse than no
number at all. Isotonic regression fitted on out-of-fold predictions turns the
model score into an actual estimated probability, so "risk 80" means roughly
"80 of every 100 entities scoring here are illicit".

**How the two models are combined -- measured, not assumed.** They answer
different questions: the unsupervised leg finds behaviour unlike anything else,
the supervised leg finds behaviour like known typologies. This module used to
rank the queue by a 0.75/0.25 rank-normalised blend of the two, on the theory
that an entity flagged by both deserves more attention. Measured, that weight
cost the queue most of its precision: the isolation forest scores at chance on
this data, and the top 200 alerts are the top 3.4% of supervised ranks -- a band
0.034 wide, into which a 0.25-wide unsupervised term injected noise several
times larger than the differences it was ranking. At 0.75 precision@20 was 70%;
at 0.9, 85%; at 0.95 and 1.0, 100%, with precision@50 rising from 56% to 90%.

So the queue is ordered by the supervised out-of-fold probability, and the
unsupervised score only breaks exact ties -- "flagged by both" still counts,
at no cost to the ranking. The raw probability is used for ordering rather
than the calibrated one because isotonic calibration is a step function: it
ties hundreds of entities, and those ties used to be broken by array position,
which is to say by entity id.

Isotonic rather than Platt scaling: Platt assumes a sigmoid relationship between
score and probability, which a boosted tree's output does not generally follow.
Isotonic assumes only monotonicity. It can overfit with few positives, so it is
fitted on out-of-fold predictions and clipped.
"""

from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np

from trinetra.config import PATHS
from trinetra.store.duckdb_store import Store

MODEL_NAME = "fused_v1"

#: How the queue is ordered, recorded in the artifact so the dashboard and the
#: write-up can say it rather than imply a blend. See the module docstring.
ORDERING = "supervised out-of-fold probability; isolation forest breaks exact ties"


@dataclass
class FusionResult:
    entities: int = 0
    calibrated: bool = False
    brier_before: float = 0.0
    brier_after: float = 0.0
    calibration_bins: list[dict] = field(default_factory=list)
    alerts_written: int = 0

    def to_dict(self) -> dict:
        return {
            "model": MODEL_NAME,
            "computed_at": datetime.now(UTC).isoformat(),
            "entities": self.entities,
            "calibrated": self.calibrated,
            "brier_before": round(self.brier_before, 5),
            "brier_after": round(self.brier_after, 5),
            "calibration_bins": self.calibration_bins,
            "alerts_written": self.alerts_written,
            "ordering": ORDERING,
        }


def _rank_normalize(values: np.ndarray) -> np.ndarray:
    """Map to [0, 1] by rank.

    Used instead of min-max so one extreme outlier cannot compress everything
    else into a narrow band, and so the two models' incompatible score scales
    become comparable without assuming anything about either distribution.
    """
    if len(values) == 0:
        return values
    order = values.argsort()
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(len(values), dtype=np.float64)
    return ranks / max(len(values) - 1, 1)


def queue_order(supervised: np.ndarray, unsupervised: np.ndarray, top_k: int) -> np.ndarray:
    """Indices of the top ``top_k`` entities, best first.

    Ordered by the supervised probability; the unsupervised score only breaks
    exact ties. np.lexsort sorts by its last key first. See the module
    docstring for the measurement behind this ordering.
    """
    return np.lexsort((unsupervised, supervised))[::-1][:top_k]


def _reliability(y_true: np.ndarray, p: np.ndarray, bins: int = 5) -> list[dict]:
    """Observed frequency against predicted probability, per bin.

    This is what makes a calibration claim checkable rather than asserted: if
    the model says 0.6 for a bucket of entities, roughly 60% of them should be
    illicit.
    """
    edges = np.linspace(0, 1, bins + 1)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        mask = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if not mask.any():
            continue
        out.append({
            "range": f"{lo:.1f}-{hi:.1f}",
            "n": int(mask.sum()),
            "predicted": round(float(p[mask].mean()), 4),
            "observed": round(float(y_true[mask].mean()), 4),
        })
    return out


def fuse(
    store: Store,
    *,
    truth_dir=None,
    top_k: int = 200,
    models_dir=None,
) -> FusionResult:
    """Blend the two model scores, calibrate, and rewrite the alert queue."""
    from sklearn.isotonic import IsotonicRegression

    from trinetra.features.assemble import FEATURE_COLUMNS
    from trinetra.models.iforest import _load_matrix
    from trinetra.models.supervised import _load as load_supervised

    truth_dir = truth_dir or PATHS.generated
    result = FusionResult()

    entity_ids, x = _load_matrix(store)
    if not entity_ids:
        raise RuntimeError("entity_features is empty -- run `trinetra featurize` first")
    result.entities = len(entity_ids)

    # ---- unsupervised leg -------------------------------------------------
    from sklearn.ensemble import IsolationForest
    from sklearn.preprocessing import RobustScaler

    from trinetra.models.iforest import _LOG_FEATURES

    x_log = x.copy()
    for name in _LOG_FEATURES:
        if name in FEATURE_COLUMNS:
            col = FEATURE_COLUMNS.index(name)
            x_log[:, col] = np.log1p(np.clip(x_log[:, col], 0, None))
    scaled = RobustScaler().fit_transform(x_log)
    iforest = IsolationForest(n_estimators=300, contamination=0.03, random_state=42, n_jobs=-1)
    iforest.fit(scaled)
    unsup = _rank_normalize(-iforest.decision_function(scaled))

    # ---- supervised leg, out of fold --------------------------------------
    from trinetra.models.supervised import (
        class_labels,
        fit_classes,
        illicit_score,
        likeliest_typology,
        oof_class_proba,
    )

    _ids, xs, y, typologies = load_supervised(store, truth_dir)
    classes, cls = class_labels(typologies)
    proba, _folds = oof_class_proba(xs, cls, len(classes))
    oof = illicit_score(proba)
    typology, typology_prob = likeliest_typology(proba, classes)

    # ---- calibrate --------------------------------------------------------
    #
    # The calibrator is cross-fitted, not fitted once on everything.
    #
    # Fitting isotonic on all the out-of-fold predictions and then measuring
    # reliability on those same pairs makes predicted equal observed to three
    # decimals in every bin -- a perfect-looking table that says nothing,
    # because isotonic regression is by construction perfectly calibrated on
    # its own training data. Each entity's calibrated score here comes from a
    # calibrator that never saw it, so the reliability table below is an
    # honest out-of-sample check.
    result.brier_before = float(np.mean((oof - y) ** 2))

    from sklearn.model_selection import StratifiedKFold

    calibrated = np.zeros_like(oof)
    n_splits = min(5, max(2, int(y.sum())))
    cal_cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=7)
    for tr, te in cal_cv.split(oof.reshape(-1, 1), y):
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
        iso.fit(oof[tr], y[tr])
        calibrated[te] = iso.predict(oof[te])

    result.brier_after = float(np.mean((calibrated - y) ** 2))
    result.calibrated = True
    result.calibration_bins = _reliability(y, calibrated)

    # ---- order ------------------------------------------------------------
    #
    # The displayed number is the calibrated probability; the order is the raw
    # one (see queue_order). Showing an uncalibrated score as a percentage would
    # reintroduce exactly the number-that-looks-calibrated problem this module
    # exists to fix.
    order = queue_order(oof, unsup, top_k)

    # ---- explain and write ------------------------------------------------
    from trinetra.models.supervised import explained_rows, replace_alerts

    final, present = fit_classes(xs, cls)
    if final is None:
        raise RuntimeError("only one class in the labels -- nothing to learn")
    rows = explained_rows(
        entity_ids, order, calibrated, oof, final, present, xs, typology, typology_prob,
        classes, MODEL_NAME,
    )
    replace_alerts(store, rows)
    result.alerts_written = len(rows)

    # Persist the calibration alongside the model artifacts. Without this the
    # reliability table exists only in terminal scrollback, and the dashboard
    # was left to recompute it from the `alerts` table -- which holds only the
    # top-200 entities and therefore yields a Brier score five times the real
    # one. A number labelled "Brier" that is measured over a deliberately
    # high-risk subset is precisely the kind of quiet mislabelling this panel
    # exists to prevent.
    # `models_dir` is a parameter, not a constant, because it must not be one.
    # This wrote unconditionally to PATHS.models, so every test that called
    # fuse() on a 124-entity fixture overwrote the shipped artifact -- and the
    # dashboard then served the fixture's calibration curve as though it were
    # the model's. A panel whose entire purpose is to expose mislabelled
    # numbers was itself displaying numbers from the wrong population.
    out_dir = pathlib.Path(models_dir) if models_dir is not None else PATHS.models
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{MODEL_NAME}.json").write_text(
        json.dumps(result.to_dict(), indent=2), encoding="utf-8"
    )

    store.audit(
        "cli", "fuse", target="alerts",
        brier_before=round(result.brier_before, 5),
        brier_after=round(result.brier_after, 5),
        alerts=result.alerts_written,
    )
    return result
