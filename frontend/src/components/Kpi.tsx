export function KpiStrip({ items }: { items: { label: string; value: string; hint?: string }[] }) {
  return (
    <div className="grid gap-px border-y border-ink-600 bg-ink-600"
         style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
      {items.map((k) => (
        <div key={k.label} className="bg-ink-800 px-4 py-2.5">
          <div className="nums text-[20px] font-semibold leading-tight">{k.value}</div>
          <div className="text-[11px] uppercase tracking-wide text-fg-muted">{k.label}</div>
          {k.hint && <div className="mt-0.5 text-[10.5px] text-fg-dim">{k.hint}</div>}
        </div>
      ))}
    </div>
  );
}
