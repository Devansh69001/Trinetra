"""QA the generated deck: structure, template compliance, stray placeholders,
and every quoted number cross-checked against the evaluation artifacts.

Usage:  python scripts/deck/qa_deck.py

Needs python-pptx (pip install python-pptx). Deliberately not in
requirements-dev.txt: the deck is built on a networked machine, and the
offline wheelhouse should not carry a tool the target never runs.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from pptx import Presentation

DECK = Path("docs/ppt-assets/Trinetra-SIH2026-Idea-Presentation.pptx")
SLIDE_W, FOOTER_Y = 13.333, 6.95
fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}")
    if not cond:
        fails.append(msg)


prs = Presentation(str(DECK))
texts = {
    i: "\n".join(sh.text_frame.text for sh in s.shapes
                 if sh.has_text_frame and sh.text_frame.text.strip())
    for i, s in enumerate(prs.slides, 1)
}

print("STRUCTURE")
# The template's own rule: six slides at most, including the title slide. Its
# instructions page is the seventh and must not ship.
check(len(prs.slides) == 6, f"6 slides, the template's limit (got {len(prs.slides)})")
check("IMPORTANT INSTRUCTIONS" not in "\n".join(texts.values()),
      "template instructions page removed")
for i, title in {2: "IDEA TITLE", 3: "TECHNICAL APPROACH", 4: "FEASIBILITY AND VIABILITY",
                 5: "IMPACT AND BENEFITS", 6: "RESEARCH  AND REFERENCES"}.items():
    check(title in texts[i], f"slide {i} keeps its template title")
check("SIH26146" in texts[1], "title slide carries the problem statement ID")
for i in (2, 3, 4, 5, 6):
    names = {sh.name for sh in prs.slides[i - 1].shapes}
    for prefix, what in (("Footer", "footer"), ("Slide Number", "page number"),
                         ("Picture", "SIH logo"), ("Oval", "team badge")):
        check(any(n.startswith(prefix) for n in names), f"slide {i} {what} intact")

print("\nTEMPLATE POINTERS PRESERVED")
for slide, phrases in {
    2: ["Proposed Solution", "Detailed explanation of the proposed solution",
        "How it addresses the problem", "Innovation and uniqueness of the solution"],
    3: ["Technologies to be used", "Methodology and process for implementation"],
    4: ["Analysis of the feasibility of the idea", "Potential challenges and risks",
        "Strategies for overcoming these challenges"],
    5: ["Potential impact on the target audience",
        "Benefits of the solution (social, economic, environmental, etc.)"],
    6: ["Details / Links of the reference and research work"],
}.items():
    for ph in phrases:
        check(ph in texts[slide], f"slide {slide}: '{ph}'")

print("\nPLACEHOLDER SWEEP")
BAD = re.compile(r"lorem|ipsum|\bTODO\b|\[insert|\bx{3,}\b|this (page|slide) layout", re.I)
for i in (2, 3, 4, 5, 6):
    check(not BAD.findall(texts[i]), f"slide {i} free of placeholder text")
check(all("Your Team Name" not in texts[i] and "Sentinels" in texts[i] for i in (2, 3, 4, 5, 6)),
      "team badge filled on every content slide")
for field in ("Theme- Blockchain & Cybersecurity", "Team ID- 172739", "Sentinels"):
    check(field in texts[1], f"title slide carries '{field}'")
check("Thinking and Finding Clues Beyond the Normal Eyes" in texts[2], "tagline on slide 2")

print("\nGEOMETRY")
geo_ok = True
for i in (2, 3, 4, 5, 6):
    for sh in prs.slides[i - 1].shapes:
        if sh.left is None or sh.name.startswith(
                ("Footer", "Slide Number", "Picture", "Oval", "Title", "Rectangle")):
            continue
        left, top = sh.left / 914400, sh.top / 914400
        right, bottom = left + sh.width / 914400, top + sh.height / 914400
        if right > SLIDE_W - 0.39 or left < 0.39 or bottom > FOOTER_Y - 0.1:
            geo_ok = False
            print(f"        slide {i} '{sh.name}' out of bounds "
                  f"({left:.2f},{top:.2f})-({right:.2f},{bottom:.2f})")
check(geo_ok, "added content inside margins and clear of the footer")

print("\nNUMBERS CROSS-CHECK")
ev = json.loads(Path("docs/ppt-assets/eval-final.json").read_text(encoding="utf-8"))
joined = "\n".join(texts[i] for i in (2, 3, 4, 5))
p100, lift100 = ev["precision_at_k"]["100"], ev["lift_at_k"]["100"]
check(f"{p100:.0%}" in texts[2] and f"{p100:.0%}" in texts[5],
      f"precision@100 matches eval-final.json on slides 2 and 5 ({p100:.0%})")
check(f"{lift100:.1f}" in texts[2], f"lift@100 matches on slide 2 ({lift100:.1f})")
check(f"{round(lift100)}×" in texts[5], f"lift@100 rounded on slide 5 ({round(lift100)}x)")
check("synthetic" in texts[2].lower() and "synthetic" in texts[5].lower(),
      "headline figures are qualified as a synthetic benchmark")
emb = next(r for r in ev["ablation"] if r["step"] == "+ embeddings")
check(f"+{emb['delta']:.2f}" in joined, f"embedding gain matches ablation (+{emb['delta']:.2f})")
rules = next(r for r in ev["ablation"] if r["step"] == "rules only")
full = max(r["pr_auc"] for r in ev["ablation"])
ratio = round(full / rules["pr_auc"])
check(f"{ratio}×" in texts[2] and f"{ratio}×" in texts[5],
      f"model-over-rules ratio matches on slides 2 and 5 ({ratio}x)")
check(f"{ev['base_rate']:.1%}" in joined, f"base rate matches ({ev['base_rate']:.1%})")

print("\n" + ("ALL CHECKS PASSED" if not fails else f"{len(fails)} FAILURE(S)"))
sys.exit(1 if fails else 0)
