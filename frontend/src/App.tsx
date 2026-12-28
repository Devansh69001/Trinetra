import { NavLink, Route, Routes } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "./lib/api";
import Overview from "./pages/Overview";
import Alerts from "./pages/Alerts";
import EntityProfile from "./pages/EntityProfile";
import LinkAnalysis from "./pages/LinkAnalysis";
import Geo from "./pages/Geo";
import DataQuality from "./pages/DataQuality";
import Audit from "./pages/Audit";
import Metrics from "./pages/Metrics";
import Triage from "./pages/Triage";
import Watchlist from "./pages/Watchlist";
import EntitySearch from "./components/EntitySearch";

const NAV = [
  { to: "/", label: "Overview", end: true },
  { to: "/alerts", label: "Alert queue" },
  { to: "/graph", label: "Link analysis" },
  { to: "/geo", label: "Geography" },
  { to: "/triage", label: "Triage" },
  { to: "/watchlist", label: "Watchlist" },
  { to: "/metrics", label: "Model metrics" },
  { to: "/quality", label: "Data quality" },
  { to: "/audit", label: "Audit trail" },
];

export default function App() {
  const { data: stats } = useQuery({ queryKey: ["stats"], queryFn: api.stats });
  const model = stats?.model ?? "";
  const supervised = model !== "" && !model.includes("isolation_forest");
  const calibrated = model.includes("fused");

  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-4 border-b border-ink-600 bg-ink-800 px-5 py-3">
        <div className="flex items-baseline gap-2.5">
          <span className="text-[17px] font-semibold tracking-tight text-accent">Trinetra</span>
          <span className="text-[12.5px] text-fg-muted">
            Bitcoin transaction traffic monitor · SIH26146
          </span>
        </div>

        <nav className="ml-6 flex gap-0.5">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              className={({ isActive }) =>
                `rounded px-3 py-1.5 text-[13px] transition-colors ${
                  isActive
                    ? "bg-ink-600 text-fg"
                    : "text-fg-muted hover:bg-ink-700 hover:text-fg"
                }`
              }
            >
              {n.label}
            </NavLink>
          ))}
        </nav>

        <div className="ml-auto flex items-center gap-3">
          <EntitySearch />
        </div>

        {/* Says on every screenshot what a reader most needs to know about the
            numbers: when the unsupervised baseline is the active model, and
            otherwise that every score is measured against synthetic labels. */}
        <span className="rounded border border-warn/60 px-2.5 py-1 text-[11.5px] text-warn">
          {model.includes("isolation_forest") ? "unsupervised baseline" : "synthetic benchmark"} ·{" "}
          {stats?.model ?? "no model"}
        </span>
      </header>

      <main className="min-h-0 flex-1 overflow-auto">
        <Routes>
          <Route path="/" element={<Overview />} />
          <Route path="/alerts" element={<Alerts />} />
          <Route path="/entity/:id" element={<EntityProfile />} />
          <Route path="/graph" element={<LinkAnalysis />} />
          <Route path="/graph/:id" element={<LinkAnalysis />} />
          <Route path="/geo" element={<Geo />} />
          <Route path="/triage" element={<Triage />} />
          <Route path="/watchlist" element={<Watchlist />} />
          <Route path="/metrics" element={<Metrics />} />
          <Route path="/quality" element={<DataQuality />} />
          <Route path="/audit" element={<Audit />} />
        </Routes>
      </main>

      <footer className="border-t border-ink-600 px-5 py-2 text-[11.5px] text-fg-dim">
        Offline build — no network access at runtime. GeoIP data by{" "}
        <a className="text-accent hover:underline" href="https://db-ip.com">
          DB-IP
        </a>{" "}
        (CC BY 4.0).{" "}
        {supervised ? (
          <>
            Risk is {calibrated ? "a calibrated probability" : "a supervised model score"} with
            SHAP attribution; labels come from the synthetic generator, so it measures{" "}
            <strong className="text-fg-muted">pattern recovery, not real-world accuracy</strong>.
          </>
        ) : (
          <>
            Risk is a rank percentile from an unsupervised Isolation Forest baseline,{" "}
            <strong className="text-fg-muted">not a calibrated probability</strong>.
          </>
        )}
      </footer>
    </div>
  );
}
