"""Scale benchmark: wall-clock per stage and peak RSS, across dataset sizes.

Answers the question a judge actually asks -- "does this fall over on real
volumes?" -- with numbers instead of an assurance.

Two things it does deliberately:

* **Runs each size in a subprocess against a scratch data directory.** Peak
  memory can only be measured from outside the process being measured, and
  isolating the data directory means a benchmark can never overwrite the working
  dataset. That has gone wrong here before, which is why `TRINETRA_DATA_DIR`
  now redirects everything a run produces rather than the database alone.

* **Reports peak RSS, not average.** The number that decides whether this runs
  on a 8 GB laptop is the high-water mark, and it is reached during ingest and
  the graph build rather than spread evenly.

Usage:
    python scripts/benchmark.py 10000 50000 100000 500000
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SIZES = (10_000, 50_000, 100_000, 500_000)
POLL_SECONDS = 0.25

STAGE_RE = re.compile(r"^\s{2}(\w+)\s+([\d.]+)\s{3}(.*)$")


def _peak_rss(proc: subprocess.Popen, out: dict) -> None:
    """Poll the child's resident set, including its children.

    DuckDB and XGBoost both allocate outside the Python heap, so tracemalloc
    would report a fraction of the real figure.
    """
    import psutil

    try:
        ps = psutil.Process(proc.pid)
    except Exception:
        return
    peak = 0
    while proc.poll() is None:
        try:
            rss = ps.memory_info().rss
            for child in ps.children(recursive=True):
                # A child that exits mid-poll is normal, not an error.
                with contextlib.suppress(Exception):
                    rss += child.memory_info().rss
            peak = max(peak, rss)
        except Exception:
            break
        time.sleep(POLL_SECONDS)
    out["peak_rss"] = peak


def run_one(rows: int, scratch: Path, python: str) -> dict:
    data_dir = scratch / f"bench-{rows}"
    data_dir.mkdir(parents=True, exist_ok=True)

    env = {**dict(__import__("os").environ), "TRINETRA_DATA_DIR": str(data_dir)}
    cmd = [python, "-m", "trinetra.cli", "pipeline",
           "--rows", str(rows), "--seed", "42", "--reset"]

    started = time.perf_counter()
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace")
    mem: dict = {}
    watcher = threading.Thread(target=_peak_rss, args=(proc, mem), daemon=True)
    watcher.start()
    output, _ = proc.communicate()
    watcher.join(timeout=5)
    wall = time.perf_counter() - started

    stages: dict[str, float] = {}
    details: dict[str, str] = {}
    for line in output.splitlines():
        m = STAGE_RE.match(line.rstrip())
        if m and m.group(1) not in {"stage", "total"}:
            stages[m.group(1)] = float(m.group(2))
            details[m.group(1)] = m.group(3).strip()

    db = data_dir / "trinetra.duckdb"
    return {
        "rows": rows,
        "ok": proc.returncode == 0,
        "wall_seconds": round(wall, 2),
        "peak_rss_mb": round(mem.get("peak_rss", 0) / 1e6, 1),
        "db_mb": round(db.stat().st_size / 1e6, 1) if db.is_file() else None,
        "stages": {k: round(v, 2) for k, v in stages.items()},
        "details": details,
    }


def main() -> int:
    sizes = [int(a) for a in sys.argv[1:]] or list(DEFAULT_SIZES)
    scratch = Path(
        __import__("os").environ.get("BENCH_SCRATCH")
        or (ROOT / "data" / "_bench")
    )
    scratch.mkdir(parents=True, exist_ok=True)
    python = sys.executable

    results = []
    for rows in sizes:
        print(f"[  ] {rows:>9,} rows ...", flush=True)
        r = run_one(rows, scratch, python)
        results.append(r)
        status = "ok" if r["ok"] else "FAILED"
        print(f"[{status:>4}] {rows:>9,} rows  {r['wall_seconds']:>8.1f} s  "
              f"peak {r['peak_rss_mb']:>7.1f} MB  db {r['db_mb']} MB", flush=True)

    out = ROOT / "docs" / "ppt-assets" / "benchmark.json"
    out.write_text(json.dumps({"results": results}, indent=2), encoding="utf-8")

    print("\n| rows | wall (s) | peak RSS (MB) | db (MB) |")
    print("|---|---|---|---|")
    for r in results:
        print(f"| {r['rows']:,} | {r['wall_seconds']:.1f} | {r['peak_rss_mb']:.0f} | "
              f"{r['db_mb']:.0f} |")
    print(f"\nwritten to {out}")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
