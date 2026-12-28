"""DuckDB storage layer.

DuckDB is a library, not a server. There is no daemon to start, no port to bind,
and nothing that can fail to come up during a live demo -- the entire database
is one file that the Python process opens directly. That is the whole reason it
was chosen over a graph database or Postgres.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from trinetra.config import PATHS
from trinetra.schemas import IngestManifest, QuarantineRecord

SCHEMA_VERSION = 5
_MIGRATIONS = Path(__file__).with_name("migrations.sql")


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    """Hash a file for the chain-of-custody manifest.

    Streamed rather than read whole: source captures are expected to be large,
    and an evaluator may hand over a multi-gigabyte file.
    """
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


class Store:
    """Thin wrapper over a DuckDB connection.

    Deliberately not an ORM. The feature layer is written in SQL because
    aggregating tens of millions of rows into per-entity features is what an
    analytical database is for; pulling that into Python would be slower and
    considerably longer.
    """

    def __init__(self, path: Path | None = None, read_only: bool = False) -> None:
        self.path = path or PATHS.db
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.read_only = read_only
        self._con: duckdb.DuckDBPyConnection | None = None

    # ------------------------------------------------------------------ #
    # connection management                                               #
    # ------------------------------------------------------------------ #

    @property
    def con(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            self._con = duckdb.connect(str(self.path), read_only=self.read_only)
            # Every timestamp is TIMESTAMPTZ, and DuckDB truncates and extracts
            # them -- date_trunc('hour'), hour(), day buckets -- in the session
            # time zone, which defaults to the machine's. On an IST machine the
            # +5:30 offset split hours differently from UTC, so hour-of-day and
            # burst features, and therefore every metric, depended on where the
            # pipeline ran; the dashboard also showed a 14-day capture as 15
            # days. The data is UTC (the generator defines its daily rhythms
            # there), so every session reads it in UTC.
            self._con.execute("SET TimeZone = 'UTC'")
        return self._con

    def close(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Run a unit of work atomically.

        Ingest batches use this so that an exception partway through a file
        cannot leave the database holding half a batch.
        """
        self.con.execute("BEGIN TRANSACTION")
        try:
            yield self.con
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------------ #
    # schema                                                              #
    # ------------------------------------------------------------------ #

    def migrate(self) -> int:
        """Apply the schema. Idempotent -- every statement is IF NOT EXISTS.

        Skipped outright when the database already records the current
        version. That is not an optimisation of a cheap check: DuckDB's
        `CREATE INDEX IF NOT EXISTS` costs seconds on a large table *even when
        the index exists*, and the file carries eight of them. Every CLI verb
        was paying ~7 s to re-verify a schema it had verified last time, which
        made `explain` and `case list` feel broken in a demo.

        The contract this relies on: changing migrations.sql means bumping
        SCHEMA_VERSION. The EXPECTED_TABLES test is what enforces it.
        """
        if self.schema_version() == SCHEMA_VERSION:
            return SCHEMA_VERSION

        self.con.execute(_MIGRATIONS.read_text(encoding="utf-8"))
        already = self.con.execute(
            "SELECT count(*) FROM schema_version WHERE version = ?", [SCHEMA_VERSION]
        ).fetchone()[0]
        if not already:
            self.con.execute(
                "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
                [SCHEMA_VERSION, datetime.now(UTC), "predicted typology on alerts"],
            )
        return SCHEMA_VERSION

    def schema_version(self) -> int | None:
        try:
            row = self.con.execute("SELECT max(version) FROM schema_version").fetchone()
            return row[0] if row else None
        except duckdb.CatalogException:
            return None

    def table_counts(self) -> dict[str, int]:
        """Row count per table -- the quickest sanity check that a stage ran."""
        tables = [
            r[0]
            for r in self.con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' ORDER BY table_name"
            ).fetchall()
        ]
        return {
            t: self.con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables
        }

    # ------------------------------------------------------------------ #
    # provenance                                                          #
    # ------------------------------------------------------------------ #

    def record_manifest(self, manifest: IngestManifest) -> None:
        self.con.execute(
            "INSERT INTO ingest_manifest VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                manifest.source_file,
                manifest.sha256,
                manifest.size_bytes,
                manifest.format,
                manifest.mapping,
                manifest.ingested_at,
                manifest.rows_total,
                manifest.rows_accepted,
                manifest.rows_quarantined,
            ],
        )

    def record_quarantine(self, records: list[QuarantineRecord]) -> None:
        if not records:
            return
        self.con.executemany(
            "INSERT INTO quarantine (source_file, row_number, reason, raw) VALUES (?, ?, ?, ?)",
            [(r.source_file, r.row_number, r.reason, json.dumps(r.raw, default=str)) for r in records],
        )

    def audit(self, actor: str, action: str, target: str | None = None, **detail: Any) -> None:
        """Append to the immutable audit log.

        An investigative tool has to be able to answer "who ran what, against
        which data, and when" months later. Nothing in this codebase updates or
        deletes from this table.
        """
        self.con.execute(
            "INSERT INTO audit_log (ts, actor, action, target, detail) VALUES (?, ?, ?, ?, ?)",
            [datetime.now(UTC), actor, action, target, json.dumps(detail, default=str)],
        )

    def already_ingested(self, sha256: str) -> bool:
        """Has a file with this exact content been ingested before?

        Keyed on content hash rather than filename, so a renamed copy of the
        same capture is still recognized as a duplicate.
        """
        return bool(
            self.con.execute(
                "SELECT count(*) FROM ingest_manifest WHERE sha256 = ?", [sha256]
            ).fetchone()[0]
        )


def open_store(path: Path | None = None, migrate: bool = True) -> Store:
    """Open (and by default migrate) the database."""
    store = Store(path)
    if migrate:
        store.migrate()
    return store
