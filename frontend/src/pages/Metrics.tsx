/**
 * Model metrics — the seventh view, and the one that argues the project is
 * honest rather than merely impressive.
 *
 * Everything here is measured, including the parts that reflect badly on the
 * model: the typologies it barely catches, the feature groups that turned out
 * to do nothing, and the region of the calibration curve where it is
 * overconfident. That is deliberate. An investigative tool that only displays
 * its successes is asking an analyst to trust a number they cannot audit, and
 * a reviewer who finds the weaknesses themselves discounts everything else on
 * the page.
 */
import { useQuery } from "@tanstack/react-query";
import { api, type AblationRow } from "../lib/api";
import { num, pct, TYPOLOGY_LABELS } from "../lib/format";
import { Empty, Panel } from "../components/Panel";

/** A delta counts only if it clears twice the standard error of the estimate.
 *  Without this gate the table reports noise as progress — which it did, once,
 *  crediting the graph layer with a +0.030 win that repeated CV erased. */
const verdict = (row: AblationRow): { text: string; cls: string } => {
  if (row.delta === null) return { text: "baseline", cls: "text-fg-dim" };
  const threshold = 2 * row.pr_auc_stderr;
  if (row.delta > threshold) return { text: "helps", cls: "text-good font-semibold" };
  if (row.delta < -threshold) return { text: "hurts", cls: "text-hot" };
  return { text: "no measurable effect", cls: "text-fg-dim" };
};

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="px-4 py-3">
      <div className="text-[11px] uppercase tracking-wide text-fg-muted">{label}</div>
      <div className="nums mt-1 text-[22px] font-semibold">{value}</div>
      {note && <div className="mt-0.5 text-[11.5px] text-fg-dim">{note}</div>}
    </div>
  );
}

export default function Metrics() {
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: api.metrics, retry: false });
  const calib = useQuery({ queryKey: ["calibration"], queryFn: api.calibration, retry: false });

  const m = metrics.data;
  const cv = m?.cross_validated;

  if (metrics.isError) {
    return (
      <div className="p-3.5">
        <Panel title="Model metrics">
          <Empty>
            No evaluation artifact yet. Run <code className="text-accent">trinetra eval --out</code>{" "}
            to produce one.
          </Empty>
        </Panel>
      </div>
    );
  }

  const ks = m ? Object.keys(m.precision_at_k).sort((a, b) => Number(a) - Number(b)) : [];
  const bins = calib.data?.bins ?? [];
  const maxObserved = Math.max(0.01, ...bins.map((b) => Math.max(b.predicted, b.observed)));

  return (
    <div className="grid grid-cols-2 gap-3.5 p-3.5">
      <Panel
        title="Detection quality"
        note={m ? `${m.model} · ${m.scored_entities.toLocaleString()} entities` : undefined}
        className="col-span-2"
        bodyClassName="grid grid-cols-4 divide-x divide-ink-700"
      >
        {/* Two PR-AUCs answer two questions, and one of them unlabelled read as
            a contradiction of every document: the model's cross-validated
            ranking of all entities, and the 200-alert queue an analyst works,
            where everything unflagged scores zero. */}
        <Stat
          label="PR-AUC · cross-validated"
          value={cv?.available && cv.pr_auc_mean != null ? cv.pr_auc_mean.toFixed(4) : "—"}
          note={
            !m
              ? undefined
              : cv?.available
                ? `${cv.pr_auc_std != null ? `± ${cv.pr_auc_std.toFixed(4)} · ` : ""}supervised leg · random = ${m.base_rate.toFixed(4)}`
                : (cv?.reason ?? "not recorded")
          }
        />
        <Stat
          label="PR-AUC · alert queue"
          value={m ? m.pr_auc.toFixed(4) : "—"}
          note={
            m
              ? `top ${m.alerts} only, the rest scored 0 · ROC-AUC ${m.roc_auc.toFixed(3)}`
              : undefined
          }
        />
        <Stat
          label="Illicit entities"
          value={m ? num(m.illicit_entities) : "—"}
          note={m ? `${pct(m.base_rate)} base rate` : undefined}
        />
        <Stat
          label="Precision @20"
          value={m ? pct(m.precision_at_k["20"]) : "—"}
          note={m ? `${m.lift_at_k["20"].toFixed(1)}× lift over chance` : undefined}
        />
      </Panel>

      <Panel title="Ranked retrieval" note="what an analyst finds working the queue" bodyClassName="p-0">
        {m ? (
          <table className="w-full">
            <thead>
              <tr>
                {["k", "Hits", "Precision", "Recall", "Lift"].map((h) => (
                  <th
                    key={h}
                    className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted"
                  >
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {ks.map((k) => (
                <tr key={k} className="border-b border-ink-700">
                  <td className="nums px-3 py-2 text-[12.5px]">{k}</td>
                  <td className="nums px-3 py-2 text-[12.5px]">{m.hits_at_k[k]}</td>
                  <td className="nums px-3 py-2 text-[12.5px] font-semibold text-good">
                    {pct(m.precision_at_k[k])}
                  </td>
                  <td className="nums px-3 py-2 text-[12.5px]">{pct(m.recall_at_k[k])}</td>
                  <td className="nums px-3 py-2 text-[12.5px] text-fg-muted">
                    {m.lift_at_k[k].toFixed(1)}×
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty>Loading…</Empty>
        )}
        <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
          Every score is out-of-fold. Alerts are never written from a model's predictions on the
          rows it trained on, which would look near-perfect and make this table meaningless.
        </p>
      </Panel>

      <Panel title="Recall by typology" note="where the model is weak" bodyClassName="p-0">
        {m ? (
          <div className="px-4 py-3">
            {Object.entries(m.per_typology)
              .sort((a, b) => b[1].recall - a[1].recall)
              .map(([key, v]) => (
                <div key={key} className="mb-2.5 last:mb-0">
                  <div className="flex items-baseline justify-between text-[12.5px]">
                    <span>{TYPOLOGY_LABELS[key] ?? key}</span>
                    <span className="nums text-fg-muted">
                      {v.caught_at_200}/{v.entities}{" "}
                      <span className={v.recall < 0.2 ? "text-hot" : "text-fg-dim"}>
                        ({pct(v.recall)})
                      </span>
                    </span>
                  </div>
                  <div className="mt-1 h-1.5 rounded-full bg-ink-700">
                    <div
                      className={`h-1.5 rounded-full ${v.recall < 0.2 ? "bg-hot" : "bg-accent"}`}
                      style={{ width: `${Math.max(2, v.recall * 100)}%` }}
                    />
                  </div>
                </div>
              ))}
          </div>
        ) : (
          <Empty>Loading…</Empty>
        )}
        <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
          Ransomware collection and rapid cross-border are the queue's weakest classes.
          Ransomware was unscored rather than undetectable until its collection points — one
          transaction out, many in — were admitted. Per-typology feature sets are the next step.
        </p>
      </Panel>

      <Panel
        title="Feature ablation"
        note="does each layer earn its place?"
        className="col-span-2"
        bodyClassName="p-0"
      >
        {m?.ablation?.length ? (
          <>
            <table className="w-full">
              <thead>
                <tr>
                  {["Feature set", "Features", "PR-AUC", "Δ", "Verdict"].map((h) => (
                    <th
                      key={h}
                      className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted"
                    >
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {m.ablation.map((row) => {
                  const v = verdict(row);
                  return (
                    <tr key={row.step} className="border-b border-ink-700">
                      <td className="px-3 py-2 text-[12.5px]">{row.step}</td>
                      <td className="nums px-3 py-2 text-[12.5px] text-fg-muted">{row.features}</td>
                      <td className="nums px-3 py-2 text-[12.5px]">
                        {row.pr_auc.toFixed(4)}{" "}
                        <span className="text-fg-dim">± {row.pr_auc_std.toFixed(4)}</span>
                      </td>
                      <td className="nums px-3 py-2 text-[12.5px]">
                        {row.delta === null ? "—" : row.delta > 0 ? `+${row.delta.toFixed(4)}` : row.delta.toFixed(4)}
                      </td>
                      <td className={`px-3 py-2 text-[12.5px] ${v.cls}`}>{v.text}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
              Each row retrains the same model on one more group of features, over 5×5 repeated
              stratified cross-validation. A change counts only if it clears twice its standard
              error — a single-pass ablation once credited the graph layer with a win that this
              test erased as noise.
            </p>
          </>
        ) : (
          <Empty>
            No ablation recorded. Run <code className="text-accent">trinetra eval --ablation</code>.
          </Empty>
        )}
      </Panel>

      <Panel
        title="Calibration"
        note={
          calib.data?.brier != null
            ? `Brier ${calib.data.brier_before?.toFixed(4) ?? "—"} → ${calib.data.brier.toFixed(4)} over ${calib.data.entities.toLocaleString()} entities`
            : "reliability by band"
        }
        className="col-span-2"
        bodyClassName="p-0"
      >
        {bins.length ? (
          <>
            <table className="w-full">
              <thead>
                <tr>
                  {["Score band", "n", "Predicted", "Observed", ""].map((h) => (
                    <th
                      key={h}
                      className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted"
                    >
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {bins.map((b) => {
                  const gap = b.predicted - b.observed;
                  return (
                    <tr key={b.range} className="border-b border-ink-700">
                      <td className="nums px-3 py-2 text-[12.5px]">{b.range}</td>
                      <td className="nums px-3 py-2 text-[12.5px] text-fg-muted">{b.n}</td>
                      <td className="nums px-3 py-2 text-[12.5px]">{b.predicted.toFixed(3)}</td>
                      <td className="nums px-3 py-2 text-[12.5px]">{b.observed.toFixed(3)}</td>
                      <td className="px-3 py-2">
                        <div className="flex h-2 items-center gap-1">
                          <div
                            className="h-2 rounded-sm bg-accent/70"
                            style={{ width: `${(b.predicted / maxObserved) * 45}%` }}
                            title={`predicted ${b.predicted.toFixed(3)}`}
                          />
                          <div
                            className={`h-2 rounded-sm ${Math.abs(gap) > 0.15 ? "bg-hot/70" : "bg-good/70"}`}
                            style={{ width: `${(b.observed / maxObserved) * 45}%` }}
                            title={`observed ${b.observed.toFixed(3)}`}
                          />
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
              Isotonic calibration, cross-fitted — fitting it on the same predictions it is measured
              against produces a flawless table that says nothing. Bars show predicted (blue) against
              observed (green, or red where they disagree by more than 0.15). Calibration is good
              where most of the mass sits and overconfident at the very top, on small counts.
            </p>
          </>
        ) : (
          <Empty>
            No calibration data. Run <code className="text-accent">trinetra fuse</code> to produce
            calibrated scores.
          </Empty>
        )}
      </Panel>
    </div>
  );
}
