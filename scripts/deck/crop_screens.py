"""Crop raw dashboard captures to the aspect ratios the deck slides need.

Captures come from headless Chrome at 2x device scale (3200x2000); the browser
pane returns 800x600 regardless of viewport and looks soft in a PDF. Cropping
to the target ratio here rather than letting PowerPoint scale means nothing is
ever squashed. Corners are rounded in the PNG alpha channel because PowerPoint
has no rounded-corner option for a picture.

Usage:  python scripts/deck/crop_screens.py <raw-dir>
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

RAW = Path(sys.argv[1])
OUT = Path("docs/ppt-assets/screens")
RADIUS = 22

JOBS = [
    ("alerts.png", "alerts-hero.png", (0, 0, 3200, 1237), 5.95 / 2.30),
    ("graph.png", "graph-panel.png", (0, 150, 3200, 1426), 5.25 / 2.09),
    ("metrics.png", "metrics-panel.png", (0, 150, 3200, 1150), 5.25 / 1.64),
]


def rounded(img: Image.Image, r: int) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([(0, 0), img.size], radius=r, fill=255)
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for src, dst, box, want in JOBS:
        im = Image.open(RAW / src).crop(box)
        got = im.width / im.height
        assert abs(got - want) < 0.02, f"{dst}: aspect {got:.3f} != {want:.3f}"
        rounded(im, RADIUS).save(OUT / dst, optimize=True)
        print(f"{dst:22s} {im.width}x{im.height}  aspect {got:.3f}")


if __name__ == "__main__":
    main()
