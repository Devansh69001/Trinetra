"""Tests for the YAML field-mapping layer.

The mapping layer is what lets an unfamiliar dataset be absorbed by writing a
config file instead of editing parsers. Its correctness is therefore load
bearing for the whole "adaptability" claim, and the equivalence test at the
bottom is the one that would actually save a day at evaluation.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from trinetra.config import PATHS
from trinetra.ingest.mapping import FieldMapping, MappingError, _leaf_items
from trinetra.schemas import TxObservation

DEFAULT_MAPPING = PATHS.mappings / "default.yaml"
ALT_MAPPING = PATHS.mappings / "example_alt.yaml"


def build(fields: dict, **top) -> FieldMapping:
    return FieldMapping.from_dict({"version": 1, "fields": fields, **top}, name="test.yaml")


# --------------------------------------------------------------------------- #
# loading and validation                                                       #
# --------------------------------------------------------------------------- #


def test_shipped_mappings_load():
    for path in (DEFAULT_MAPPING, ALT_MAPPING):
        m = FieldMapping.load(path)
        assert len(m.specs) == 12
        assert m.unmapped == "keep"


def test_shorthand_string_form():
    """`txid: tx_hash` should mean the same as `{from: tx_hash}`."""
    m = build({"txid": "tx_hash"})
    assert m.apply({"tx_hash": "abc"})["txid"] == "abc"


def test_missing_from_rejected():
    with pytest.raises(MappingError, match="missing 'from'"):
        build({"txid": {"type": "str"}})


def test_no_fields_section_rejected():
    with pytest.raises(MappingError, match="no 'fields'"):
        FieldMapping.from_dict({"version": 1}, name="x.yaml")


def test_bad_unmapped_value_rejected():
    with pytest.raises(MappingError, match="'keep' or 'drop'"):
        build({"txid": "t"}, unmapped="maybe")


def test_missing_file_rejected():
    with pytest.raises(MappingError, match="not found"):
        FieldMapping.load(PATHS.mappings / "does_not_exist.yaml")


# --------------------------------------------------------------------------- #
# path resolution                                                              #
# --------------------------------------------------------------------------- #


def test_dotted_path():
    m = build({"txid": {"from": "meta.inner.id"}})
    assert m.apply({"meta": {"inner": {"id": "x"}}})["txid"] == "x"


def test_list_walk_path():
    m = build({"input_addresses": {"from": "inputs[].addr", "type": "list"}})
    got = m.apply({"inputs": [{"addr": "a"}, {"addr": "b"}]})
    assert got["input_addresses"] == ["a", "b"]


def test_missing_path_is_absent_not_an_error():
    """Absence is the schema's business, not the mapping's.

    Pydantic produces a far better message for a missing required field than
    this layer could, so the mapping simply omits it.
    """
    m = build({"txid": {"from": "nope.not.here"}})
    assert "txid" not in m.apply({"other": 1})


def test_default_applied_when_absent():
    m = build({"dst_port": {"from": "dport", "type": "int", "default": 8333}})
    assert m.apply({})["dst_port"] == 8333
    assert m.apply({"dport": 18333})["dst_port"] == 18333


# --------------------------------------------------------------------------- #
# coercion                                                                     #
# --------------------------------------------------------------------------- #


def test_satoshi_unit_conversion():
    m = build({"fee": {"from": "fee_sat", "type": "decimal", "unit": "satoshi"}})
    assert m.apply({"fee_sat": 25000})["fee"] == Decimal("0.00025000")


def test_list_decimal_with_satoshi_unit():
    m = build({"input_amounts": {"from": "inputs[].v", "type": "list[decimal]", "unit": "satoshi"}})
    got = m.apply({"inputs": [{"v": 50000000}, {"v": 1}]})
    assert got["input_amounts"] == [Decimal("0.50000000"), Decimal("0.00000001")]


def test_epoch_seconds_becomes_utc_datetime():
    m = build({"timestamp": {"from": "ts", "type": "datetime", "format": "epoch_seconds"}})
    got = m.apply({"ts": 1741079662})["timestamp"]
    assert got == datetime(2025, 3, 4, 9, 14, 22, tzinfo=UTC)


def test_iso_with_trailing_z():
    m = build({"timestamp": {"from": "ts", "type": "datetime"}})
    assert m.apply({"ts": "2025-03-04T09:14:22Z"})["timestamp"].tzinfo is not None


def test_non_utc_naive_timestamp_rejected_explicitly():
    """Better to fail loudly than to guess an offset and corrupt every
    temporal feature and the first-relay ordering downstream."""
    m = build({"timestamp": {"from": "ts", "type": "datetime", "tz": "Asia/Kolkata"}})
    with pytest.raises(MappingError, match="not supported"):
        m.apply({"ts": "2025-03-04T09:14:22"})


def test_explicit_delimiter_used_exclusively():
    m = build({"output_addresses": {"from": "outs", "type": "list", "delimiter": "|"}})
    # A comma inside a value must survive when the delimiter is declared as "|".
    assert m.apply({"outs": "a,b|c"})["output_addresses"] == ["a,b", "c"]


@pytest.mark.parametrize("packed", ["a|b|c", "a,b,c", "a;b;c"])
def test_delimiter_sniffed_when_unspecified(packed):
    m = build({"output_addresses": {"from": "outs", "type": "list"}})
    assert m.apply({"outs": packed})["output_addresses"] == ["a", "b", "c"]


def test_enum_map_normalizes_vendor_vocabulary():
    m = build({"script_type": {"from": "kind", "enum_map": {"weird_vendor_name": "p2tr"}}})
    assert m.apply({"kind": "WEIRD_VENDOR_NAME"})["script_type"] == "p2tr"
    # Unknown values pass through for ScriptType.coerce to handle.
    assert m.apply({"kind": "p2pkh"})["script_type"] == "p2pkh"


def test_uncoercible_value_names_the_field():
    m = build({"src_port": {"from": "p", "type": "int"}})
    with pytest.raises(MappingError, match="src_port"):
        m.apply({"p": "not-a-number"})


# --------------------------------------------------------------------------- #
# unmapped passthrough                                                         #
# --------------------------------------------------------------------------- #


def test_top_level_unmapped_kept():
    m = build({"txid": "tx"})
    assert m.apply({"tx": "a", "sensor": "01"})["raw_extra"] == {"sensor": "01"}


def test_unmapped_sibling_of_nested_field_kept():
    """Regression: unmapped detection must work at leaf level.

    An earlier version compared top-level keys only, so mapping `meta.seen_at`
    marked the whole `meta` object consumed and silently dropped `meta.capture`
    -- contradicting the guarantee that `unmapped: keep` makes.
    """
    m = build({"timestamp": {"from": "meta.seen_at", "type": "datetime", "format": "epoch_seconds"}})
    got = m.apply({"meta": {"seen_at": 1741079662, "capture": "sensor-01"}})
    assert got["raw_extra"] == {"meta.capture": "sensor-01"}


def test_unmapped_field_inside_consumed_list_kept():
    m = build({"input_addresses": {"from": "inputs[].addr", "type": "list"}})
    got = m.apply({"inputs": [{"addr": "a", "prevout_n": 3}, {"addr": "b", "prevout_n": 7}]})
    assert got["raw_extra"] == {"inputs[].prevout_n": [3, 7]}


def test_unmapped_drop_mode():
    m = build({"txid": "tx"}, unmapped="drop")
    assert "raw_extra" not in m.apply({"tx": "a", "sensor": "01"})


def test_leaf_items_flattening():
    got = dict(_leaf_items({"a": 1, "b": {"c": 2}, "d": [{"e": 3}, {"e": 4}], "f": [1, 2]}))
    assert got == {"a": 1, "b.c": 2, "d[].e": [3, 4], "f": [1, 2]}


# --------------------------------------------------------------------------- #
# the test that matters                                                        #
# --------------------------------------------------------------------------- #


def test_hostile_schema_produces_identical_records():
    """Two mappings, two wildly different source layouts, identical output.

    observations_alt.json renames every key, nests peer/meta objects, uses
    integer satoshis and epoch seconds, and speaks Bitcoin Core's script
    vocabulary. Ingesting it must reproduce the canonical records exactly --
    with no code changes, only a different YAML file.
    """
    canon_map = FieldMapping.load(DEFAULT_MAPPING)
    alt_map = FieldMapping.load(ALT_MAPPING)

    canon_rows = json.loads((PATHS.samples / "observations.json").read_text(encoding="utf-8"))
    alt_rows = json.loads((PATHS.samples / "observations_alt.json").read_text(encoding="utf-8"))

    canon = [TxObservation(**canon_map.apply(r)) for r in canon_rows]
    alt = [TxObservation(**alt_map.apply(r)) for r in alt_rows]

    assert len(canon) == len(alt) == 8

    for a, b in zip(canon, alt, strict=False):
        da = {k: v for k, v in a.model_dump().items() if k != "raw_extra"}
        db = {k: v for k, v in b.model_dump().items() if k != "raw_extra"}
        assert da == db

    # The alt source carries provenance the canonical one lacks; it must be
    # preserved rather than dropped.
    assert alt[0].raw_extra == {"meta.capture": "sensor-01"}
