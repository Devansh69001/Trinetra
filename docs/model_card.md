# Model Card — Trinetra

Two models ship. Both are described here, including what they do badly.

---

## Model 1 — `isolation_forest_v1` (unsupervised baseline)

**Task.** Rank entities by how unusual their behaviour is, using no labels.

**Why it exists.** A detector that needs labels is useless on real traffic where
nobody has labelled anything. This leg answers "what looks strange here" without
being told what strange means.

**Inputs.** All 68 per-entity features. Heavy-tailed magnitudes are log-compressed
before scaling; without that the model simply ranks entities by size and puts
ten exchanges at the top.

**Output.** A rank percentile 0–100. **Not a probability.** Isolation Forest
scores have no calibrated meaning and the dashboard says so wherever the score
appears.

**Measured performance.** precision@20 = 10%, precision@200 = 1.5%, PR-AUC
0.0370 against a 0.0360 random baseline. At chance: on this data the generator's benign
actors are as unusual as its illicit ones, which is what the rules baseline
finds too. It used to carry a 0.25 weight in the queue's ranking, which cost
precision@20 thirty points (100% without it, 70% with it); it now breaks exact
ties only.

**Use it for:** surfacing behaviour no labelled typology covers.
**Do not use it for:** prioritising an analyst's time. Model 2 is strictly better
at that.

---

## Model 2 — `xgboost_typology_v2` (supervised)

**Task.** Multi-class classification of an entity as benign or one of seven
illicit typologies. The ranking score is 1 − P(benign); the likeliest typology
and its probability are recorded on every alert.

**Architecture.** XGBoost `multi:softprob`, 350 rounds, depth 4, learning rate
0.06, class-balanced sample weights. At a ~3% base rate an unweighted model
reaches 97% accuracy by always predicting benign. It replaced a binary
illicit-versus-benign model (v1): on 25 identical folds, 0.4790 against 0.4482
PR-AUC, a paired difference of +0.0308 ± 0.0050.

**Training data.** 8,850 entities, 319 labelled illicit (3.60%), from a synthetic
generator with seven injected typologies — peeling chain, layering fan-out and
fan-in, mixer round, ransomware collection, rapid cross-border, and darknet
cash-out. Extortion is not a separate class; its shape is the ransomware pattern
under a different motive.

**Validation.** Stratified 5-fold cross-validation, entity-level. Every reported
score is out-of-fold, and the alert queue is written from out-of-fold predictions
— in-sample scores on a boosted tree are near-perfect and would misrepresent the
system.

**Measured performance.**

| Metric | Value |
|---|---|
| precision@50 | 100.0% |
| precision@100 | 98.0% |
| precision@200 | 64.0% |
| lift@100 | 27.2× |
| CV PR-AUC | 0.4750 ± 0.0581 |
| Random baseline PR-AUC | 0.0360 |
| Rules-only baseline PR-AUC | 0.0480 — just above chance |

Per-typology recall @200: mixer 76%, peeling 64%, fan-in 41%, darknet 36%,
fan-out 25%, ransomware 15%, cross-border 15%.

The previous build reported precision@20 of 95% and CV PR-AUC of 0.531. Those
figures were inflated by the generator: illicit activity ran up to six weeks
past the 14-day capture window while benign activity stopped at its edge, so
"still active after the capture" predicted the label. With the window enforced,
the aggregate fell by about one standard error and precision@20 by twenty
points — the leak was concentrated at the top of the queue. The build before
that had fixed two features that contributed nothing (`fresh_output_ratio` was
identically zero; `dst_ip` was one placeholder on every row); those fixes stand.
Separately, hour and day buckets used to follow the machine's time zone; with
every session pinned to UTC, the binary model's CV PR-AUC was 0.489 on any
machine. Queue precision then rose from 70% to 100% at k=20 when the isolation
forest stopped shaping the ranking — no model changed, only the order it is
read in. The multi-class model then took CV PR-AUC from 0.489 to 0.568.
Finally the ransomware class turned out to be scored on the wrong entities: its
collection points send one transaction and were below the featurisation floor.
Admitting entities that received three or more payments grew the population
from 5,879 to 8,850 and made the task harder (CV PR-AUC 0.475), while queue
precision@100 rose from 81% to 98% and ransomware went from none caught to 8 of
53.

**Explainability.** Exact TreeSHAP per-feature contributions on every alert,
for the class the entity most resembles — why it looks like a peel chain,
rather than why it is not benign.
TreeSHAP is exact for tree ensembles, so these are real attributions rather than
a proxy such as gain-based importance.

---

## What both models are not

**They do not measure real-world accuracy.** The labels come from our own
generator. These metrics answer "does the method recover patterns we injected",
which is a genuine test of the method and nothing more. Deploying against real
traffic would require real labels and would produce different numbers.

**They do not establish guilt.** A high score means an entity resembles a
pattern. Bitcoin has many legitimate reasons to look unusual: exchanges batch,
mining pools fan out, privacy-conscious users avoid address reuse and route
through VPNs. The system produces investigative leads for a human to assess.

**Anonymiser ASNs are a feature, not a verdict.** Plenty of legitimate traffic
originates from hosting providers.

---

## Known failure modes

| Failure | Effect | Status |
|---|---|---|
| CoinJoin | Merges unrelated parties into one entity | Inherent to CIOH; documented |
| NAT / VPN / Tor | Breaks IP attribution | Confidence-scored, never asserted |
| False change-address merge | Cascades transitively, can destroy clustering | Mitigated by a deliberately conservative heuristic |
| Ransomware / cross-border | Queue recall 15% each at k=200 | Open — the per-typology table is the work list |
| Collection points unscored | Ransomware collections send once and fell below the featurisation floor | Fixed: floor also admits three or more received payments; tested |
| Feature dilution | Fan-out AP falls 0.548 → 0.454, cross-border 0.317 → 0.160 as groups are added | Open — argues for per-typology models |
| Generator leakage | Illicit activity past the capture window inflated precision@20 (95% vs 75%) | Fixed; pinned by a test |
| Machine-dependent time buckets | Hour features followed the host time zone, so metrics differed by machine | Fixed: sessions pinned to UTC; tested |
| Unmeasured score blend | A 0.25 weight on an at-chance model cut precision@20 from 100% to 70% | Fixed: supervised order, forest breaks ties; tested |
| Class imbalance | 3.60% positives; single splits are noisy | Mitigated by repeated stratified CV |
| No temporal holdout | Features aggregate whole lifetimes | Open — needs rolling-window features |

---

## Reproduction

```bash
trinetra pipeline --rows 500000 --seed 42
trinetra eval --ablation --out eval.json
```

Fixed seeds throughout. The graph-building query is explicitly ordered because
SQL does not promise an order for `GROUP BY`, and Louvain partitions depend on
node insertion order — without it the same seed produced different community
counts on different platforms.
