import { useQuery } from "@tanstack/react-query";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { num, pct } from "../lib/format";
import { KpiStrip } from "../components/Kpi";
import { Empty, Panel } from "../components/Panel";
import { RiskBadge } from "../components/RiskBadge";

const axis = { stroke: "#5f6b85", fontSize: 11 };
const tooltipStyle = {
  background: "#131a29",
  border: "1px solid #28324a",
  borderRadius: 6,
  fontSize: 12,
};

export default function Overview() {
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats });
  const dist = useQuery({ queryKey: ["dist"], queryFn: api.distribution });
  const timeline = useQuery({ queryKey: ["timeline"], queryFn: api.timeline });
  const scripts = useQuery({ queryKey: ["scripts"], queryFn: api.scripts });
  const alerts = useQuery({ queryKey: ["alerts", 10], queryFn: () => api.alerts(10) });

  const s = stats.data;

  return (
    <div className="flex flex-col">
      <KpiStrip
        items={[
          { label: "Observations", value: num(s?.observations) },
          { label: "Transactions", value: num(s?.transactions) },
          { label: "Addresses", value: num(s?.addresses) },
          {
            label: "Entities",
            value: num(s?.entities),
            hint: `${num(s?.unresolved_addresses)} unresolved`,
          },
          { label: "Scored", value: num(s?.entities_scored) },
          { label: "IP links", value: num(s?.ip_links) },
          { label: "Countries", value: num(s?.countries) },
          { label: "Quarantined", value: num(s?.quarantined) },
        ]}
      />

      <div className="grid grid-cols-3 gap-3.5 p-3.5">
        <Panel
          title="Activity over time"
          note={`${timeline.data?.days.length ?? 0} days observed`}
          className="col-span-2"
          bodyClassName="p-3"
        >
          <ResponsiveContainer width="100%" height={190}>
            <AreaChart data={timeline.data?.days ?? []}>
              <defs>
                <linearGradient id="obs" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#6c8cff" stopOpacity={0.5} />
                  <stop offset="100%" stopColor="#6c8cff" stopOpacity={0.03} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke="#1f2739" vertical={false} />
              <XAxis dataKey="day" tick={axis} tickLine={false} axisLine={false}
                     tickFormatter={(d: string) => d.slice(5)} />
              <YAxis tick={axis} tickLine={false} axisLine={false} width={46} />
              <Tooltip contentStyle={tooltipStyle} labelStyle={{ color: "#8b98b4" }} />
              <Area type="monotone" dataKey="observations" stroke="#6c8cff"
                    fill="url(#obs)" strokeWidth={1.6} />
              <Area type="monotone" dataKey="transactions" stroke="#3ddc97"
                    fill="transparent" strokeWidth={1.4} />
            </AreaChart>
          </ResponsiveContainer>
        </Panel>

        <Panel title="Risk score distribution" note="alerts only" bodyClassName="p-3">
          <ResponsiveContainer width="100%" height={190}>
            <BarChart data={dist.data?.buckets ?? []}>
              <CartesianGrid stroke="#1f2739" vertical={false} />
              <XAxis dataKey="bucket" tick={axis} tickLine={false} axisLine={false} />
              <YAxis tick={axis} tickLine={false} axisLine={false} width={34} />
              <Tooltip contentStyle={tooltipStyle} cursor={{ fill: "#1b2437" }} />
              <Bar dataKey="count" radius={[2, 2, 0, 0]}>
                {(dist.data?.buckets ?? []).map((b) => (
                  <Cell key={b.bucket}
                        fill={b.bucket >= 99 ? "#ff5c72" : b.bucket >= 95 ? "#ffb454" : "#6c8cff"} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </Panel>

        <Panel title="Highest risk entities" note="top 10" bodyClassName="p-0">
          {alerts.data?.alerts.length ? (
            <table className="w-full">
              <tbody>
                {alerts.data.alerts.map((a) => (
                  <tr key={a.entity_id} className="border-b border-ink-700 last:border-0">
                    <td className="px-4 py-1.5 text-[12px] text-fg-dim">{a.rank}</td>
                    <td className="px-1 py-1.5">
                      <Link to={`/entity/${a.entity_id}`}
                            className="font-mono text-[12.5px] text-accent hover:underline">
                        {a.entity_id}
                      </Link>
                    </td>
                    <td className="px-4 py-1.5 text-right">
                      <RiskBadge value={a.risk_score} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <Empty>{alerts.isLoading ? "Loading…" : "No alerts. Run the pipeline first."}</Empty>
          )}
        </Panel>

        <Panel title="Script type mix" bodyClassName="p-3">
          <ResponsiveContainer width="100%" height={175}>
            <BarChart data={scripts.data?.scripts ?? []} layout="vertical"
                      margin={{ left: 8, right: 12 }}>
              <CartesianGrid stroke="#1f2739" horizontal={false} />
              <XAxis type="number" tick={axis} tickLine={false} axisLine={false} />
              <YAxis type="category" dataKey="script_type" tick={axis} tickLine={false}
                     axisLine={false} width={62} />
              <Tooltip contentStyle={tooltipStyle} cursor={{ fill: "#1b2437" }} />
              <Bar dataKey="count" fill="#6c8cff" radius={[0, 2, 2, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </Panel>

        <Panel title="Network layer" bodyClassName="p-4">
          <dl className="grid grid-cols-[1fr_auto] gap-y-2 text-[13px]">
            {[
              ["Distinct relaying IPs", num(s?.distinct_ips)],
              ["Countries observed", num(s?.countries)],
              ["Anonymiser-ASN IPs", `${num(s?.anonymizer_ips)} (${pct((s?.anonymizer_ips ?? 0) / (s?.distinct_ips || 1))})`],
              ["IP↔entity links", num(s?.ip_links)],
              ["Entities scored", num(s?.entities_scored)],
            ].map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-fg-muted">{k}</dt>
                <dd className="nums text-right">{v}</dd>
              </div>
            ))}
          </dl>
          <p className="mt-3 border-t border-ink-700 pt-2.5 text-[11.5px] leading-relaxed text-fg-dim">
            Anonymiser ASNs are a modelled feature, not a verdict — plenty of legitimate
            traffic originates from hosting providers.
          </p>
        </Panel>
      </div>
    </div>
  );
}
