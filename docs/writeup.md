# Trinetra — Technical Write-up

**Smart India Hackathon 2026 · Problem Statement SIH26146**
AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic

Every number in this document is produced by `trinetra eval` and is regenerable:

```bash
trinetra pipeline --rows 500000 --seed 42
trinetra eval --ablation --out docs/ppt-assets/eval-final.json
```

---

## 1. The problem, and where the difficulty actually is

Bitcoin is pseudonymous, not anonymous. An address is a pseudonym; a transaction
graph is public. The hard parts of turning that into investigative leads are:

1. **Addresses are not actors.** One person controls many addresses. Grouping
   them is a heuristic exercise with an unrecoverable failure mode — a wrong
   merge propagates through everything downstream.
2. **Illicit activity is rare.** At a realistic base rate around 2–4%, a
   detector that predicts "benign" for everything is 96% accurate and useless.
3. **Ranking beats classifying.** An analyst works down a queue. What matters is
   precision at the top of that queue, not aggregate accuracy.
4. **A score is not evidence.** "Confidence 0.87" cannot go in a case file. The
   specific transactions, addresses and IPs behind a flag can.

Trinetra correlates the **network layer** (which peer relayed a transaction,
from which ASN and country, when) with the **blockchain layer** (what moved
between which addresses), builds a graph over the two, and ranks entities with
an explainable model.

---

## 2. Approach

Nine stages, each a CLI verb, each persisting to disk. Two consequences, both
deliberate: any layer can be demonstrated alone if a later one breaks, and the
pipeline is restartable rather than all-or-nothing.

```
ingest → store+enrich → entity resolution → graph → features
       → ML ensemble → explainability → alerts → API/dashboard
```

### 2.1 Ingest

Parsers never reference source column names. Everything resolves through a YAML
field mapping, so absorbing a dataset with an unfamiliar schema is a config file
rather than a code change. `trinetra inspect` profiles an unknown file and drafts
that mapping automatically; the draft it produces for our deliberately hostile
fixture (renamed keys, nested objects, integer satoshis, epoch timestamps,
Bitcoin Core's script vocabulary) reproduces the canonical records exactly, with
no human edits.

Unmapped columns are preserved in `raw_extra` rather than dropped. Malformed
rows are quarantined with a reason and counted, so a partially bad file is
visible instead of quietly shrinking the dataset.

**Amounts are `Decimal` end to end**, stored as `DECIMAL(18,8)`. Bitcoin values
are exact integer satoshis; binary floating point reintroduces error in the 1e-8
range, and an anomaly detector will faithfully learn that noise as signal.

### 2.2 The observation/transaction split

A transaction is a blockchain fact and appears once. Seeing it relayed from a
peer is a *network observation*, and the same txid legitimately appears many
times from different peers. These are stored separately.

This distinction is load-bearing. Collapsing them destroys first-relay
attribution, and getting it wrong in the other direction is subtler: our network
features originally aggregated over *every* observation, which meant they
measured the global relay pool rather than the entity. Every entity appeared to
relay from ~9 countries. Restricted to first-relay origins, the same statistic
averages 1.3.

### 2.3 Entity resolution

Two heuristics, both producing evidence rather than assertions:

- **Common-input-ownership** — all inputs of a transaction are presumed
  co-controlled, merged with union-find.
- **Change-address detection** — deliberately conservative. It fires only on a
  two-output transaction with exactly one never-seen output whose amount is
  awkward while its sibling is round.

The conservatism is the lesson. A permissive version merged a payment to a new
counterparty with the payer; because union-find merges are transitive, the
errors chained into a single component holding **531 of 583 true entities** and
destroyed the clustering entirely. False merges are the dominant failure mode of
address clustering: missing a real change output costs recall, inventing one
costs everything.

| Metric | Value |
|---|---|
| Adjusted Rand Index, all addresses | **0.4988** |
| Adjusted Rand Index, linkable addresses | **0.6295** |
| Addresses with no co-spend evidence | 37.0% |

The two figures are both reported because the first has a ceiling set by the
data, not the algorithm: 37% of addresses are received once and never spent, so
no method could attach them to an owner.

### 2.4 IP ↔ wallet correlation

The earliest peer to relay a transaction is the likely originator. Confidence
combines three things: what share of the entity's transactions that peer led,
how specific the peer is to that entity (inverse-frequency, as in TF-IDF — a
busy relay proves little), and how many independent sightings support it, with
diminishing returns.

49,954 links at 500k observations. **NAT, VPN and Tor all break this
association.** A link is evidence with a confidence attached, never an
identification.

**Both ends of the observation are used.** The problem statement lists `dst_ip`
as a core field, and for most of this project's life it was ingested, stored,
and never read — the generator wrote one placeholder address on every row. It
is now modelled as the *next hop*: a node keeps a small, stable set of outbound
peers (Bitcoin Core's default is eight) and hands each transaction to one of
them, while some operators route everything through a single private relay.
Three destination-side features follow — distinct destinations, concentration on
the commonest one, and destination ASN diversity. Concentration is deliberately
not an illicit tell on its own: exchanges and mining pools run their own relay
infrastructure too. It is a signal that interacts, which is the kind the model
can use and a rule cannot.

### 2.5 Features

73 per entity across seven families — blockchain, network (both ends), graph,
temporal, a linear autoencoder over activity rhythm, 16 learned graph-embedding
dimensions, and an inbound family describing what an entity *receives*, since
every other feature is computed over the transactions it sends. Ground-truth labels are absent from the feature
table by construction; they live in separate files that the pipeline never
reads.

One feature deserves its own paragraph because of how it was found.
`fresh_output_ratio` — the share of an entity's outputs paid to never-seen
addresses, the peeling and layering signature — was defined as "output address
has no entity". Entity resolution registers every output address as at least a
singleton, so that condition was never true, and the feature was identically
zero for every entity in every model this project ever trained. It was found
when a hand-written rule against it could not fire. It now means "never spent
from", varies across its full range, and peeling-chain recall roughly tripled
when it came alive. A feature that is always zero raises no error, fails no
test, and shows up in a feature-importance chart as simply unimportant. The only
thing that catches it is trying to use it.

### 2.6 Models

- **Isolation Forest** — unsupervised baseline. Answers "which entities are
  unusual".
- **Multi-class XGBoost + TreeSHAP** — supervised typology classifier over
  benign plus one class per typology. The ranking score is 1 − P(benign), and
  every alert names the typology it most resembles, explained by TreeSHAP for
  that class. Answers "which known pattern does this look like", and is where
  the accuracy comes from; it replaced a single illicit-versus-benign model that
  scored 0.07 PR-AUC lower on identical folds (§3.3).
- **Graph embeddings** — biased random walks factorized through positive PMI and
  truncated SVD; closely related to skip-gram (Levy & Goldberg 2014) but
  deterministic and free of both gensim and torch. The single largest measured
  improvement in this project.
- **Temporal autoencoder** — a linear autoencoder over each entity's activity
  rhythm, solved in closed form because PCA is the global optimum of a linear
  autoencoder under squared error (Baldi & Hornik 1989). Measured, and it does
  not help; see §3.3. Retained because the measurement is the useful artifact
  and the features cost nothing to compute.
- **Calibrated ranking** — the queue is ordered by the supervised probability,
  with the isolation forest breaking exact ties only, and the displayed number
  is isotonic-calibrated so it is an estimated probability rather than an
  arbitrary index. The two legs were once blended 0.75/0.25; measured, the blend
  cost the queue most of its precision (§3.1).
- **HDBSCAN behavioural clustering** — unsupervised discovery of actor
  archetypes; the only mechanism here capable of surfacing a pattern nobody has
  labelled.

Alerts are written from **out-of-fold** predictions, never the final model's
in-sample scores, which would be near-perfect and would make the alert queue a
lie.

---

## 3. Results

### The AI/ML focus areas, chosen deliberately

The published problem statement reads *"Suggested AI/ML Focus Areas — Attach
Table Here"* and *"see Section 4"*, and neither the table nor a Section 4 exists
in the published text. The choice of focus areas is therefore delegated to the
team by omission. This is the table the statement was missing, mapped to the
threats its Background names and the objectives it lists:

| Focus area | Addresses | Technique | Measured |
|---|---|---|---|
| Entity resolution | "cluster entities" | common-input ownership, union-find, conservative change heuristic | ARI 0.63 over spendable addresses |
| Network ↔ chain correlation | "correlates network-layer with blockchain-layer" | first-relay attribution, inverse-frequency confidence, both ends of the observation | §3.3, per-typology |
| Anomaly detection | "detect anomalies" | Isolation Forest | the unsupervised leg of the fused score |
| Typology classification | ransomware · laundering · darknet · extortion | XGBoost + TreeSHAP, seven injected typologies | §3.1, §3.2 |
| Graph representation | "entity/transaction graph" | biased random walks → PPMI → truncated SVD | the ablation's largest single effect |
| Behavioural clustering | "cluster entities" | HDBSCAN over PCA | recovers actor archetypes, not typologies |
| Explainability | "why flagged, with a confidence score" | exact TreeSHAP, isotonic calibration, fired-rules list | §4 |

**Extortion is not a separate class.** Its shape — many unique payers,
consolidation, burst onward movement — is the ransomware-collection pattern
under a different motive, and one class covers both. Darknet-market cash-out
*is* separate: small varied amounts over weeks, periodic sweeps to the same
exchange, which is a different shape at the graph layer.

Dataset: 499,860 observations · 166,666 transactions · 661,155 addresses ·
2,911 simulated entities · 87 injected illicit entities, all inside a 14-day
capture window.

### 3.1 Ranked retrieval

Scored: 8,850 entities — every entity that sent at least two transactions or
received at least three payments — of which 319 are labelled illicit (base rate
3.60%).

| k | hits | precision | recall | lift |
|---|---|---|---|---|
| 20 | 20 | **100.0%** | 6.3% | **27.7×** |
| 50 | 50 | **100.0%** | 15.7% | 27.7× |
| 100 | 98 | **98.0%** | 30.7% | 27.2× |
| 200 | 128 | 64.0% | 40.1% | 17.8× |

An analyst working the top 100 finds 98 genuinely illicit entities; working the
top 200 finds 128, which is 40% of every illicit entity in the capture. A near-
perfect top 100 is a hundred entities against labels we generated, and should be
read as that. Cross-validated PR-AUC for the supervised leg is
**0.4750 ± 0.0581** against a random baseline of 0.0360 — stratified,
entity-level folds, every score out-of-fold. Ranking the calibrated queue scores
PR-AUC 0.4063; that figure scores every entity outside the top 200 as zero,
which is what "not flagged" means operationally, and is why it sits below the
cross-validated one.

The displayed score is the supervised leg's **calibrated probability**.
Isotonic calibration is cross-fitted and improves the Brier score from 0.0336 to
0.0230 over all 8,850 scored entities; the 0.4–0.6 band predicts 0.502 and
delivers 0.500.

The tail is where the honest shape of the result shows: precision holds at
100% through k=50 and 98% at k=100, then falls to 64% by k=200 — a 18× lift, but
the two hundredth alert is still a lead to check, not a finding.

### 3.1.1 How these figures got here

Every earlier build's headline number was corrected at least once. The
corrections are kept here in order, because a reader deciding how far to trust
the figures above should know what they used to say and why they moved.

**First, a leak in our own generator.** An earlier build reported precision@20
of 95% and CV PR-AUC of 0.531, and both were inflated. Typologies ran on their own clocks — a darknet vendor
sweeping for weeks, a ransomware operator moving funds for days after
collection — and nothing stopped them at the edge of the 14-day capture, while
benign traffic did stop there. 744 illicit transactions, 40% of all typology
activity, were broadcast up to six weeks after the window closed, so an entity
still active after the capture ended was nearly three times as likely to be
illicit (9.1% against a 3.4% base rate), and the model's temporal features could
see it. The generator now drops anything past the window, as a real capture
would; last-seen time alone now scores PR-AUC 0.0346 against chance at 0.0342.
Running the pre-fix code on the same machine reproduced the old figures exactly,
so the whole difference is the fix, not the platform. (Those before-and-after
figures, 95% → 75% and 0.531 → 0.506, were both measured in the machine's own
time zone; see the next paragraph.)

**A second, smaller correction: the figures depended on where they were
computed.** Every timestamp is stored with its zone, but DuckDB truncates to
the hour and the day in the session's time zone, which defaulted to the
machine's. On an IST machine (+5:30) hour buckets split differently from UTC
ones, so the burst and hour-of-day features — and every metric downstream —
differed between a machine in India and a UTC server; the dashboard also
showed the 14-day capture as 15 days. Every session now reads time in UTC, the
zone the generator defines its daily rhythms in. That moved precision@20 from
75% to 70% and CV PR-AUC from 0.506 to 0.489, under one standard error. The
old code on a UTC machine would already have computed today's features; the
old figures could only be reproduced in IST.

**A third correction, and the largest: the queue was ordered by a blend that
measurably hurt it.** The alert queue used to rank entities by 0.75 × the
supervised rank plus 0.25 × the isolation forest's rank, a weight set on an
early dataset and never measured since. The isolation forest scores at chance
on this data (PR-AUC 0.0342 against 0.0342), and the top 200 alerts are the
top 3.4% of supervised ranks — a band 0.034 wide, into which the blend added a
term up to 0.25 wide. Calibration compounded it: isotonic regression is a step
function, so hundreds of entities tied, and ties were broken by entity id.
Measured through the real fuse-and-evaluate path, every increment of weight on
the forest cost precision — at 0.25, precision@20 was 70% and precision@50
56%; at zero, 100% and 90%. The queue is now ordered by the supervised
out-of-fold probability, with the forest breaking exact ties only. No model and
no cross-validated figure changed; only the order an analyst reads. It moved
precision@20 from 70% to 100%, recall@200 from 28% to 45%, and the queue's
PR-AUC from 0.249 to 0.398. One class got worse: rapid cross-border, whose
signal is network-only, went from one of ten caught to none.

**Then the model itself changed: the supervised leg is multi-class.** It was a
single illicit-versus-benign classifier, which forces seven typologies with
little in common — a peel chain and a ransomware collection share almost
nothing — onto one decision surface. It now predicts benign or one of the seven,
with class-balanced weights, and ranks by 1 − P(benign). On 25 identical folds
it beats the binary model by +0.073 ± 0.009 PR-AUC (§3.3), and through the
pipeline the queue moved: precision@50 from 94% to 100%, recall@200 from 45%
to 54%, queue PR-AUC from 0.398 to 0.487, and cross-border from none of ten to
two. Every alert now also says which typology it most resembles. Ransomware did
not move: two of 34 before, two of 34 after.

The leak sat on top of a genuine improvement: the build before that measured
precision@20 at 65% and CV PR-AUC at 0.344, with two feature groups that had
never contributed anything — `fresh_output_ratio`, identically zero since it
was written, and three `dst_ip` features whose input was a single placeholder
address on every row. Those were real fixes to the inputs, and they survive.

**Then the ransomware class turned out to be measured on the wrong entities.**
Ransomware sat at two of 34 under every model and feature set, and an inbound
feature family built for it — what an entity *receives*, since every other
feature describes what it sends — measured as no effect at all. Tracing single
operations through the database showed why, in two layers:

- *The generator did not do what its typology said.* "Consolidate the victims'
  payments" spent random coins from the actor's whole wallet, and so did the
  darknet sweeps. Every victim payment stayed unspent and unlinkable. The
  consolidation now spends exactly the victims' addresses, the onward hops walk
  the consolidated funds, and each darknet sweep spends its orders and the
  float the last sweep left — all pinned by a test.
- *The collection points were never scored.* With that fixed, every victim
  payment landed in one cluster, correctly labelled ransomware — which then sent
  exactly one transaction, the consolidation. The feature table required two
  sent transactions, so every collection point was excluded before any model saw
  it; ransomware fell to none of 30. The floor now also admits entities that
  *received* at least three payments.

The scored population grew from 5,879 to 8,850 entities and the illicit ones
from 187 to 319, and many of the newcomers are hard: one transaction out, a
handful in. So recall and CV PR-AUC fell (CV 0.524 → 0.475 on the same
regenerated data), while the queue got more precise — precision@100 from 81% to
98%, precision@200 from 47% to 64% — and ransomware went from none of 30 to
eight of 53. On blockchain features alone its AP went from 0.008 to 0.138: the
class was not undetectable, it was unscored.

### 3.2 Per typology

| Typology | Entities | Recall @200 |
|---|---|---|
| mixer_round | 33 | 76% |
| peeling_chain | 58 | 64% |
| layering_fanin | 39 | 41% |
| darknet_cashout | 88 | 36% |
| layering_fanout | 28 | 25% |
| ransomware_collection | 53 | 15% |
| rapid_cross_border | 20 | 15% |

Reported per class because an aggregate hides that mixers and peeling chains
are found reliably while ransomware and rapid cross-border are still largely
missed — and those need different fixes. The entity counts are larger than in
earlier builds because collection points are now scored: one simulated
operator can resolve to a wallet entity and a collection entity, both correctly
labelled. Ransomware is off the floor for the first time, and remains the
weakest class alongside cross-border, whose signal lives only in the network
layer.

### 3.3 Ablation

Repeated stratified cross-validation (5 folds × 5 repeats = 25 estimates), with
a verdict given only when a delta clears two standard errors. Every row trains
the model that ships — multi-class, ranked by 1 − P(benign) — on folds
stratified by typology. **Row 0 is the rules baseline** — nine hand-written
rules, thresholds at the 95th–99th percentile of each feature's *unlabelled*
distribution, scored in-sample. It gets its in-sample number while every model
row is out-of-fold, so the comparison is conservative against the model.

| Feature set | n | PR-AUC | Δ | Verdict |
|---|---|---|---|---|
| **rules only** | 9 | 0.0480 | — | baseline (chance is 0.0360) |
| blockchain only | 19 | 0.2915 ± 0.0101 | **+0.2435** | **helps** — 6× rules |
| + temporal | 24 | 0.2939 ± 0.0098 | +0.0024 | no measurable effect |
| + network | 38 | 0.3238 ± 0.0116 | **+0.0299** | **helps** |
| + graph | 47 | 0.3501 ± 0.0119 | **+0.0262** | **helps** |
| **+ embeddings** | 63 | **0.4543 ± 0.0102** | **+0.1043** | **helps** |
| + temporal AE | 68 | 0.4695 ± 0.0113 | +0.0152 | no measurable effect |
| + inbound | 73 | 0.4811 ± 0.0112 | +0.0116 | no measurable effect |

**Not just rules — shown.** The rules baseline sits just above chance. Every
one of its nine rules fires overwhelmingly on benign entities: `high_fanout`
fires on 192 exchanges, mining pools and other benign entities for six of the
layering operations it was written for, and `cross_border_burst` catches 136
benign for three of its targets. Single-feature thresholds cannot separate this
data because the generator's benign actors share the surface shapes — which is
the deliberate design, and which is also what real data does. Blockchain
features alone, through a model, reach six times the rules' score; the full
model reaches ten. The model separates by interactions no threshold can express.

**The network layer earns its place in aggregate**, by 2.6 standard errors, as
it has since both ends of the observation were featurised.

**Embeddings remain the largest gain** — +0.1043, a 30% increase on everything
before them. Graph structure adds a further +0.0262.

**The temporal autoencoder does not earn its place, for the fifth measurement
running** (+0.0152, inside two standard errors). Retained with the result
reported; the measurement is the deliverable.

**The inbound family does not earn its place in aggregate either** (+0.0116) —
but on ransomware, the class it was built for, it is the largest lift in that
column (0.111 → 0.159). That is the pattern the network layer showed before it
cleared the aggregate bar: a targeted group diluted six to one by classes it was
never meant for. Retained, with both results reported.

Average precision per typology asks the sharper question. Each column trains a
dedicated model for one typology against benign entities only and scores it
out-of-fold. These columns are what made the case for a multi-class model:
a class could score well here and still be missed by a single
illicit-versus-benign model.

| Feature set | darknet | fan-in | fan-out | mixer | peeling | ransomware | cross-border |
|---|---|---|---|---|---|---|---|
| rules only | 0.012 | 0.005 | 0.022 | 0.004 | 0.018 | 0.009 | 0.003 |
| blockchain | 0.257 | 0.049 | **0.385** | 0.309 | 0.518 | 0.138 | 0.200 |
| + temporal | 0.257 | 0.080 | 0.345 | 0.309 | 0.514 | 0.133 | 0.218 |
| + network | 0.269 | 0.140 | **0.386** | 0.598 | 0.524 | 0.135 | **0.265** |
| + graph | 0.271 | 0.167 | 0.371 | 0.724 | 0.594 | 0.133 | 0.230 |
| + embeddings | 0.375 | 0.454 | 0.370 | 0.916 | 0.732 | 0.134 | 0.205 |
| + temporal AE | 0.381 | **0.476** | 0.341 | 0.921 | 0.755 | 0.111 | 0.232 |
| + inbound | **0.396** | **0.476** | 0.306 | **0.922** | **0.760** | **0.159** | 0.192 |

Five things follow.

1. **Ransomware is detectable once its collection points are scored.**
   Blockchain features alone reach 0.138, where they reached 0.008 when those
   points were excluded; the inbound family adds the largest lift in the column.
   It is still the weakest class but one.
2. **Fan-in is carried by the neighbourhood.** Consolidating many inputs to one
   output is what an ordinary wallet does when it tidies up, so the shape alone
   scores 0.049; network features take it to 0.140 and embeddings to 0.454.
3. **Network features earn their place on cross-border** (0.200 → 0.265) and on
   mixers (0.309 → 0.598), then later groups dilute cross-border again. With 20
   entities in the class the later figures are noisy.
4. **Adding features past the network layer hurts fan-out** (0.386 → 0.306).
   Per-typology *feature sets* — the evidence here that fan-out and cross-border
   are better served by fewer features — remain the next step.
5. **The window fix cost the aggregate little and the top of the queue a
   lot.** Measured at the time, with the time zone held fixed, CV PR-AUC fell by
   about one standard error (0.531 → 0.506) but precision@20 fell from 95% to
   75%. The leak was concentrated in the highest-scored entities, which is
   exactly where an analyst would have trusted it most.

**Multi-class against binary.** The same repeated folds, every feature, the two
models side by side; the standard error is of the per-fold difference, which
removes the variation the two share:

| Model | PR-AUC |
|---|---|
| binary (illicit vs benign, v1) | 0.4482 ± 0.0125 |
| **multi-class (v2, shipped)** | **0.4790 ± 0.0110** |
| paired difference | **+0.0308 ± 0.0050** — helps, by 6 standard errors |

The margin is smaller than the +0.073 measured before collection points were
scored: the newcomers are thin entities that neither model separates well.
`trinetra eval --ablation` reports this block alongside the table above.

### 3.4 Scale and offline operation

| Stage | 500k observations |
|---|---|
| generate | 119.4 s |
| ingest | 125.0 s |
| enrich | 0.9 s |
| cluster | 30.9 s |
| graph | 24.8 s |
| embed | 84.0 s |
| sequence | 0.8 s |
| featurize | 3.0 s |
| score | 2.4 s |
| train | 11.7 s |
| fuse | 11.0 s |
| discover | 11.9 s |
| **total** | **425.8 s** |

Seven minutes from an empty directory to a calibrated, explained alert
queue, on one laptop, with no network. All twelve stages of a single
`trinetra pipeline --rows 500000 --seed 42 --reset`; a second run of the same
command took 394.1 s and produced byte-identical output. Generation and ingest
are 57% of the total, and every model stage together is under two minutes.

### Scaling

Each size is a full twelve-stage run from an empty directory, executed in its
own subprocess against its own data directory, with peak resident memory sampled
from outside (`scripts/benchmark.py`). Peak rather than average: the number that
decides whether this runs on a given laptop is the high-water mark, and it is
reached during ingest and the graph build rather than spread evenly.

| Observations | Wall clock | Peak RSS | Database |
|---|---|---|---|
| 10,000 | 18.9 s | 350 MB | 24 MB |
| 50,000 | 43.7 s | 499 MB | 71 MB |
| 100,000 | 80.4 s | 636 MB | 140 MB |
| 500,000 | 407.1 s | 1,825 MB | 676 MB |

Time is close to linear to 100k and turns superlinear beyond it: five times the
rows costs five times the wall clock, but the graph and embedding stages grow
faster than ingest does. Memory stays modest — 1.8 GB at half a million
observations fits an 8 GB laptop with room to spare, which is the constraint
that actually matters for an offline tool that runs on whatever machine the
investigator has.

The honest limit: this has not been run at 10M rows. The plan called for it, the
architecture has nothing in it that should prevent it, and that is a prediction
rather than a measurement, so it is recorded as one.

The complete pipeline runs inside a network-isolated namespace:

```bash
make offline-check        # unshare -rn, loopback only
```

All twelve stages complete with no route out. This is a checkable claim, not an
assertion.

> **Build note.** The two Linux results in this section (`offline-check` and
> the clean-machine install below) were recorded on an earlier build. They have
> not been re-run on the final SIH submission build. That build was re-tested
> on Windows 11 with Python 3.11 only: clean install, full test suite,
> twelve-stage pipeline and dashboard.

### Clean-machine install

The stronger test, and the one that found real defects: build the release
tarball, extract it somewhere that has never seen this project, and install it
with the network removed.

```bash
make release                                   # 305 MB: source, wheelhouse, GeoIP, built frontend
sha256sum -c trinetra-YYYYMMDD.tar.gz.sha256   # on the target
unshare -rn ./install.sh                       # no network at all
```

Result on a clean Ubuntu 24.04: install completes, `trinetra info` reports every
prerequisite present, the full twelve-stage pipeline runs in 18.9 s at 20k rows,
and the **shipped test suite runs there too — 200 passed, 1 skipped**. That last
part is deliberate: dev tools are in the tarball and installed by default, so
"the tests pass" is something a judge can check rather than believe.

Two failures were found this way, and neither was visible from a developer
machine:

1. **`install.sh` had CRLF line endings.** On Linux the shebang resolves to
   `bash
`, so the very first command a judge would run failed instantly. The
   offline install — a headline claim of this project — could never have worked.
   Now pinned by `.gitattributes` and asserted by a test.
2. **The editable install had no build backend.** Python 3.12 removed setuptools
   from `ensurepip`, so a fresh venv has none, and `--no-build-isolation` uses
   the current environment's backend rather than fetching one. The install died
   on `Cannot import 'setuptools.build_meta'`. Fixed by installing setuptools
   and wheel from the wheelhouse first.

Both are the kind of defect that only appears when the claim is actually
executed, which is the argument for executing it rather than asserting it.

### Timed rehearsals

`python scripts/dry_run.py --runs 3` executes every command in the demo script
against the live database and times it against a budget.

| | pass 1 | pass 2 | pass 3 |
|---|---|---|---|
| total | 75.3 s | 74.8 s | 75.3 s |

No step failed and none exceeded its budget across three passes; the slowest is
`trinetra eval` at 23 s. The budgets cover the *machine*, not the narration —
what a rehearsal is for is catching the step that takes ninety seconds when
twenty were planned, and the command that quietly stopped working since the last
time anyone ran them in order.

---

## 4. Explainability

Every alert carries exact **TreeSHAP** contributions — not feature importances,
not a proxy. `trinetra explain <entity>` prints the attribution, the entity's
behaviour, the relaying IPs with their confidence and ASN, and the largest
transactions behind the flag. The dashboard shows the same evidence, with the
signed contribution of each feature.

When the unsupervised model is active the dashboard labels the same panel
"indicators" and explains that they are deviations from the population median
rather than a model attribution. The interface never claims more than the active
model supports.

---

## 5. Limitations

Stated plainly, because they are real and a knowledgeable reviewer will find them.

- **The labels are ours.** Ground truth comes from our generator, so every
  supervised metric measures whether the model recovers patterns we injected.
  That is a meaningful test of method and not a claim about real-world accuracy.
- **CoinJoin defeats common-input-ownership.** Collaborative spending merges
  unrelated parties into one apparent entity.
- **NAT, VPN and Tor defeat IP attribution.** First-relay is evidence, never an
  identification.
- **GeoIP is a dated snapshot.** Offline operation means shipping a database with
  a vintage; `ip_geo.geoip_db_version` records which build produced each row.
- **No temporal holdout.** Splits are entity-level only. Every feature aggregates
  an entity's whole lifetime, so a time split would leak the future into training
  regardless of fold. Fixing this properly means recomputing features over
  rolling windows.
- **Evaluation labels clusters by majority vote.** A cluster that wrongly merges
  an illicit entity into a larger benign one reads as benign, which understates
  recall.
- **Low queue recall on ransomware and rapid cross-border.** 15% each at
  k=200. Ransomware was unscored rather than undetectable until the collection
  points were admitted (§3.1.1); it is still the weakest class but one. The
  per-typology table shows exactly where the work is.
- **Thin entities are scored.** Admitting collection points brings in entities
  with one sent transaction and a few received; their behavioural features are
  sparse, and they are why recall and CV PR-AUC fell when they were admitted.
- **The generator is ours, and it has leaked before.** Illicit activity once ran
  past the capture window and inflated precision@20 from 75% to 95% (§3.1).
  `test_typologies_stay_inside_the_capture_window` now pins that one; the
  general lesson is that a synthetic benchmark can leak through any property
  the benign and illicit generators do not share.

---

## 6. Attribution

GeoIP data by [DB-IP](https://db-ip.com) (CC BY 4.0). Country boundaries from
Natural Earth via world-atlas.
