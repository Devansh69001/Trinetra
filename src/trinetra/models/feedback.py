"""Analyst feedback loop: what to review next, and retraining on the answers.

Two halves, and the first is the one that matters more.

**Selection.** An analyst has time for a handful of entities, and the top of the
alert queue is the wrong place to spend it once the top has been worked. The
model already believes those. What it needs is the cases it is *least sure*
about, because a label there moves the decision boundary, while a label on
something scored 0.99 mostly confirms what the model already encoded. This is
classical uncertainty sampling: rank by proximity to the 0.5 decision boundary.

Ranking purely by uncertainty, though, sends an investigator to look at entities
nobody cares about — maximally ambiguous and entirely unimportant. So selection
blends uncertainty with the model's own risk estimate, which keeps the queue
both informative to the model and worth an analyst's afternoon. The weighting is
exposed rather than buried, because it is a policy choice, not a fact.

**Retraining.** Analyst labels are folded in on top of the synthetic ground
truth and weighted higher, since one real verdict is worth more than one
simulated one. What this cannot do is tell you the retrained model is *better*:
the only labels available to score it are the ones it just trained on. That is a
real limitation of an active-learning loop with no held-out human-labelled set,
and it is reported rather than hidden -- `retrain` prints how much the model
moved, not a claim that it improved.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from trinetra.config import DEFAULT_SEED, PATHS
from trinetra.store.duckdb_store import Store

#: How much an analyst verdict outweighs a synthetic label during retraining.
#: Above 1 because a human looked at it; finite because a handful of human
#: labels should not be allowed to overwhelm thousands of generated ones.
ANALYST_WEIGHT = 5.0

#: Blend between "the model is unsure" and "the model thinks this matters".
#: 1.0 would be pure uncertainty sampling and would send analysts to look at
#: irrelevant entities; 0.0 would just re-read the top of the queue.
UNCERTAINTY_WEIGHT = 0.65


@dataclass
class ReviewItem:
    entity_id: str
    risk_score: float
    rank: int | None
    uncertainty: float
    value: float
    state: str
    reason: str


@dataclass
class RetrainResult:
    analyst_labels: int = 0
    synthetic_labels: int = 0
    entities: int = 0
    pr_auc_mean: float = 0.0
    pr_auc_std: float = 0.0
    rank_shift_mean: float = 0.0
    rank_shift_max: int = 0
    entered_top_50: list[str] = field(default_factory=list)
    left_top_50: list[str] = field(default_factory=list)
    model_path: Path | None = None

    def to_dict(self) -> dict:
        return {
            "computed_at": datetime.now(UTC).isoformat(),
            "analyst_labels": self.analyst_labels,
            "synthetic_labels": self.synthetic_labels,
            "entities": self.entities,
            "pr_auc_mean": round(self.pr_auc_mean, 4),
            "pr_auc_std": round(self.pr_auc_std, 4),
            "rank_shift_mean": round(self.rank_shift_mean, 2),
            "rank_shift_max": self.rank_shift_max,
            "entered_top_50": self.entered_top_50,
            "left_top_50": self.left_top_50,
        }


# --------------------------------------------------------------------------- #
# selection                                                                    #
# --------------------------------------------------------------------------- #
def next_for_review(store: Store, *, limit: int = 10,
                    uncertainty_weight: float = UNCERTAINTY_WEIGHT) -> list[ReviewItem]:
    """The entities whose labels would teach the model most, worth looking at.

    Already-labelled entities are excluded: asking an analyst to re-decide
    something they have decided is how a review queue loses their trust.
    """
    rows = store.con.execute(
        """
        SELECT a.entity_id, a.risk_score, a.rank, coalesce(c.state, 'new')
        FROM alerts a
        LEFT JOIN case_state c ON c.entity_id = a.entity_id
        WHERE a.entity_id NOT IN (SELECT entity_id FROM analyst_feedback)
        ORDER BY a.rank
        """
    ).fetchall()
    if not rows:
        return []

    items: list[ReviewItem] = []
    for entity_id, score, rank, state in rows:
        p = float(score) / 100.0
        # Peaks at p = 0.5 and falls to 0 at either extreme.
        uncertainty = 1.0 - abs(p - 0.5) * 2.0
        value = uncertainty_weight * uncertainty + (1.0 - uncertainty_weight) * p
        if uncertainty >= 0.6:
            reason = "model is undecided -- a label here moves the boundary"
        elif p >= 0.8:
            reason = "high confidence, unreviewed -- confirms or breaks a pattern"
        else:
            reason = "mid-queue, unreviewed"
        items.append(ReviewItem(entity_id, float(score), int(rank) if rank else None,
                                round(uncertainty, 4), round(value, 4), state, reason))

    items.sort(key=lambda i: i.value, reverse=True)
    return items[:limit]


# --------------------------------------------------------------------------- #
# retraining                                                                   #
# --------------------------------------------------------------------------- #
def _label_vector(store: Store, entity_ids: list[str], truth_dir: Path
                  ) -> tuple[np.ndarray, np.ndarray, int, int]:
    """Merge synthetic ground truth with analyst verdicts.

    Analyst labels win where the two disagree -- that is the entire point of
    collecting them -- and carry a heavier sample weight.
    """
    from trinetra.models.evaluate import BENIGN, label_clusters, load_address_labels

    # label_clusters takes the address->label mapping, not the directory it came
    # from; load_address_labels is what turns one into the other.
    synthetic = label_clusters(store, load_address_labels(truth_dir))
    analyst = dict(
        store.con.execute("SELECT entity_id, label FROM analyst_feedback").fetchall()
    )

    y = np.zeros(len(entity_ids), dtype=int)
    w = np.ones(len(entity_ids), dtype=float)
    n_analyst = 0
    for i, eid in enumerate(entity_ids):
        if eid in analyst:
            y[i] = int(analyst[eid])
            w[i] = ANALYST_WEIGHT
            n_analyst += 1
        else:
            y[i] = 0 if synthetic.get(eid, BENIGN) == BENIGN else 1
    return y, w, n_analyst, int(y.sum()) - n_analyst


def retrain(store: Store, truth_dir: Path | None = None, *, seed: int = DEFAULT_SEED,
            top_k: int = 200) -> RetrainResult:
    """Retrain the supervised leg with analyst labels folded in.

    Reports how far the queue moved rather than whether it improved. With no
    human-labelled holdout there is nothing honest to measure improvement
    against, and inventing one would be worse than saying so.
    """
    from sklearn.metrics import average_precision_score
    from sklearn.model_selection import StratifiedKFold
    from xgboost import XGBClassifier

    from trinetra.models.supervised import _load as load_supervised
    from trinetra.models.supervised import shap_factors

    truth_dir = truth_dir or PATHS.generated
    result = RetrainResult()

    entity_ids, x, _y_synth, _typologies = load_supervised(store, truth_dir)
    if not len(entity_ids):
        raise RuntimeError("no features -- run `trinetra featurize` first")

    y, weights, n_analyst, n_synth = _label_vector(store, list(entity_ids), truth_dir)
    result.entities = len(entity_ids)
    result.analyst_labels = n_analyst
    result.synthetic_labels = n_synth

    if n_analyst == 0:
        raise RuntimeError(
            "no analyst feedback yet -- close a case as confirmed or false_positive, "
            "or use `trinetra feedback`"
        )
    if y.sum() < 2 or (len(y) - y.sum()) < 2:
        raise RuntimeError("need at least two entities on each side to train")

    before = dict(
        store.con.execute("SELECT entity_id, rank FROM alerts").fetchall()
    )

    n_splits = min(5, max(2, int(y.sum())))
    cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
    oof = np.zeros(len(y), dtype=float)
    scores: list[float] = []
    for tr, te in cv.split(x, y):
        model = XGBClassifier(
            n_estimators=350, max_depth=4, learning_rate=0.06, subsample=0.85,
            colsample_bytree=0.8, min_child_weight=2, reg_lambda=1.5,
            scale_pos_weight=float((len(y) - y.sum()) / max(y.sum(), 1)),
            eval_metric="aucpr", random_state=seed, n_jobs=-1, tree_method="hist",
        )
        model.fit(x[tr], y[tr], sample_weight=weights[tr])
        oof[te] = model.predict_proba(x[te])[:, 1]
        if y[te].any() and not y[te].all():
            scores.append(average_precision_score(y[te], oof[te]))

    result.pr_auc_mean = float(np.mean(scores)) if scores else 0.0
    result.pr_auc_std = float(np.std(scores)) if scores else 0.0

    # Rewrite the queue from out-of-fold scores, exactly as `train` does.
    order = np.argsort(-oof)[:top_k]
    after = {str(entity_ids[i]): rank for rank, i in enumerate(order, start=1)}

    shifts = [abs(before[e] - after[e]) for e in after if e in before]
    result.rank_shift_mean = float(np.mean(shifts)) if shifts else 0.0
    result.rank_shift_max = int(max(shifts)) if shifts else 0
    top_before = {e for e, r in before.items() if r <= 50}
    top_after = {e for e, r in after.items() if r <= 50}
    result.entered_top_50 = sorted(top_after - top_before)
    result.left_top_50 = sorted(top_before - top_after)

    # Explain the retrained ranking the way `train` and `fuse` explain theirs:
    # TreeSHAP on a final fit over everything, analyst weights included. The
    # queue used to carry one placeholder factor, "analyst_feedback" at 0.00,
    # which the dashboard then displayed under "TreeSHAP attribution".
    final = XGBClassifier(
        n_estimators=350, max_depth=4, learning_rate=0.06, subsample=0.85,
        colsample_bytree=0.8, min_child_weight=2, reg_lambda=1.5,
        scale_pos_weight=float((len(y) - y.sum()) / max(y.sum(), 1)),
        eval_metric="aucpr", random_state=seed, n_jobs=-1, tree_method="hist",
    )
    final.fit(x, y, sample_weight=weights)
    factors = shap_factors(final, x[order])

    _write_queue(store, entity_ids, oof, order, factors)
    store.audit("cli", "retrain", target="alerts", analyst_labels=n_analyst,
                pr_auc=round(result.pr_auc_mean, 4),
                rank_shift_mean=round(result.rank_shift_mean, 2))
    return result


def _write_queue(store, entity_ids, oof, order, factors) -> None:
    """Replace the alert queue with the retrained, SHAP-explained ranking."""
    import json as _json

    import pyarrow as pa

    now = datetime.now(UTC)
    rows = [
        (str(entity_ids[i]), round(float(oof[i]) * 100, 2), float(oof[i]),
         "feedback_v1", rank, _json.dumps(factors[rank - 1]), now)
        for rank, i in enumerate(order, start=1)
    ]
    table = pa.table({
        "entity_id": pa.array([r[0] for r in rows], pa.string()),
        "risk_score": pa.array([r[1] for r in rows], pa.float64()),
        "raw_score": pa.array([r[2] for r in rows], pa.float64()),
        "model": pa.array([r[3] for r in rows], pa.string()),
        "rank": pa.array([r[4] for r in rows], pa.int32()),
        "top_factors": pa.array([r[5] for r in rows], pa.string()),
        "created_at": pa.array([r[6] for r in rows], pa.timestamp("us", tz="UTC")),
    })
    store.con.execute("DELETE FROM alerts")
    with store.transaction() as c:
        c.register("_batch_retrain", table)
        c.execute(
            "INSERT INTO alerts (entity_id, risk_score, raw_score, model, rank, "
            "top_factors, created_at) SELECT * FROM _batch_retrain"
        )
    store.con.unregister("_batch_retrain")
