import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import cytoscape from "cytoscape";
import { api } from "../lib/api";
import { Empty, Panel } from "../components/Panel";
import { RiskBadge } from "../components/RiskBadge";
import { num } from "../lib/format";

const LEGEND = [
  ["#ff5c72", "selected entity"],
  ["#6c8cff", "counterparty"],
  ["#3ddc97", "relaying IP"],
  ["#ffb454", "anonymiser ASN"],
];

export default function LinkAnalysis() {
  const { id } = useParams();
  const navigate = useNavigate();
  const container = useRef<HTMLDivElement>(null);
  const cy = useRef<cytoscape.Core | null>(null);
  const [depth, setDepth] = useState(40);

  const alerts = useQuery({ queryKey: ["alerts", 200], queryFn: () => api.alerts(200) });
  const rootId = id ?? alerts.data?.alerts[0]?.entity_id;

  const graph = useQuery({
    queryKey: ["graph", rootId, depth],
    queryFn: () => api.graph(rootId!, depth),
    enabled: Boolean(rootId),
  });

  useEffect(() => {
    if (!container.current || !graph.data) return;
    cy.current?.destroy();

    cy.current = cytoscape({
      container: container.current,
      elements: [
        ...graph.data.nodes.map((n) => ({
          data: {
            id: n.id,
            type: n.type,
            root: n.root ? "1" : "0",
            anon: n.anonymizer ? "1" : "0",
            label: n.type === "ip" ? n.id : n.id.slice(0, 7),
          },
        })),
        ...graph.data.edges.map((e, i) => ({
          data: { id: `e${i}`, source: e.source, target: e.target, kind: e.kind },
        })),
      ],
      style: [
        {
          selector: "node",
          style: {
            "background-color": "#6c8cff",
            label: "data(label)",
            color: "#8b98b4",
            "font-size": 8,
            width: 16,
            height: 16,
            "text-valign": "bottom",
            "text-margin-y": 3,
          },
        },
        { selector: 'node[type="ip"]', style: { "background-color": "#3ddc97", shape: "diamond" } },
        { selector: 'node[anon="1"]', style: { "background-color": "#ffb454" } },
        {
          selector: 'node[root="1"]',
          style: { "background-color": "#ff5c72", width: 30, height: 30, color: "#e6ebf5", "font-size": 11 },
        },
        {
          selector: "edge",
          style: {
            width: 1,
            "line-color": "#33405e",
            "curve-style": "bezier",
            "target-arrow-shape": "triangle",
            "target-arrow-color": "#33405e",
            "arrow-scale": 0.6,
          },
        },
        {
          selector: 'edge[kind="relayed"]',
          style: { "line-color": "#2c5c48", "target-arrow-color": "#2c5c48", "line-style": "dashed" },
        },
      ],
      layout: {
        name: "cose",
        animate: false,
        padding: 30,
        nodeRepulsion: 9000,
        idealEdgeLength: 60,
        nodeDimensionsIncludeLabels: true,
      } as cytoscape.LayoutOptions,
    });

    // Clicking a counterparty re-roots the view -- the expand-on-click idiom
    // an investigator expects from link analysis.
    cy.current.on("tap", "node", (evt) => {
      const n = evt.target.data();
      if (n.type === "entity" && n.root !== "1") navigate(`/graph/${n.id}`);
    });

    return () => cy.current?.destroy();
  }, [graph.data, navigate]);

  return (
    <div className="grid grid-cols-[1fr_300px] gap-3.5 p-3.5">
      <Panel
        title="Link analysis"
        note={
          graph.data
            ? `${graph.data.nodes.length} nodes · ${graph.data.edges.length} edges · bounded neighbourhood`
            : "select an entity"
        }
        bodyClassName="p-0"
      >
        <div className="flex items-center gap-3 border-b border-ink-600 px-4 py-2">
          <span className="text-[12.5px] text-fg-muted">root</span>
          <span className="font-mono text-[13px]">{rootId ?? "—"}</span>
          <label className="ml-auto flex items-center gap-2 text-[12px] text-fg-muted">
            neighbours
            <input
              type="range"
              min={10}
              max={80}
              step={10}
              value={depth}
              onChange={(e) => setDepth(Number(e.target.value))}
            />
            <span className="nums w-6">{depth}</span>
          </label>
        </div>

        <div ref={container} className="h-[520px] bg-ink-950" />

        <div className="flex gap-4 border-t border-ink-600 px-4 py-2 text-[11.5px] text-fg-muted">
          {LEGEND.map(([c, l]) => (
            <span key={l} className="flex items-center gap-1.5">
              <i className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: c }} />
              {l}
            </span>
          ))}
          <span className="ml-auto text-fg-dim">click a counterparty to re-centre</span>
        </div>
      </Panel>

      <Panel title="Alert queue" note="jump to" bodyClassName="p-0">
        <div className="max-h-[600px] overflow-auto">
          {alerts.data?.alerts.length ? (
            alerts.data.alerts.slice(0, 60).map((a) => (
              <Link
                key={a.entity_id}
                to={`/graph/${a.entity_id}`}
                className={`flex items-center gap-2 border-b border-ink-700 px-3 py-1.5 hover:bg-ink-700 ${
                  a.entity_id === rootId ? "bg-ink-600" : ""
                }`}
              >
                <span className="w-6 text-[11.5px] text-fg-dim">{a.rank}</span>
                <span className="flex-1 font-mono text-[12px]">{a.entity_id}</span>
                <RiskBadge value={a.risk_score} />
              </Link>
            ))
          ) : (
            <Empty>{alerts.isLoading ? "Loading…" : "No alerts."}</Empty>
          )}
        </div>
      </Panel>

      <div className="col-span-2 -mt-1 text-[11.5px] text-fg-dim">
        The full graph is never drawn. Link analysis is always a capped neighbourhood — rendering
        {" "}{num(135045)} addresses would help nobody and would lock up the browser.
      </div>
    </div>
  );
}
