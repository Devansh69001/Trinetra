"""Paginated PDF rendering of an evidence bundle.

The HTML bundle already exists and already prints, so this needs a reason. It
has one: a case file is a document that gets attached to something, page-cited,
and read months later on a machine that may not have the browser it was made
with. A fixed-layout PDF pages predictably, carries the entity id and a page
number on every sheet, and does not reflow because someone's default font
differs. The HTML bundle is for reading now; this is for filing.

ReportLab is used because it is pure Python with no system libraries behind it —
no cairo, no wkhtmltopdf, no headless browser. That matters more than usual
here: the whole system must install from a wheelhouse onto an offline Linux box,
and a PDF writer that needs a native toolchain would be the one component that
cannot.

The caveats travel with the document rather than sitting in an appendix. A case
file that states its own failure modes on the page an investigator actually
reads is the entire argument for generating this at all.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trinetra.alerts.export import CAVEATS, EvidenceBundle

# Muted, print-first palette. Screen colours photocopy badly and this document
# is expected to be printed at least once.
INK = "#1a1a1a"
MUTED = "#5a6570"
RULE = "#c8d2dc"
ACCENT = "#0b5f9e"
WARN = "#8a3a34"
BAND = "#eef4f9"


def _styles():
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    base = getSampleStyleSheet()
    s = {
        "title": ParagraphStyle(
            "title", parent=base["Title"], fontName="Helvetica-Bold", fontSize=17,
            textColor=ACCENT, spaceAfter=2, alignment=TA_LEFT,
        ),
        "subtitle": ParagraphStyle(
            "subtitle", parent=base["Normal"], fontName="Helvetica", fontSize=9,
            textColor=MUTED, spaceAfter=12,
        ),
        "h2": ParagraphStyle(
            "h2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=10.5,
            textColor=ACCENT, spaceBefore=13, spaceAfter=5,
        ),
        "body": ParagraphStyle(
            "body", parent=base["Normal"], fontName="Helvetica", fontSize=8.8,
            textColor=INK, leading=12,
        ),
        "small": ParagraphStyle(
            "small", parent=base["Normal"], fontName="Helvetica", fontSize=7.6,
            textColor=MUTED, leading=10,
        ),
        "caveat": ParagraphStyle(
            "caveat", parent=base["Normal"], fontName="Helvetica", fontSize=8,
            textColor=WARN, leading=11, leftIndent=9, spaceAfter=4,
        ),
        "mono": ParagraphStyle(
            "mono", parent=base["Normal"], fontName="Courier", fontSize=7.2,
            textColor=INK, leading=9,
        ),
    }
    return s


def _table(data, widths, *, header=True, font_size=7.6, align_right=()):
    from reportlab.lib import colors
    from reportlab.platypus import Table, TableStyle

    t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    style = [
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), font_size),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor(INK)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 0), (-1, -2), 0.25, colors.HexColor(RULE)),
    ]
    if header:
        style += [
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor(MUTED)),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(BAND)),
            ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor(RULE)),
        ]
    for col in align_right:
        style.append(("ALIGN", (col, 0), (col, -1), "RIGHT"))
    t.setStyle(TableStyle(style))
    return t


def _kv(pairs, widths) -> Any:
    from reportlab.lib import colors
    from reportlab.platypus import Table, TableStyle

    t = Table([[k, v] for k, v in pairs], colWidths=widths)
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.2),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor(MUTED)),
        ("TEXTCOLOR", (1, 0), (1, -1), colors.HexColor(INK)),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return t


def _shorten(value: str, n: int) -> str:
    value = str(value)
    return value if len(value) <= n else value[: n - 1] + "…"


def _footer(entity_id: str):
    """Entity id and page number on every sheet.

    A page of an evidence bundle that becomes separated from its cover sheet
    should still say what it belongs to. That is the entire job here.
    """
    from reportlab.lib import colors
    from reportlab.lib.units import mm

    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(18 * mm, 12 * mm, f"Trinetra evidence bundle | {entity_id}")
        canvas.drawRightString(
            doc.pagesize[0] - 18 * mm, 12 * mm, f"page {canvas.getPageNumber()}"
        )
        canvas.setStrokeColor(colors.HexColor(RULE))
        canvas.setLineWidth(0.4)
        canvas.line(18 * mm, 15 * mm, doc.pagesize[0] - 18 * mm, 15 * mm)
        canvas.restoreState()

    return draw


def render_pdf(bundle: EvidenceBundle, path: Path) -> Path:
    """Write the bundle as a paginated PDF."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
    )

    st = _styles()
    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        leftMargin=18 * mm, rightMargin=18 * mm,
        topMargin=16 * mm, bottomMargin=20 * mm,
        title=f"Trinetra evidence bundle {bundle.entity_id}",
        author="Trinetra", subject="Bitcoin transaction traffic analysis",
    )
    width = doc.width
    flow: list[Any] = []

    # ---- cover ------------------------------------------------------------
    flow.append(Paragraph(f"Evidence bundle &mdash; {bundle.entity_id}", st["title"]))
    flow.append(Paragraph(
        f"Generated {bundle.generated_at or datetime.now(UTC).isoformat(timespec='seconds')}"
        " &middot; Trinetra, SIH26146 &middot; offline analysis of Bitcoin "
        "transaction traffic", st["subtitle"],
    ))

    alert = bundle.alert or {}
    risk = alert.get("risk_score")
    flow.append(_kv([
        ("Entity", bundle.entity_id),
        ("Risk score", f"{risk:.1f} / 100" if isinstance(risk, int | float) else "not scored"),
        ("Queue rank", str(alert.get("rank", "-"))),
        ("Model", str(alert.get("model", "-"))),
        ("Resembles", (f"{alert['typology'].replace('_', ' ')} "
                       f"(p {alert.get('typology_prob') or 0:.2f})")
                      if alert.get("typology") else "-"),
        ("Addresses", f"{len(bundle.addresses)} shown"),
        ("Transactions", f"{len(bundle.transactions)} shown"),
    ], [32 * mm, width - 32 * mm]))

    # ---- caveats, up front ------------------------------------------------
    #
    # Deliberately before the evidence rather than after it. An investigator who
    # reads only the first page should still have read the limitations.
    flow.append(Paragraph("What this document does not establish", st["h2"]))
    for c in CAVEATS:
        flow.append(Paragraph(f"&bull; {c}", st["caveat"]))

    # ---- why it was flagged ----------------------------------------------
    if bundle.attribution:
        flow.append(Paragraph("Why this entity was flagged", st["h2"]))
        rows = [["Feature", "Contribution", "Direction"]]
        for a in bundle.attribution[:12]:
            contrib = a.get("shap") if "shap" in a else a.get("z")
            rows.append([
                _shorten(a.get("feature", ""), 46),
                f"{contrib:+.4f}" if isinstance(contrib, int | float) else "-",
                str(a.get("direction", "")),
            ])
        flow.append(_table(rows, [width * 0.55, width * 0.22, width * 0.23],
                           align_right=(1,)))

    # ---- network attribution ---------------------------------------------
    if bundle.ip_evidence:
        flow.append(Paragraph("Network attribution", st["h2"]))
        flow.append(Paragraph(
            "Relaying peers associated with this entity. Confidence is the "
            "strength of the association, not the probability of an identification.",
            st["small"]))
        flow.append(Spacer(1, 4))
        rows = [["IP", "Evidence", "Obs", "Confidence", "Country", "ASN"]]
        for ip in bundle.ip_evidence[:20]:
            conf = ip.get("confidence")
            rows.append([
                _shorten(ip.get("ip", ""), 22),
                _shorten(ip.get("evidence_type", ""), 16),
                str(ip.get("observations", "")),
                f"{conf:.2f}" if isinstance(conf, int | float) else "-",
                str(ip.get("country") or "-"),
                _shorten(f"{ip.get('asn') or ''} {ip.get('asn_org') or ''}".strip(), 26),
            ])
        flow.append(_table(
            rows, [width * 0.22, width * 0.16, width * 0.08, width * 0.13,
                   width * 0.11, width * 0.30],
            align_right=(2, 3)))

    # ---- transactions -----------------------------------------------------
    if bundle.transactions:
        flow.append(Paragraph("Transactions", st["h2"]))
        rows = [["TXID", "First seen", "In", "Out", "Value", "Fee"]]
        for tx in bundle.transactions[:25]:
            rows.append([
                _shorten(tx.get("txid", ""), 30),
                str(tx.get("first_seen", ""))[:19],
                str(tx.get("n_inputs", "")),
                str(tx.get("n_outputs", "")),
                f"{tx.get('total_output', 0):,.4f}",
                f"{tx.get('fee', 0):,.6f}",
            ])
        flow.append(_table(
            rows, [width * 0.34, width * 0.21, width * 0.07, width * 0.07,
                   width * 0.17, width * 0.14],
            font_size=6.6, align_right=(2, 3, 4, 5)))

    # ---- addresses --------------------------------------------------------
    if bundle.addresses:
        flow.append(Paragraph("Controlled addresses", st["h2"]))
        flow.append(Paragraph(
            "Grouped by the common-input-ownership heuristic. See the first "
            "caveat before treating this as a single owner.", st["small"]))
        flow.append(Spacer(1, 4))
        for addr in bundle.addresses[:40]:
            flow.append(Paragraph(addr, st["mono"]))

    # ---- provenance -------------------------------------------------------
    prov = bundle.provenance or {}
    block: list[Any] = [Paragraph("Provenance and chain of custody", st["h2"])]
    sources = prov.get("source_files") or []
    if sources:
        rows = [["Source file", "SHA-256", "Ingested"]]
        for f in sources[:10]:
            rows.append([
                _shorten(str(f.get("source_file", "")).replace("\\", "/").split("/")[-1], 34),
                _shorten(str(f.get("sha256", "")), 40),
                str(f.get("ingested_at", ""))[:19],
            ])
        block.append(_table(rows, [width * 0.33, width * 0.44, width * 0.23],
                            font_size=6.4))
    extra = [(k, str(v)) for k, v in prov.items()
             if k != "source_files" and not isinstance(v, list | dict)]
    if extra:
        block.append(Spacer(1, 5))
        block.append(_kv(extra, [40 * mm, width - 40 * mm]))
    flow.append(KeepTogether(block))

    doc.build(flow, onFirstPage=_footer(bundle.entity_id),
              onLaterPages=_footer(bundle.entity_id))
    return path
