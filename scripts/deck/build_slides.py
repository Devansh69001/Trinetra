"""Build the SIH Idea Title and Technical Approach slides.

Works on a copy of the official template so the blank original stays reusable,
and is re-runnable end to end: fixes go here, never into the packed XML.

Two constraints from the template's own instruction slide shape everything:
points rather than paragraphs, and the "idea details pointers" are kept -- the
template's guidance wording survives as the bold section headings, so a judge
can see every required point was answered.

Every figure is from docs/ppt-assets/eval-final.json or models/fused_v1.json.
Nothing is quoted here that `trinetra eval` cannot reproduce.

Usage:  python scripts/deck/build_slides.py

Needs python-pptx (pip install python-pptx). Deliberately not in
requirements-dev.txt: the deck is built on a networked machine, and the
offline wheelhouse should not carry a tool the target never runs.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

TEMPLATE = Path("docs/ppt-assets/SIH2026-IDEA-Presentation-Format.pptx")
OUTPUT = Path("docs/ppt-assets/Trinetra-SIH2026-Idea-Presentation.pptx")
SCREENS = Path("docs/ppt-assets/screens")

TAGLINE = "Thinking and Finding Clues Beyond the Normal Eyes"
TEAM_NAME = "Sentinels"
TEAM_ID = "172739"
THEME = "Blockchain & Cybersecurity"

# Anchored on the template's own footer blue so additions read as part of it.
BLUE = RGBColor(0x00, 0x70, 0xC0)
NAVY = RGBColor(0x1F, 0x38, 0x64)
CARD = RGBColor(0xEA, 0xF3, 0xFB)
EDGE = RGBColor(0xBB, 0xD5, 0xEC)
BODY = RGBColor(0x3B, 0x4A, 0x54)
MUTED = RGBColor(0x6B, 0x7A, 0x85)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
# Used once per slide, on the IP<->wallet layer -- the differentiator.
FLAG = RGBColor(0xC0, 0x50, 0x4D)
FLAG_BG = RGBColor(0xFB, 0xEE, 0xED)
FONT = "Arial"


def drop(shape) -> None:
    shape._element.getparent().remove(shape._element)


def textbox(slide, x, y, w, h, *, anchor=MSO_ANCHOR.TOP):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    return tb, tf


def para(tf, text, *, size, bold=False, color=BODY, first=False, space_after=0,
         space_before=0, italic=False, align=PP_ALIGN.LEFT, line=None):
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.alignment = align
    if space_after:
        p.space_after = Pt(space_after)
    if space_before:
        p.space_before = Pt(space_before)
    if line:
        p.line_spacing = line
    r = p.add_run()
    r.text = text
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.italic = italic
    r.font.color.rgb = color
    r.font.name = FONT
    return p


def bullet(tf, text, *, size=10.5, color=BODY, first=False, space_after=5,
           lead=None, lead_color=None):
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.space_after = Pt(space_after)
    p.line_spacing = 0.95
    dash = p.add_run()
    dash.text = "— "
    dash.font.size = Pt(size)
    dash.font.color.rgb = EDGE
    dash.font.name = FONT
    if lead:
        r0 = p.add_run()
        r0.text = lead
        r0.font.size = Pt(size)
        r0.font.bold = True
        r0.font.color.rgb = lead_color or NAVY
        r0.font.name = FONT
    r = p.add_run()
    r.text = text
    r.font.size = Pt(size)
    r.font.color.rgb = color
    r.font.name = FONT
    return p


def card(slide, x, y, w, h, *, fill=CARD, edge=EDGE, radius=0.06):
    sh = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                Inches(x), Inches(y), Inches(w), Inches(h))
    sh.fill.solid()
    sh.fill.fore_color.rgb = fill
    sh.line.color.rgb = edge
    sh.line.width = Pt(0.75)
    sh.shadow.inherit = False
    sh.adjustments[0] = radius
    sh.text_frame.text = ""
    return sh


def section_label(slide, x, y, w, text, *, size=13):
    tb, tf = textbox(slide, x, y, w, 0.3)
    para(tf, text, size=size, bold=True, color=NAVY, first=True)
    return tb


def picture(slide, path: Path, x, y, w, h):
    pic = slide.shapes.add_picture(str(path), Inches(x), Inches(y), Inches(w), Inches(h))
    pic.line.color.rgb = EDGE
    pic.line.width = Pt(0.75)
    return pic


def numbered(slide, x, y, d, n, *, fill=BLUE):
    c = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(x), Inches(y), Inches(d), Inches(d))
    c.fill.solid()
    c.fill.fore_color.rgb = fill
    c.line.fill.background()
    c.shadow.inherit = False
    tf = c.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = n
    r.font.size = Pt(9)
    r.font.bold = True
    r.font.color.rgb = WHITE
    r.font.name = FONT
    return c


def arrow(slide, x, y, w, h):
    a = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(x), Inches(y), Inches(w), Inches(h))
    a.fill.solid()
    a.fill.fore_color.rgb = EDGE
    a.line.fill.background()
    a.shadow.inherit = False
    return a


# --------------------------------------------------------------------------- #
# slide 2 -- IDEA TITLE
# --------------------------------------------------------------------------- #
def build_idea(slide) -> None:
    for sh in list(slide.shapes):
        if sh.name == "TextBox 8":
            drop(sh)

    tb, tf = textbox(slide, 0.45, 1.30, 6.15, 1.05)
    para(tf, "TRINETRA", size=40, bold=True, color=BLUE, first=True, line=0.92)
    para(tf, TAGLINE, size=16, italic=True, color=MUTED, space_before=2)

    tb, tf = textbox(slide, 0.45, 2.52, 6.15, 1.05)
    para(tf, "SIH26146  ·  AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic",
         size=10.5, bold=True, color=NAVY, first=True, space_after=5, line=1.0)
    para(tf, "Blockchain analytics see wallets but not who broadcast them; network "
             "monitoring sees IPs but not money. Trinetra joins the two, offline — IP, port, "
             "timing, geo, ASN with wallets, TXIDs and amounts — and returns a ranked "
             "queue of explainable leads.",
         size=10, color=BODY, line=1.05)

    picture(slide, SCREENS / "alerts-hero.png", 6.90, 1.30, 5.95, 2.30)
    tb, tf = textbox(slide, 6.90, 3.66, 5.95, 0.22)
    para(tf, "Live prototype — the prioritised alert queue, every row carrying its own evidence",
         size=8.5, italic=True, color=MUTED, first=True)

    section_label(slide, 0.45, 3.98, 8.0,
                  "Proposed Solution  (Describe your Idea/Solution/Prototype)")

    cards = [
        ("Detailed explanation of the proposed solution", [
            (None, "Bulk CSV / JSON / XML ingested through a YAML field map — an "
                   "unfamiliar schema is a config edit, not a code change"),
            (None, "Addresses resolved into real-world entities, then a graph over "
                   "wallets, transactions, IPs and ASNs — both ends of every observation"),
            (None, "Runs fully offline on Linux: embedded DuckDB, no server, no port, "
                   "no runtime network call"),
        ], EDGE),
        ("How it addresses the problem", [
            ("Ranked, not classified — ", "98% of the top 100 alerts are illicit, a "
                                                 "27.2× lift over a 3.6% base rate "
                                                 "(synthetic benchmark)"),
            ("Evidence, not a score — ", "each alert names the TXIDs, addresses and "
                                                "relaying IPs behind it"),
            ("A real probability — ", "isotonic-calibrated, exported as HTML, JSON and "
                                             "PDF with SHA-256 chain of custody"),
        ], EDGE),
        ("Innovation and uniqueness of the solution", [
            ("First-relay IP↔wallet attribution — ", "the correlation layer most "
                                                             "solutions leave out entirely"),
            ("Learned graph embeddings — ", "the largest measured gain, +0.10 PR-AUC, "
                                                   "a 30% increase"),
            ("Not just rules, shown — ", "a hand-written rules baseline sits near chance; "
                                              "the model reaches 10× it"),
        ], FLAG),
    ]

    x, w, gap = 0.45, 3.95, 0.25
    for i, (title, points, accent) in enumerate(cards):
        cx = x + i * (w + gap)
        hot = accent is FLAG
        card(slide, cx, 4.36, w, 2.16, fill=FLAG_BG if hot else CARD, edge=FLAG if hot else EDGE)
        tb, tf = textbox(slide, cx + 0.22, 4.54, w - 0.44, 0.42)
        para(tf, title, size=11.5, bold=True, color=FLAG if hot else BLUE, first=True, line=0.95)
        tb, tf = textbox(slide, cx + 0.22, 4.92, w - 0.44, 1.45)
        for j, (lead, text) in enumerate(points):
            bullet(tf, text, size=9.5, first=(j == 0), space_after=6,
                   lead=lead, lead_color=FLAG if hot else NAVY)


# --------------------------------------------------------------------------- #
# slide 3 -- TECHNICAL APPROACH
# --------------------------------------------------------------------------- #
def build_technical(slide) -> None:
    for sh in list(slide.shapes):
        if sh.name == "TextBox 8":
            drop(sh)

    LEFT_W, RIGHT_X, RIGHT_W = 6.85, 7.60, 5.25

    section_label(slide, 0.45, 1.28, LEFT_W, "Methodology and process for implementation")

    steps = [
        ("1", "Ingest", "3 formats · YAML field map ·\nquarantine + SHA-256 manifest"),
        ("2", "Store + Enrich", "DuckDB, DECIMAL(18,8) ·\noffline GeoIP, both endpoints"),
        ("3", "Entity Resolution", "Common-input ownership ·\nfirst-relay IP↔wallet links"),
        ("4", "Graph + Features", "PageRank, k-core, Louvain ·\n73 features, 7 families"),
        ("5", "ML Ensemble", "Multi-class XGBoost\n+ embeddings → calibrated"),
        ("6", "Explain + Alerts", "SHAP, rules, evidence subgraph ·\nranked queue, case bundle"),
    ]
    cw, ch, gx, gy = 2.11, 0.98, 0.26, 0.17
    for i, (n, title, detail) in enumerate(steps):
        col, row = i % 3, i // 3
        cx, cy = 0.45 + col * (cw + gx), 1.60 + row * (ch + gy)
        hot = n == "3"
        card(slide, cx, cy, cw, ch, fill=FLAG_BG if hot else CARD, edge=FLAG if hot else EDGE)
        numbered(slide, cx + 0.14, cy + 0.13, 0.26, n, fill=FLAG if hot else BLUE)
        tb, tf = textbox(slide, cx + 0.46, cy + 0.13, cw - 0.60, 0.24)
        para(tf, title, size=10.5, bold=True, color=FLAG if hot else NAVY, first=True)
        tb, tf = textbox(slide, cx + 0.14, cy + 0.46, cw - 0.28, 0.60)
        for j, line in enumerate(detail.split("\n")):
            para(tf, line, size=8.5, color=BODY, first=(j == 0), line=1.0)
        if col < 2:
            arrow(slide, cx + cw + 0.045, cy + ch / 2 - 0.055, 0.17, 0.11)

    section_label(slide, 0.45, 4.02, LEFT_W, "Technologies to be used")
    groups = [
        ("Core", "Python 3.12 · Typer CLI · Pydantic v2 schema"),
        ("Store & enrich", "DuckDB (embedded) + Parquet · DECIMAL(18,8) · DB-IP .mmdb"),
        ("Graph & ML", "NetworkX · scikit-learn · XGBoost-CPU · SHAP · HDBSCAN"),
        ("Embeddings", "Biased random walks → PPMI → truncated SVD (no torch)"),
        ("Interface", "FastAPI · React + Vite + TypeScript · Cytoscape.js · d3-geo"),
        ("Offline packaging", "pip wheelhouse · committed frontend build · bundled GeoIP"),
    ]
    tb, tf = textbox(slide, 0.45, 4.42, LEFT_W, 2.25)
    for j, (label, items) in enumerate(groups):
        bullet(tf, items, size=9.5, first=(j == 0), space_after=10, lead=f"{label}:  ")

    picture(slide, SCREENS / "graph-panel.png", RIGHT_X, 1.60, RIGHT_W, 2.09)
    tb, tf = textbox(slide, RIGHT_X, 3.74, RIGHT_W, 0.22)
    para(tf, "Link analysis — 33 victims paying one ransomware collector; "
             "orange: anonymiser IP",
         size=8.5, italic=True, color=MUTED, first=True)

    picture(slide, SCREENS / "metrics-panel.png", RIGHT_X, 4.12, RIGHT_W, 1.64)
    tb, tf = textbox(slide, RIGHT_X, 5.81, RIGHT_W, 0.22)
    para(tf, "Model metrics — measured, out-of-fold, and reproducible on demand",
         size=8.5, italic=True, color=MUTED, first=True)

    strip = card(slide, 0.45, 6.34, 12.40, 0.38, fill=CARD, edge=EDGE, radius=0.30)
    tf = strip.text_frame
    tf.margin_left = tf.margin_right = Inches(0.10)
    tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    for txt, bold in [("500k observations", True), ("  ·  12 stages  ·  ", False),
                      ("7 min", True), (" end-to-end  ·  ", False),
                      ("219 tests", True), ("  ·  reproduced bit-for-bit  ·  ", False),
                      ("zero network calls", True)]:
        r = p.add_run()
        r.text = txt
        r.font.size = Pt(9.5)
        r.font.bold = bold
        r.font.color.rgb = NAVY if bold else BODY
        r.font.name = FONT


def three_cards(slide, cards, *, y=1.45, h=4.55, size=11, gap_after=13):
    """Three equal cards, each headed by a template pointer kept verbatim."""
    x, w, gap = 0.45, 3.95, 0.25
    for i, (title, points, hot) in enumerate(cards):
        cx = x + i * (w + gap)
        card(slide, cx, y, w, h, fill=FLAG_BG if hot else CARD, edge=FLAG if hot else EDGE)
        tb, tf = textbox(slide, cx + 0.22, y + 0.18, w - 0.44, 0.50)
        para(tf, title, size=11.5, bold=True, color=FLAG if hot else BLUE, first=True, line=0.95)
        tb, tf = textbox(slide, cx + 0.22, y + 0.72, w - 0.44, h - 0.85)
        for j, (lead, text) in enumerate(points):
            bullet(tf, text, size=size, first=(j == 0), space_after=gap_after,
                   lead=lead, lead_color=FLAG if hot else NAVY)


def strip(slide, y, parts, *, size=9.5):
    bar = card(slide, 0.45, y, 12.40, 0.38, fill=CARD, edge=EDGE, radius=0.30)
    tf = bar.text_frame
    tf.margin_left = tf.margin_right = Inches(0.10)
    tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    for txt, bold in parts:
        r = p.add_run()
        r.text = txt
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = NAVY if bold else BODY
        r.font.name = FONT


# --------------------------------------------------------------------------- #
# slide 1 -- TITLE PAGE
# --------------------------------------------------------------------------- #
def build_title(slide) -> None:
    """Fill the title fields. Theme, Team ID and Team Name are as registered on
    the SIH portal."""
    fills = {
        "Problem Statement ID": " SIH26146",
        "Problem Statement Title": " AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic",
        "Theme": f" {THEME}",
        "Team ID": f" {TEAM_ID}",
        # The label fills the line at 24 pt, so the name goes on its own line
        # rather than wrapping with a dangling separator.
        "Team Name": f"\n{TEAM_NAME}",
    }
    for sh in slide.shapes:
        if sh.name != "TextBox 9":
            continue
        for p in sh.text_frame.paragraphs:
            text = "".join(r.text for r in p.runs)
            for label, value in fills.items():
                if text.strip().startswith(label) and p.runs:
                    if value.startswith("\n"):
                        p.add_line_break()
                        value = value[1:]
                    r = p.add_run()
                    r.text = value
                    r.font.bold = True
                    r.font.size = Pt(18)
                    # The template justifies and double-spaces this box; a
                    # wrapped value then stretches the label across the line
                    # and pushes the last field off the slide.
                    p.alignment = PP_ALIGN.LEFT
                    p.line_spacing = 1.25
            if text.strip().startswith("PS Category") and p.runs:
                for r in p.runs:
                    r.text = r.text.replace("Software/Hardware", "Software")


# --------------------------------------------------------------------------- #
# slide 4 -- FEASIBILITY AND VIABILITY
# --------------------------------------------------------------------------- #
def build_feasibility(slide) -> None:
    for sh in list(slide.shapes):
        if sh.name == "TextBox 8":
            drop(sh)
    three_cards(slide, [
        ("Analysis of the feasibility of the idea", [
            ("Built, not proposed — ", "a working prototype: 12 stages from raw "
                                        "CSV/JSON/XML to calibrated, explained alerts"),
            ("Runs on one laptop — ", "500k observations end to end in about 7 minutes "
                                      "at 1.8 GB peak memory; no server, no GPU"),
            ("Offline by design — ", "no runtime network calls; installs from an offline "
                                     "bundle (clean-install test recorded on an earlier "
                                     "Ubuntu build)"),
            ("Checkable — ", "219 automated tests; two independent builds agree "
                             "bit-for-bit"),
        ], False),
        ("Potential challenges and risks", [
            ("No public labelled data — ", "real illicit ground truth is scarce, so our "
                                           "metrics come from a synthetic benchmark"),
            ("Attribution can be defeated — ", "CoinJoin merges wallets; NAT, VPN and "
                                               "Tor break the IP link"),
            ("Rare typologies — ", "ransomware and rapid cross-border are the weakest "
                                   "classes, 15% recall in the top 200"),
            ("Scale — ", "measured to 500k observations on one machine; tens of "
                         "millions not yet measured"),
        ], True),
        ("Strategies for overcoming these challenges", [
            ("Analyst feedback loop — ", "confirmed and false-positive verdicts retrain "
                                         "the model; review picks the most informative cases"),
            ("Evidence, not verdicts — ", "every IP link carries a confidence; every "
                                          "evidence bundle states its own limits"),
            ("Measured before claimed — ", "a feature group is credited only if it beats "
                                           "two standard errors in the ablation"),
            ("Restartable, columnar stages — ", "embedded DuckDB and per-stage outputs "
                                                "let each stage scale on its own"),
        ], False),
    ], y=1.45, h=4.50)
    strip(slide, 6.22, [
        ("Viable today:  ", True), ("open-source stack  ·  zero licence cost  ·  ", False),
        ("runs on existing workstations", True),
        ("  ·  case data never leaves the premises", False),
    ])


# --------------------------------------------------------------------------- #
# slide 5 -- IMPACT AND BENEFITS
# --------------------------------------------------------------------------- #
def build_impact(slide) -> None:
    for sh in list(slide.shapes):
        if sh.name == "TextBox 8":
            drop(sh)

    stats = [
        ("98%", "of the top 100 alerts\nare illicit"),
        ("27×", "fewer entities to review\nper real lead"),
        ("10×", "the hand-written\nrules baseline"),
        ("0", "network calls\nat runtime"),
    ]
    sw, sgap = 2.95, 0.20
    for i, (big, small) in enumerate(stats):
        sx = 0.45 + i * (sw + sgap)
        card(slide, sx, 1.40, sw, 1.08)
        tb, tf = textbox(slide, sx, 1.47, sw, 0.50)
        para(tf, big, size=24, bold=True, color=BLUE, first=True, align=PP_ALIGN.CENTER)
        tb, tf = textbox(slide, sx, 1.97, sw, 0.46)
        for j, line in enumerate(small.split("\n")):
            para(tf, line, size=9, color=BODY, first=(j == 0), align=PP_ALIGN.CENTER, line=1.0)
    tb, tf = textbox(slide, 0.45, 2.53, 12.40, 0.22)
    para(tf, "Measured on a labelled synthetic benchmark (500k observations, 3.6% illicit): "
             "these figures show pattern recovery, not real-world accuracy.",
         size=8.5, italic=True, color=MUTED, first=True, align=PP_ALIGN.CENTER)

    x, w, gap, y, h = 0.45, 6.075, 0.25, 2.92, 3.85
    halves = [
        ("Potential impact on the target audience", [
            ("Cyber-crime cells, financial-intelligence and AML units — ",
             "an analyst starts from a ranked queue instead of a haystack of addresses"),
            ("Leads an officer can act on — ", "every alert names the TXIDs, addresses, "
                                               "relaying IPs, ASN and country behind it"),
            ("Pattern named, not just flagged — ", "each alert states the typology it "
                                                   "resembles (ransomware, mixer, peel chain, "
                                                   "layering) with SHAP reasons"),
            ("Fits an investigation — ", "cases, notes, watchlists and an append-only "
                                         "audit trail are built in"),
        ]),
        ("Benefits of the solution (social, economic, environmental, etc.)", [
            ("Social — ", "faster tracing of ransomware collections and darknet cash-outs "
                          "helps disrupt harm to victims"),
            ("Economic — ", "analyst hours go to the few entities that matter; open-source, "
                            "with no licence or cloud cost"),
            ("Privacy and security — ", "sensitive case data stays on the agency network: "
                                        "no cloud, no external API"),
            ("Legal — ", "HTML/JSON/PDF evidence bundles carry a SHA-256 chain of custody "
                         "and their own stated limitations"),
            ("Environmental — ", "CPU-only and laptop-scale; no GPU cluster to run"),
        ]),
    ]
    for i, (title, points) in enumerate(halves):
        cx = x + i * (w + gap)
        card(slide, cx, y, w, h)
        tb, tf = textbox(slide, cx + 0.22, y + 0.18, w - 0.44, 0.30)
        para(tf, title, size=11.5, bold=True, color=BLUE, first=True)
        tb, tf = textbox(slide, cx + 0.22, y + 0.62, w - 0.44, h - 0.75)
        for j, (lead, text) in enumerate(points):
            bullet(tf, text, size=11, first=(j == 0), space_after=11, lead=lead)


# --------------------------------------------------------------------------- #
# slide 6 -- RESEARCH AND REFERENCES
# --------------------------------------------------------------------------- #
def build_references(slide) -> None:
    for sh in list(slide.shapes):
        if sh.name == "TextBox 8":
            drop(sh)
    section_label(slide, 0.45, 1.30, 12.0, "Details / Links of the reference and research work")

    x, w, gap, y, h = 0.45, 6.075, 0.25, 1.72, 5.05
    cols = [
        ("Methods we build on", [
            ("Meiklejohn et al. — ", "A Fistful of Bitcoins: common-input ownership and "
                                     "change heuristics. IMC 2013"),
            ("Biryukov, Khovratovich, Pustogarov — ", "Deanonymisation of clients in the "
                                                      "Bitcoin P2P network. ACM CCS 2014"),
            ("Koshy, Koshy, McDaniel — ", "An analysis of anonymity in Bitcoin using P2P "
                                          "network traffic. FC 2014"),
            ("Weber et al. — ", "Anti-money laundering in Bitcoin (Elliptic dataset). "
                                "KDD Workshop 2019"),
            ("Chen & Guestrin — ", "XGBoost: a scalable tree boosting system. KDD 2016"),
            ("Lundberg et al. — ", "From local explanations to global understanding "
                                   "(TreeSHAP). Nature Machine Intelligence 2020"),
            ("Grover & Leskovec — ", "node2vec. KDD 2016;  Levy & Goldberg — neural "
                                     "embedding as implicit matrix factorisation. NeurIPS 2014"),
            ("Liu, Ting, Zhou — ", "Isolation Forest. ICDM 2008;  Campello et al. — "
                                   "HDBSCAN. PAKDD 2013"),
            ("Zadrozny & Elkan — ", "calibrated probabilities (isotonic). KDD 2002"),
        ]),
        ("Our research and evidence", [
            ("Technical write-up — ", "docs/writeup.md: method, every measurement, and the "
                                      "corrections made to earlier figures"),
            ("Model card — ", "docs/model_card.md: what each model does, and does badly"),
            ("Ablation study — ", "7 feature groups, 25-fold repeated CV, a verdict only "
                                  "beyond two standard errors"),
            ("Reproducible — ", "trinetra pipeline --rows 500000 --seed 42 rebuilds every "
                                "figure; trinetra eval --ablation re-measures them"),
            ("Data sources — ", "DB-IP Lite GeoIP/ASN (CC BY 4.0); Natural Earth boundaries; "
                                "a labelled synthetic generator with seven typologies"),
            ("Stated limits — ", "no real labelled data yet; CoinJoin, NAT, VPN and Tor "
                                 "defeat attribution; results are pattern recovery"),
        ]),
    ]
    for i, (title, points) in enumerate(cols):
        cx = x + i * (w + gap)
        card(slide, cx, y, w, h)
        tb, tf = textbox(slide, cx + 0.22, y + 0.18, w - 0.44, 0.30)
        para(tf, title, size=11.5, bold=True, color=BLUE, first=True)
        tb, tf = textbox(slide, cx + 0.22, y + 0.60, w - 0.44, h - 0.72)
        for j, (lead, text) in enumerate(points):
            bullet(tf, text, size=10.5, first=(j == 0), space_after=8, lead=lead)


def drop_slide(prs, index: int) -> None:
    """Remove a slide -- the template's instructions page, which itself says the
    deck is limited to six slides including the title."""
    sldIdLst = prs.slides._sldIdLst
    sld = sldIdLst[index]
    prs.part.drop_rel(sld.rId)
    sldIdLst.remove(sld)


def fill_team_badges(prs) -> None:
    """The template's round "Your Team Name" badge on every content slide."""
    for slide in prs.slides:
        for sh in slide.shapes:
            if not sh.has_text_frame:
                continue
            for p in sh.text_frame.paragraphs:
                if "".join(r.text for r in p.runs).strip() == "Your Team Name":
                    p.runs[0].text = TEAM_NAME
                    for r in p.runs[1:]:
                        r.text = ""
                    # One word in a small oval: at the template's default 18 pt
                    # and insets it breaks mid-word.
                    p.runs[0].font.size = Pt(14)
                    tf = sh.text_frame
                    tf.margin_left = tf.margin_right = 0


def set_properties(prs) -> None:
    """Replace the template's own file properties (an investor pitch template)."""
    cp = prs.core_properties
    cp.title = "Trinetra - SIH 2026 Idea Presentation"
    cp.subject = "SIH26146 - AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic"
    cp.author = f"Team {TEAM_NAME}"
    cp.last_modified_by = f"Team {TEAM_NAME}"


def main() -> None:
    shutil.copy(TEMPLATE, OUTPUT)
    prs = Presentation(str(OUTPUT))
    fill_team_badges(prs)
    set_properties(prs)
    build_title(prs.slides[0])
    build_idea(prs.slides[1])
    build_technical(prs.slides[2])
    build_feasibility(prs.slides[3])
    build_impact(prs.slides[4])
    build_references(prs.slides[5])
    drop_slide(prs, 6)
    prs.save(str(OUTPUT))
    print(f"wrote {OUTPUT}")


if __name__ == "__main__":
    main()
