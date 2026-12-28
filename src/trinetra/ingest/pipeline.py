"""The ingest pipeline: file in, validated rows in DuckDB out.

Sequence per file:

1. hash it (chain of custody), skip if that exact content was already ingested
2. detect the format and stream records
3. apply the field mapping, then validate against the canonical schema
4. batch accepted rows into DuckDB; send rejects to quarantine with a reason
5. record a manifest row

The split between ``observations`` and ``transactions`` happens here. A record
is a *network observation* of a transaction, and the same txid legitimately
appears many times relayed from different peers. Blockchain facts are written
once per txid; network facts are written per observation. Collapsing the two
would destroy first-relay attribution, which the entire IP-to-wallet
correlation layer is built on.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
from pydantic import ValidationError

from trinetra.config import DEFAULT_MAPPING, PATHS
from trinetra.ingest.detect import detect_format, read_records
from trinetra.ingest.mapping import FieldMapping, MappingError
from trinetra.schemas import IngestManifest, QuarantineRecord, TxObservation
from trinetra.store.duckdb_store import Store, sha256_file

DEFAULT_BATCH_SIZE = 50_000

#: Cap on quarantined rows held in memory before flushing.
_QUARANTINE_FLUSH = 5_000


@dataclass
class IngestStats:
    """Outcome of ingesting one file."""

    source_file: str
    sha256: str = ""
    format: str = ""
    rows_total: int = 0
    rows_accepted: int = 0
    rows_quarantined: int = 0
    transactions_new: int = 0
    skipped_duplicate: bool = False
    reasons: dict[str, int] = field(default_factory=dict)

    @property
    def acceptance_rate(self) -> float:
        return self.rows_accepted / self.rows_total if self.rows_total else 0.0


def _short_reason(exc: Exception) -> str:
    """Condense an exception into a groupable quarantine reason.

    Pydantic messages embed the offending value, which would make every row its
    own unique reason and render the ingest report useless for spotting that,
    say, 4% of a file has an arity mismatch.
    """
    if isinstance(exc, ValidationError):
        parts = []
        for err in exc.errors()[:3]:
            loc = ".".join(str(p) for p in err["loc"]) or "record"
            msg = err["msg"].removeprefix("Value error, ")
            parts.append(f"{loc}: {msg}")
        return "; ".join(parts)
    if isinstance(exc, MappingError):
        return f"mapping: {exc}"
    return f"{type(exc).__name__}: {exc}"


def iter_observations(
    path: Path,
    mapping: FieldMapping,
    fmt: str | None = None,
) -> Iterator[tuple[int, TxObservation | None, dict, Exception | None]]:
    """Stream ``(row_number, observation, raw_record, error)`` for one file.

    Exactly one of ``observation`` / ``error`` is set. Yielding failures rather
    than raising keeps a single malformed row from aborting a million-row
    ingest -- the row goes to quarantine and the file keeps loading.
    """
    for row_number, raw in read_records(path, fmt):
        try:
            kwargs = mapping.apply(raw)
            kwargs["source_file"] = path.name
            yield row_number, TxObservation(**kwargs), raw, None
        except (ValidationError, MappingError, ValueError, TypeError) as exc:
            yield row_number, None, raw, exc


def _flush(store: Store, observations: list[TxObservation]) -> int:
    """Write one batch. Returns the number of newly seen transactions.

    Bulk-loaded through registered Arrow tables rather than ``executemany``.
    DuckDB runs ``executemany`` as one prepared statement per row, and combined
    with ``ON CONFLICT`` against an ART index that turned a 100k-row ingest into
    a multi-minute operation. A single ``INSERT ... SELECT`` over a registered
    Arrow table is the vectorized path and is orders of magnitude faster.

    Amounts travel as strings and are cast to ``DECIMAL(18,8)`` in SQL. Going
    through Arrow's decimal type would work but adds a conversion whose rounding
    behaviour is one more thing to have to trust; a cast in the database is
    explicit and exact.
    """
    if not observations:
        return 0

    obs_table = pa.table(
        {
            "ts": pa.array([o.timestamp for o in observations], pa.timestamp("us", tz="UTC")),
            "txid": pa.array([o.txid for o in observations], pa.string()),
            "src_ip": pa.array([str(o.src_ip) for o in observations], pa.string()),
            "dst_ip": pa.array([str(o.dst_ip) for o in observations], pa.string()),
            "src_port": pa.array([o.src_port for o in observations], pa.int32()),
            "dst_port": pa.array([o.dst_port for o in observations], pa.int32()),
            "source_file": pa.array([o.source_file for o in observations], pa.string()),
            "raw_extra": pa.array(
                [json.dumps(o.raw_extra, default=str) if o.raw_extra else None for o in observations],
                pa.string(),
            ),
        }
    )

    # Blockchain facts, deduplicated within the batch. first_seen is reconciled
    # against any existing row below, since a later batch can contain an
    # earlier sighting of a txid already stored.
    tx_rows: dict[str, tuple] = {}
    input_rows: list[tuple] = []
    output_rows: list[tuple] = []
    for o in observations:
        existing = tx_rows.get(o.txid)
        if existing is not None:
            if o.timestamp < existing[1]:
                tx_rows[o.txid] = (o.txid, o.timestamp, *existing[2:])
            continue
        tx_rows[o.txid] = (
            o.txid,
            o.timestamp,
            o.n_inputs,
            o.n_outputs,
            o.total_input,
            o.total_output,
            o.fee,
            o.script_type.value,
            o.balance_error(),
            o.is_coinbase,
        )
        for idx, (addr, amt) in enumerate(zip(o.input_addresses, o.input_amounts, strict=False)):
            input_rows.append((o.txid, idx, addr, amt))
        for idx, (addr, amt) in enumerate(zip(o.output_addresses, o.output_amounts, strict=False)):
            output_rows.append((o.txid, idx, addr, amt))

    tx_list = list(tx_rows.values())
    tx_table = pa.table(
        {
            "txid": pa.array([r[0] for r in tx_list], pa.string()),
            "first_seen": pa.array([r[1] for r in tx_list], pa.timestamp("us", tz="UTC")),
            "n_inputs": pa.array([r[2] for r in tx_list], pa.int32()),
            "n_outputs": pa.array([r[3] for r in tx_list], pa.int32()),
            "total_input": pa.array([str(r[4]) for r in tx_list], pa.string()),
            "total_output": pa.array([str(r[5]) for r in tx_list], pa.string()),
            "fee": pa.array([str(r[6]) for r in tx_list], pa.string()),
            "script_type": pa.array([r[7] for r in tx_list], pa.string()),
            "balance_error": pa.array([str(r[8]) for r in tx_list], pa.string()),
            "is_coinbase": pa.array([r[9] for r in tx_list], pa.bool_()),
        }
    )

    def _io_table(rows: list[tuple]) -> pa.Table:
        return pa.table(
            {
                "txid": pa.array([r[0] for r in rows], pa.string()),
                "idx": pa.array([r[1] for r in rows], pa.int32()),
                "address": pa.array([r[2] for r in rows], pa.string()),
                "amount": pa.array([str(r[3]) for r in rows], pa.string()),
            }
        )

    with store.transaction() as con:
        con.register("_batch_obs", obs_table)
        con.execute(
            "INSERT INTO observations (ts, txid, src_ip, dst_ip, src_port, dst_port, "
            "source_file, raw_extra) SELECT ts, txid, src_ip, dst_ip, src_port, dst_port, "
            "source_file, raw_extra FROM _batch_obs"
        )

        before = con.execute("SELECT count(*) FROM transactions").fetchone()[0]
        con.register("_batch_tx", tx_table)
        con.execute(
            "INSERT INTO transactions (txid, first_seen, n_inputs, n_outputs, total_input, "
            "total_output, fee, script_type, balance_error, is_coinbase) "
            "SELECT txid, first_seen, n_inputs, n_outputs, "
            "  CAST(total_input AS DECIMAL(18,8)), CAST(total_output AS DECIMAL(18,8)), "
            "  CAST(fee AS DECIMAL(18,8)), script_type, "
            "  CAST(balance_error AS DECIMAL(18,8)), is_coinbase "
            "FROM _batch_tx "
            "ON CONFLICT (txid) DO UPDATE SET "
            "  first_seen = least(transactions.first_seen, excluded.first_seen)"
        )
        after = con.execute("SELECT count(*) FROM transactions").fetchone()[0]

        # Inputs/outputs are immutable per txid, so a repeat sighting adds
        # nothing; DO NOTHING is cheaper than checking first.
        for rows, table_name, reg in (
            (input_rows, "tx_inputs", "_batch_in"),
            (output_rows, "tx_outputs", "_batch_out"),
        ):
            if not rows:
                continue
            con.register(reg, _io_table(rows))
            con.execute(
                f"INSERT INTO {table_name} (txid, idx, address, amount) "
                f"SELECT txid, idx, address, CAST(amount AS DECIMAL(18,8)) FROM {reg} "
                f"ON CONFLICT (txid, idx) DO NOTHING"
            )

    for reg in ("_batch_obs", "_batch_tx", "_batch_in", "_batch_out"):
        # A register that never happened (empty batch) is not an error here.
        with contextlib.suppress(Exception):
            con.unregister(reg)

    return after - before


def ingest_file(
    path: Path,
    store: Store,
    mapping: FieldMapping | None = None,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    allow_duplicate: bool = False,
) -> IngestStats:
    """Ingest one file. Idempotent by content hash unless ``allow_duplicate``."""
    mapping = mapping or FieldMapping.load(DEFAULT_MAPPING)
    stats = IngestStats(source_file=path.name)

    stats.sha256 = sha256_file(path)
    if not allow_duplicate and store.already_ingested(stats.sha256):
        stats.skipped_duplicate = True
        return stats

    stats.format = detect_format(path)

    batch: list[TxObservation] = []
    quarantine: list[QuarantineRecord] = []

    def flush_quarantine() -> None:
        if quarantine:
            store.record_quarantine(quarantine)
            quarantine.clear()

    for row_number, obs, raw, err in iter_observations(path, mapping, stats.format):
        stats.rows_total += 1

        if err is not None:
            reason = _short_reason(err)
            stats.rows_quarantined += 1
            stats.reasons[reason] = stats.reasons.get(reason, 0) + 1
            quarantine.append(
                QuarantineRecord(
                    source_file=path.name,
                    row_number=row_number,
                    reason=reason,
                    raw={k: v for k, v in raw.items()},
                )
            )
            if len(quarantine) >= _QUARANTINE_FLUSH:
                flush_quarantine()
            continue

        assert obs is not None
        batch.append(obs)
        stats.rows_accepted += 1
        if len(batch) >= batch_size:
            stats.transactions_new += _flush(store, batch)
            batch.clear()

    stats.transactions_new += _flush(store, batch)
    flush_quarantine()

    store.record_manifest(
        IngestManifest(
            source_file=str(path),
            sha256=stats.sha256,
            size_bytes=path.stat().st_size,
            format=stats.format,
            mapping=mapping.name,
            ingested_at=datetime.now(UTC),
            rows_total=stats.rows_total,
            rows_accepted=stats.rows_accepted,
            rows_quarantined=stats.rows_quarantined,
        )
    )
    store.audit(
        "cli",
        "ingest",
        target=path.name,
        sha256=stats.sha256,
        rows_total=stats.rows_total,
        rows_accepted=stats.rows_accepted,
        rows_quarantined=stats.rows_quarantined,
        mapping=mapping.name,
    )
    return stats


def ingest_files(
    paths: list[Path],
    store: Store,
    mapping: FieldMapping | None = None,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    allow_duplicate: bool = False,
) -> list[IngestStats]:
    mapping = mapping or FieldMapping.load(DEFAULT_MAPPING)
    return [
        ingest_file(
            p, store, mapping, batch_size=batch_size, allow_duplicate=allow_duplicate
        )
        for p in paths
    ]


def quarantine_dir() -> Path:
    PATHS.quarantine.mkdir(parents=True, exist_ok=True)
    return PATHS.quarantine
