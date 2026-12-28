import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getFilteredRowModel,
  getSortedRowModel,
  useReactTable,
  type SortingState,
} from "@tanstack/react-table";
import { api, type Alert } from "../lib/api";
import { btc, label, num, pct, typologyLabel } from "../lib/format";
import { Chip, RiskBadge } from "../components/RiskBadge";
import { Empty, Panel } from "../components/Panel";

const col = createColumnHelper<Alert>();

export default function Alerts() {
  const { data, isLoading } = useQuery({ queryKey: ["alerts", 200], queryFn: () => api.alerts(200) });
  const [sorting, setSorting] = useState<SortingState>([{ id: "rank", desc: false }]);
  const [filter, setFilter] = useState("");
  const [anonOnly, setAnonOnly] = useState(false);

  const rows = useMemo(() => {
    let r = data?.alerts ?? [];
    if (anonOnly) r = r.filter((a) => (a.anonymizer_frac ?? 0) > 0.2);
    return r;
  }, [data, anonOnly]);

  const columns = useMemo(
    () => [
      col.accessor("rank", {
        header: "#",
        cell: (c) => <span className="text-fg-dim">{c.getValue()}</span>,
      }),
      col.accessor("entity_id", {
        header: "Entity",
        cell: (c) => (
          <Link to={`/entity/${c.getValue()}`} className="font-mono text-accent hover:underline">
            {c.getValue()}
          </Link>
        ),
      }),
      col.accessor("risk_score", {
        header: "Risk",
        cell: (c) => <RiskBadge value={c.getValue()} />,
      }),
      col.accessor("typology", {
        header: "Resembles",
        cell: (c) => {
          const t = c.getValue();
          const p = c.row.original.typology_prob;
          return t ? (
            <span className="whitespace-nowrap">
              {typologyLabel(t)}
              {p != null && <span className="ml-1.5 text-fg-dim">{p.toFixed(2)}</span>}
            </span>
          ) : (
            <span className="text-fg-dim">—</span>
          );
        },
      }),
      col.accessor("tx_count", { header: "Txns", cell: (c) => num(c.getValue()) }),
      col.accessor("n_addresses", { header: "Addrs", cell: (c) => num(c.getValue()) }),
      col.accessor("total_out", { header: "Volume", cell: (c) => btc(c.getValue()) }),
      col.accessor("distinct_ips", { header: "IPs", cell: (c) => num(c.getValue()) }),
      col.accessor("distinct_countries", { header: "Countries", cell: (c) => num(c.getValue()) }),
      col.accessor("anonymizer_frac", {
        header: "Anon",
        cell: (c) => {
          const v = c.getValue() ?? 0;
          return <span className={v > 0.2 ? "text-warn" : ""}>{pct(v)}</span>;
        },
      }),
      col.accessor("top_factors", {
        header: "Indicators",
        enableSorting: false,
        cell: (c) => {
          // For the isolation forest, "high"/"low" is the feature's value
          // against the population. For a SHAP model it is only the direction
          // of the push -- which printed "received-amount spread high" on a
          // ransomware collector whose spread is 0.02. So for SHAP the colour
          // carries the direction (red raises, blue lowers) and the word goes.
          const deviation = c.row.original.model.includes("isolation_forest");
          return (
            <div className="flex flex-wrap gap-1">
              {c.getValue().slice(0, 3).map((f) => (
                <span
                  key={f.feature}
                  title={deviation ? undefined
                    : f.direction === "high" ? "raises the risk score" : "lowers the risk score"}
                >
                  <Chip tone={f.direction === "high" ? "up" : "down"}>
                    {label(f.feature)}
                    {deviation ? ` ${f.direction}` : ""}
                  </Chip>
                </span>
              ))}
            </div>
          );
        },
      }),
    ],
    []
  );

  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting, globalFilter: filter },
    onSortingChange: setSorting,
    onGlobalFilterChange: setFilter,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
  });

  return (
    <div className="p-3.5">
      <Panel
        title="Prioritised alert queue"
        note={`${rows.length} of ${data?.total ?? 0} entities flagged`}
        bodyClassName="p-0"
      >
        <div className="flex items-center gap-3 border-b border-ink-600 px-4 py-2.5">
          <input
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter by entity id or indicator…"
            className="w-80 rounded border border-ink-600 bg-ink-900 px-2.5 py-1.5 text-[13px] outline-none placeholder:text-fg-dim focus:border-accent"
          />
          <label className="flex cursor-pointer items-center gap-2 text-[12.5px] text-fg-muted">
            <input type="checkbox" checked={anonOnly} onChange={(e) => setAnonOnly(e.target.checked)} />
            anonymiser share &gt; 20%
          </label>
          <span className="ml-auto text-[11.5px] text-fg-dim">click a column header to sort</span>
        </div>

        {isLoading ? (
          <Empty>Loading…</Empty>
        ) : rows.length === 0 ? (
          <Empty>No alerts match. Run the pipeline, or clear the filter.</Empty>
        ) : (
          <div className="max-h-[calc(100vh-260px)] overflow-auto">
            <table className="w-full">
              <thead className="sticky top-0 bg-ink-800">
                {table.getHeaderGroups().map((hg) => (
                  <tr key={hg.id}>
                    {hg.headers.map((h) => (
                      <th
                        key={h.id}
                        onClick={h.column.getToggleSortingHandler()}
                        className={`border-b border-ink-600 px-3 py-2 text-left text-[11px] font-semibold uppercase tracking-wide text-fg-muted ${
                          h.column.getCanSort() ? "cursor-pointer select-none hover:text-fg" : ""
                        }`}
                      >
                        {flexRender(h.column.columnDef.header, h.getContext())}
                        {{ asc: " ↑", desc: " ↓" }[h.column.getIsSorted() as string] ?? ""}
                      </th>
                    ))}
                  </tr>
                ))}
              </thead>
              <tbody>
                {table.getRowModel().rows.map((r) => (
                  <tr key={r.id} className="border-b border-ink-700 hover:bg-ink-700">
                    {r.getVisibleCells().map((c) => (
                      <td key={c.id} className="nums px-3 py-1.5 text-[13px]">
                        {flexRender(c.column.columnDef.cell, c.getContext())}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}
