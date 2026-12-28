/**
 * Triage — the analyst's working queue, and the case detail beside it.
 *
 * Two things this view is careful about.
 *
 * **Closed cases are hidden by default.** The model ranks label-blind and is
 * right to — an out-of-fold score must never see its own label — so an entity
 * dismissed as a false positive genuinely does resurface near the top of the
 * alert queue. Showing it again every morning is how an analyst stops trusting
 * the queue, so the working view filters them and says it is doing so.
 *
 * **Closing a case is visibly different from moving it.** Confirming or
 * dismissing writes a training label, which is a heavier action than marking
 * something "triaging", and the interface should not present the two as five
 * identical buttons.
 */
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Case, type CaseState, type ReviewItem } from "../lib/api";
import { Empty, Panel } from "../components/Panel";
import { RiskBadge } from "../components/RiskBadge";
import {
  CLOSED,
  InlineInput,
  PriorityDot,
  STATES,
  STATE_LABELS,
  StateBadge,
  StatePicker,
} from "../components/CaseState";

function SummaryTile({
  label,
  value,
  tone = "",
  note,
}: {
  label: string;
  value: number | string;
  tone?: string;
  note?: string;
}) {
  return (
    <div className="px-4 py-3">
      <div className="text-[11px] uppercase tracking-wide text-fg-muted">{label}</div>
      <div className={`nums mt-1 text-[22px] font-semibold ${tone}`}>{value}</div>
      {note && <div className="mt-0.5 text-[11.5px] text-fg-dim">{note}</div>}
    </div>
  );
}

export default function Triage() {
  const qc = useQueryClient();
  const [stateFilter, setStateFilter] = useState<CaseState | "">("");
  const [includeClosed, setIncludeClosed] = useState(false);
  // ?entity=<id> opens that case directly -- the entity profile links here.
  const [params] = useSearchParams();
  const [selected, setSelected] = useState<string | null>(params.get("entity"));
  const [error, setError] = useState<string | null>(null);

  const cases = useQuery({
    queryKey: ["cases", stateFilter, includeClosed],
    queryFn: () =>
      api.cases({ state: stateFilter || undefined, includeClosed, limit: 150 }),
  });
  const review = useQuery({ queryKey: ["review"], queryFn: () => api.review(6) });
  const detail = useQuery({
    queryKey: ["case", selected],
    queryFn: () => api.caseDetail(selected as string),
    enabled: !!selected,
  });

  // Select the first row once the queue arrives, so the detail pane is never
  // an empty box on a screen that otherwise has plenty to show.
  useEffect(() => {
    if (!selected && cases.data?.cases.length) {
      setSelected(cases.data.cases[0].entity_id);
    }
  }, [cases.data, selected]);

  const update = useMutation({
    mutationFn: (vars: { id: string; body: Record<string, unknown> }) =>
      api.caseUpdate(vars.id, vars.body),
    onSuccess: () => {
      setError(null);
      qc.invalidateQueries({ queryKey: ["cases"] });
      qc.invalidateQueries({ queryKey: ["case"] });
      qc.invalidateQueries({ queryKey: ["review"] });
    },
    onError: (e: Error) => setError(e.message),
  });

  const summary = cases.data?.summary;
  const rows = cases.data?.cases ?? [];
  const current: Case | undefined = detail.data;

  return (
    <div className="flex h-full flex-col gap-3.5 p-3.5">
      {/* ---- summary ---------------------------------------------------- */}
      <Panel
        title="Triage"
        note={summary ? `${summary.alerts} alerts in the queue` : undefined}
        bodyClassName="grid grid-cols-5 divide-x divide-ink-700"
      >
        <SummaryTile
          label="Untouched"
          value={summary?.untouched ?? "—"}
          note="never opened"
        />
        <SummaryTile
          label="Escalated"
          value={summary?.by_state.escalated ?? "—"}
          tone={summary?.by_state.escalated ? "text-hot" : ""}
        />
        <SummaryTile label="Confirmed" value={summary?.by_state.confirmed ?? "—"} />
        <SummaryTile
          label="Dismissed"
          value={summary?.by_state.false_positive ?? "—"}
          note="false positives"
        />
        <SummaryTile
          label="Analyst labels"
          value={summary?.analyst_labels ?? "—"}
          tone={summary?.analyst_labels ? "text-good" : ""}
          note="feed retraining"
        />
      </Panel>

      {error && (
        <div className="rounded border border-hot/50 bg-hot/10 px-3.5 py-2 text-[12.5px] text-hot">
          {error}
        </div>
      )}

      <div className="grid min-h-0 flex-1 grid-cols-[1.35fr_1fr] gap-3.5">
        {/* ---- queue ---------------------------------------------------- */}
        <Panel
          title="Queue"
          note={
            <label className="flex cursor-pointer items-center gap-1.5 text-fg-dim">
              <input
                type="checkbox"
                checked={includeClosed}
                onChange={(e) => setIncludeClosed(e.target.checked)}
                className="accent-accent"
              />
              show closed
            </label>
          }
          className="flex min-h-0 flex-col"
          bodyClassName="flex min-h-0 flex-1 flex-col"
        >
          <div className="flex flex-wrap gap-1.5 border-b border-ink-700 px-3.5 py-2.5">
            <button
              onClick={() => setStateFilter("")}
              className={`rounded border px-2.5 py-1 text-[12px] transition-colors ${
                stateFilter === ""
                  ? "border-accent/40 bg-accent/10 text-accent"
                  : "border-ink-600 text-fg-muted hover:text-fg"
              }`}
            >
              All open
            </button>
            {STATES.map((s) => (
              <button
                key={s}
                onClick={() => setStateFilter(s)}
                className={`rounded border px-2.5 py-1 text-[12px] transition-colors ${
                  stateFilter === s
                    ? "border-accent/40 bg-accent/10 text-accent"
                    : "border-ink-600 text-fg-muted hover:text-fg"
                }`}
              >
                {STATE_LABELS[s]}
                {summary ? (
                  <span className="ml-1.5 text-fg-dim">{summary.by_state[s]}</span>
                ) : null}
              </button>
            ))}
          </div>

          <div className="min-h-0 flex-1 overflow-auto">
            {rows.length ? (
              <table className="w-full">
                <thead className="sticky top-0 bg-ink-800">
                  <tr>
                    {["#", "Entity", "Risk", "State", "Assignee", "Priority"].map((h) => (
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
                  {rows.map((c) => (
                    <tr
                      key={c.entity_id}
                      onClick={() => setSelected(c.entity_id)}
                      className={`cursor-pointer border-b border-ink-700 transition-colors ${
                        selected === c.entity_id ? "bg-ink-700" : "hover:bg-ink-750"
                      }`}
                    >
                      <td className="nums px-3 py-2 text-[12.5px] text-fg-dim">{c.rank}</td>
                      <td className="px-3 py-2 font-mono text-[12.5px] text-accent">
                        {c.entity_id}
                      </td>
                      <td className="px-3 py-2">
                        {c.risk_score !== null && <RiskBadge value={c.risk_score} />}
                      </td>
                      <td className="px-3 py-2">
                        <StateBadge state={c.state} />
                      </td>
                      <td className="px-3 py-2 text-[12.5px] text-fg-muted">
                        {c.assignee || "—"}
                      </td>
                      <td className="px-3 py-2">
                        <PriorityDot priority={c.priority} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <Empty>
                {cases.isLoading ? "Loading…" : "No cases in this state."}
              </Empty>
            )}
          </div>

          {!includeClosed && !stateFilter && (
            <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
              Adjudicated cases are hidden. The model ranks label-blind — an
              out-of-fold score must never see its own label — so a dismissed
              entity can and does resurface near the top.
            </p>
          )}
        </Panel>

        {/* ---- detail --------------------------------------------------- */}
        <div className="flex min-h-0 flex-col gap-3.5">
          <Panel
            title={current ? `Case ${current.entity_id}` : "Case"}
            note={
              current?.updated_at
                ? `updated by ${current.updated_by}`
                : undefined
            }
            className="flex min-h-0 flex-1 flex-col overflow-hidden"
            bodyClassName="flex min-h-0 flex-1 flex-col overflow-auto"
          >
            {current ? (
              <>
                <div className="flex items-center gap-3 border-b border-ink-700 px-4 py-3">
                  {current.risk_score !== null && (
                    <RiskBadge value={current.risk_score} />
                  )}
                  <StateBadge state={current.state} />
                  <PriorityDot priority={current.priority} />
                  <Link
                    to={`/entity/${current.entity_id}`}
                    className="ml-auto text-[12.5px] text-accent hover:underline"
                  >
                    open profile →
                  </Link>
                </div>

                <div className="border-b border-ink-700 px-4 py-3">
                  <div className="mb-2 text-[11px] uppercase tracking-wide text-fg-muted">
                    State
                  </div>
                  <StatePicker
                    current={current.state}
                    busy={update.isPending}
                    onPick={(next) =>
                      update.mutate({
                        id: current.entity_id,
                        body: { state: next, actor: "analyst" },
                      })
                    }
                  />
                  {CLOSED.includes(current.state) && (
                    <p className="mt-2 text-[11.5px] text-good">
                      Analyst label recorded — this case now feeds retraining.
                    </p>
                  )}
                </div>

                <div className="border-b border-ink-700 px-4 py-3">
                  <div className="mb-2 text-[11px] uppercase tracking-wide text-fg-muted">
                    Assign
                  </div>
                  <InlineInput
                    placeholder={current.assignee || "analyst name…"}
                    cta="Assign"
                    busy={update.isPending}
                    onSubmit={(who) =>
                      update.mutate({
                        id: current.entity_id,
                        body: { state: current.state, assignee: who, actor: "analyst" },
                      })
                    }
                  />
                </div>

                {/* The composer stays put while only the list scrolls. With the
                    input at the end of a single scrolling block, adding a note
                    got harder the more notes a case had -- exactly backwards. */}
                <div className="flex min-h-0 flex-1 flex-col px-4 py-3">
                  <div className="mb-2 text-[11px] uppercase tracking-wide text-fg-muted">
                    Notes
                  </div>
                  {current.notes.length ? (
                    <ul className="mb-3 min-h-0 flex-1 space-y-2 overflow-auto pr-1">
                      {current.notes.map((n) => (
                        <li
                          key={n.note_id}
                          className="rounded border border-ink-700 bg-ink-850 px-3 py-2"
                        >
                          <div className="text-[12.5px] leading-relaxed text-fg">
                            {n.body}
                          </div>
                          <div className="mt-1 text-[11px] text-fg-dim">
                            {n.author} · {n.created_at.slice(0, 16).replace("T", " ")}
                          </div>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mb-3 flex-1 text-[12.5px] text-fg-dim">No notes yet.</p>
                  )}
                  <InlineInput
                    placeholder="Add a note…"
                    busy={update.isPending}
                    onSubmit={(body) =>
                      update.mutate({
                        id: current.entity_id,
                        body: { note: body, actor: "analyst" },
                      })
                    }
                  />
                  <p className="mt-2 text-[11px] text-fg-dim">
                    Notes are append-only. A record that can be quietly rewritten
                    is not a record.
                  </p>
                </div>
              </>
            ) : (
              <Empty>Select a case from the queue.</Empty>
            )}
          </Panel>

          {/* ---- active learning ---------------------------------------- */}
          {/* Both right-hand panels shrink and scroll their own content. Neither
              could before, so on a 900-pixel screen the case's note composer
              was drawn underneath this panel. */}
          <Panel
            title="Suggested for review"
            note="where a label teaches most"
            className="flex max-h-[42%] min-h-0 flex-col overflow-hidden"
            bodyClassName="min-h-0 overflow-auto"
          >
            {review.data?.items.length ? (
              <ul className="divide-y divide-ink-700">
                {review.data.items.map((r: ReviewItem) => (
                  <li
                    key={r.entity_id}
                    onClick={() => setSelected(r.entity_id)}
                    className="flex cursor-pointer items-center gap-3 px-4 py-2 hover:bg-ink-750"
                  >
                    <span className="font-mono text-[12.5px] text-accent">
                      {r.entity_id}
                    </span>
                    <span className="nums text-[12px] text-fg-muted">
                      {r.risk_score.toFixed(1)}
                    </span>
                    <span className="ml-auto flex items-center gap-2">
                      <span className="h-1 w-16 overflow-hidden rounded-full bg-ink-700">
                        <span
                          className="block h-1 rounded-full bg-warn"
                          style={{ width: `${Math.max(4, r.uncertainty * 100)}%` }}
                        />
                      </span>
                      <span className="nums w-10 text-right text-[11.5px] text-fg-dim">
                        {r.uncertainty.toFixed(2)}
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>
                {review.isLoading ? "Loading…" : "Every alert already has a label."}
              </Empty>
            )}
            <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
              Uncertainty sampling blended with risk. A label near the decision
              boundary moves it; one at 0.99 mostly confirms what the model
              already encoded.
            </p>
          </Panel>
        </div>
      </div>
    </div>
  );
}
