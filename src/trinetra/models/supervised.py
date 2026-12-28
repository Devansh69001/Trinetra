"""Supervised typology classifier (XGBoost) with SHAP attribution.

The unsupervised leg answers "which entities are unusual". This one answers
"which entities look like the patterns we know about", and it is where detection
accuracy actually comes from: an Isolation Forest cannot learn that a high
out-degree matters for layering but not for a mining pool, because nothing tells
it what layering is.

Three honesty constraints, all load-bearing:

**The labels are ours.** They come from the generator, so these metrics measure
whether the model recovers patterns we injected -- a real test of the method,
and not a claim about real-world accuracy. The write-up must say so plainly.

**Leakage control is by entity, and only by entity.** Each entity appears in
exactly one fold, so no entity is scored by a model that saw it. A *temporal*
holdout is not offered, and that is a deliberate omission rather than an
oversight: every feature here aggregates the entity's whole lifetime, so
splitting on time would leak the future into the training rows regardless of
which fold they landed in. Fixing that properly means recomputing features over
rolling windows, which is a larger change than this module.

**Positives are scarce.** At a realistic ~2% prevalence a single train/test split
puts a handful of positives in test and the resulting number would be noise.
Stratified cross-validation is used instead, and the spread across folds is
reported alongside the mean -- a mean without a spread would imply precision the
data cannot support.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa

from trinetra.config import DEFAULT_SEED, PATHS
from trinetra.features.assemble import FEATURE_COLUMNS
from trinetra.models.evaluate import BENIGN, label_clusters, load_address_labels
from trinetra.store.duckdb_store import Store

#: v2 is multi-class: benign plus one class per typology. v1 was a single
#: illicit-versus-benign model, and on identical folds it scored 0.07 PR-AUC
#: below this one (`trinetra eval --ablation` reports the comparison). Seven
#: typologies with different shapes -- a peel chain and a ransomware collection
#: share almost nothing -- were being forced into one decision surface.
MODEL_NAME = "xgboost_typology_v2"

#: Folds for cross-validation. Five keeps at least a few positives per fold at
#: the prevalences this dataset produces.
N_FOLDS = 5


# --------------------------------------------------------------------------- #
# the multi-class model, shared by train, fuse and the ablation               #
# --------------------------------------------------------------------------- #


def class_labels(typologies: list[str]) -> tuple[list[str], np.ndarray]:
    """Class names and each entity's class index. Class 0 is always benign."""
    classes = [BENIGN, *sorted(set(typologies) - {BENIGN})]
    index = {c: i for i, c in enumerate(classes)}
    return classes, np.array([index[t] for t in typologies], dtype=int)


def _classifier(seed: int, n_present: int):
    from xgboost import XGBClassifier

    return XGBClassifier(
        n_estimators=350, max_depth=4, learning_rate=0.06, subsample=0.85,
        colsample_bytree=0.8, min_child_weight=2, reg_lambda=1.5,
        # XGBoost's multi-class objective refuses exactly two classes, which a
        # training fold of a small dataset can hold; binary is the same model then.
        objective="multi:softprob" if n_present > 2 else "binary:logistic",
        random_state=seed, n_jobs=-1, tree_method="hist",
    )


def fit_classes(x: np.ndarray, cls: np.ndarray, seed: int = DEFAULT_SEED):
    """Fit on the classes present in ``cls``. Returns (model, present).

    ``present`` maps the model's local class indices back to global ones: a
    training fold of a small dataset can lack a rare typology entirely, and
    XGBoost requires contiguous labels. Classes are weighted to balance --
    benign outnumbers the rarest typology several hundred to one, and an
    unweighted model would learn to say "benign".
    """
    present = np.unique(cls)
    if len(present) < 2:
        return None, present
    local = np.searchsorted(present, cls)
    counts = np.bincount(local)
    weights = (len(local) / (len(present) * counts))[local]
    model = _classifier(seed, len(present))
    model.fit(x, local, sample_weight=weights)
    return model, present


def predict_classes(model, present: np.ndarray, x: np.ndarray, n_classes: int) -> np.ndarray:
    """Probabilities over every global class; absent classes get zero."""
    out = np.zeros((len(x), n_classes))
    if model is None:
        out[:, present[0]] = 1.0
    else:
        out[:, present] = model.predict_proba(x)
    return out


def oof_class_proba(
    x: np.ndarray, cls: np.ndarray, n_classes: int, seed: int = DEFAULT_SEED,
) -> tuple[np.ndarray, list[np.ndarray]]:
    """Out-of-fold class probabilities, and the test indices of each fold.

    Folds are stratified on the typology rather than the binary label, so every
    class is spread across folds instead of landing in one by chance.
    """
    import warnings

    from sklearn.model_selection import StratifiedKFold

    n_splits = min(N_FOLDS, max(2, int((cls > 0).sum())))
    proba = np.zeros((len(cls), n_classes))
    folds = []
    with warnings.catch_warnings():
        # A typology with fewer members than folds is expected on small
        # datasets and handled by fit_classes; the warning adds nothing.
        warnings.filterwarnings("ignore", message="The least populated class")
        splits = list(StratifiedKFold(n_splits=n_splits, shuffle=True,
                                      random_state=seed).split(x, cls))
    for tr, te in splits:
        model, present = fit_classes(x[tr], cls[tr], seed)
        proba[te] = predict_classes(model, present, x[te], n_classes)
        folds.append(te)
    return proba, folds


def illicit_score(proba: np.ndarray) -> np.ndarray:
    """The ranking score: probability of any typology, 1 - P(benign)."""
    return 1.0 - proba[:, 0]


def likeliest_typology(proba: np.ndarray, classes: list[str]) -> tuple[list[str], np.ndarray]:
    """The typology each entity most resembles, and its probability."""
    if proba.shape[1] < 2:
        return [BENIGN] * len(proba), np.zeros(len(proba))
    best = np.argmax(proba[:, 1:], axis=1) + 1
    return [classes[b] for b in best], proba[np.arange(len(proba)), best]


@dataclass
class TrainResult:
    entities: int = 0
    positives: int = 0
    base_rate: float = 0.0
    folds: int = 0
    pr_auc_mean: float = 0.0
    pr_auc_std: float = 0.0
    roc_auc_mean: float = 0.0
    per_typology_recall: dict[str, float] = field(default_factory=dict)
    top_features: list[tuple[str, float]] = field(default_factory=list)
    model_path: str = ""
    warning: str = ""

    def to_dict(self) -> dict:
        return {
            "model": MODEL_NAME,
            "computed_at": datetime.now(UTC).isoformat(),
            "entities": self.entities,
            "positives": self.positives,
            "base_rate": round(self.base_rate, 5),
            "folds": self.folds,
            "pr_auc_mean": round(self.pr_auc_mean, 4),
            "pr_auc_std": round(self.pr_auc_std, 4),
            "roc_auc_mean": round(self.roc_auc_mean, 4),
            "per_typology_recall": self.per_typology_recall,
            "top_features": [(f, round(v, 4)) for f, v in self.top_features],
            "warning": self.warning,
        }


def _load(store: Store, truth_dir: Path) -> tuple[list[str], np.ndarray, np.ndarray, list[str]]:
    """Feature matrix, binary labels, and the typology of each entity."""
    cols = ", ".join(FEATURE_COLUMNS)
    rows = store.con.execute(
        f"SELECT entity_id, {cols} FROM entity_features ORDER BY entity_id"
    ).fetchall()
    if not rows:
        raise RuntimeError("entity_features is empty -- run `trinetra featurize` first")

    entity_ids = [r[0] for r in rows]
    x = np.array([[float(v) for v in r[1:]] for r in rows], dtype=np.float64)

    cluster_labels = label_clusters(store, load_address_labels(truth_dir))
    typologies = [cluster_labels.get(e, BENIGN) for e in entity_ids]
    y = np.array([0 if t == BENIGN else 1 for t in typologies], dtype=int)
    return entity_ids, x, y, typologies


def train(
    store: Store,
    truth_dir: Path | None = None,
    *,
    seed: int = DEFAULT_SEED,
    write_alerts: bool = True,
    top_k: int = 200,
) -> TrainResult:
    """Cross-validate, then fit on everything and score every entity."""
    from sklearn.metrics import average_precision_score, roc_auc_score

    truth_dir = truth_dir or PATHS.generated
    entity_ids, x, y, typologies = _load(store, truth_dir)

    result = TrainResult(
        entities=len(entity_ids),
        positives=int(y.sum()),
        base_rate=float(y.mean()),
    )
    if result.positives < N_FOLDS * 2:
        result.warning = (
            f"only {result.positives} positive entities. Cross-validated metrics "
            f"below are computed but should be read as indicative at best -- "
            f"generate a larger dataset for a number worth quoting."
        )

    # ---- cross-validation -------------------------------------------------
    classes, cls = class_labels(typologies)
    proba, folds = oof_class_proba(x, cls, len(classes), seed)
    oof = illicit_score(proba)
    pr_aucs, roc_aucs = [], []
    for test_idx in folds:
        if y[test_idx].any() and not y[test_idx].all():
            pr_aucs.append(average_precision_score(y[test_idx], oof[test_idx]))
            roc_aucs.append(roc_auc_score(y[test_idx], oof[test_idx]))

    result.folds = len(folds)
    result.pr_auc_mean = float(np.mean(pr_aucs)) if pr_aucs else 0.0
    result.pr_auc_std = float(np.std(pr_aucs)) if pr_aucs else 0.0
    result.roc_auc_mean = float(np.mean(roc_aucs)) if roc_aucs else 0.0

    # Per-typology recall measured on out-of-fold predictions only -- every
    # entity scored by a model that never saw it.
    cutoff = np.sort(oof)[::-1][: min(top_k, len(oof))][-1] if len(oof) else 1.0
    by_typology: dict[str, list[int]] = {}
    for i, t in enumerate(typologies):
        if t != BENIGN:
            by_typology.setdefault(t, []).append(i)
    result.per_typology_recall = {
        t: round(float(np.mean([oof[i] >= cutoff for i in idxs])), 3)
        for t, idxs in sorted(by_typology.items())
    }

    # ---- final model ------------------------------------------------------
    final, present = fit_classes(x, cls, seed)
    if final is None:
        raise RuntimeError("only one class in the labels -- nothing to learn")

    importances = sorted(
        zip(FEATURE_COLUMNS, final.feature_importances_, strict=True),
        key=lambda kv: -kv[1],
    )
    result.top_features = [(f, float(v)) for f, v in importances[:15]]

    PATHS.models.mkdir(parents=True, exist_ok=True)
    model_path = PATHS.models / f"{MODEL_NAME}.json"
    final.save_model(str(model_path))
    result.model_path = str(model_path)

    manifest = {
        "model": MODEL_NAME,
        "trained_at": datetime.now(UTC).isoformat(),
        "seed": seed,
        "features": list(FEATURE_COLUMNS),
        "entities": result.entities,
        "positives": result.positives,
        "cv_pr_auc_mean": round(result.pr_auc_mean, 4),
        "cv_pr_auc_std": round(result.pr_auc_std, 4),
        "classes": classes,
        "score": "1 - P(benign), multi-class, class-balanced weights",
        "label_source": "synthetic generator ground truth -- not real-world labels",
    }
    (PATHS.models / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if write_alerts:
        # Out-of-fold scores are written, not the final model's in-sample
        # predictions. In-sample scores on a boosted tree are close to perfect
        # and would make the alert queue -- and any screenshot of it -- a lie.
        typology, typology_prob = likeliest_typology(proba, classes)
        _write_alerts(store, entity_ids, oof, final, present, x, typology, typology_prob,
                      classes, top_k=top_k)

    store.audit(
        "cli", "train", target=MODEL_NAME,
        entities=result.entities, positives=result.positives,
        cv_pr_auc=round(result.pr_auc_mean, 4), seed=seed,
    )
    return result


def shap_factors(
    model, x: np.ndarray, top: int = 5, classes: np.ndarray | None = None,
) -> list[list[dict]]:
    """The largest TreeSHAP contributions for each row of ``x``, as alert factors.

    TreeSHAP is exact for tree ensembles and fast enough to run on the whole
    alert list, so every alert carries a real attribution rather than the
    deviation heuristic the unsupervised leg had to use.

    For a multi-class model ``classes`` gives, per row, the model's own class
    index to explain -- the typology that entity most resembles, which says
    far more to an analyst than why it is "not benign". A binary model has one
    margin, and that is what is explained.
    """
    import shap

    shap_values = shap.TreeExplainer(model).shap_values(x)
    if shap_values.ndim == 3:
        if classes is None:
            raise ValueError("a multi-class model needs a class to explain per row")
        shap_values = shap_values[np.arange(len(x)), :, classes]
    out = []
    for row in shap_values:
        contributions = sorted(
            zip(FEATURE_COLUMNS, row, strict=True), key=lambda kv: -abs(kv[1])
        )[:top]
        out.append([
            {"feature": f, "z": round(float(v), 4), "direction": "high" if v > 0 else "low"}
            for f, v in contributions
            if abs(v) > 1e-6
        ])
    return out


def explained_rows(
    entity_ids: list[str],
    order: np.ndarray,
    display: np.ndarray,
    raw: np.ndarray,
    model,
    present: np.ndarray,
    x: np.ndarray,
    typology: list[str],
    typology_prob: np.ndarray,
    classes: list[str],
    model_name: str,
) -> list[dict]:
    """One alert row per entity in ``order``, explained by the typology it most
    resembles. ``display`` is what the analyst sees (0-1), ``raw`` what it was
    ranked by."""
    local = np.searchsorted(present, [classes.index(typology[i]) for i in order])
    all_factors = shap_factors(model, x[order], classes=local)
    now = datetime.now(UTC)
    return [
        {
            "entity_id": entity_ids[idx],
            "risk_score": round(float(display[idx]) * 100, 2),
            "raw_score": float(raw[idx]),
            "model": model_name,
            "rank": rank,
            "top_factors": json.dumps(all_factors[rank - 1]),
            "created_at": now,
            "typology": typology[idx],
            "typology_prob": round(float(typology_prob[idx]), 4),
        }
        for rank, idx in enumerate(order, start=1)
    ]


def replace_alerts(store: Store, rows: list[dict]) -> None:
    """Replace the whole alert queue in one transaction."""
    table = pa.table({
        "entity_id": pa.array([r["entity_id"] for r in rows], pa.string()),
        "risk_score": pa.array([r["risk_score"] for r in rows], pa.float64()),
        "raw_score": pa.array([r["raw_score"] for r in rows], pa.float64()),
        "model": pa.array([r["model"] for r in rows], pa.string()),
        "rank": pa.array([r["rank"] for r in rows], pa.int32()),
        "top_factors": pa.array([r["top_factors"] for r in rows], pa.string()),
        "created_at": pa.array([r["created_at"] for r in rows], pa.timestamp("us", tz="UTC")),
        "typology": pa.array([r["typology"] for r in rows], pa.string()),
        "typology_prob": pa.array([r["typology_prob"] for r in rows], pa.float64()),
    })
    store.con.execute("DELETE FROM alerts")
    with store.transaction() as c:
        c.register("_batch_alerts", table)
        c.execute(
            "INSERT INTO alerts (entity_id, risk_score, raw_score, model, rank, top_factors, "
            "created_at, typology, typology_prob) SELECT * FROM _batch_alerts"
        )
    store.con.unregister("_batch_alerts")


def _write_alerts(
    store: Store,
    entity_ids: list[str],
    scores: np.ndarray,
    model,
    present: np.ndarray,
    x: np.ndarray,
    typology: list[str],
    typology_prob: np.ndarray,
    classes: list[str],
    *,
    top_k: int,
) -> None:
    """Replace the alert queue with supervised, SHAP-explained alerts."""
    order = np.argsort(scores)[::-1][:top_k]
    replace_alerts(store, explained_rows(
        entity_ids, order, scores, scores, model, present, x, typology, typology_prob,
        classes, MODEL_NAME,
    ))
