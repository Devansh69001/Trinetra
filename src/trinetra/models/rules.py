"""Rules-only baseline: what an analyst would write by hand, scored honestly.

The problem statement asks for "a working model -- not just rules". That is a
claim about *relative* value, and it cannot be demonstrated without a rules
system to compare against. This module is that comparison.

The rules are deliberately the good ones. A strawman baseline -- three thresholds
chosen to lose -- would prove nothing. These are the five heuristics a competent
investigator reaches for first, each targeting a typology the generator injects,
with thresholds set where an analyst would set them rather than tuned on the
labels. If the learned model cannot beat *this*, "not just rules" is not a claim
this project gets to make.

Scoring is transparent by construction: the score is the number of rules that
fired, weighted by how specific each rule is. Every alert it raises can be
explained in one sentence per rule, which is the property rules have and models
have to work for.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from trinetra.features.assemble import FEATURE_COLUMNS
from trinetra.store.duckdb_store import Store


@dataclass(frozen=True)
class Rule:
    name: str
    feature: str
    op: str            # ">" or "<"
    threshold: float
    weight: float      # how much a firing counts; specific rules count more
    targets: str       # the typology this rule was written to catch
    rationale: str

    def fires(self, value: float) -> bool:
        return value > self.threshold if self.op == ">" else value < self.threshold


#: The baseline.
#:
#: Thresholds sit at the 95th-99th percentile of each feature's *unlabelled*
#: distribution -- the top one to five percent -- which is how an analyst who
#: has looked at the data but not the answers would set them. They are never
#: tuned against ground truth: doing that would turn each rule into a
#: one-feature classifier and the comparison into a fraud.
#:
#: The first draft used round numbers (fan-out > 20, fresh outputs > 0.8)
#: without looking at the data. Two of six rules never fired and the baseline
#: scored exactly at chance -- a strawman that would have "proved" the model's
#: value while proving nothing. Percentile thresholds are the honest version.
RULES: tuple[Rule, ...] = (
    Rule(
        "high_fanout", "fanout_ratio", ">", 5.0, 1.0, "layering_fanout",
        "Outputs outnumbering inputs five to one across an entity's history is "
        "splitting, not spending.",
    ),
    Rule(
        "round_amounts", "round_amount_frac", ">", 0.6, 1.0, "mixer_round",
        "Mixers and structured payments use round denominations; organic "
        "spending almost never does.",
    ),
    Rule(
        "anonymiser_relay", "anonymizer_frac", ">", 0.5, 1.5, "rapid_cross_border",
        "Half or more of relays from Tor/VPN ASNs is deliberate origin "
        "concealment.",
    ),
    Rule(
        "cross_border_burst", "max_countries_1h", ">", 3, 1.5, "rapid_cross_border",
        "Relaying from four countries within one hour is not one wallet on "
        "one machine.",
    ),
    Rule(
        "peeling", "peel_ratio", ">", 0.4, 1.0, "peeling_chain",
        "One-in, two-out transactions as the dominant shape is a peel chain: "
        "pay a little, keep the rest, repeat.",
    ),
    Rule(
        "fresh_outputs", "fresh_output_ratio", ">", 0.85, 1.0, "layering_fanout",
        "Paying almost exclusively to never-spent addresses is the layering "
        "pattern; real counterparties recur and spend.",
    ),
    Rule(
        "many_small_inbound", "counterparties_per_tx", ">", 8, 1.0, "ransomware_collection",
        "Many unique payers per transaction is a collection address -- "
        "ransomware, extortion, or a darknet vendor.",
    ),
    Rule(
        "periodic_sweeps", "self_output_ratio", "<", 0.05, 0.5, "darknet_cashout",
        "An entity that receives constantly and never pays itself change is a "
        "collection point being swept, not a wallet being used.",
    ),
    Rule(
        "consolidation", "consolidation_ratio", ">", 0.9, 1.0, "layering_fanin",
        "Almost every transaction sweeping five-plus inputs to one output is "
        "cash-out preparation.",
    ),
)


def score_rules(store: Store) -> tuple[list[str], np.ndarray, dict[str, int]]:
    """Score every entity by the rules. Returns ids, scores, and per-rule fire counts."""
    needed = sorted({r.feature for r in RULES})
    missing = [f for f in needed if f not in FEATURE_COLUMNS]
    if missing:
        raise RuntimeError(f"rules reference features not in the table: {missing}")

    cols = ", ".join(needed)
    rows = store.con.execute(
        f"SELECT entity_id, {cols} FROM entity_features ORDER BY entity_id"
    ).fetchall()
    if not rows:
        raise RuntimeError("entity_features is empty -- run `trinetra featurize` first")

    idx = {f: i + 1 for i, f in enumerate(needed)}
    ids = [r[0] for r in rows]
    scores = np.zeros(len(rows), dtype=float)
    fired: dict[str, int] = {r.name: 0 for r in RULES}

    for i, row in enumerate(rows):
        for rule in RULES:
            value = float(row[idx[rule.feature]] or 0.0)
            if rule.fires(value):
                scores[i] += rule.weight
                fired[rule.name] += 1
    return ids, scores, fired


def explain_rules(store: Store, entity_id: str) -> list[dict]:
    """Which rules fired for one entity, and why. The explanation *is* the rule."""
    needed = sorted({r.feature for r in RULES})
    cols = ", ".join(needed)
    row = store.con.execute(
        f"SELECT {cols} FROM entity_features WHERE entity_id = ?", [entity_id]
    ).fetchone()
    if not row:
        return []
    values = dict(zip(needed, row, strict=True))
    return [
        {"rule": r.name, "feature": r.feature, "value": float(values[r.feature] or 0),
         "threshold": r.threshold, "targets": r.targets, "rationale": r.rationale}
        for r in RULES if r.fires(float(values[r.feature] or 0.0))
    ]
