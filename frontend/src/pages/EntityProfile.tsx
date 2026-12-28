import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { btc, label, num, pct, shortId, typologyLabel } from "../lib/format";
import { Empty, Panel } from "../components/Panel";
import { RiskBadge } from "../components/RiskBadge";

/** Horizontal deviation bar. Signed, so "unusually low" is as visible as
 *  "unusually high" -- a suppressed feature is evidence too. */
function DeviationBar({ z }: { z: number }) {
  const magnitude = Math.min(Math.abs(z), 6) / 6;
  const width = `${magnitude * 50}%`;
  return (
    <div className="relative h-3 w-full rounded bg-ink-900">
      <div className="absolute left-1/2 top-0 h-full w-px bg-ink-500" />
      <div
        className={`absolute top-0 h-full rounded ${z > 0 ? "bg-hot/70" : "bg-accent/70"}`}
        style={z > 0 ? { left: "50%", width } : { right: "50%", width }}
      />
    </div>
  );
}

export default function EntityProfile() {
  const { id = "" } = useParams();
  const { data, isLoading, isError } = useQuery({
    queryKey: ["entity", id],
    queryFn: () => api.entity(id),
  });

  if (isLoading) return <div className="p-6 text-fg-dim">Loading…</div>;
  if (isError || !data)
    return <div className="p-6 text-hot">No entity “{id}”. It may have fewer than 2 transactions.</div>;

  const f = data.features as Record<string, number>;
  const supervised = !(data.alert?.model ?? "").includes("isolation_forest");
  const factors = data.alert?.top_factors ?? [];

  return (
    <div className="grid grid-cols-[1.05fr_1fr] gap-3.5 p-3.5">
      <div className="flex flex-col gap-3.5">
        <Panel bodyClassName="p-4">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <span className="font-mono text-[17px]">{data.entity_id}</span>
            {data.alert && <RiskBadge value={data.alert.risk_score} />}
            {data.alert && (
              <span className="whitespace-nowrap text-[12px] text-fg-dim">rank #{data.alert.rank}</span>
            )}
            {data.alert?.typology && (
              <span className="whitespace-nowrap text-[12.5px] text-fg-muted">
                resembles <strong className="text-fg">{typologyLabel(data.alert.typology)}</strong>
                {data.alert.typology_prob != null && (
                  <span className="text-fg-dim"> · p {data.alert.typology_prob.toFixed(2)}</span>
                )}
              </span>
            )}
            <div className="ml-auto flex gap-2">
              <Link
                to={`/graph/${data.entity_id}`}
                className="whitespace-nowrap rounded border border-ink-600 px-2.5 py-1 text-[12.5px] text-accent hover:bg-ink-700"
              >
                Link analysis →
              </Link>
              <Link
                to={`/triage?entity=${data.entity_id}`}
                className="whitespace-nowrap rounded border border-ink-600 px-2.5 py-1 text-[12.5px] text-accent hover:bg-ink-700"
              >
                Open case →
              </Link>
            </div>
          </div>
          <dl className="mt-3 grid grid-cols-4 gap-y-2.5 border-t border-ink-700 pt-3 text-[13px]">
            {[
              ["Transactions", num(f.tx_count)],
              ["Addresses", num(f.n_addresses)],
              ["Total outbound", btc(f.total_out)],
              ["Active days", num(f.active_days)],
              ["Mean fan-out", num(f.mean_n_outputs, 1)],
              ["Countries", num(f.distinct_countries)],
              ["Relaying IPs", num(f.distinct_ips)],
              ["Anonymiser share", pct(f.anonymizer_frac)],
            ].map(([k, v]) => (
              <div key={k}>
                <dt className="text-[11px] uppercase tracking-wide text-fg-muted">{k}</dt>
                <dd className="nums mt-0.5">{v}</dd>
              </div>
            ))}
          </dl>
        </Panel>

        <Panel
          title="Why this entity was flagged"
          note={supervised ? "TreeSHAP attribution" : "deviation from population median"}
          bodyClassName="p-4"
        >
          {factors.length === 0 ? (
            <Empty>Not in the alert list.</Empty>
          ) : (
            <>
              <div className="flex flex-col gap-2.5">
                {factors.map((fa) => (
                  <div key={fa.feature} className="grid grid-cols-[170px_1fr_54px] items-center gap-3">
                    <span className="text-[12.5px] text-fg-muted">{label(fa.feature)}</span>
                    <DeviationBar z={fa.z} />
                    <span className={`nums text-right text-[12px] ${fa.z > 0 ? "text-hot" : "text-accent"}`}>
                      {fa.z > 0 ? "+" : ""}{fa.z.toFixed(2)}
                    </span>
                  </div>
                ))}
              </div>
              {/* What these numbers actually are depends on which model
                  produced them, and overstating it is the easiest way to lose
                  credibility in a review. */}
              <p className="mt-3.5 border-t border-ink-700 pt-2.5 text-[11.5px] leading-relaxed text-fg-dim">
                {supervised ? (
                  <>
                    <strong className="text-fg-muted">TreeSHAP attribution</strong> — exact
                    per-feature contributions to{" "}
                    {data.alert?.typology
                      ? <>how closely this entity resembles <em>{typologyLabel(data.alert.typology).toLowerCase()}</em></>
                      : <>this entity&rsquo;s score</>}
                    . Positive values pushed it up, negative pulled it down.
                  </>
                ) : (
                  <>
                    These are <strong className="text-fg-muted">indicators</strong>, not a model
                    attribution: they show how far each feature sits from the population median,
                    not what the detector actually used.
                  </>
                )}
              </p>
            </>
          )}
        </Panel>

        <Panel title="Transactions" note={`${data.transactions.length} most recent`} bodyClassName="p-0">
          <div className="max-h-72 overflow-auto">
            <table className="w-full">
              <thead className="sticky top-0 bg-ink-800">
                <tr>
                  {["TXID", "First seen", "In", "Out", "Value", "Fee"].map((h) => (
                    <th key={h} className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.transactions.map((t) => (
                  <tr key={t.txid} className="border-b border-ink-700">
                    <td className="px-3 py-1.5 font-mono text-[12px]">{shortId(t.txid, 16)}</td>
                    <td className="nums px-3 py-1.5 text-[12px] text-fg-muted">
                      {t.first_seen.replace("T", " ").slice(0, 16)}
                    </td>
                    <td className="nums px-3 py-1.5 text-[12.5px]">{t.n_inputs}</td>
                    <td className="nums px-3 py-1.5 text-[12.5px]">{t.n_outputs}</td>
                    <td className="nums px-3 py-1.5 text-[12.5px]">{btc(t.total_output)}</td>
                    <td className="nums px-3 py-1.5 text-[12px] text-fg-muted">{Number(t.fee).toFixed(6)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      </div>

      <div className="flex flex-col gap-3.5">
        <Panel
          title="Network attribution"
          note="first-relay evidence, with confidence"
          bodyClassName="p-0"
        >
          {data.ips.length === 0 ? (
            <Empty>No first-relay evidence for this entity.</Empty>
          ) : (
            <table className="w-full">
              <thead>
                <tr>
                  {["Relaying IP", "Geo", "ASN", "Obs", "Conf"].map((h) => (
                    <th key={h} className="border-b border-ink-600 px-3 py-2 text-left text-[11px] uppercase tracking-wide text-fg-muted">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.ips.slice(0, 12).map((ip) => (
                  <tr key={ip.ip} className="border-b border-ink-700">
                    <td className="px-3 py-1.5 font-mono text-[12.5px]">{ip.ip}</td>
                    <td className="px-3 py-1.5 text-[12.5px]">{ip.country ?? "—"}</td>
                    <td className="px-3 py-1.5 text-[12px] text-fg-muted">
                      {ip.is_anonymizer && <span className="mr-1 text-warn">●</span>}
                      {(ip.asn_org ?? "—").slice(0, 24)}
                    </td>
                    <td className="nums px-3 py-1.5 text-[12.5px]">{ip.observations}</td>
                    <td className="nums px-3 py-1.5 text-[12.5px]">{ip.confidence.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="border-t border-ink-700 px-4 py-2.5 text-[11.5px] leading-relaxed text-fg-dim">
            The earliest peer to relay a transaction is the likely originator. Confidence rises with
            repeated independent sightings and falls when a peer relays for many entities. NAT, VPN
            and Tor all break this association — it is evidence, never an identification.
          </p>
        </Panel>

        <Panel title="Addresses" note={`${data.addresses.length} shown`} bodyClassName="p-3">
          <div className="flex max-h-56 flex-col gap-1 overflow-auto font-mono text-[11.5px] text-fg-muted">
            {data.addresses.map((a) => (
              <div key={a} className="truncate">{a}</div>
            ))}
          </div>
        </Panel>
      </div>
    </div>
  );
}
