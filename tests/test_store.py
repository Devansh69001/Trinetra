"""Tests for the DuckDB storage layer."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from trinetra.schemas import IngestManifest, QuarantineRecord
from trinetra.store.duckdb_store import SCHEMA_VERSION, Store, open_store, sha256_file

EXPECTED_TABLES = {
    # schema v1 -- ingest and provenance
    "schema_version",
    "observations",
    "transactions",
    "tx_inputs",
    "tx_outputs",
    "ip_geo",
    "ingest_manifest",
    "quarantine",
    "audit_log",
    # schema v2 -- entity resolution, features, alerts
    "address_entity",
    "tx_entity",
    "ip_entity_link",
    "alerts",
    # schema v4 -- case management, analyst feedback, watchlists
    "case_state",
    "case_note",
    "analyst_feedback",
    "watchlist",
    "saved_query",
    # schema v3 -- graph metrics
    "entity_graph",
    # entity_features is absent by design: `featurize` creates it with
    # CREATE OR REPLACE so its shape always matches FEATURE_COLUMNS.
}


@pytest.fixture()
def store(tmp_path) -> Store:
    s = open_store(tmp_path / "test.duckdb")
    yield s
    s.close()


def test_migration_creates_all_tables(store):
    assert set(store.table_counts()) == EXPECTED_TABLES


def test_migration_is_idempotent(store):
    """The installer and `pipeline` both migrate; running twice must be safe."""
    store.migrate()
    store.migrate()
    assert store.schema_version() == SCHEMA_VERSION
    assert store.con.execute("SELECT count(*) FROM schema_version").fetchone()[0] == 1


def test_audit_log_appends(store):
    store.audit("cli", "ingest", target="a.csv", rows=10)
    store.audit("cli", "featurize", target=None)
    rows = store.con.execute("SELECT actor, action FROM audit_log ORDER BY audit_id").fetchall()
    assert rows == [("cli", "ingest"), ("cli", "featurize")]


def test_manifest_roundtrip_and_duplicate_detection(store):
    m = IngestManifest(
        source_file="a.csv",
        sha256="f" * 64,
        size_bytes=1234,
        format="csv",
        mapping="default.yaml",
        ingested_at=datetime.now(UTC),
        rows_total=100,
        rows_accepted=97,
        rows_quarantined=3,
    )
    assert not store.already_ingested(m.sha256)
    store.record_manifest(m)
    assert store.already_ingested(m.sha256)
    assert m.acceptance_rate == pytest.approx(0.97)


def test_quarantine_records_persist(store):
    store.record_quarantine([
        QuarantineRecord(source_file="a.csv", row_number=4, reason="input arity mismatch", raw={"x": 1}),
        QuarantineRecord(source_file="a.csv", row_number=9, reason="malformed txid", raw={}),
    ])
    assert store.table_counts()["quarantine"] == 2
    reasons = [r[0] for r in store.con.execute("SELECT reason FROM quarantine ORDER BY q_id").fetchall()]
    assert reasons == ["input arity mismatch", "malformed txid"]


def test_quarantine_empty_list_is_noop(store):
    store.record_quarantine([])
    assert store.table_counts()["quarantine"] == 0


def test_amounts_keep_satoshi_precision_through_duckdb(store):
    """DECIMAL(18,8) must survive a round-trip without becoming a float.

    A DOUBLE column here would silently reintroduce the very rounding error the
    schema layer works to avoid.
    """
    from decimal import Decimal

    store.con.execute(
        "INSERT INTO tx_outputs (txid, idx, address, amount) VALUES (?, ?, ?, ?)",
        ["a" * 64, 0, "bc1qtest", Decimal("0.00000001")],
    )
    got = store.con.execute("SELECT amount FROM tx_outputs").fetchone()[0]
    assert got == Decimal("0.00000001")
    assert isinstance(got, Decimal)


def test_v4_database_gains_the_alert_typology_columns(tmp_path):
    """A database built before schema v5 must pick up the typology columns
    on its next open, not fail the first time a model writes an alert.

    The v4 database is built from the migration script as it stood before the
    v5 section -- DuckDB will not drop a column from an indexed table, so a
    current database cannot be downgraded to fake one.
    """
    import duckdb

    from trinetra.store.duckdb_store import _MIGRATIONS

    sql = _MIGRATIONS.read_text(encoding="utf-8")
    v4 = sql[: sql.index("-- predicted typology on alerts  (schema version 5)")]
    path = tmp_path / "v4.duckdb"
    con = duckdb.connect(str(path))
    con.execute(v4)
    con.execute("INSERT INTO schema_version VALUES (4, now(), 'v4')")
    con.close()

    with open_store(path) as s:
        assert s.schema_version() == SCHEMA_VERSION
        cols = {r[0] for r in s.con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'alerts'"
        ).fetchall()}
    assert {"typology", "typology_prob"} <= cols


def test_sessions_bucket_time_in_utc_whatever_the_machine(store, tmp_path):
    """Hour and day buckets must not depend on the machine's time zone.

    DuckDB truncates TIMESTAMPTZ in the session zone, which defaulted to the
    machine's: on an IST machine a UTC midnight became hour 5, so features --
    and every metric -- depended on where the pipeline ran.
    """
    ts = "TIMESTAMPTZ '2026-08-14 23:45:00+00'"
    with Store(tmp_path / "fresh.duckdb") as fresh:  # a bare Store, not open_store
        for s in (store, fresh):
            tz, hour, day = s.con.execute(
                f"SELECT current_setting('TimeZone'), hour({ts}), "
                f"strftime(date_trunc('day', {ts}), '%Y-%m-%d')"
            ).fetchone()
            assert (tz, hour, day) == ("UTC", 23, "2026-08-14")


def test_transaction_rolls_back_on_error(store):
    with pytest.raises(RuntimeError), store.transaction() as con:
        con.execute(
            "INSERT INTO tx_inputs (txid, idx, address, amount) VALUES (?, ?, ?, ?)",
            ["b" * 64, 0, "addr", 1],
        )
        raise RuntimeError("boom")
    assert store.table_counts()["tx_inputs"] == 0


def test_sha256_file_is_stable(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"trinetra")
    first = sha256_file(p)
    assert first == sha256_file(p)
    assert len(first) == 64
    p.write_bytes(b"trinetra!")
    assert sha256_file(p) != first


def test_data_dir_override_redirects_everything_a_run_produces(tmp_path, monkeypatch):
    """TRINETRA_DATA_DIR must move outputs, not just the database.

    It used to apply to `db` alone, so a run launched against a scratch tree
    wrote its database there and its *generated dataset* into the repository,
    silently replacing whatever was already present. That destroyed a 500k-row
    dataset twice -- both times during an offline verification run whose entire
    purpose was to be isolated from the working tree.

    Read-only inputs are deliberately excluded: samples, GeoIP and mappings are
    inputs to a run rather than products of it, and a scratch tree should not
    need its own copy of a 400 MB .mmdb.
    """
    import importlib

    import trinetra.config as config

    monkeypatch.setenv("TRINETRA_DATA_DIR", str(tmp_path))
    importlib.reload(config)
    try:
        paths = config.PATHS
        for name in ("db", "generated", "models", "quarantine"):
            produced = getattr(paths, name)
            assert tmp_path in produced.parents or produced.parent == tmp_path, (
                f"{name} escaped the override: {produced}"
            )

        for name in ("samples", "geoip", "mappings"):
            assert tmp_path not in getattr(paths, name).parents, (
                f"{name} is a read-only input and should not be redirected"
            )
    finally:
        monkeypatch.delenv("TRINETRA_DATA_DIR", raising=False)
        importlib.reload(config)


def test_shell_scripts_use_lf_line_endings():
    """A .sh file with CRLF fails on Linux at the shebang.

    `/usr/bin/env: 'bash\r': No such file or directory` -- and install.sh
    shipped that way for most of this project's life, which would have made the
    very first command a judge runs on a clean Ubuntu box fail. It was found
    only when the wheelhouse build was actually executed under WSL.

    .gitattributes now pins these to LF; this asserts the working tree agrees,
    because a developer on Windows can still write CRLF into one by hand.
    """
    from trinetra.config import PATHS

    targets = [PATHS.root / "install.sh", PATHS.root / "Makefile"]
    targets += sorted((PATHS.root / "scripts").glob("*.sh"))

    offenders = [
        p.name for p in targets
        if p.is_file() and b"\r\n" in p.read_bytes()
    ]
    assert not offenders, f"CRLF line endings would break on Linux: {offenders}"
