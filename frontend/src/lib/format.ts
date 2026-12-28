/** Coerce defensively. DuckDB DECIMAL columns arrive as strings unless the API
 *  converts them, and a formatter that assumes `number` takes the whole page
 *  down with it when that assumption breaks. */
const toNum = (n: unknown): number | null => {
  if (n === null || n === undefined || n === "") return null;
  const v = typeof n === "number" ? n : Number(n);
  return Number.isFinite(v) ? v : null;
};

export const num = (n: unknown, d = 0) => {
  const v = toNum(n);
  return v === null
    ? "—"
    : v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
};

export const btc = (n: unknown) => {
  const v = toNum(n);
  return v === null ? "—" : `${num(v, v < 1 ? 4 : 2)} BTC`;
};

export const pct = (n: unknown) => {
  const v = toNum(n);
  return v === null ? "—" : `${(v * 100).toFixed(1)}%`;
};

export const shortId = (s: string, n = 10) => (s.length > n ? `${s.slice(0, n)}…` : s);

/** Risk band. Thresholds are presentational only — the score is a rank
 *  percentile, so these mark position in the queue, not calibrated severity. */
export const riskBand = (v: number): "high" | "mid" | "low" =>
  v >= 99 ? "high" : v >= 95 ? "mid" : "low";

export const riskClasses: Record<string, string> = {
  high: "bg-hot/15 text-hot",
  mid: "bg-warn/15 text-warn",
  low: "bg-accent/15 text-accent",
};

/** Feature names as an investigator would read them. */
export const FEATURE_LABELS: Record<string, string> = {
  tx_count: "transaction count",
  n_addresses: "addresses controlled",
  address_reuse_rate: "address reuse",
  total_out: "total outbound",
  mean_out: "mean output value",
  std_out: "output value spread",
  max_out: "largest output",
  mean_n_inputs: "mean inputs/tx",
  mean_n_outputs: "mean outputs/tx",
  max_n_outputs: "peak fan-out",
  fanout_ratio: "fan-out ratio",
  mean_fee_rate: "fee rate",
  round_amount_frac: "round amounts",
  distinct_ips: "distinct relaying IPs",
  distinct_asns: "distinct ASNs",
  distinct_countries: "countries seen",
  anonymizer_frac: "anonymiser share",
  nonstandard_port_frac: "non-standard ports",
  active_days: "active days",
  tx_per_active_day: "tx per active day",
  hour_entropy: "hour-of-day entropy",
  burstiness: "burstiness",
  mean_interarrival_h: "mean gap (hours)",
  out_amount_cv: "output uniformity",
  fresh_output_ratio: "fresh-address outputs",
  self_output_ratio: "self-directed outputs",
  consolidation_ratio: "consolidation shape",
  peel_ratio: "peel shape",
  counterparties_per_tx: "counterparties/tx",
  distinct_dst_ips: "distinct destination peers",
  dst_concentration: "destination concentration",
  dst_asn_diversity: "destination ASNs",
  in_payments: "payments received",
  in_payers: "distinct payers",
  in_payer_uniqueness: "one-time payers",
  in_amount_cv: "received-amount spread",
  collection_ratio: "collection ratio",
};

export const label = (k: string) => FEATURE_LABELS[k] ?? k.replace(/_/g, " ");

export const TYPOLOGY_LABELS: Record<string, string> = {
  layering_fanin: "Layering (fan-in)",
  layering_fanout: "Layering (fan-out)",
  mixer_round: "Mixer round",
  peeling_chain: "Peeling chain",
  ransomware_collection: "Ransomware collection",
  rapid_cross_border: "Rapid cross-border",
  darknet_cashout: "Darknet cash-out",
};

export const typologyLabel = (t: string) => TYPOLOGY_LABELS[t] ?? t.replace(/_/g, " ");
