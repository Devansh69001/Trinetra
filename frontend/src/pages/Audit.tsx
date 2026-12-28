import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { Empty, Panel } from "../components/Panel";

export default function Audit() {
  const { data } = useQuery({ queryKey: ["audit"], queryFn: api.audit });

  return (
    <div className="p-3.5">
      <Panel
        title="Audit trail"
        note="append-only — nothing in the codebase updates or deletes from this table"
        bodyClassName="p-0"
      >
        {data?.events.length ? (
          <table className="w-full">
            <thead>
              <tr>
                {["When", "Actor", "Action", "Target", "Detail"].map((h) => (
                  <th key={h} className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.events.map((e, i) => (
                <tr key={i} className="border-b border-ink-700 align-top">
                  <td className="nums whitespace-nowrap px-3 py-2 text-[12px] text-fg-muted">
                    {e.ts.replace("T", " ").slice(0, 19)}
                  </td>
                  <td className="px-3 py-2 text-[12.5px]">{e.actor}</td>
                  <td className="px-3 py-2 text-[12.5px] text-accent">{e.action}</td>
                  <td className="px-3 py-2 font-mono text-[12px] text-fg-muted">{e.target ?? "—"}</td>
                  <td className="px-3 py-2 text-[11.5px] text-fg-dim">
                    <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                      {Object.entries(e.detail).map(([k, v]) => (
                        <span key={k}>
                          {k}=<span className="text-fg-muted">{String(v).slice(0, 40)}</span>
                        </span>
                      ))}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty>No audit events recorded.</Empty>
        )}
        <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
          An investigative tool has to answer “who ran what, against which data, and when” months
          later. Every pipeline stage writes here, and the ingest entries carry the SHA-256 of the
          exact file they consumed.
        </p>
      </Panel>
    </div>
  );
}
