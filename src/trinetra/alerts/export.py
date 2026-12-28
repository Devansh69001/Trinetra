"""Evidence bundle export.

A risk score is not evidence. What an investigator can act on is the specific
transactions, addresses and relaying IPs behind a flag, together with what the
model weighed and where the underlying data came from. This module assembles
that into a case file.

**Self-contained HTML rather than PDF.** A PDF would mean adding ReportLab to
the offline wheelhouse for output that is harder to grep, harder to diff, and no
easier to read. HTML opens on any machine with no reader installed, prints to
PDF from the browser when somebody actually needs a PDF, and embeds its own
styling so it survives being emailed as a single file. The JSON bundle beside it
is the machine-readable form for a case-management system.

Every bundle carries its provenance: the model that produced the score, the
SHA-256 of every ingested source file, and the GeoIP database vintage behind the
geo claims. A case file that cannot say where its facts came from is not much
use months later in front of a court.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trinetra.store.duckdb_store import Store


@dataclass
class EvidenceBundle:
    entity_id: str
    generated_at: str = ""
    alert: dict[str, Any] = field(default_factory=dict)
    features: dict[str, Any] = field(default_factory=dict)
    attribution: list[dict] = field(default_factory=list)
    ip_evidence: list[dict] = field(default_factory=list)
    transactions: list[dict] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    counterparties: list[dict] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "entity_id": self.entity_id,
            "generated_at": self.generated_at,
            "alert": self.alert,
            "attribution": self.attribution,
            "features": self.features,
            "ip_evidence": self.ip_evidence,
            "transactions": self.transactions,
            "addresses": self.addresses,
            "counterparties": self.counterparties,
            "provenance": self.provenance,
            "caveats": CAVEATS,
        }


#: Carried in every bundle. These are not boilerplate -- each one describes a
#: way this specific evidence can be wrong, and a case file that omits them
#: overstates what it contains.
CAVEATS = [
    "Address clustering is heuristic. CoinJoin and other collaborative spending "
    "merge unrelated parties into one apparent entity.",
    "IP attribution is probabilistic. NAT, VPN and Tor break the link between a "
    "relaying peer and an originator. A link is evidence, never an identification.",
    "Model labels derive from synthetic training data. A score measures "
    "resemblance to a known pattern, not guilt.",
    "GeoIP data is a dated snapshot. Country and ASN are accurate as of the "
    "database build recorded under provenance, and no later.",
]


def _rows(cur) -> list[dict]:
    from decimal import Decimal

    cols = [d[0] for d in cur.description]
    out = []
    for row in cur.fetchall():
        out.append({
            k: (float(v) if isinstance(v, Decimal) else v)
            for k, v in zip(cols, row, strict=True)
        })
    return out


def build_bundle(store: Store, entity_id: str) -> EvidenceBundle:
    """Gather everything supporting one flag."""
    con = store.con
    bundle = EvidenceBundle(
        entity_id=entity_id,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )

    alerts = _rows(con.execute("SELECT * FROM alerts WHERE entity_id = ?", [entity_id]))
    if alerts:
        bundle.alert = alerts[0]
        bundle.attribution = json.loads(bundle.alert.pop("top_factors", None) or "[]")

    feats = _rows(con.execute("SELECT * FROM entity_features WHERE entity_id = ?", [entity_id]))
    if not feats and not alerts:
        raise LookupError(f"no such entity: {entity_id}")
    if feats:
        bundle.features = feats[0]

    bundle.ip_evidence = _rows(con.execute(
        """
        SELECT l.ip, l.evidence_type, l.observations, l.confidence,
               g.country, g.city, g.asn, g.asn_org, g.is_anonymizer, g.geoip_db_version
        FROM ip_entity_link l LEFT JOIN ip_geo g ON g.ip = l.ip
        WHERE l.entity_id = ? ORDER BY l.confidence DESC LIMIT 25
        """,
        [entity_id],
    ))

    bundle.transactions = _rows(con.execute(
        """
        SELECT t.txid, t.first_seen, t.n_inputs, t.n_outputs, t.total_input,
               t.total_output, t.fee, t.script_type
        FROM tx_entity te JOIN transactions t ON t.txid = te.txid
        WHERE te.entity_id = ? ORDER BY t.total_output DESC LIMIT 50
        """,
        [entity_id],
    ))

    bundle.addresses = [
        r["address"] for r in _rows(con.execute(
            "SELECT address FROM address_entity WHERE entity_id = ? ORDER BY address LIMIT 100",
            [entity_id],
        ))
    ]

    bundle.counterparties = _rows(con.execute(
        """
        SELECT ae.entity_id AS counterparty,
               count(DISTINCT o.txid) AS transactions,
               sum(o.amount)::DOUBLE  AS total_btc
        FROM tx_entity te
        JOIN tx_outputs o      ON o.txid = te.txid
        JOIN address_entity ae ON ae.address = o.address
        WHERE te.entity_id = ? AND ae.entity_id <> ?
        GROUP BY ae.entity_id ORDER BY total_btc DESC LIMIT 15
        """,
        [entity_id, entity_id],
    ))

    manifest = _rows(con.execute(
        "SELECT source_file, sha256, format, rows_total, rows_accepted, ingested_at "
        "FROM ingest_manifest ORDER BY ingested_at"
    ))
    geoip = con.execute(
        "SELECT any_value(geoip_db_version) FROM ip_geo WHERE geoip_db_version IS NOT NULL"
    ).fetchone()
    bundle.provenance = {
        "model": bundle.alert.get("model", "none"),
        "resembles": bundle.alert.get("typology"),
        "resembles_probability": bundle.alert.get("typology_prob"),
        "source_files": manifest,
        "geoip_database": geoip[0] if geoip else None,
        "tool": "Trinetra (SIH26146)",
    }

    store.audit("cli", "export", target=entity_id, model=bundle.provenance["model"])
    return bundle


def _fmt(v: Any, digits: int = 4) -> str:
    if isinstance(v, float):
        return f"{v:,.{digits}f}"
    if isinstance(v, int):
        return f"{v:,}"
    return html.escape(str(v)) if v is not None else "--"


def render_html(bundle: EvidenceBundle) -> str:
    """Render a printable, self-contained case file."""
    b = bundle
    risk = b.alert.get("risk_score")
    rank = b.alert.get("rank")

    def table(headers: list[str], rows: list[list[Any]]) -> str:
        if not rows:
            return '<p class="empty">None recorded.</p>'
        head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
        body = "".join(
            "<tr>" + "".join(f"<td>{_fmt(c)}</td>" for c in row) + "</tr>" for row in rows
        )
        return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"

    attribution = table(
        ["Feature", "Contribution", "Direction"],
        [[a["feature"], a["z"], a["direction"]] for a in b.attribution],
    )
    ips = table(
        ["IP", "Country", "ASN", "Organisation", "Observations", "Confidence", "Anonymiser"],
        [[r["ip"], r.get("country"), r.get("asn"), r.get("asn_org"),
          r["observations"], r["confidence"], "yes" if r.get("is_anonymizer") else "no"]
         for r in b.ip_evidence],
    )
    txs = table(
        ["TXID", "First seen", "In", "Out", "Value (BTC)", "Fee (BTC)", "Script"],
        [[r["txid"], str(r["first_seen"])[:19], r["n_inputs"], r["n_outputs"],
          r["total_output"], r["fee"], r["script_type"]] for r in b.transactions[:25]],
    )
    cps = table(
        ["Counterparty", "Transactions", "Total (BTC)"],
        [[r["counterparty"], r["transactions"], r["total_btc"]] for r in b.counterparties],
    )
    sources = table(
        ["Source file", "Format", "Rows", "Accepted", "SHA-256"],
        [[Path(r["source_file"]).name, r["format"], r["rows_total"],
          r["rows_accepted"], r["sha256"]] for r in b.provenance.get("source_files", [])],
    )

    key_features = [
        (k, b.features.get(k))
        for k in ("tx_count", "n_addresses", "total_out", "mean_n_outputs",
                  "distinct_ips", "distinct_countries", "max_countries_1h",
                  "anonymizer_frac", "peel_ratio", "consolidation_ratio")
        if k in b.features
    ]
    feature_rows = table(["Feature", "Value"], [[k, v] for k, v in key_features])

    caveats = "".join(f"<li>{html.escape(c)}</li>" for c in CAVEATS)
    addresses = "".join(f"<code>{html.escape(a)}</code>" for a in b.addresses[:40])

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Trinetra evidence bundle — {html.escape(b.entity_id)}</title>
<style>
  body {{ font: 13px/1.55 "Segoe UI", Inter, system-ui, sans-serif; color: #1a1f2b;
         max-width: 940px; margin: 0 auto; padding: 32px 28px; }}
  h1 {{ font-size: 21px; margin: 0 0 2px; }}
  h2 {{ font-size: 13px; text-transform: uppercase; letter-spacing: .09em;
        color: #5b6577; margin: 28px 0 8px; border-bottom: 1px solid #dfe3ea;
        padding-bottom: 5px; }}
  .sub {{ color: #5b6577; margin: 0 0 18px; }}
  .risk {{ display: inline-block; padding: 3px 11px; border-radius: 4px;
           font-weight: 600; background: #fdecee; color: #c0293f; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 12px; margin-top: 4px; }}
  th {{ text-align: left; padding: 5px 8px; background: #f4f6f9; color: #5b6577;
        font-size: 11px; text-transform: uppercase; letter-spacing: .04em; }}
  td {{ padding: 5px 8px; border-top: 1px solid #eceff4;
        font-variant-numeric: tabular-nums; }}
  code {{ display: inline-block; font: 11px Consolas, monospace; background: #f4f6f9;
          padding: 2px 5px; margin: 2px 3px 0 0; border-radius: 3px; }}
  .empty {{ color: #8b95a7; font-size: 12px; }}
  .caveats {{ background: #fff9e8; border: 1px solid #f0dfae; border-radius: 6px;
              padding: 12px 16px; margin-top: 26px; }}
  .caveats h2 {{ border: 0; margin-top: 0; color: #8a6d1f; }}
  .caveats li {{ margin-bottom: 6px; }}
  footer {{ margin-top: 28px; padding-top: 10px; border-top: 1px solid #dfe3ea;
            color: #8b95a7; font-size: 11px; }}
  @media print {{ body {{ padding: 0; }} h2 {{ break-after: avoid; }} }}
</style></head><body>

<h1>Evidence bundle — {html.escape(b.entity_id)}</h1>
<p class="sub">
  {'<span class="risk">risk ' + _fmt(risk, 1) + '</span> &nbsp; rank #' + str(rank) if risk is not None else 'Not currently flagged.'}
  &nbsp;·&nbsp; generated {html.escape(b.generated_at)}
  &nbsp;·&nbsp; model <strong>{html.escape(str(b.provenance.get('model', 'none')))}</strong>
  {('&nbsp;·&nbsp; resembles <strong>' + html.escape(str(b.provenance['resembles']).replace('_', ' '))
    + '</strong> (p ' + _fmt(b.provenance.get('resembles_probability'), 2) + ')')
   if b.provenance.get('resembles') else ''}
</p>

<h2>Why this entity was flagged</h2>
{attribution}

<h2>Behaviour</h2>
{feature_rows}

<h2>Network attribution — first-relay evidence</h2>
{ips}

<h2>Transactions</h2>
{txs}

<h2>Counterparties</h2>
{cps}

<h2>Controlled addresses ({len(b.addresses)} shown)</h2>
<div>{addresses or '<p class="empty">None recorded.</p>'}</div>

<h2>Provenance — chain of custody</h2>
{sources}
<p class="sub" style="margin-top:8px">
  GeoIP database: <strong>{html.escape(str(b.provenance.get('geoip_database') or 'not recorded'))}</strong>
</p>

<div class="caveats">
  <h2>Limitations of this evidence</h2>
  <ul>{caveats}</ul>
</div>

<footer>
  Generated by Trinetra (SIH26146). GeoIP data by DB-IP (CC BY 4.0).
  This document supports an investigation; it does not establish guilt.
</footer>
</body></html>
"""


def export(store: Store, entity_id: str, out_dir: Path, *, pdf: bool = True
           ) -> dict[str, Path]:
    """Write the case file for one entity as HTML, JSON and PDF.

    The PDF is optional at runtime rather than at import: ReportLab is a
    declared dependency, but a partial offline install should still produce the
    HTML and JSON rather than failing outright, since those carry the same
    content and the HTML prints.
    """
    bundle = build_bundle(store, entity_id)
    out_dir.mkdir(parents=True, exist_ok=True)

    html_path = out_dir / f"{entity_id}_evidence.html"
    json_path = out_dir / f"{entity_id}_evidence.json"
    html_path.write_text(render_html(bundle), encoding="utf-8")
    json_path.write_text(
        json.dumps(bundle.to_dict(), indent=2, default=str), encoding="utf-8"
    )
    written = {"html": html_path, "json": json_path}

    if pdf:
        try:
            from trinetra.alerts.export_pdf import render_pdf

            written["pdf"] = render_pdf(bundle, out_dir / f"{entity_id}_evidence.pdf")
        except ImportError:
            pass

    return written
