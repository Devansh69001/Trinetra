# Trinetra — SIH Submission Kit

Everything needed to record the 2-minute demo and finalise the deck, based only
on what the prototype actually does. Prepared on branch `sih-submission`.

---

## A. Current project status

### Works — verified end to end on this machine

| Area | What was checked |
|---|---|
| Pipeline | All 12 stages (generate → ingest → GeoIP → entity resolution → graph → embeddings → temporal → features → isolation forest → supervised model → calibration → clusters) on 500k observations; two from-scratch runs agree bit-for-bit |
| Ingest | CSV / JSON / XML via YAML field maps; `trinetra inspect` drafts a mapping for an unseen schema; bad rows are quarantined with a reason |
| Correlation | First-relay IP ↔ entity attribution with confidence; offline GeoIP/ASN |
| AI/ML | Multi-class XGBoost (benign + 7 typologies), isotonic calibration, TreeSHAP per alert, isolation forest, graph embeddings, HDBSCAN clusters |
| Dashboard | All 9 views load with no console errors; all 20 read endpoints return 200 |
| Analyst workflow | Case states, assignment, append-only notes, watchlists, saved queries, audit trail, analyst feedback → retrain |
| Evidence export | `trinetra export` writes HTML + JSON + PDF with SHA-256 chain of custody |
| Tests | 219 (218 pass, 1 skipped by design) |

### Partially works / known limits (say so, never hide)

- **All labels are synthetic.** Metrics measure pattern recovery on our own
  generator, not real-world accuracy. No real Bitcoin data has been used.
- **Weakest classes:** ransomware collection and rapid cross-border, 15% each in
  the top 200.
- **IP attribution is probabilistic.** The demo alert's relay has confidence
  0.05 — evidence, never identification (NAT/VPN/Tor break the link).
- **Offline Ubuntu install** is documented and was verified by the original
  author; it could not be re-run here (no Linux on this machine).
- **Scale** measured to 500k observations on one machine only.

### Not implemented — do not claim

Real-time/streaming ingest · live Bitcoin node connection · real-world labelled
data · multi-user / authentication · identifying people · per-typology feature
sets.

### Fixed for the submission (all general fixes, none demo-only)

| Problem found walking the demo path | Fix |
|---|---|
| Link analysis showed only money *out*; a ransomware collector drew as one edge | `/api/graph` now also returns inbound payers (tested) |
| No route from an alert to its case | "Open case →" on the entity profile; Triage honours `?entity=` |
| Header badge said "interim build" (stale since the first model) | Now "synthetic benchmark · fused_v1" (or "unsupervised baseline" when that is active) |
| "No alerts. Run the pipeline first." flashed while loading | Shows "Loading…" |
| Triage note composer drawn under the next panel at 900 px | Panels scroll their own content |
| New inbound features had raw names ("in amount cv") | Readable labels |
| Queue chips said "received-amount spread **high**" for a collector whose spread is 0.02 — for SHAP models "high" only meant "raises the score" | Chips name the feature; colour gives the direction (red raises, blue lowers), with a tooltip. "high/low" kept only for the isolation forest, where it describes the value |
| Deck: 3 of 6 content slides were blank template; instructions slide included | Slides 1, 4, 5, 6 written; instructions slide removed; QA extended |

---

## B. Exact run instructions (Windows, for recording)

One-time setup is already done (`venv\`, built dashboard, canonical data in
`data\`). From **PowerShell**:

```powershell
cd path\to\Trinetra    # the project root
.\venv\Scripts\python.exe scripts\demo\demo.py reset    # fresh demo copy (~5 s)
.\venv\Scripts\python.exe scripts\demo\demo.py check    # must end in READY
.\venv\Scripts\python.exe scripts\demo\demo.py serve    # leave this window open
```

Then open **http://127.0.0.1:8020/app/** in Chrome.

Terminal shot (second PowerShell window, pre-typed, press Enter on cue):

```powershell
.\venv\Scripts\python.exe -m trinetra.cli inspect data\samples\observations_alt.json --out $env:TEMP\draft.yaml
```

Between takes: stop the server (Ctrl+C), `demo.py reset`, `demo.py serve`.
(`reset` needs the server stopped — Windows locks the open database file.)

If the canonical data is ever lost, rebuild it (≈5 minutes, deterministic):
`.\venv\Scripts\python.exe -m trinetra.cli pipeline --rows 500000 --seed 42 --reset`

---

## C. Recommended 2-minute demo — action sequence

Record at **1920×1080**, Chrome full screen (F11), zoom 100%.

| Time | Screen | Action |
|---|---|---|
| 0:00 | Overview (`/app/`) | Page already loaded. Still. |
| 0:12 | Overview | Slowly move the pointer across the stat tiles, then the Activity chart. |
| 0:25 | Terminal | Switch window, press Enter on the pre-typed `inspect` command. Pointer on the `-> canonical` column. |
| 0:45 | Alert queue | Switch to Chrome, click **Alert queue**. Pointer down the **Resembles** column. |
| 0:55 | Alert queue | Click the search box, type `C000219`, click the suggestion. |
| 1:03 | Entity profile | Pointer on "resembles **Ransomware collection** · p 0.96", then the SHAP bars, then the transaction row (33 in → 1 out), then the relaying IP row. |
| 1:25 | Link analysis | Click **Link analysis →**. Wait for the layout to settle. Pointer on the centre node, then the orange diamond. |
| 1:42 | Triage | Click **Open case →** (on the profile, via browser Back if needed — or open it before 1:25; see note). Click **Escalated**. |
| 1:52 | Model metrics | Click **Model metrics**. Hold on the tiles. |
| 2:00 | — | End. |

Note: "Open case →" lives on the entity profile. Simplest path: at 1:42 press
the browser **Back** button (returns to the profile), then **Open case →**.

## D. 2-minute narration script (~280 words, speak at a steady pace)

**0:00 — Problem** (Overview)
> Bitcoin is pseudonymous, not anonymous. Blockchain tools see wallets but not
> who broadcast them; network monitoring sees IP addresses but not money.
> Trinetra joins the two.

**0:12 — Solution** (Overview)
> This is our working prototype, running entirely offline on one laptop. It has
> processed half a million network observations — 166 thousand transactions and
> 661 thousand addresses — from a labelled synthetic capture.

**0:25 — Input** (Terminal)
> Input is bulk CSV, JSON or XML. Here Trinetra profiles a file it has never
> seen and maps every field automatically: timestamp, transaction ID, source and
> destination IP and port, addresses, amounts and fee. A new data source is a
> configuration file, not new code.

**0:45 — Detection** (Alert queue)
> Trinetra resolves addresses into entities, links each transaction to the IP
> that first relayed it, builds the payment graph, and a multi-class XGBoost
> model ranks every entity. The result is a prioritised queue — each alert names
> the pattern it most resembles.

**1:03 — Explainable alert** (Entity profile)
> Take this one. The model says it resembles a ransomware collection, with
> probability 0.96. Why? The TreeSHAP reasons are right here: its top reason is
> how uniform its incoming payments are — thirty-three payers, each paying about
> a quarter of a bitcoin, like a fixed ransom demand. And the evidence:
> thirty-three per-victim addresses swept in one consolidation of 8.24 bitcoin,
> first relayed from a hosting-provider IP in Singapore — with a confidence
> score, because this is evidence, not identification.

**1:25 — Graph** (Link analysis)
> In link analysis every blue node is an entity that paid into this address:
> thirty-three victims converging on one collector, and the orange diamond is
> its relaying IP, on a hosting network flagged as anonymising. IP, wallet, transaction, wallet —
> one connected picture.

**1:42 — Analyst workflow** (Triage)
> The analyst escalates the case in one click; notes are append-only, and every
> action is recorded in an audit trail.

**1:52 — Impact** (Model metrics)
> On our labelled benchmark, 98 of the top 100 alerts are labelled illicit, and
> the model scores ten times a hand-written rules baseline. Trinetra turns raw
> traffic into explainable, investigable leads.

### Emphasise
The IP ↔ wallet correlation · "resembles ransomware, p 0.96" · the SHAP reason ·
33 → 1 consolidation · the converging graph · "evidence, not identification" ·
offline.

### Do NOT show or say
- Real-world accuracy, "detects criminals", "identifies the person", "real time".
- Watchlist and Saved queries (empty in the demo data — they work, but show nothing).
- Audit trail (full of development `eval` entries).
- Behavioural clusters / HDBSCAN (no dedicated view).
- The first 20 alerts' "1 transaction, 1 address" rows up close — real
  detections, but thin to explain in seconds.
- Any number not in this script.

---

## E. Recording checklist

- [ ] `demo.py reset` then `demo.py check` → **READY** (0 cases touched)
- [ ] `demo.py serve` running; open each view once to warm the database
- [ ] Chrome: 1920×1080, full screen (F11), zoom 100%, bookmarks bar hidden, single tab
- [ ] Header badge reads **synthetic benchmark · fused_v1**
- [ ] `C000219` search suggestion appears; profile shows **p 0.96**
- [ ] Link analysis shows ~36 nodes with the orange diamond
- [ ] Terminal: font ≥ 18 pt, window cleared, command pre-typed, not yet run
- [ ] Windows notifications off (Focus Assist), no other windows visible
- [ ] Microphone level checked; recorder at 1080p, 30 fps
- [ ] One full rehearsal against the timeline, then `reset` before the real take
- [ ] After recording: stop the server; development data in `data\` was never touched

---

## F. PPT refinement — slide by slide

The deck is generated by `scripts/deck/build_slides.py` and checked by
`scripts/deck/qa_deck.py` (every number cross-checked against
`docs/ppt-assets/eval-final.json`). Render with `scripts/deck/render_slides.ps1`.

| Slide | Was | Changed to | Still needed from the team |
|---|---|---|---|
| 1 Title | Unfilled template | PS ID **SIH26146**, PS title, category **Software**, theme **Blockchain & Cybersecurity**, team ID **172739**, team name **Sentinels**; justified double-spacing fixed so all fields fit | — |
| 2 Idea title | Good, but no "why existing tools fall short"; headline number unqualified; screenshot showed "interim build" | Opening line states the gap (blockchain tools vs network tools); "98% of top 100 … (synthetic benchmark)"; fresh screenshot; tagline *Thinking and Finding Clues Beyond the Normal Eyes*; team badge **Sentinels** | — |
| 3 Technical approach | Good; graph was a generic alert | Graph is now the demo's ransomware collector, so deck and video match; test count updated; team badge **Sentinels** | — |
| 4 Feasibility & viability | **Blank template** | Feasibility (working prototype, laptop-scale, offline, 219 tests) · risks (no real labels, attribution defeatable, weak classes, scale) · mitigations · viability strip; offline-install line marked as recorded on an earlier Ubuntu build; team badge **Sentinels** | — |
| 5 Impact & benefits | **Blank template** | Four measured headline numbers with an explicit synthetic-benchmark caveat; audience impact; social/economic/privacy/legal/environmental benefits; team badge **Sentinels** | — |
| 6 Research & references | **Blank template** | 12 peer-reviewed methods we build on + our own evidence (write-up, model card, ablation, reproducibility, data sources, stated limits) | Optionally add the repository link |
| 7 Instructions | Template's own instruction page | **Removed** — the template itself limits the deck to 6 slides | — |

Claims checked: every figure on slides 2, 3 and 5 is in `eval-final.json`; the
synthetic caveat appears wherever a headline number does.

---

## G. SIH consistency check — PPT ↔ prototype ↔ video

| Topic | PPT | Prototype | Video |
|---|---|---|---|
| Problem | Slide 2 opening line | — | 0:00 |
| Solution | Slide 2 cards | Overview | 0:12 |
| Architecture / data flow | Slide 3, six stages | CLI verbs, one per stage | 0:45 (spoken) |
| Input fields | Slide 3 "Ingest" | `trinetra inspect` | 0:25 |
| AI/ML | Slide 3 "ML Ensemble" (multi-class XGBoost, embeddings, calibrated) | Model metrics view | 0:45, 1:52 |
| Graph analytics | Slide 3 graph screenshot (C000219) | Link analysis | 1:25 (same entity) |
| Detection | Slide 2 "Ranked, not classified" | Alert queue + Resembles | 0:45 |
| Explainability | Slide 2 "Evidence, not a score"; slide 3 SHAP | Entity profile | 1:03 |
| Alerts / workflow | Slide 5 "Fits an investigation" | Triage | 1:42 |
| Security / privacy / offline | Slides 2, 4, 5 | Runs on localhost, no network | 0:12 |
| Feasibility | Slide 4 | This demo | implied |
| Scalability | Slide 4 (500k measured; beyond not yet) | — | not claimed |
| Impact | Slide 5 (98%, 27×, 10×, 0 network calls) | Model metrics | 1:52 (98%, 10×) |
| Limits | Slides 4, 5 caveat, 6 | Footer + badge say "synthetic" | "labelled synthetic capture", "evidence, not identification" |
| Future scope | Slide 4 strategies | — | not in video (time) |

Numbers used in both: 500k observations · 98% of top 100 · 10× rules baseline ·
p 0.96 · 33 victims · offline.

---

## H. Post-SIH continuation

### Temporary / demo-specific (safe to keep or remove)

| Item | Where | To remove |
|---|---|---|
| Demo tooling | `scripts/demo/demo.py` | delete the folder |
| Demo data copy | `data/demo/` (gitignored, disposable) | delete the folder |
| Branch | `sih-submission` — all SIH work, not merged | `git switch main` to leave it; `git merge --ff-only sih-submission` to keep it |

Nothing in the application is hard-coded for the demo. The demo entity
`C000219` appears only in `scripts/demo/demo.py`. Every application change on
this branch is a general fix (listed in section A) that should be kept.

### Return to normal development

```powershell
git switch main                       # or merge sih-submission first
.\venv\Scripts\python.exe -m pytest   # 219 tests
.\venv\Scripts\python.exe -m trinetra.cli serve --port 8020   # dev data in data\
```

### Backlog found during SIH prep (not fixed — would change the dataset)

- The peeling-chain generator's hops spend random wallet coins instead of the
  previous hop's change — the same class of bug fixed for ransomware.
- The entity graph excludes entities with fewer than two sent transactions, so
  collection points get zero graph features.
- Per-typology feature sets (fan-out and cross-border do better with fewer).
- The rules baseline's `many_small_inbound` rule measures an outbound feature.
- Header navigation wraps below ~1600 px width.
- Writeup §3.4 timings are from the original Linux runs.
