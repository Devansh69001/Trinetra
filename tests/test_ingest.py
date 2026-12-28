"""Tests for format detection, the three readers, and the ingest pipeline.

The headline test is :func:`test_all_three_formats_produce_identical_records`,
which is a Phase 1 exit-gate requirement: CSV, JSON and XML holding the same
data must converge on identical canonical records.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from trinetra.config import PATHS
from trinetra.ingest import csv_, json_, xml_
from trinetra.ingest.base import UnsupportedFormatError
from trinetra.ingest.detect import detect_format, read_records
from trinetra.ingest.inspect import profile, render_mapping, suggest
from trinetra.ingest.mapping import FieldMapping
from trinetra.ingest.pipeline import ingest_file, iter_observations
from trinetra.schemas import TxObservation
from trinetra.store.duckdb_store import open_store

CANON = PATHS.mappings / "default.yaml"
ALT = PATHS.mappings / "example_alt.yaml"


@pytest.fixture()
def store(tmp_path):
    s = open_store(tmp_path / "ingest.duckdb")
    yield s
    s.close()


@pytest.fixture()
def canon_mapping():
    return FieldMapping.load(CANON)


def core(obs: TxObservation) -> dict:
    """Model fields that must agree across formats and mappings."""
    return {
        k: v for k, v in obs.model_dump().items() if k not in ("raw_extra", "source_file")
    }


# --------------------------------------------------------------------------- #
# format detection                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("observations.csv", "csv"),
        ("observations.json", "json"),
        ("observations.xml", "xml"),
        ("observations_alt.json", "json"),
        ("observations_bad.csv", "csv"),
    ],
)
def test_detect_format(name, expected):
    assert detect_format(PATHS.samples / name) == expected


def test_content_beats_extension(tmp_path):
    """A .json file holding CSV is a trap; the name must not win.

    Trusting the extension here produces a parse failure several layers away
    from the actual cause.
    """
    f = tmp_path / "actually_csv.json"
    f.write_text("a,b\n1,2\n", encoding="utf-8")
    assert detect_format(f) == "csv"


def test_missing_file_rejected(tmp_path):
    with pytest.raises(UnsupportedFormatError):
        detect_format(tmp_path / "nope.csv")


# --------------------------------------------------------------------------- #
# readers                                                                      #
# --------------------------------------------------------------------------- #


def test_csv_reader_row_count():
    rows = list(csv_.read(PATHS.samples / "observations.csv"))
    assert len(rows) == 8
    assert rows[0][0] == 1  # 1-based


def test_csv_sniffs_semicolons(tmp_path):
    f = tmp_path / "semi.csv"
    f.write_text("a;b\n1;2\n", encoding="utf-8")
    assert list(csv_.read(f))[0][1] == {"a": "1", "b": "2"}


def test_csv_strips_bom(tmp_path):
    """Excel exports carry a BOM that would corrupt the first column name."""
    f = tmp_path / "bom.csv"
    f.write_bytes(b"\xef\xbb\xbftxid,fee\nabc,1\n")
    assert "txid" in list(csv_.read(f))[0][1]


def test_json_array_streaming():
    rows = list(json_.read(PATHS.samples / "observations.json"))
    assert len(rows) == 8


def test_json_lines_supported(tmp_path):
    f = tmp_path / "data.jsonl"
    f.write_text('{"a": 1}\n{"a": 2}\n\n{"a": 3}\n', encoding="utf-8")
    assert [r[1]["a"] for r in json_.read(f)] == [1, 2, 3]


def test_json_array_split_across_buffer_boundary(tmp_path, monkeypatch):
    """Objects straddling the read buffer must not break the incremental decoder.

    With a 1 MiB buffer this never triggers on a fixture, so shrink the buffer
    rather than fabricate a huge file.
    """
    monkeypatch.setattr(json_, "_CHUNK", 8)
    f = tmp_path / "big.json"
    f.write_text(json.dumps([{"n": i, "pad": "x" * 20} for i in range(25)]), encoding="utf-8")
    assert [r[1]["n"] for r in json_.read(f)] == list(range(25))


def test_json_single_object(tmp_path):
    f = tmp_path / "one.json"
    f.write_text('{\n  "a": 1,\n  "b": 2\n}\n', encoding="utf-8")
    assert list(json_.read(f))[0][1] == {"a": 1, "b": 2}


def test_xml_reader_row_count():
    rows = list(xml_.read(PATHS.samples / "observations.xml"))
    assert len(rows) == 8


def test_xml_item_wrapper_becomes_list():
    _row, rec = next(iter(xml_.read(PATHS.samples / "observations.xml")))
    assert isinstance(rec["output_addresses"], list)
    assert len(rec["output_addresses"]) == 2


def test_xml_repeated_siblings_become_list(tmp_path):
    f = tmp_path / "sib.xml"
    f.write_text(
        "<root><rec><addr>a</addr><addr>b</addr><fee>1</fee></rec></root>", encoding="utf-8"
    )
    rec = list(xml_.read(f))[0][1]
    assert rec["addr"] == ["a", "b"]
    assert rec["fee"] == "1"


def test_read_records_dispatches(tmp_path):
    assert len(list(read_records(PATHS.samples / "observations.xml"))) == 8


# --------------------------------------------------------------------------- #
# the exit-gate test                                                           #
# --------------------------------------------------------------------------- #


def test_all_three_formats_produce_identical_records(canon_mapping):
    """CSV, JSON and XML of the same data must converge exactly.

    Phase 1 exit-gate requirement. A divergence here means one reader is
    silently reshaping data, which would surface much later as an unexplainable
    difference in model scores between source formats.
    """
    parsed = {}
    for name in ("observations.csv", "observations.json", "observations.xml"):
        obs = [
            TxObservation(**canon_mapping.apply(rec))
            for _row, rec in read_records(PATHS.samples / name)
        ]
        parsed[name] = obs

    counts = {name: len(obs) for name, obs in parsed.items()}
    assert set(counts.values()) == {8}, counts

    reference = [core(o) for o in parsed["observations.csv"]]
    for name, obs in parsed.items():
        assert [core(o) for o in obs] == reference, f"{name} diverged"

    txids = {name: {o.txid for o in obs} for name, obs in parsed.items()}
    assert len(set(map(frozenset, txids.values()))) == 1


def test_hostile_schema_matches_canonical(canon_mapping):
    """A renamed, re-nested, satoshi/epoch variant -- via YAML only."""
    alt_mapping = FieldMapping.load(ALT)
    canon = [
        TxObservation(**canon_mapping.apply(r))
        for _n, r in read_records(PATHS.samples / "observations.json")
    ]
    alt = [
        TxObservation(**alt_mapping.apply(r))
        for _n, r in read_records(PATHS.samples / "observations_alt.json")
    ]
    assert [core(o) for o in canon] == [core(o) for o in alt]


# --------------------------------------------------------------------------- #
# pipeline                                                                     #
# --------------------------------------------------------------------------- #


def test_ingest_populates_tables(store, canon_mapping):
    stats = ingest_file(PATHS.samples / "observations.csv", store, canon_mapping)
    assert (stats.rows_total, stats.rows_accepted, stats.rows_quarantined) == (8, 8, 0)

    counts = store.table_counts()
    assert counts["observations"] == 8
    # Eight observations but seven transactions: one txid was relayed twice.
    assert counts["transactions"] == 7
    assert counts["tx_inputs"] == 8
    assert counts["tx_outputs"] == 13


def test_txid_is_not_unique_across_observations(store, canon_mapping):
    """The observation/transaction split is the basis of first-relay attribution."""
    ingest_file(PATHS.samples / "observations.csv", store, canon_mapping)
    dupes = store.con.execute(
        "SELECT txid, count(*) c FROM observations GROUP BY txid HAVING c > 1"
    ).fetchall()
    assert len(dupes) == 1 and dupes[0][1] == 2

    txid = dupes[0][0]
    first_seen, n_obs = store.con.execute(
        "SELECT t.first_seen, count(*) FROM transactions t JOIN observations o USING (txid) "
        "WHERE t.txid = ? GROUP BY t.first_seen",
        [txid],
    ).fetchone()
    earliest = store.con.execute(
        "SELECT min(ts) FROM observations WHERE txid = ?", [txid]
    ).fetchone()[0]
    assert n_obs == 2
    assert first_seen == earliest  # anchored to the earliest sighting


def test_same_data_three_formats_one_transaction_set(store, canon_mapping):
    for name in ("observations.csv", "observations.json", "observations.xml"):
        ingest_file(PATHS.samples / name, store, canon_mapping, allow_duplicate=True)
    counts = store.table_counts()
    assert counts["observations"] == 24  # network facts accumulate
    assert counts["transactions"] == 7  # blockchain facts do not


def test_duplicate_file_skipped_by_content_hash(store, canon_mapping):
    first = ingest_file(PATHS.samples / "observations.csv", store, canon_mapping)
    second = ingest_file(PATHS.samples / "observations.csv", store, canon_mapping)
    assert not first.skipped_duplicate
    assert second.skipped_duplicate
    assert store.table_counts()["observations"] == 8


def test_bad_rows_quarantined_with_reasons(store, canon_mapping):
    stats = ingest_file(PATHS.samples / "observations_bad.csv", store, canon_mapping)
    assert stats.rows_total == 5
    assert stats.rows_accepted == 0
    assert stats.rows_quarantined == 5
    # Five different defects must give five distinct, groupable reasons.
    assert len(stats.reasons) == 5
    joined = " | ".join(stats.reasons).lower()
    for fragment in ("arity", "64 characters", "no outputs", "negative", "ip"):
        assert fragment in joined


def test_one_bad_row_does_not_abort_the_file(store, canon_mapping, tmp_path):
    """A million-row ingest must survive a single malformed record."""
    good = (PATHS.samples / "observations.csv").read_text(encoding="utf-8").splitlines()
    mixed = tmp_path / "mixed.csv"
    mixed.write_text(
        "\n".join([good[0], good[1], "2025-03-04T09:00:00+00:00,bad,,,,,,,,,,", *good[2:]]) + "\n",
        encoding="utf-8",
    )
    stats = ingest_file(mixed, store, canon_mapping)
    assert stats.rows_accepted == 8
    assert stats.rows_quarantined == 1


def test_manifest_and_audit_recorded(store, canon_mapping):
    stats = ingest_file(PATHS.samples / "observations.csv", store, canon_mapping)
    row = store.con.execute(
        "SELECT sha256, format, mapping, rows_accepted FROM ingest_manifest"
    ).fetchone()
    assert row == (stats.sha256, "csv", "default.yaml", 8)
    assert store.con.execute(
        "SELECT count(*) FROM audit_log WHERE action = 'ingest'"
    ).fetchone()[0] == 1


def test_amounts_survive_as_decimal(store, canon_mapping):
    ingest_file(PATHS.samples / "observations.csv", store, canon_mapping)
    total = store.con.execute("SELECT sum(amount) FROM tx_outputs").fetchone()[0]
    assert isinstance(total, Decimal)
    # 13 outputs summed exactly; a float column would drift here.
    assert total == Decimal("16.53800000")


def test_iter_observations_reports_errors_without_raising(canon_mapping):
    results = list(iter_observations(PATHS.samples / "observations_bad.csv", canon_mapping))
    assert len(results) == 5
    assert all(obs is None and err is not None for _n, obs, _raw, err in results)


# --------------------------------------------------------------------------- #
# inspect                                                                      #
# --------------------------------------------------------------------------- #


def test_inspect_matches_all_fields_on_flat_csv():
    fmt, profiles = profile(PATHS.samples / "observations.csv")
    assert fmt == "csv"
    assert len(suggest(profiles)) == 12


def test_inspect_matches_all_fields_on_nested_json():
    _fmt, profiles = profile(PATHS.samples / "observations_alt.json")
    s = suggest(profiles)
    assert len(s) == 12
    # Regression: an always-empty `inputs: []` (coinbase) used to exact-match
    # and outrank the real nested path, sending it to raw_extra.
    assert s["input_addresses"].path == "inputs[].addr"
    assert s["input_amounts"].path == "inputs[].value_sat"


def test_inspect_infers_units_and_epoch():
    _fmt, profiles = profile(PATHS.samples / "observations_alt.json")
    s = suggest(profiles)
    assert s["timestamp"].looks_like_epoch()
    assert s["fee"].looks_like_satoshi()
    assert not suggest(profile(PATHS.samples / "observations.csv")[1])["fee"].looks_like_satoshi()


def test_generated_mapping_reproduces_canonical_records(tmp_path, canon_mapping):
    """The draft mapping must actually work, used verbatim.

    This is what makes `inspect` a real answer to an unfamiliar dataset rather
    than a pretty report.
    """
    src = PATHS.samples / "observations_alt.json"
    fmt, profiles = profile(src)
    draft = tmp_path / "auto.yaml"
    draft.write_text(render_mapping(src, fmt, profiles, suggest(profiles)), encoding="utf-8")

    auto = FieldMapping.load(draft)
    generated = [TxObservation(**auto.apply(r)) for _n, r in read_records(src)]
    expected = [
        TxObservation(**canon_mapping.apply(r))
        for _n, r in read_records(PATHS.samples / "observations.json")
    ]
    assert [core(o) for o in generated] == [core(o) for o in expected]
