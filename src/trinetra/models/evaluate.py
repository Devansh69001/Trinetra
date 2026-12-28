"""Evaluation against the generator's ground truth.

Detection quality has been measured so far with throwaway scripts, which means
no change could be compared against the last one and no number in the write-up
could be regenerated on demand. This module makes it a pipeline stage like any
other: one command, deterministic, results written to disk.

**Ground truth is evaluation input, never pipeline input.** It is read from the
generator's separate label files at evaluation time and nothing here writes back
into the tables the models consume. That separation is the only reason the
unsupervised numbers mean anything.

**The cluster-to-label mapping is a convenience with a known bias.** Predicted
entities are cluster ids that have no counterpart in the ground truth, so each
is labelled by majority vote over the addresses it contains. A cluster that
wrongly merges an illicit entity with a larger benign one therefore reads as
benign, which understates recall. Stated here because it flatters nothing and a
reviewer would otherwise have to reverse-engineer it.
"""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from trinetra.store.duckdb_store import Store

BENIGN = "benign"

#: Cut-offs an analyst would actually work down in a shift.
DEFAULT_KS = (20, 50, 100, 200)


@dataclass
class EvalResult:
    scored_entities: int = 0
    illicit_entities: int = 0
    base_rate: float = 0.0
    alerts: int = 0
    precision_at_k: dict[int, float] = field(default_factory=dict)
    recall_at_k: dict[int, float] = field(default_factory=dict)
    lift_at_k: dict[int, float] = field(default_factory=dict)
    hits_at_k: dict[int, int] = field(default_factory=dict)
    pr_auc: float = 0.0
    roc_auc: float = 0.0
    per_typology: dict[str, dict] = field(default_factory=dict)
    clustering: dict = field(default_factory=dict)
    model: str = ""
    computed_at: str = ""

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "computed_at": self.computed_at,
            "scored_entities": self.scored_entities,
            "illicit_entities": self.illicit_entities,
            "base_rate": round(self.base_rate, 5),
            "alerts": self.alerts,
            "precision_at_k": {str(k): round(v, 4) for k, v in self.precision_at_k.items()},
            "recall_at_k": {str(k): round(v, 4) for k, v in self.recall_at_k.items()},
            "lift_at_k": {str(k): round(v, 3) for k, v in self.lift_at_k.items()},
            "hits_at_k": {str(k): v for k, v in self.hits_at_k.items()},
            "pr_auc": round(self.pr_auc, 4),
            "roc_auc": round(self.roc_auc, 4),
            "per_typology": self.per_typology,
            "clustering": self.clustering,
        }


def load_address_labels(truth_dir: Path) -> dict[str, str]:
    """address -> ground-truth typology label (or 'benign')."""
    path = truth_dir / "ground_truth_addresses.csv"
    if not path.is_file():
        raise FileNotFoundError(
            f"ground truth not found at {path}. Run `trinetra gen` first -- "
            f"evaluation needs the generator's label files."
        )
    with path.open(encoding="utf-8") as fh:
        return {row["address"]: row["label"] for row in csv.DictReader(fh)}


def label_clusters(store: Store, address_labels: dict[str, str]) -> dict[str, str]:
    """Assign each predicted cluster the majority label of its addresses."""
    members: dict[str, list[str]] = defaultdict(list)
    for entity_id, address in store.con.execute(
        "SELECT entity_id, address FROM address_entity"
    ).fetchall():
        label = address_labels.get(address)
        if label is not None:
            members[entity_id].append(label)

    return {
        entity_id: Counter(labels).most_common(1)[0][0]
        for entity_id, labels in members.items()
        if labels
    }


def evaluate(
    store: Store,
    truth_dir: Path,
    ks: tuple[int, ...] = DEFAULT_KS,
) -> EvalResult:
    """Score the current alert list against ground truth."""
    import numpy as np
    from sklearn.metrics import average_precision_score, roc_auc_score

    address_labels = load_address_labels(truth_dir)
    cluster_labels = label_clusters(store, address_labels)

    scored = [
        r[0] for r in store.con.execute("SELECT entity_id FROM entity_features").fetchall()
    ]
    truth = {e: cluster_labels.get(e, BENIGN) for e in scored}
    illicit = {e for e, lab in truth.items() if lab != BENIGN}

    result = EvalResult(
        scored_entities=len(scored),
        illicit_entities=len(illicit),
        base_rate=len(illicit) / len(scored) if scored else 0.0,
        computed_at=datetime.now(UTC).isoformat(),
    )
    if not scored:
        return result

    ranked = store.con.execute(
        "SELECT entity_id, risk_score, model FROM alerts ORDER BY rank"
    ).fetchall()
    result.alerts = len(ranked)
    result.model = ranked[0][2] if ranked else ""

    order = [r[0] for r in ranked]
    for k in ks:
        top = order[:k]
        hits = sum(1 for e in top if e in illicit)
        result.hits_at_k[k] = hits
        result.precision_at_k[k] = hits / k if k else 0.0
        result.recall_at_k[k] = hits / len(illicit) if illicit else 0.0
        result.lift_at_k[k] = (
            (hits / k) / result.base_rate if k and result.base_rate else 0.0
        )

    # Ranking metrics over every scored entity. Entities that never made the
    # alert list score 0, which is what "not flagged" means operationally.
    risk_by_entity = {e: s for e, s, _m in ranked}
    y_true = np.array([1 if e in illicit else 0 for e in scored])
    y_score = np.array([risk_by_entity.get(e, 0.0) for e in scored])
    if y_true.any() and not y_true.all():
        result.pr_auc = float(average_precision_score(y_true, y_score))
        result.roc_auc = float(roc_auc_score(y_true, y_score))

    # Per typology: an aggregate hides that one class may be caught reliably
    # while another is missed entirely, and those need different fixes.
    top_k = max(ks)
    flagged = set(order[:top_k])
    by_typology: dict[str, dict] = {}
    for entity_id, lab in truth.items():
        if lab == BENIGN:
            continue
        bucket = by_typology.setdefault(lab, {"entities": 0, f"caught_at_{top_k}": 0})
        bucket["entities"] += 1
        if entity_id in flagged:
            bucket[f"caught_at_{top_k}"] += 1
    for bucket in by_typology.values():
        bucket["recall"] = round(bucket[f"caught_at_{top_k}"] / bucket["entities"], 3)
    result.per_typology = dict(sorted(by_typology.items()))

    from trinetra.entity.cioh import cluster_quality

    result.clustering = cluster_quality(store, truth_dir / "ground_truth_addresses.csv")

    store.audit(
        "cli", "eval", target="alerts",
        model=result.model,
        base_rate=round(result.base_rate, 5),
        pr_auc=round(result.pr_auc, 4),
        precision_at_50=round(result.precision_at_k.get(50, 0.0), 4),
    )
    return result


#: Feature groups for the ablation. The point of the study is to show whether
#: each layer earns its cost -- particularly the network layer, which is the
#: part of this problem statement most teams skip and the part that is hardest
#: to justify on intuition alone.
FEATURE_GROUPS: dict[str, tuple[str, ...]] = {
    "blockchain": (
        "tx_count", "n_addresses", "address_reuse_rate", "total_out", "mean_out",
        "std_out", "max_out", "mean_n_inputs", "mean_n_outputs", "max_n_outputs",
        "fanout_ratio", "mean_fee_rate", "round_amount_frac", "out_amount_cv",
        "fresh_output_ratio", "self_output_ratio", "consolidation_ratio",
        "peel_ratio", "counterparties_per_tx",
    ),
    "temporal": (
        "active_days", "tx_per_active_day", "hour_entropy", "burstiness",
        "mean_interarrival_h",
    ),
    # Held apart from "temporal" deliberately. The five scalars above are
    # hand-written summaries; these five are learned reconstruction errors over
    # the same activity. Merging them would make it impossible to tell which
    # kind of temporal feature earned any gain -- the exact mistake that made
    # the hand-written graph statistics look valuable until embeddings were
    # separated from them.
    "sequence": (
        "temporal_recon_error", "temporal_recon_hod", "temporal_recon_seq",
        "burst_peak_ratio", "dormancy_frac",
    ),
    "network": (
        "distinct_ips", "distinct_asns", "distinct_countries", "anonymizer_frac",
        "nonstandard_port_frac", "origin_ip_churn", "max_countries_1h",
        "max_asns_1h", "country_switch_rate", "min_cross_country_gap_s",
        "first_relay_concentration",
        "distinct_dst_ips", "dst_concentration", "dst_asn_diversity",
    ),
    "graph": (
        "g_in_degree", "g_out_degree", "g_degree_ratio", "g_value_throughput",
        "g_pagerank", "g_core_number", "g_clustering_coeff", "g_betweenness",
        "g_community_size",
    ),
    "embedding": tuple(f"emb_{d:02d}" for d in range(16)),
    # Added after the rest and measured last, so its delta answers one question:
    # does the receiving side help on top of everything else?
    "inbound": (
        "in_payments", "in_payers", "in_payer_uniqueness", "in_amount_cv",
        "collection_ratio",
    ),
}

#: Cumulative ablation steps, each adding one group to the previous.
#: Repeats of the k-fold split. 5x5 gives 25 estimates per feature set,
#: roughly halving the standard error versus a single pass.
CV_REPEATS = 5

ABLATION_STEPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("blockchain only", ("blockchain",)),
    ("+ temporal", ("blockchain", "temporal")),
    ("+ network", ("blockchain", "temporal", "network")),
    ("+ graph", ("blockchain", "temporal", "network", "graph")),
    ("+ embeddings", ("blockchain", "temporal", "network", "graph", "embedding")),
    (
        "+ temporal AE",
        ("blockchain", "temporal", "network", "graph", "embedding", "sequence"),
    ),
    (
        "+ inbound",
        ("blockchain", "temporal", "network", "graph", "embedding", "sequence", "inbound"),
    ),
)


def run_ablation(store: Store, truth_dir: Path, seed: int = 42) -> list[dict]:
    """Cross-validated PR-AUC for progressively larger feature sets.

    Each row retrains the same model on one more group of features, so the
    difference between rows is attributable to that group and nothing else.
    """
    import numpy as np
    from sklearn.metrics import average_precision_score
    from sklearn.model_selection import RepeatedStratifiedKFold
    from xgboost import XGBClassifier

    from trinetra.features.assemble import FEATURE_COLUMNS

    cols = ", ".join(FEATURE_COLUMNS)
    rows = store.con.execute(
        f"SELECT entity_id, {cols} FROM entity_features ORDER BY entity_id"
    ).fetchall()
    if not rows:
        raise RuntimeError("entity_features is empty -- run `trinetra featurize` first")

    entity_ids = [r[0] for r in rows]
    full = np.array([[float(v) for v in r[1:]] for r in rows], dtype=np.float64)
    labels = label_clusters(store, load_address_labels(truth_dir))
    typologies = [labels.get(e, BENIGN) for e in entity_ids]
    y = np.array([0 if t == BENIGN else 1 for t in typologies], dtype=int)

    from trinetra.models.supervised import (
        class_labels,
        fit_classes,
        illicit_score,
        predict_classes,
    )

    classes, cls = class_labels(typologies)
    base_rate = float(y.mean())
    index_of = {name: i for i, name in enumerate(FEATURE_COLUMNS)}
    results: list[dict] = []
    previous: float | None = None

    # ---- row 0: rules only ----------------------------------------------
    #
    # The problem statement asks for "a working model -- not just rules". That
    # is a comparative claim, and it needs a rules system to compare against.
    #
    # The rules are scored on the full population with no cross-validation,
    # because they have no training step and therefore no generalisation gap
    # to estimate. That makes this comparison *conservative against the ML
    # rows*: the rules get their in-sample number while every model row is
    # out-of-fold. If the model still wins, the win is not an artefact.
    from trinetra.models.rules import RULES, score_rules

    rule_ids, rule_scores, fired = score_rules(store)
    assert rule_ids == entity_ids, "rules and features disagree on entity order"
    rules_ap = float(average_precision_score(y, rule_scores)) if y.any() else 0.0

    rules_per_typology: dict[str, float] = {}
    for typ in sorted(set(typologies) - {BENIGN}):
        mask = np.array([t_ in (BENIGN, typ) for t_ in typologies])
        y_sub = np.array([1 if t_ == typ else 0 for t_ in typologies])[mask]
        if y_sub.any() and not y_sub.all():
            rules_per_typology[typ] = round(
                float(average_precision_score(y_sub, rule_scores[mask])), 4
            )

    results.append({
        "step": "rules only",
        "features": len({r.feature for r in RULES}),
        "runs": 1,
        "pr_auc": round(rules_ap, 4),
        "pr_auc_std": 0.0,
        "pr_auc_stderr": 0.0,
        "lift_over_random": round(rules_ap / base_rate, 2) if base_rate else 0.0,
        "delta": None,
        "per_typology_ap": rules_per_typology,
        "rules_fired": fired,
    })
    previous = rules_ap

    for label, groups in ABLATION_STEPS:
        names = [n for g in groups for n in FEATURE_GROUPS[g] if n in index_of]
        x = full[:, [index_of[n] for n in names]]

        # Repeated CV, not a single pass.
        #
        # One 5-fold run gave a fold spread of +/-0.03 to +/-0.05 while the
        # differences between feature sets were +/-0.006 to +/-0.016 -- the noise
        # was an order of magnitude larger than the effect, so the study could
        # not distinguish "this layer does nothing" from "this layer helps and
        # the estimate is noisy". Repeating the split shrinks the standard error
        # by sqrt(repeats) and makes the comparison capable of resolving an
        # effect this size. Concluding from the single-pass numbers would have
        # been reading tea leaves.
        #
        # Each row trains the model that ships -- multi-class, scored as
        # 1 - P(benign) -- so the table measures the feature groups under the
        # model an analyst actually gets. Folds are stratified on the typology.
        n_splits = min(5, max(2, int(y.sum())))
        scores = []
        for train_idx, test_idx in _repeated_folds(x, cls, n_splits, seed):
            model, present = fit_classes(x[train_idx], cls[train_idx], seed)
            proba = illicit_score(predict_classes(model, present, x[test_idx], len(classes)))
            if y[test_idx].any() and not y[test_idx].all():
                scores.append(average_precision_score(y[test_idx], proba))

        mean = float(np.mean(scores)) if scores else 0.0
        std = float(np.std(scores)) if scores else 0.0
        stderr = std / (len(scores) ** 0.5) if scores else 0.0

        # Aggregate PR-AUC is the wrong question for a targeted feature group.
        # Only `rapid_cross_border` is defined by network behaviour -- 31 of 221
        # positives -- so network features are measured against five typologies
        # they were never meant to detect, and any real effect is diluted five
        # to one. Per-typology one-vs-rest AP asks whether each group helps with
        # what it was actually built for.
        per_typology_ap: dict[str, float] = {}
        for typ in sorted(set(typologies) - {BENIGN}):
            mask = np.array([t in (BENIGN, typ) for t in typologies])
            y_sub = np.array([1 if t == typ else 0 for t in typologies])[mask]
            if y_sub.sum() < n_splits:
                continue
            x_sub = x[mask]
            sub_scores = []
            sub_cv = RepeatedStratifiedKFold(
                n_splits=n_splits, n_repeats=2, random_state=seed
            )
            for tr, te in sub_cv.split(x_sub, y_sub):
                m = XGBClassifier(
                    n_estimators=250, max_depth=4, learning_rate=0.06,
                    subsample=0.85, colsample_bytree=0.8, min_child_weight=2,
                    reg_lambda=1.5,
                    scale_pos_weight=float((len(y_sub) - y_sub.sum()) / max(y_sub.sum(), 1)),
                    eval_metric="aucpr", random_state=seed, n_jobs=-1, tree_method="hist",
                )
                m.fit(x_sub[tr], y_sub[tr])
                if y_sub[te].any() and not y_sub[te].all():
                    sub_scores.append(
                        average_precision_score(y_sub[te], m.predict_proba(x_sub[te])[:, 1])
                    )
            if sub_scores:
                per_typology_ap[typ] = round(float(np.mean(sub_scores)), 4)
        results.append({
            "step": label,
            "features": len(names),
            "runs": len(scores),
            "pr_auc": round(mean, 4),
            "pr_auc_std": round(std, 4),
            "pr_auc_stderr": round(stderr, 4),
            "lift_over_random": round(mean / base_rate, 2) if base_rate else 0.0,
            "delta": round(mean - previous, 4) if previous is not None else None,
            "per_typology_ap": per_typology_ap,
        })
        previous = mean

    store.audit("cli", "ablation", target="entity_features", steps=len(results))
    return results


def _repeated_folds(x, cls, n_splits: int, seed: int):
    """CV_REPEATS x n_splits stratified folds on the typology."""
    import warnings

    from sklearn.model_selection import RepeatedStratifiedKFold

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="The least populated class")
        return list(RepeatedStratifiedKFold(
            n_splits=n_splits, n_repeats=CV_REPEATS, random_state=seed
        ).split(x, cls))


def compare_models(store: Store, truth_dir: Path, seed: int = 42) -> dict:
    """The shipped multi-class model against the binary model it replaced.

    Both are trained on identical folds over every feature, so the comparison
    is paired: the standard error is of the per-fold difference, which removes
    the fold-to-fold variation both models share. That is what makes a
    difference of a few hundredths resolvable at all.
    """
    import numpy as np
    from sklearn.metrics import average_precision_score
    from xgboost import XGBClassifier

    from trinetra.models.supervised import (
        _load,
        class_labels,
        fit_classes,
        illicit_score,
        predict_classes,
    )

    _ids, x, y, typologies = _load(store, truth_dir)
    classes, cls = class_labels(typologies)
    n_splits = min(5, max(2, int(y.sum())))
    binary, multi = [], []
    for tr, te in _repeated_folds(x, cls, n_splits, seed):
        if not (y[te].any() and not y[te].all() and y[tr].any()):
            continue
        b = XGBClassifier(
            n_estimators=350, max_depth=4, learning_rate=0.06, subsample=0.85,
            colsample_bytree=0.8, min_child_weight=2, reg_lambda=1.5,
            scale_pos_weight=float((len(tr) - y[tr].sum()) / max(y[tr].sum(), 1)),
            eval_metric="aucpr", random_state=seed, n_jobs=-1, tree_method="hist",
        )
        b.fit(x[tr], y[tr])
        binary.append(average_precision_score(y[te], b.predict_proba(x[te])[:, 1]))
        model, present = fit_classes(x[tr], cls[tr], seed)
        p = illicit_score(predict_classes(model, present, x[te], len(classes)))
        multi.append(average_precision_score(y[te], p))

    def summary(v):
        v = np.array(v)
        return {"pr_auc": round(float(v.mean()), 4),
                "pr_auc_stderr": round(float(v.std() / len(v) ** 0.5), 4)}

    d = np.array(multi) - np.array(binary)
    delta, stderr = float(d.mean()), float(d.std() / len(d) ** 0.5)
    verdict = ("helps" if delta > 2 * stderr else
               "hurts" if delta < -2 * stderr else "no measurable effect")
    store.audit("cli", "model-comparison", target="entity_features",
                delta=round(delta, 4), stderr=round(stderr, 4))
    return {
        "runs": len(d),
        "binary_v1": summary(binary),
        "multiclass_v2": summary(multi),
        "delta": round(delta, 4),
        "delta_stderr": round(stderr, 4),
        "verdict": verdict,
    }


def write_report(
    result: EvalResult, path: Path, *, ablation: list[dict] | None = None,
    model_comparison: dict | None = None,
) -> Path:
    """Persist metrics so the write-up quotes a file, not a scrollback buffer.

    The ablation is included when it was computed. It is the most argued-over
    number in the project and it used to exist only in terminal scrollback,
    which meant every quotation of it in the write-up was a hand-copy nobody
    could re-check.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = result.to_dict()
    if ablation is not None:
        payload["ablation"] = ablation
    if model_comparison is not None:
        payload["model_comparison"] = model_comparison
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path
