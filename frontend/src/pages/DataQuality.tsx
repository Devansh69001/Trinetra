import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { num, pct } from "../lib/format";
import { Empty, Panel } from "../components/Panel";

export default function DataQuality() {
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats });
  const quar = useQuery({ queryKey: ["quarantine"], queryFn: api.quarantine });
  const s = stats.data;

  return (
    <div className="grid grid-cols-2 gap-3.5 p-3.5">
      <Panel title="Chain of custody" note="every ingested file is hashed" bodyClassName="p-0">
        {s?.manifest.length ? (
          <table className="w-full">
            <thead>
              <tr>
                {["Source", "Fmt", "Rows", "Accepted", "SHA-256"].map((h) => (
                  <th key={h} className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {s.manifest.map((m) => (
                <tr key={m.sha256 + m.ingested_at} className="border-b border-ink-700">
                  <td className="px-3 py-2 text-[12.5px]">{m.source_file.split(/[\/]/).pop()}</td>
                  <td className="px-3 py-2 text-[12px] text-fg-muted">{m.format}</td>
                  <td className="nums px-3 py-2 text-[12.5px]">{num(m.rows_total)}</td>
                  <td className="nums px-3 py-2 text-[12.5px]">
                    <span className={m.rows_quarantined === 0 ? "text-good" : "text-warn"}>
                      {pct(m.rows_accepted / (m.rows_total || 1))}
                    </span>
                  </td>
                  <td className="px-3 py-2 font-mono text-[11px] text-fg-dim">{m.sha256.slice(0, 20)}…</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty>Nothing ingested yet.</Empty>
        )}
        <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
          Files are keyed by content hash, not filename, so a renamed copy of the same capture is
          recognised as a duplicate and not double-counted.
        </p>
      </Panel>

      <Panel title="Rejected rows" note="grouped by reason" bodyClassName="p-0">
        {quar.data?.reasons.length ? (
          <table className="w-full">
            <tbody>
              {quar.data.reasons.map((r) => (
                <tr key={r.reason} className="border-b border-ink-700 last:border-0">
                  <td className="px-3 py-2 text-[12.5px]">{r.reason}</td>
                  <td className="nums px-3 py-2 text-right text-[12.5px] text-warn">{num(r.count)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <div className="px-4 py-8 text-center">
            <div className="text-[15px] text-good">No rows rejected</div>
            <p className="mx-auto mt-2 max-w-md text-[11.5px] leading-relaxed text-fg-dim">
              Every row of the current dataset validated. Malformed rows are not dropped silently —
              each is stored with the reason it failed, so a partially bad file is visible rather
              than quietly shrinking the dataset.
            </p>
          </div>
        )}
      </Panel>

      <Panel title="Enrichment coverage" bodyClassName="p-4">
        <dl className="grid grid-cols-[1fr_auto] gap-y-2 text-[13px]">
          {[
            ["Distinct source IPs", num(s?.distinct_ips)],
            ["Resolved to a country", num(s?.countries) + " countries"],
            ["On anonymiser ASNs", `${num(s?.anonymizer_ips)} (${pct((s?.anonymizer_ips ?? 0) / (s?.distinct_ips || 1))})`],
          ].map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-fg-muted">{k}</dt>
              <dd className="nums text-right">{v}</dd>
            </div>
          ))}
        </dl>
      </Panel>

      <Panel title="Entity resolution" bodyClassName="p-4">
        <dl className="grid grid-cols-[1fr_auto] gap-y-2 text-[13px]">
          {[
            ["Addresses", num(s?.addresses)],
            ["Resolved into entities", num(s?.entities)],
            ["Unresolved (single address)", num(s?.unresolved_addresses)],
            ["Entities scored", num(s?.entities_scored)],
          ].map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-fg-muted">{k}</dt>
              <dd className="nums text-right">{v}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-3 border-t border-ink-700 pt-2.5 text-[11.5px] leading-relaxed text-fg-dim">
          An address received once and never spent carries no co-spending evidence, so no clustering
          method can attach it to an owner. Those are reported as unresolved rather than counted as
          single-address “entities”.
        </p>
      </Panel>
    </div>
  );
}
