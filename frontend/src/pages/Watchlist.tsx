/**
 * Watchlist — identifiers an analyst cares about regardless of what the model
 * thinks, plus the saved queries that re-run a line of enquiry.
 *
 * This view travels in the opposite direction from the alert queue. An
 * investigation usually starts from something already in hand — an address from
 * a seizure, an IP from a warrant, a jurisdiction from an intelligence report —
 * and the question is where it turns up, not what scored highest.
 *
 * Two consequences show up in the interface:
 *
 * - **Unranked matches are shown, not filtered out.** Restricting matches to
 *   scored entities would mean the one thing an analyst explicitly asked to be
 *   told about is the one thing they are not told about.
 * - **A watchlist hit is never fed back into the score,** and the page says so.
 *   If it were, adding an address would raise its risk and the resulting alert
 *   would read as corroboration of a suspicion the analyst supplied themselves.
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type QueryRow, type WatchMatch } from "../lib/api";
import { Empty, Panel } from "../components/Panel";
import { RiskBadge } from "../components/RiskBadge";
import { StateBadge } from "../components/CaseState";
import { btc, num } from "../lib/format";

const KINDS = ["entity", "address", "ip", "asn", "country"] as const;
type Kind = (typeof KINDS)[number];

const KIND_TONES: Record<Kind, string> = {
  entity: "border-accent/40 text-accent",
  address: "border-good/40 text-good",
  ip: "border-warn/40 text-warn",
  asn: "border-ink-500 text-fg-muted",
  country: "border-hot/40 text-hot",
};

function KindChip({ kind }: { kind: string }) {
  return (
    <span
      className={`rounded border bg-ink-800 px-1.5 py-0.5 font-mono text-[11px] ${
        KIND_TONES[kind as Kind] ?? "border-ink-600 text-fg-muted"
      }`}
    >
      {kind}
    </span>
  );
}

function AddForm({
  busy,
  onAdd,
}: {
  busy: boolean;
  onAdd: (v: { kind: Kind; value: string; label?: string }) => void;
}) {
  const [kind, setKind] = useState<Kind>("address");
  const [value, setValue] = useState("");
  const [label, setLabel] = useState("");

  const submit = () => {
    if (!value.trim()) return;
    onAdd({ kind, value: value.trim(), label: label.trim() || undefined });
    setValue("");
    setLabel("");
  };

  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-ink-700 px-3.5 py-3">
      <select
        value={kind}
        onChange={(e) => setKind(e.target.value as Kind)}
        className="rounded border border-ink-600 bg-ink-900 px-2 py-1.5 text-[12.5px] text-fg focus:border-accent focus:outline-none"
      >
        {KINDS.map((k) => (
          <option key={k} value={k}>
            {k}
          </option>
        ))}
      </select>
      <input
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && submit()}
        placeholder="identifier to watch…"
        spellCheck={false}
        className="min-w-[220px] flex-1 rounded border border-ink-600 bg-ink-900 px-2.5 py-1.5 font-mono text-[12.5px] text-fg placeholder:font-sans placeholder:text-fg-dim focus:border-accent focus:outline-none"
      />
      <input
        value={label}
        onChange={(e) => setLabel(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && submit()}
        placeholder="why it matters (optional)"
        className="min-w-[180px] flex-1 rounded border border-ink-600 bg-ink-900 px-2.5 py-1.5 text-[12.5px] text-fg placeholder:text-fg-dim focus:border-accent focus:outline-none"
      />
      <button
        onClick={submit}
        disabled={busy || !value.trim()}
        className="rounded border border-ink-600 px-3 py-1.5 text-[12.5px] text-fg-muted transition-colors hover:border-accent hover:text-accent disabled:opacity-40"
      >
        Watch
      </button>
    </div>
  );
}

export default function Watchlist() {
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [activeQuery, setActiveQuery] = useState<string | null>(null);

  const watch = useQuery({ queryKey: ["watchlist"], queryFn: api.watchlist });
  const queries = useQuery({ queryKey: ["queries"], queryFn: api.queries });
  const queryRows = useQuery({
    queryKey: ["query", activeQuery],
    queryFn: () => api.runQuery(activeQuery as string),
    enabled: !!activeQuery,
  });

  const invalidate = () => {
    setError(null);
    qc.invalidateQueries({ queryKey: ["watchlist"] });
  };

  const add = useMutation({
    mutationFn: api.watchAdd,
    onSuccess: invalidate,
    onError: (e: Error) => setError(e.message),
  });
  const remove = useMutation({
    mutationFn: (v: { kind: string; value: string }) =>
      api.watchRemove(v.kind, v.value),
    onSuccess: invalidate,
    onError: (e: Error) => setError(e.message),
  });

  const entries = watch.data?.entries ?? [];
  const matches: WatchMatch[] = watch.data?.matches ?? [];
  const ranked = matches.filter((m) => m.rank !== null);
  const unranked = matches.filter((m) => m.rank === null);

  return (
    <div className="grid grid-cols-2 gap-3.5 p-3.5">
      {error && (
        <div className="col-span-2 rounded border border-hot/50 bg-hot/10 px-3.5 py-2 text-[12.5px] text-hot">
          {error}
        </div>
      )}

      {/* ---- entries ------------------------------------------------------ */}
      <Panel
        title="Watched identifiers"
        note={`${entries.length} on the list`}
        bodyClassName="p-0"
      >
        <AddForm busy={add.isPending} onAdd={(v) => add.mutate(v)} />
        {entries.length ? (
          <table className="w-full">
            <tbody>
              {entries.map((e) => (
                <tr key={`${e.kind}:${e.value}`} className="border-b border-ink-700">
                  <td className="w-16 px-3 py-2">
                    <KindChip kind={e.kind} />
                  </td>
                  <td className="max-w-0 truncate px-3 py-2 font-mono text-[12px]">
                    {e.value}
                  </td>
                  <td className="px-3 py-2 text-[12px] text-fg-muted">
                    {e.label || "—"}
                  </td>
                  <td className="w-10 px-3 py-2 text-right">
                    <button
                      onClick={() => remove.mutate({ kind: e.kind, value: e.value })}
                      disabled={remove.isPending}
                      title="Stop watching"
                      className="text-fg-dim transition-colors hover:text-hot disabled:opacity-40"
                    >
                      ✕
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty>
            Nothing watched yet. Add an address from a seizure, an IP from a
            warrant, or a jurisdiction of interest.
          </Empty>
        )}
        <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
          A watchlist hit is evidence for a human, never an input to the score.
          Feeding it back would make the ranking self-fulfilling — the analyst's
          own suspicion returning as corroboration.
        </p>
      </Panel>

      {/* ---- matches ------------------------------------------------------ */}
      <Panel
        title="Matches"
        note={`${ranked.length} ranked · ${unranked.length} unranked`}
        bodyClassName="p-0"
      >
        {matches.length ? (
          <div className="max-h-[420px] overflow-auto">
            <table className="w-full">
              <thead className="sticky top-0 bg-ink-800">
                <tr>
                  {["#", "Entity", "Risk", "Why it matched"].map((h) => (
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
                {matches.map((m, i) => (
                  <tr
                    key={`${m.kind}:${m.value}:${m.entity_id}:${i}`}
                    className="border-b border-ink-700 hover:bg-ink-750"
                  >
                    <td className="nums w-14 px-3 py-2 text-[12px] text-fg-dim">
                      {m.rank ?? "—"}
                    </td>
                    <td className="px-3 py-2">
                      <Link
                        to={`/entity/${m.entity_id}`}
                        className="font-mono text-[12.5px] text-accent hover:underline"
                      >
                        {m.entity_id}
                      </Link>
                    </td>
                    <td className="w-20 px-3 py-2">
                      {m.risk_score !== null ? (
                        <RiskBadge value={m.risk_score} />
                      ) : (
                        <span className="text-[12px] text-fg-dim">unscored</span>
                      )}
                    </td>
                    <td className="max-w-0 truncate px-3 py-2 text-[12px] text-fg-muted">
                      {m.detail}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>No matches for the current watchlist.</Empty>
        )}
        {unranked.length > 0 && (
          <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
            {unranked.length} match
            {unranked.length === 1 ? "" : "es"} the model never flagged. Those are
            shown deliberately: filtering to scored entities would hide the one
            thing an analyst explicitly asked about.
          </p>
        )}
      </Panel>

      {/* ---- saved queries ------------------------------------------------ */}
      <Panel
        title="Saved queries"
        note="a line of enquiry, re-runnable"
        className="col-span-2"
        bodyClassName="p-0"
      >
        <div className="flex flex-wrap gap-2 border-b border-ink-700 px-3.5 py-3">
          {queries.data?.queries.length ? (
            queries.data.queries.map((q) => (
              <button
                key={q.name}
                onClick={() => setActiveQuery(q.name)}
                title={q.description || undefined}
                className={`rounded border px-3 py-1.5 text-[12.5px] transition-colors ${
                  activeQuery === q.name
                    ? "border-accent/40 bg-accent/10 text-accent"
                    : "border-ink-600 text-fg-muted hover:border-ink-500 hover:text-fg"
                }`}
              >
                {q.name}
                <span className="ml-2 font-mono text-[11px] text-fg-dim">
                  {Object.entries(q.filters)
                    .map(([k, v]) => `${k}=${v}`)
                    .join(" ")}
                </span>
              </button>
            ))
          ) : (
            <span className="text-[12.5px] text-fg-dim">
              No saved queries. Create one with{" "}
              <code className="text-accent">trinetra query save</code>.
            </span>
          )}
        </div>

        {activeQuery && (
          <>
            {queryRows.data?.rows.length ? (
              <div className="max-h-[300px] overflow-auto">
                <table className="w-full">
                  <thead className="sticky top-0 bg-ink-800">
                    <tr>
                      {["#", "Entity", "Risk", "Txns", "Volume", "Countries", "State"].map(
                        (h) => (
                          <th
                            key={h}
                            className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted"
                          >
                            {h}
                          </th>
                        ),
                      )}
                    </tr>
                  </thead>
                  <tbody>
                    {queryRows.data.rows.map((r: QueryRow) => (
                      <tr key={r.entity_id} className="border-b border-ink-700 hover:bg-ink-750">
                        <td className="nums px-3 py-2 text-[12px] text-fg-dim">{r.rank}</td>
                        <td className="px-3 py-2">
                          <Link
                            to={`/entity/${r.entity_id}`}
                            className="font-mono text-[12.5px] text-accent hover:underline"
                          >
                            {r.entity_id}
                          </Link>
                        </td>
                        <td className="px-3 py-2">
                          <RiskBadge value={r.risk_score} />
                        </td>
                        <td className="nums px-3 py-2 text-[12.5px]">{num(r.tx_count)}</td>
                        <td className="nums px-3 py-2 text-[12.5px]">{btc(r.total_out)}</td>
                        <td className="nums px-3 py-2 text-[12.5px]">
                          {num(r.distinct_countries)}
                        </td>
                        <td className="px-3 py-2">
                          <StateBadge state={r.state} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty>
                {queryRows.isLoading ? "Running…" : "No entities match this query."}
              </Empty>
            )}
          </>
        )}
        <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
          A saved query is a named set of filters, not stored SQL. The filter
          names are an allowlist checked when the query is saved, so a stored
          query cannot become an injection vector wearing a friendly name.
        </p>
      </Panel>
    </div>
  );
}
