# Trinetra — Technical Summary

**SIH26146 · AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic**
One page. The full account, with every measurement and its method, is
[`writeup.md`](writeup.md); model limitations are in [`model_card.md`](model_card.md).

## Approach

Trinetra ingests bulk Bitcoin metadata (CSV / JSON / XML) through a YAML field
map, so an unfamiliar schema is a config edit rather than a code change. It
splits every row into a **blockchain fact** (the transaction, deduplicated per
TXID) and a **network observation** (which peer relayed it, to whom, when) —
the distinction that makes IP↔wallet correlation possible at all. Addresses are
resolved into entities by common-input ownership; the earliest relay of each
transaction is attributed to its originating entity with an inverse-frequency
confidence; a heterogeneous graph links entities, transactions, IPs and ASNs.
Seventy-three features across seven families feed an ensemble whose output is a
ranked, calibrated queue of investigative leads, each carrying the transactions,
addresses and relaying IPs behind it. The whole system runs offline: it makes
no network calls at runtime, and is packaged to install on Linux from a 305 MB
offline tarball. *The clean-machine Ubuntu install is documentation only for
the final submission build: it was recorded on an earlier build
([`writeup.md`](writeup.md), "Clean-machine install") and has not been re-run
since. The final build was tested on Windows 11 with Python 3.11.*

## Model choice

| Component | Technique | Why this one |
|---|---|---|
| Entity resolution | Union-find over common-input ownership; conservative change heuristic | A false merge is transitive and unrecoverable; under-merging only costs recall |
| Network correlation | First-relay attribution, TF-IDF-style confidence | A busy relay proves little, a rare IP proves a lot |
| Anomaly detection | Isolation Forest | Label-free baseline for patterns nobody has named |
| Typology classification | Multi-class XGBoost | Seven typologies share little; one class each beat a single illicit-vs-benign model by 0.07 PR-AUC, names the pattern, exact TreeSHAP |
| Graph representation | Biased random walks → PPMI → truncated SVD | Skip-gram's factorisation done exactly; deterministic; no torch |
| Calibration | Cross-fitted isotonic over the supervised score | Turns an index into a probability an analyst can act on |
| Discovery | HDBSCAN | Can say "this belongs nowhere", which k-means cannot |

**Not just rules — shown, not asserted.** A baseline of hand-written rules,
thresholds set from the unlabelled feature distributions, scores at chance on
this data: every rule fires on exchanges and mining pools as readily as on the
typology it targets. The learned model separates them by interactions no single
threshold can express. The comparison is deliberately conservative — rules get
their in-sample score, the model is scored out-of-fold — and the model wins by
an order of magnitude.

## Explainability

Every alert carries exact TreeSHAP attributions, the evidence subgraph, the
relaying IPs with confidence and ASN, and a fired-rules list where any rule
applies. The score is a calibrated probability, not an arbitrary index. The
evidence bundle — HTML, JSON and a paginated PDF — states its own failure modes
on page one: CoinJoin defeats address clustering; NAT, VPN and Tor break IP
attribution; labels derive from synthetic data and measure pattern recovery,
not real-world guilt.

## Measured

Every figure is produced by `trinetra eval` and reproduces exactly run to run —
two independent from-scratch builds agree on every derived artifact, including
the 660,910-row address→entity mapping.

| | |
|---|---|
| Scale | 500k observations, 12 stages, ~7 min, 1.8 GB peak |
| Precision @100 / @200 | **98%** / 64%, a 27× lift at k=100 over a 3.6% base rate |
| Rules baseline | just above chance; the model reaches 10× it |
| What did not help | a temporal autoencoder — no measurable effect on four datasets running; kept, reported |
| Largest single gain | learned graph embeddings, +0.10 PR-AUC, a 30% increase |
| Weakest classes | ransomware collection and rapid cross-border, 15% each in the queue |
| A leak we found in our own data | illicit activity ran past the capture window; fixing it cut precision@20 from 95% to 75% |
| …and one in our own code | hour buckets followed the machine's time zone; pinning UTC moved precision@20 to 70% |
| …and a blend that hurt | the queue mixed in an isolation forest that scores at chance; ordering by the supervised model took precision@20 from 70% to 100% |
| …and a class scored on the wrong entities | ransomware collection points were never featurised; admitting them took ransomware from none caught to 8 of 53 |

## Limitations, stated

No real Bitcoin data has touched this system; it measures pattern recovery on a
generator we wrote. Rules-vs-model gaps on real data may be smaller. The
feedback loop has no human-labelled holdout, so retraining reports movement
rather than improvement. DuckDB permits one writer: single-analyst by design.
