"""Demo environment for the SIH recording -- separate from development data.

The recording clicks things that write to the database (triage state, notes),
and a rehearsal should never leave marks on the development database or on the
next take. So the demo runs on a *copy* in ``data/demo/``, which ``reset``
recreates in seconds. Nothing here changes how the application works: it is
the ordinary ``trinetra serve`` pointed at another data directory through
``TRINETRA_DATA_DIR``, the same mechanism the tests use.

Usage (from the repository root, with the project venv):

    python scripts/demo/demo.py reset    # fresh copy of the canonical data
    python scripts/demo/demo.py check    # pre-flight: everything the take needs
    python scripts/demo/demo.py serve    # dashboard on http://127.0.0.1:8020

The canonical data is whatever ``trinetra pipeline --rows 500000 --seed 42
--reset`` produced in ``data/``. It is deterministic, so every copy -- and every
rebuild -- shows the same alerts, the same ranks and the same numbers.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE_DB = ROOT / "data" / "trinetra.duckdb"
SOURCE_MODELS = ROOT / "models"
DEMO_DIR = ROOT / "data" / "demo"
EVAL_ARTIFACT = ROOT / "docs" / "ppt-assets" / "eval-final.json"

#: The alert the video is built around: a ransomware collection point -- 33
#: per-victim addresses swept by one consolidation. Deterministic under seed
#: 42; `check` fails loudly if a rebuild ever moves it.
DEMO_ENTITY = "C000219"

DEFAULT_PORT = 8020


def reset() -> int:
    if not SOURCE_DB.is_file():
        print(f"no canonical database at {SOURCE_DB}")
        print("build it first:  trinetra pipeline --rows 500000 --seed 42 --reset")
        return 1
    if DEMO_DIR.exists():
        shutil.rmtree(DEMO_DIR)
    (DEMO_DIR / "models").mkdir(parents=True)
    shutil.copy2(SOURCE_DB, DEMO_DIR / "trinetra.duckdb")
    wal = SOURCE_DB.with_suffix(".duckdb.wal")
    if wal.is_file():
        shutil.copy2(wal, DEMO_DIR / wal.name)
    for f in SOURCE_MODELS.glob("*.json"):
        shutil.copy2(f, DEMO_DIR / "models" / f.name)
    size = (DEMO_DIR / "trinetra.duckdb").stat().st_size / 1e6
    print(f"demo data reset: {DEMO_DIR}  ({size:.0f} MB database, "
          f"{len(list((DEMO_DIR / 'models').glob('*.json')))} model files)")
    return 0


def check() -> int:
    import duckdb

    failures: list[str] = []

    def need(ok: bool, what: str) -> None:
        print(f"  [{'ok' if ok else 'FAIL'}] {what}")
        if not ok:
            failures.append(what)

    db = DEMO_DIR / "trinetra.duckdb"
    need(db.is_file(), f"demo database at {db}  (run: demo.py reset)")
    need((DEMO_DIR / "models" / "manifest.json").is_file(), "model manifest copied")
    need(EVAL_ARTIFACT.is_file(), "evaluation artifact for the Model metrics view")
    need((ROOT / "frontend" / "dist" / "index.html").is_file(), "built dashboard")
    need((ROOT / "data" / "samples" / "observations_alt.json").is_file(),
         "sample file for the `trinetra inspect` shot")
    if not db.is_file():
        return 1

    con = duckdb.connect(str(db), read_only=True)
    try:
        n_alerts, model = con.execute(
            "SELECT count(*), any_value(model) FROM alerts").fetchone()
        need(n_alerts == 200, f"alert queue holds 200 alerts (has {n_alerts})")
        need(model == "fused_v1", f"active model is fused_v1 (is {model})")
        row = con.execute(
            "SELECT rank, risk_score, typology, typology_prob FROM alerts WHERE entity_id = ?",
            [DEMO_ENTITY]).fetchone()
        need(row is not None, f"demo entity {DEMO_ENTITY} is in the alert queue")
        if row:
            rank, risk, typology, prob = row
            need(typology == "ransomware_collection",
                 f"{DEMO_ENTITY} resembles ransomware collection (resembles {typology})")
            print(f"       rank #{rank}, risk {risk:.1f}, p {prob:.2f}")
        touched = con.execute("SELECT count(*) FROM case_state").fetchone()[0]
        need(touched == 0, f"no triage state left from a rehearsal ({touched} cases touched)")
    finally:
        con.close()

    print("")
    print("READY" if not failures else f"{len(failures)} problem(s) -- fix before recording")
    return 1 if failures else 0


def serve(port: int = DEFAULT_PORT) -> int:
    if not (DEMO_DIR / "trinetra.duckdb").is_file():
        print("no demo data -- run: demo.py reset")
        return 1
    env = dict(os.environ, TRINETRA_DATA_DIR=str(DEMO_DIR))
    print(f"serving the demo copy on http://127.0.0.1:{port}/app/  (Ctrl+C to stop)")
    return subprocess.call(
        [sys.executable, "-m", "trinetra.cli", "serve", "--port", str(port)],
        cwd=ROOT, env=env,
    )


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in {"reset", "check", "serve"}:
        print(__doc__)
        return 2
    if argv[0] == "serve":
        return serve(int(argv[1]) if len(argv) > 1 else DEFAULT_PORT)
    return {"reset": reset, "check": check}[argv[0]]()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
