/**
 * Typed client for the Trinetra API.
 *
 * Every call is relative, so the bundle works from whatever origin serves it --
 * which is what lets the same build run under `npm run dev` (proxied) and from
 * FastAPI's static mount with no network at all.
 */

export interface Stats {
  observations: number;
  transactions: number;
  addresses: number;
  entities: number;
  unresolved_addresses: number;
  entities_scored: number;
  alerts: number;
  ip_links: number;
  distinct_ips: number;
  countries: number;
  anonymizer_ips: number;
  quarantined: number;
  model: string | null;
  manifest: ManifestRow[];
}

export interface ManifestRow {
  source_file: string;
  format: string;
  rows_total: number;
  rows_accepted: number;
  rows_quarantined: number;
  sha256: string;
  ingested_at: string;
}

export interface Factor {
  feature: string;
  z: number;
  direction: "high" | "low";
}

export interface Alert {
  rank: number;
  entity_id: string;
  risk_score: number;
  model: string;
  top_factors: Factor[];
  /** The typology the multi-class model says this most resembles; null for
   *  models that have none (isolation forest, feedback retrain). */
  typology: string | null;
  typology_prob: number | null;
  tx_count: number | null;
  total_out: number | null;
  distinct_ips: number | null;
  distinct_countries: number | null;
  anonymizer_frac: number | null;
  n_addresses: number | null;
}

export interface IpLink {
  ip: string;
  evidence_type: string;
  observations: number;
  confidence: number;
  country: string | null;
  city: string | null;
  asn: number | null;
  asn_org: string | null;
  is_anonymizer: boolean | null;
}

export interface TxRow {
  txid: string;
  first_seen: string;
  n_inputs: number;
  n_outputs: number;
  total_output: number;
  fee: number;
  script_type: string;
}

export interface EntityDetail {
  entity_id: string;
  features: Record<string, number | string>;
  alert: (Omit<Alert, "top_factors"> & { top_factors: Factor[] }) | null;
  ips: IpLink[];
  transactions: TxRow[];
  addresses: string[];
}

export interface GraphNode {
  id: string;
  type: "entity" | "ip";
  root?: boolean;
  country?: string | null;
  anonymizer?: boolean;
}

export interface GraphEdge {
  source: string;
  target: string;
  kind: "pays" | "relayed";
  weight?: number;
  value?: number;
  confidence?: number;
}

export interface GraphData {
  root: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface CountryRelay {
  country: string;
  ips: number;
  observations: number;
  anonymizer_obs: number;
}

export interface AuditEvent {
  ts: string;
  actor: string;
  action: string;
  target: string | null;
  detail: Record<string, unknown>;
}

export interface AblationRow {
  step: string;
  features: number;
  runs: number;
  pr_auc: number;
  pr_auc_std: number;
  pr_auc_stderr: number;
  lift_over_random: number;
  delta: number | null;
  per_typology_ap: Record<string, number>;
}

export interface ModelMetrics {
  model: string;
  computed_at: string;
  scored_entities: number;
  illicit_entities: number;
  base_rate: number;
  alerts: number;
  pr_auc: number;
  roc_auc: number;
  precision_at_k: Record<string, number>;
  recall_at_k: Record<string, number>;
  lift_at_k: Record<string, number>;
  hits_at_k: Record<string, number>;
  per_typology: Record<string, { entities: number; caught_at_200: number; recall: number }>;
  clustering: Record<string, number>;
  ablation?: AblationRow[];
  ablation_source?: string | null;
  /** The supervised leg's cross-validated PR-AUC, paired only when it was
   *  trained on the same population this evaluation scored. */
  cross_validated?: {
    available: boolean;
    reason?: string;
    model?: string;
    pr_auc_mean?: number;
    pr_auc_std?: number | null;
    trained_at?: string;
  };
}

export interface CalibrationBin {
  range: string;
  n: number;
  predicted: number;
  observed: number;
}

export interface Calibration {
  model: string;
  computed_at: string;
  entities: number;
  bins: CalibrationBin[];
  brier: number | null;
  brier_before: number | null;
}

export interface SearchResult {
  entities: { entity_id: string; tx_count: number; total_out: number; distinct_ips: number }[];
  addresses: { address: string; entity_id: string }[];
}

export interface BehaviourCluster {
  cluster_id: number;
  size: number;
  mean_tx: number;
  mean_volume: number;
  mean_countries: number;
  mean_burst: number;
}

export interface CaseNote {
  note_id: number;
  author: string;
  body: string;
  created_at: string;
}

export interface Case {
  entity_id: string;
  state: CaseState;
  assignee: string | null;
  priority: string | null;
  updated_at: string | null;
  updated_by: string;
  risk_score: number | null;
  rank: number | null;
  notes: CaseNote[];
}

export type CaseState =
  | "new"
  | "triaging"
  | "escalated"
  | "confirmed"
  | "false_positive";

export interface CaseSummary {
  alerts: number;
  untouched: number;
  by_state: Record<CaseState, number>;
  analyst_labels: number;
  notes: number;
}

export interface ReviewItem {
  entity_id: string;
  risk_score: number;
  rank: number | null;
  uncertainty: number;
  value: number;
  state: CaseState;
  reason: string;
}

export interface WatchEntry {
  kind: string;
  value: string;
  label: string | null;
  added_by: string;
  added_at: string;
}

export interface WatchMatch {
  kind: string;
  value: string;
  label: string | null;
  entity_id: string;
  risk_score: number | null;
  rank: number | null;
  detail: string;
}

export interface SavedQuery {
  name: string;
  description: string | null;
  filters: Record<string, string | number>;
  created_by: string;
  created_at: string;
}

export interface QueryRow {
  rank: number;
  entity_id: string;
  risk_score: number;
  tx_count: number | null;
  total_out: number | null;
  distinct_countries: number | null;
  anonymizer_frac: number | null;
  state: CaseState;
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} — ${path}`);
  return res.json() as Promise<T>;
}

async function send<T>(path: string, method: "POST" | "DELETE", body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    // The API returns a useful 400 for a rejected transition or a bad watch
    // kind; surfacing that beats a generic failure the analyst cannot act on.
    let detail = `${res.status} ${res.statusText}`;
    try {
      const payload = await res.json();
      if (payload?.detail) detail = String(payload.detail);
    } catch {
      /* non-JSON error body; the status line is all we have */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  stats: () => get<Stats>("/api/stats"),
  alerts: (limit = 200) => get<{ total: number; alerts: Alert[] }>(`/api/alerts?limit=${limit}`),
  entity: (id: string) => get<EntityDetail>(`/api/entity/${encodeURIComponent(id)}`),
  graph: (id: string, limit = 40) =>
    get<GraphData>(`/api/graph/${encodeURIComponent(id)}?limit=${limit}`),
  distribution: () => get<{ buckets: { bucket: number; count: number }[] }>("/api/overview/distribution"),
  timeline: () =>
    get<{ days: { day: string; observations: number; transactions: number }[] }>("/api/overview/timeline"),
  scripts: () => get<{ scripts: { script_type: string; count: number }[] }>("/api/overview/scripts"),
  geo: () => get<{ countries: CountryRelay[] }>("/api/geo/relays"),
  quarantine: () => get<{ reasons: { reason: string; count: number }[] }>("/api/quarantine"),
  audit: () => get<{ events: AuditEvent[] }>("/api/audit"),
  metrics: () => get<ModelMetrics>("/api/model/metrics"),
  calibration: () => get<Calibration>("/api/model/calibration"),
  clusters: () => get<{ clusters: BehaviourCluster[] }>("/api/clusters"),
  search: (q: string) => get<SearchResult>(`/api/entities/search?q=${encodeURIComponent(q)}`),

  cases: (opts: { state?: string; includeClosed?: boolean; limit?: number } = {}) => {
    const p = new URLSearchParams();
    if (opts.state) p.set("state", opts.state);
    if (opts.includeClosed) p.set("include_closed", "true");
    p.set("limit", String(opts.limit ?? 100));
    return get<{ summary: CaseSummary; cases: Case[] }>(`/api/cases?${p}`);
  },
  caseDetail: (id: string) => get<Case>(`/api/case/${encodeURIComponent(id)}`),
  caseUpdate: (id: string, body: Record<string, unknown>) =>
    send<Case>(`/api/case/${encodeURIComponent(id)}`, "POST", body),

  review: (limit = 10) => get<{ items: ReviewItem[] }>(`/api/review?limit=${limit}`),

  watchlist: () =>
    get<{ entries: WatchEntry[]; matches: WatchMatch[] }>("/api/watchlist"),
  watchAdd: (body: { kind: string; value: string; label?: string }) =>
    send<{ entries: WatchEntry[] }>("/api/watchlist", "POST", body),
  watchRemove: (kind: string, value: string) =>
    send<{ removed: boolean; entries: WatchEntry[] }>(
      `/api/watchlist/${encodeURIComponent(kind)}/${encodeURIComponent(value)}`,
      "DELETE",
    ),

  queries: () => get<{ queries: SavedQuery[] }>("/api/queries"),
  runQuery: (name: string) =>
    get<{ name: string; rows: QueryRow[] }>(`/api/queries/${encodeURIComponent(name)}`),
};
