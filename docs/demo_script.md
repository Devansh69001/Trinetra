# Demo Script — Trinetra

Target: 5 minutes. Every command is offline.

## 0. Setup (before the room)

Run `trinetra info` once before walking in. The first invocation after a cold
boot takes ~20 s while the ML libraries load from disk; every later one takes
~6 s. A rehearsal that starts cold looks broken for twenty seconds and is not.

```bash
./install.sh                                  # offline, from the wheelhouse
trinetra pipeline --rows 500000 --seed 42     # ~6 minutes; do this beforehand
trinetra serve
```

## 1. The problem (30s)

Bitcoin is pseudonymous, not anonymous. An address is a pseudonym; an IP plus a
timestamp is a subpoena target. Trinetra correlates the two.

## 2. It handles a schema it has never seen (45s)

```bash
trinetra inspect data/samples/observations_alt.json
```

Point out: renamed keys, nested objects, integer satoshis, epoch timestamps. The
tool profiles the file and drafts a mapping. Ingesting with that draft reproduces
the canonical records exactly — **a new dataset is a config file, not a code
change.**

## 3. Data quality is tracked, not assumed (30s)

Dashboard → **Data quality**. SHA-256 per ingested file, keyed on content so a
renamed copy is recognised as a duplicate. Rejected rows are kept with a reason.

## 4. The alert queue (60s)

Dashboard → **Alert queue**. 200 entities ranked. Top 100 contains 98 genuinely
illicit entities — 27× better than chance. The **Resembles** column is the
multi-class model naming the pattern each one looks like.

Click the top alert → **Entity profile**. TreeSHAP attribution, then the
evidence: relaying IPs with country, ASN and a confidence score.

Say the limitation out loud: *NAT, VPN and Tor break this association. It is
evidence, not an identification.*

## 5. Link analysis (45s)

Dashboard → **Link analysis**. Bounded neighbourhood, never the full graph.
Click a counterparty to re-centre. Green diamonds are relaying IPs; orange is an
anonymiser ASN.

## 6. Geography (20s)

Dashboard → **Geography**. Offline choropleth from bundled Natural Earth
polygons — no tile server, so it works with the network unplugged.

## 6b. Model metrics — the honest view (45s)

Navigate to **Model metrics**.

Five things to point at, in this order:

1. **Precision@100 is 98%.** Say immediately that this is 100 entities against
   synthetic labels, and that precision falls to 64% by k=200. Volunteering the
   limit is what makes the number credible. The two PR-AUC tiles answer two
   questions: 0.48 is how well the supervised model ranks every entity,
   cross-validated; 0.41 is the 200-alert queue an analyst actually works, with
   every unflagged entity scored zero.
   If asked why it used to say 95%: our generator leaked — illicit activity ran
   past the capture window — and fixing that, plus a time-zone bug that made
   the features depend on the machine, took it to 70%. Then we measured the
   queue's blend with the isolation forest, which scores at chance: taking it
   out of the ranking took the top back to 100%, with no model changed. Then
   the model went multi-class — one class per typology — and beat the binary
   one on identical folds. Last, we found ransomware's collection points were
   never being scored at all, and fixed that.
2. **The rules row.** The ablation's first row is nine hand-written rules, and
   it scores at chance. Every one fires on exchanges and mining pools as readily
   as on its target. The model reaches ten times it. This is the PS's "not
   just rules" — shown, not asserted.
3. **Recall by typology.** Ransomware and rapid cross-border sit at 15% each.
   Name them as the weakest classes before anyone asks, and say why ransomware
   was at zero until recently: its collection points send one transaction and
   fell below the featurisation floor — it was unscored, not undetectable. Then
   say that fan-in, an earlier blind spot, is caught because network features
   and embeddings see what the transaction shape carries nothing of.
4. **The ablation.** Four groups help; the temporal autoencoder built for this
   phase does not, on its fifth measurement, and the inbound family helps only
   the ransomware class it was built for. "We built it, measured it, and it did
   not earn its place" is a stronger claim than any positive result on this
   page.
5. **Calibration.** The 0.4–0.6 band predicts 0.502 and delivers 0.500; the top
   band predicts 0.976 and delivers 0.963. The score is a probability, and the
   table shows where it is still slightly overconfident.

If asked "why report your failures?" — because an investigator has to decide how
much to trust a lead, and a tool that only shows its successes cannot help them
do that.

## 7. The proof (45s)

```bash
make offline-check
```

Shows loopback only, then runs all twelve pipeline stages inside a
network-isolated namespace. **This is checkable, not a claim on a slide.**

## 8. Close on honesty (30s)

```bash
trinetra eval --ablation
```

- The labels are ours; this measures pattern recovery, not real-world accuracy.
- Rules sit just above chance; blockchain features through a model reach six
  times that, and the full model ten.
- The network layer earns its place in aggregate, and lifts mixer AP from 0.309
  to 0.598 and fan-in from 0.049 to 0.140.
- Ransomware and cross-border queue recall are 15%. We know where the work is.

## If something breaks

Every stage is independent and restartable. If the dashboard fails, the CLI
demonstrates the same results:

```bash
trinetra explain 1        # top alert with full evidence
trinetra eval             # measured performance
```
