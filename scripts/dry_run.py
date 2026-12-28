"""Timed dry-run of the demo script.

The plan asks for three full timed rehearsals. This automates the part a
rehearsal is actually for: catching the step that takes ninety seconds when you
budgeted twenty, and the command that has quietly stopped working since the last
time anyone ran it in order.

It executes the real commands from `docs/demo_script.md` against the real
database and times each one. What it deliberately does *not* claim to rehearse
is the talking — a human still has to say the words — so the budgets here are
for the machine, and the narration time is recorded separately in the script.

Usage:
    python scripts/dry_run.py            # one pass
    python scripts/dry_run.py --runs 3   # the three the plan asks for
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

#: (label, argv, budget_seconds)
#:
#: Budgets are what the demo script allots the *command*, not the segment: the
#: narration around it is the analyst's time, not the machine's. A step that
#: exceeds its budget is what this harness exists to surface.
STEPS: list[tuple[str, list[str], float]] = [
    ("version", ["-m", "trinetra.cli", "--version"], 5.0),
    ("info", ["-m", "trinetra.cli", "info"], 8.0),
    ("inspect an unfamiliar file",
     ["-m", "trinetra.cli", "inspect", "data/samples/observations_alt.json"], 10.0),
    ("data quality / manifest",
     ["-c", "from trinetra.store.duckdb_store import Store;"
            "s=Store(read_only=True);"
            "print(s.con.execute('SELECT count(*) FROM ingest_manifest').fetchone());"
            "s.close()"], 8.0),
    ("alert queue",
     ["-c", "from trinetra.store.duckdb_store import Store;"
            "s=Store(read_only=True);"
            "print(s.con.execute('SELECT count(*) FROM alerts').fetchone());"
            "s.close()"], 8.0),
    ("explain the top alert",
     ["-m", "trinetra.cli", "explain", "1"], 15.0),
    ("triage queue", ["-m", "trinetra.cli", "case", "list", "--limit", "5"], 10.0),
    ("what to review next", ["-m", "trinetra.cli", "review", "--limit", "5"], 10.0),
    ("watchlist", ["-m", "trinetra.cli", "watch", "list"], 10.0),
    ("evidence bundle",
     ["-m", "trinetra.cli", "export", "1", "--out", "data/_dryrun"], 20.0),
    ("evaluation", ["-m", "trinetra.cli", "eval"], 40.0),
]


def run_step(label: str, argv: list[str], budget: float) -> dict:
    start = time.perf_counter()
    proc = subprocess.run([PY, *argv], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300)
    elapsed = time.perf_counter() - start
    return {
        "step": label,
        "seconds": round(elapsed, 2),
        "budget": budget,
        "over_budget": elapsed > budget,
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stderr_tail": proc.stderr.strip().splitlines()[-3:] if proc.returncode else [],
    }


def one_pass(index: int) -> list[dict]:
    print(f"\n--- pass {index} " + "-" * 52)
    results = []
    for label, argv, budget in STEPS:
        r = run_step(label, argv, budget)
        results.append(r)
        mark = "ok  " if r["ok"] else "FAIL"
        flag = "  OVER BUDGET" if r["over_budget"] and r["ok"] else ""
        print(f"  [{mark}] {label:<28} {r['seconds']:>6.2f}s "
              f"(budget {budget:>5.1f}s){flag}")
        if not r["ok"]:
            for line in r["stderr_tail"]:
                print(f"          {line}")
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1, help="How many timed passes.")
    ap.add_argument("--out", type=Path,
                    default=ROOT / "docs" / "ppt-assets" / "dry-run.json")
    args = ap.parse_args()

    passes = [one_pass(i) for i in range(1, args.runs + 1)]

    # Aggregate across passes: the spread matters as much as the mean, because a
    # step that is fast twice and slow once will be slow in front of the judges.
    labels = [s[0] for s in STEPS]
    summary = []
    for i, label in enumerate(labels):
        times = [p[i]["seconds"] for p in passes]
        summary.append({
            "step": label,
            "budget": STEPS[i][2],
            "mean": round(statistics.mean(times), 2),
            "max": round(max(times), 2),
            "runs": times,
            "ok": all(p[i]["ok"] for p in passes),
            "over_budget": max(times) > STEPS[i][2],
        })

    totals = [round(sum(s["seconds"] for s in p), 2) for p in passes]
    failures = [s for s in summary if not s["ok"]]
    over = [s for s in summary if s["over_budget"] and s["ok"]]

    print("\n" + "=" * 68)
    print(f"  passes            {args.runs}")
    print(f"  total per pass    {', '.join(f'{t:.1f}s' for t in totals)}")
    print(f"  slowest pass      {max(totals):.1f}s")
    print(f"  failing steps     {len(failures)}")
    print(f"  over budget       {len(over)}")
    for s in failures:
        print(f"    FAIL  {s['step']}")
    for s in over:
        print(f"    SLOW  {s['step']}: {s['max']:.1f}s vs {s['budget']:.1f}s budget")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(
        {"runs": args.runs, "totals": totals, "steps": summary}, indent=2
    ), encoding="utf-8")
    print(f"\n  written to {args.out}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
