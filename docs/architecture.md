# Trinetra — Architecture

**SIH26146 · AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic**

This document is about *structure and the reasons for it*. What the system
achieves is in [`writeup.md`](writeup.md); what the models do and where they fail
is in [`model_card.md`](model_card.md).

---

## 1. The shape of the problem

Bitcoin is pseudonymous, not anonymous. The ledger is public, so the hard part
is not obtaining data — it is that the data is about *addresses*, and an
investigation is about *actors*. Three consequences drive the whole design:

1. **Addresses are not actors.** Grouping them is heuristic, and the failure
   mode is asymmetric: a wrong merge is transitive and unrecoverable, while a
   missed merge only costs recall. Every clustering decision here is biased
   toward under-merging.
2. **The interesting signal is not on the ledger.** Which peer relayed a
   transaction, from which ASN, at what time, is network metadata that never
   touches the blockchain. It is also the only layer that yields something an
   investigator can act on: an address is a pseudonym, an IP with a timestamp is
   a subpoena target.
3. **Illicit activity is rare.** At a 3.6% base rate a detector that always says
   "benign" is 96% accurate and useless. Ranking is the task, not classification.

## 2. Layer structure

Twelve stages, each a CLI verb, each persisting its output to disk.

```
                    ┌──────────────────────────────────────────┐
  CSV / JSON / XML  │  1  ingest     format detect → YAML map  │
  GeoIP .mmdb       │                → validate → quarantine   │
                    │  2  enrich     IP → country, city, ASN   │
                    ├──────────────────────────────────────────┤
                    │  3  cluster    common-input ownership,   │
                    │                change heuristic,         │
                    │                first-relay IP↔wallet     │  ← the differentiator
                    │  4  graph      entity graph + metrics    │
                    │  5  embed      biased walks → PPMI → SVD │
                    │  6  sequence   temporal autoencoder      │
                    │  7  featurize  73 features, 7 families   │
                    ├──────────────────────────────────────────┤
                    │  8  score      isolation forest          │
                    │  9  train      multi-class XGB + SHAP    │
                    │ 10  fuse       order + isotonic          │
                    │ 11  discover   HDBSCAN archetypes        │
                    ├──────────────────────────────────────────┤
                    │ 12  serve      FastAPI + React SPA       │
                    └──────────────────────────────────────────┘
```

**Every stage writes to disk, and that is a design decision rather than an
implementation detail.** Two things follow. Any layer can be demonstrated alone
when a later one is broken — there is no state in which a dashboard bug makes
the detection engine undemonstrable. And the pipeline is restartable: re-running
`featurize` does not re-run twenty minutes of ingest.

## 3. Data model

### 3.1 The observation/transaction split

The single most load-bearing modelling decision in the project.

> A **txid** is a blockchain fact. A **row** is a network observation.

One transaction appears in many rows, once per peer that relayed it. Blockchain
facts are deduplicated per txid into `transactions`; network facts are kept per
observation in `observations`. Collapsing the two — the obvious first
implementation — destroys first-relay attribution entirely, because the earliest
sighting is exactly the row that would be discarded as a duplicate.

It also produced a real bug worth recording: network features were originally
aggregated over *all* observations of a transaction. Two of every three are
random peers re-broadcasting, so every entity appeared to relay from ~9
countries. Restricted to first-relay origins the same statistic averages 1.3,
with genuine outliers at 37.

### 3.2 Tables

| Group | Tables | Rewritten by |
|---|---|---|
| Ingest | `observations`, `transactions`, `tx_inputs`, `tx_outputs`, `ingest_manifest`, `quarantine` | `ingest` |
| Enrichment | `ip_geo` | `enrich` |
| Resolution | `address_entity`, `tx_entity`, `ip_entity_link` | `cluster` |
| Derived | `entity_graph`, `entity_embedding`, `entity_temporal`, `entity_features`, `entity_cluster` | their own stage |
| Output | `alerts` | every scoring run |
| **Human** | `case_state`, `case_note`, `analyst_feedback`, `watchlist`, `saved_query` | **never** |
| Provenance | `audit_log`, `schema_version` | append-only |

**The last two groups are the point of the table.** `alerts` is deleted and
rewritten wholesale by `score`, `train`, `fuse` and `retrain`. If triage state
lived there, re-running the pipeline would erase an afternoon of analyst work
with nothing reporting that it had happened. Human judgement and model output
are separate concerns with separate lifetimes, so they are separate tables.

### 3.3 Amounts

`DECIMAL(18,8)` everywhere, never `float`. Satoshi values in floating point
produce rounding artefacts that surface as phantom anomalies — an entity whose
outputs sum to 0.30000000000000004 looks like it has a peculiar amount
distribution. The conversion to `float` happens exactly once, at the JSON
boundary in the API, and is lossless there: the entire 21M BTC supply is
2.1 × 10¹⁵ satoshis, inside float64's 9 × 10¹⁵ exact-integer range.

## 4. The correlation layer

The part that makes this investigative rather than analytical, and the part the
[ablation](writeup.md#33-ablation) shows earns its place both in aggregate
(+0.030 PR-AUC, once both ends of the observation are featurised) and most
sharply on fan-in and mixer typologies (AP 0.049 → 0.140 and 0.309 → 0.598).

Three independent evidence sources, each producing a weighted, confidence-scored
link rather than an assertion:

- **First-relay attribution.** The earliest observed `src_ip` for a txid is the
  likely originator. Confidence scales with how much earlier it was and how many
  peers were seen — the same inverse-frequency logic as TF-IDF, because a busy
  relay proves little and a rare IP proves a lot.
- **Co-occurrence.** IP↔entity pairs seen together across independent
  transactions accumulate affinity.
- **ASN/geo consistency.** An entity historically on one ASN suddenly relaying
  from another country is itself a signal.

Every link in `ip_entity_link` carries `evidence_type`, `weight`, `confidence`
and the supporting transactions. That is what fills the evidence panel and the
case file; a link that cannot be traced back to specific txids is not evidence.

**Stated limitation:** NAT, VPN and Tor break the relationship between relaying
peer and originator. A link is evidence, never an identification, and the
evidence bundle says so on its first page.

## 5. Feature families

73 features across seven families, materialised into one wide table keyed by
`entity_id`. An entity is scored if it sent at least two transactions or
received at least three payments — the second half is what admits a collection
point, which sends once and receives many times. Ground-truth labels live in a **separate file**, never in the
feature table, so no unsupervised stage can see them.

| Family | n | Examples |
|---|---|---|
| Blockchain | 19 | volume, fan-in/out ratio, address reuse, round-amount fraction, peel shape |
| Temporal | 5 | hour entropy, burstiness, interarrival CV |
| Network | 14 | ASN/country diversity, anonymiser share, `max_countries_1h`, first-relay concentration, destination concentration |
| Graph | 9 | PageRank, k-core, betweenness, community size |
| Embedding | 16 | learned neighbourhood representation |
| Sequence | 5 | temporal autoencoder reconstruction error |
| Inbound | 5 | payments received, distinct payers, payer uniqueness, received-amount spread, collection ratio |

Splits are by **entity and by time**, never random rows. A random split leaks:
two transactions of one entity land on both sides and the model learns the
entity rather than the behaviour.

## 6. Models

| Model | Role | Answers |
|---|---|---|
| Isolation Forest | unsupervised | "what is unlike everything else?" |
| Multi-class XGBoost + TreeSHAP | supervised | "which known pattern does this resemble?" |
| Node2Vec-style embeddings | representation | neighbourhood shape |
| Linear temporal autoencoder | representation | activity rhythm |
| Isotonic calibration | calibration | turns an index into a probability; the queue keeps the supervised order |
| HDBSCAN | discovery | "what groups exist that nobody labelled?" |

Two implementation choices worth their reasons:

**Embeddings without gensim or torch.** Biased random walks factorised through
positive PMI and truncated SVD. Skip-gram performs the same factorisation
implicitly (Levy & Goldberg 2014), so this is equivalent in spirit, deterministic
rather than stochastic, and free of a 167 MB dependency.

**The temporal autoencoder is linear and solved in closed form.** A linear
autoencoder under squared error has PCA as its global optimum (Baldi & Hornik
1989), so an SVD reaches the optimum exactly rather than approaching it with
SGD. It is also the one model that *did not earn its place* — measured at
no measurable effect on three successive datasets — and it is retained with that result reported, because the
measurement is the deliverable.

## 7. The human loop

```
alerts ──▶ case_state ──▶ confirmed / false_positive ──▶ analyst_feedback ──▶ retrain
   ▲                                                                            │
   └────────────────────────── new ranking ─────────────────────────────────────┘
```

`review` chooses what to put in front of an analyst by **uncertainty sampling
blended with the model's own risk**. Pure uncertainty sends an investigator to
look at entities that are maximally ambiguous and entirely unimportant; pure risk
just re-reads the top of the queue. The blend is a parameter because it is a
policy choice rather than a fact.

Closing a case as `confirmed` or `false_positive` records the label in the same
action. Two separate actions would let an analyst close a case and forget to
tell the model what they concluded — which is how a feedback loop quietly
collects nothing.

`retrain` reports how far the queue **moved**, not that it improved. With no
human-labelled holdout there is nothing honest to measure improvement against.

## 8. Offline operation

A hard requirement, treated as its own workstream rather than an assumption.

| Concern | Approach |
|---|---|
| Python packages | pip wheelhouse, every version pinned including transitives |
| Frontend | `frontend/dist/` committed; no CDN, no `npm install` on the target |
| GeoIP | DB-IP Lite `.mmdb` bundled; vintage recorded per row |
| Map | d3-geo with bundled TopoJSON — **no tile server**, which would render blank |
| Models | trained artifacts shipped in `models/` with a manifest |
| Database | DuckDB — a library, not a daemon; nothing to fail to start |

**Checkable, not asserted:** `make offline-check` runs all twelve stages inside a
network-isolated namespace (`unshare -rn`, loopback only). *This was run on
Linux on an earlier build; it has not been re-run on the final submission
build.* Two CUDA leaks were
caught by the wheelhouse guard rail this way — the default `torch` wheel and
`xgboost`'s `nvidia-nccl-cu12` declaration — and both are now excluded.

## 9. Reproducibility

Every stage is seeded, and that was not sufficient.

Two from-scratch runs on identical input once produced byte-identical
observations, addresses, graph nodes and graph edges — then 20 Louvain
communities against 17. Entity ids are assigned from `sorted()` over Union-Find
roots; Union-Find breaks ties on arrival order; and the query feeding it grouped
without `ORDER BY`. DuckDB's parallel aggregate returned **four different
orderings in four consecutive executions**. The clusters were identical each
time and only the labels moved, but node insertion order follows the labels and
Louvain depends on visit order.

Both queries feeding Union-Find are now fully ordered. Two independent
`pipeline --rows 500000 --seed 42 --reset` runs agree on every derived artifact,
including the 660,910-row address→entity mapping and the final alert ordering.

A second source of machine-dependence came later, from time rather than
order. Timestamps are `TIMESTAMPTZ`, and DuckDB truncates them to the hour or
the day in the session time zone, which defaults to the machine's. An IST
machine (+5:30) put hour boundaries half an hour away from a UTC server's, so
the same seed produced different burst and hour-of-day features, and different
metrics, depending on where it ran. `Store` now sets `TimeZone = 'UTC'` on
every connection, and a test asserts it.

The lesson generalises beyond the bug: **a test asserting a count is not a test
of determinism.** The clustering test compared entity counts and the graph test
rebuilt twice in one interpreter — neither can see a labelling that is stable
within a run and different between runs.

## 10. Repository map

```
src/trinetra/
├── config.py schemas.py cli.py pipeline.py
├── ingest/     detect · mapping · csv_ · json_ · xml_ · inspect · pipeline
├── store/      duckdb_store · migrations.sql
├── enrich/     geoip
├── entity/     unionfind · cioh          ← correlation layer
├── graph/      builder
├── features/   assemble                  ← the 65-feature SQL
├── models/     iforest · supervised · node2vec · sequence · clustering
│               fusion · evaluate · feedback
├── alerts/     export · export_pdf · triage · watchlist
└── api/        main.py                   ← 24 endpoints, serves the SPA too
datagen/        profiles · network_sim · typologies · tx · generate · emit
frontend/       React SPA; dist/ committed
```

Where the code differs from an obvious reading: SHAP lives in
`models/supervised.py` rather than an `explain/` package, and alert writing lives
with each model rather than in `alerts/scoring.py`. The work landed where its
data was.

## 11. What this architecture does not do

- **No streaming.** Batch only. Real-time ingest would need a different store
  and is not what the problem statement asks for.
- **No multi-user concurrency.** DuckDB permits one writer. Correct for a
  single-analyst offline tool, wrong for a shared deployment, and the API's
  write endpoints say so in a comment rather than pretending otherwise.
- **No authentication.** There is no network surface to defend; a login screen
  on a loopback-only offline tool would be theatre.
- **No per-typology feature sets.** The supervised model is multi-class, but
  every class sees every feature, and the evaluation shows two of seven
  typologies would be better served by *fewer*. Not built.
