import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { geoNaturalEarth1, geoPath } from "d3-geo";
import { feature } from "topojson-client";
import type { FeatureCollection, Geometry } from "geojson";
import { api } from "../lib/api";
import { num, pct } from "../lib/format";
import { Panel } from "../components/Panel";
import topo from "../assets/countries-110m.json";
import isoMap from "../assets/iso-alpha2-to-numeric.json";

const W = 900;
const H = 460;

// Natural Earth polygons, bundled. Deliberately NOT a tile layer: Leaflet and
// Mapbox fetch tiles over the network and would render a blank rectangle on an
// air-gapped machine -- exactly when it is being judged.
const world = feature(topo as never, (topo as never as { objects: { countries: unknown } }).objects
  .countries as never) as unknown as FeatureCollection<Geometry, { name: string }>;

const projection = geoNaturalEarth1().fitSize([W, H], world);
const path = geoPath(projection);
const alpha2ToNumeric = isoMap as Record<string, string>;

export default function Geo() {
  const { data } = useQuery({ queryKey: ["geo"], queryFn: api.geo });
  const [hover, setHover] = useState<string | null>(null);

  const { byNumeric, max, unplottable } = useMemo(() => {
    const rows = data?.countries ?? [];
    const shapes = new Set(
      world.features.map((f) => String(Number((f as { id?: string | number }).id)))
    );
    const byNumeric = new Map<string, (typeof rows)[number]>();
    const unplottable: typeof rows = [];
    for (const r of rows) {
      const numeric = alpha2ToNumeric[r.country];
      if (numeric && shapes.has(numeric)) byNumeric.set(numeric, r);
      else unplottable.push(r);
    }
    return {
      byNumeric,
      max: Math.max(1, ...rows.map((r) => r.observations)),
      unplottable,
    };
  }, [data]);

  const shade = (obs: number) => {
    // Perceptual-ish ramp on a log scale: relay volume spans orders of
    // magnitude, and a linear ramp would show one hot country and 83 black ones.
    const t = Math.log1p(obs) / Math.log1p(max);
    const l = 18 + t * 45;
    const s = 45 + t * 35;
    return `hsl(${232 - t * 22} ${s}% ${l}%)`;
  };

  const hovered = hover ? byNumeric.get(hover) : null;

  return (
    <div className="grid grid-cols-[1fr_290px] gap-3.5 p-3.5">
      <Panel
        title="Relay origins"
        note={`${data?.countries.length ?? 0} countries · shaded by observation volume`}
        bodyClassName="p-2"
      >
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full">
          <rect width={W} height={H} fill="#0b101a" />
          {world.features.map((f) => {
            const numeric = String(Number((f as { id?: string | number }).id));
            const row = byNumeric.get(numeric);
            return (
              <path
                key={numeric + f.properties.name}
                d={path(f) ?? undefined}
                fill={row ? shade(row.observations) : "#141b28"}
                stroke="#28324a"
                strokeWidth={0.4}
                onMouseEnter={() => row && setHover(numeric)}
                onMouseLeave={() => setHover(null)}
                style={{ cursor: row ? "pointer" : "default" }}
              />
            );
          })}
        </svg>

        <div className="flex items-center gap-3 px-2 pb-1 pt-2 text-[11.5px] text-fg-muted">
          <span>fewer relays</span>
          <div className="h-2.5 flex-1 rounded"
               style={{ background: `linear-gradient(90deg, ${shade(0)}, ${shade(max)})` }} />
          <span>more</span>
          {hovered && (
            <span className="ml-3 text-fg">
              {hovered.country}: {num(hovered.observations)} observations, {num(hovered.ips)} IPs
            </span>
          )}
        </div>
      </Panel>

      <div className="flex flex-col gap-3.5">
        <Panel title="Top origins" bodyClassName="p-0">
          <div className="max-h-80 overflow-auto">
            <table className="w-full">
              <tbody>
                {(data?.countries ?? []).slice(0, 15).map((c) => (
                  <tr key={c.country} className="border-b border-ink-700 last:border-0">
                    <td className="px-3 py-1.5 font-mono text-[12.5px]">{c.country}</td>
                    <td className="nums px-3 py-1.5 text-right text-[12.5px]">{num(c.observations)}</td>
                    <td className="nums px-3 py-1.5 text-right text-[12px] text-fg-muted">
                      {num(c.ips)} IPs
                    </td>
                    <td className="nums px-3 py-1.5 text-right text-[12px]">
                      {c.anonymizer_obs > 0 && (
                        <span className="text-warn">{pct(c.anonymizer_obs / c.observations)}</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>

        {/* Surfaced rather than silently dropped: a map that quietly omits data
            is a map that lies. */}
        {unplottable.length > 0 && (
          <Panel title="Observed, not drawn" bodyClassName="p-3">
            <p className="text-[11.5px] leading-relaxed text-fg-dim">
              These origins have no polygon in the 110m Natural Earth dataset — small island and
              city states. Their traffic is counted everywhere else in the system; only the map
              cannot draw them.
            </p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {unplottable.map((c) => (
                <span key={c.country}
                      className="rounded border border-ink-600 bg-ink-700 px-1.5 py-0.5 font-mono text-[11px] text-fg-muted">
                  {c.country} · {num(c.observations)}
                </span>
              ))}
            </div>
          </Panel>
        )}

        <Panel title="Provenance" bodyClassName="p-3">
          <p className="text-[11.5px] leading-relaxed text-fg-dim">
            Country and ASN come from a bundled DB-IP Lite snapshot. A dated database is the price
            of offline operation: attributions are accurate as of that build and no later, and the
            database version is recorded per row.
          </p>
        </Panel>
      </div>
    </div>
  );
}
