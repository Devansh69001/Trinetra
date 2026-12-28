import { riskBand, riskClasses } from "../lib/format";

export function RiskBadge({ value }: { value: number }) {
  return (
    <span
      className={`nums inline-block min-w-[48px] rounded px-2 py-0.5 text-center text-[12.5px] font-semibold ${
        riskClasses[riskBand(value)]
      }`}
    >
      {value.toFixed(1)}
    </span>
  );
}

export function Chip({ children, tone = "neutral" }: { children: React.ReactNode; tone?: "up" | "down" | "neutral" }) {
  const tones = {
    up: "border-hot/40 text-hot",
    down: "border-accent/40 text-accent",
    neutral: "border-ink-600 text-fg-muted",
  };
  return (
    <span className={`rounded border bg-ink-700 px-1.5 py-0.5 text-[11px] ${tones[tone]}`}>
      {children}
    </span>
  );
}
