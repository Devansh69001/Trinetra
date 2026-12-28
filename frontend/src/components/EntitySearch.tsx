/**
 * Look up an entity by id, or by any address it controls.
 *
 * The lookup-by-address direction is the one that matters investigatively: an
 * analyst arrives holding an address from a report or a seizure, not an entity
 * id this system invented. Resolving that address to the wallet cluster it
 * belongs to — and from there to the alert, the relaying IPs and the evidence
 * — is the actual entry point into a case.
 */
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { num, shortId } from "../lib/format";

export default function EntitySearch() {
  const [term, setTerm] = useState("");
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();

  // Two characters is the point where the ILIKE stops matching most of the
  // database; querying on one would return a wall of arbitrary rows.
  const enabled = term.trim().length >= 2;
  const { data, isFetching } = useQuery({
    queryKey: ["search", term],
    queryFn: () => api.search(term),
    enabled,
  });

  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const go = (id: string) => {
    setOpen(false);
    setTerm("");
    navigate(`/entity/${encodeURIComponent(id)}`);
  };

  const entities = data?.entities ?? [];
  const addresses = data?.addresses ?? [];
  const empty = enabled && !isFetching && !entities.length && !addresses.length;

  return (
    <div ref={box} className="relative">
      <input
        value={term}
        onChange={(e) => {
          setTerm(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        placeholder="Find entity or address…"
        spellCheck={false}
        className="w-56 rounded border border-ink-600 bg-ink-900 px-2.5 py-1.5 text-[12.5px] text-fg placeholder:text-fg-dim focus:border-accent focus:outline-none"
      />

      {open && enabled && (
        <div className="absolute right-0 z-30 mt-1 max-h-96 w-96 overflow-auto rounded-lg border border-ink-600 bg-ink-800 shadow-xl">
          {empty && (
            <div className="px-3.5 py-4 text-center text-[12.5px] text-fg-dim">
              Nothing matches “{term}”.
            </div>
          )}

          {entities.length > 0 && (
            <div>
              <div className="border-b border-ink-700 px-3.5 py-1.5 text-[10.5px] uppercase tracking-wide text-fg-muted">
                Entities
              </div>
              {entities.map((e) => (
                <button
                  key={e.entity_id}
                  onClick={() => go(e.entity_id)}
                  className="flex w-full items-baseline gap-3 px-3.5 py-2 text-left hover:bg-ink-700"
                >
                  <span className="font-mono text-[12.5px] text-accent">{e.entity_id}</span>
                  <span className="nums ml-auto text-[11.5px] text-fg-dim">
                    {num(e.tx_count)} tx · {num(e.distinct_ips)} IPs
                  </span>
                </button>
              ))}
            </div>
          )}

          {addresses.length > 0 && (
            <div>
              <div className="border-b border-t border-ink-700 px-3.5 py-1.5 text-[10.5px] uppercase tracking-wide text-fg-muted">
                Addresses
              </div>
              {addresses.map((a) => (
                <button
                  key={a.address}
                  onClick={() => go(a.entity_id)}
                  className="flex w-full items-baseline gap-3 px-3.5 py-2 text-left hover:bg-ink-700"
                >
                  <span className="font-mono text-[12px]">{shortId(a.address, 22)}</span>
                  <span className="ml-auto font-mono text-[11.5px] text-accent">
                    {a.entity_id}
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
