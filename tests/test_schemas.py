"""Tests for the canonical schema.

The schema is the contract every later layer is written against, so these tests
are deliberately picky about the two things most likely to cause silent damage
much later: decimal precision on amounts, and timezone handling on timestamps.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from trinetra.config import PATHS
from trinetra.schemas import ScriptType, TxObservation, to_btc

VALID = {
    "timestamp": "2025-03-04T09:14:22+00:00",
    "txid": "a" * 64,
    "src_ip": "203.0.113.17",
    "dst_ip": "198.51.100.4",
    "src_port": 51022,
    "dst_port": 8333,
    "input_addresses": ["bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"],
    "input_amounts": ["0.50000000"],
    "output_addresses": ["bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"],
    "output_amounts": ["0.49990000"],
    "fee": "0.00010000",
    "script_type": "p2wpkh",
}


def obs(**overrides) -> TxObservation:
    return TxObservation(**{**VALID, **overrides})


# --------------------------------------------------------------------------- #
# amounts                                                                      #
# --------------------------------------------------------------------------- #


def test_amounts_are_decimal_not_float():
    o = obs()
    assert isinstance(o.input_amounts[0], Decimal)
    assert isinstance(o.fee, Decimal)


def test_float_input_routed_through_str_not_binary():
    """``Decimal(0.1)`` carries binary noise; ``Decimal(str(0.1))`` does not.

    Quantizing to 8 dp happens to hide this for 0.1 specifically, which is why
    the drift test below matters more -- but the conversion path itself must
    still be the string one.
    """
    assert Decimal(0.1) != Decimal("0.1")  # the hazard is real
    assert to_btc(0.1) == Decimal("0.10000000")  # to_btc sidesteps it


def test_decimal_totals_do_not_drift_over_many_inputs():
    """The actual danger: error accumulating across a consolidation.

    Fourteen inputs of 0.1 BTC do not sum to 1.4 in binary float. A
    many-input consolidation is exactly the shape the layering detector cares
    about, so a drifting total would corrupt the feature that matters most.

    Which counts drift depends on the interpreter, which is precisely why this
    class of bug survives casual testing: Python 3.12 made ``sum()`` of floats
    compensated, so seven inputs drift on 3.12 and land exactly on 0.7 on 3.11,
    while ten drift on 3.11 and land on 1.0 on 3.12. Fourteen drift under both,
    and under a plain ``+=`` loop -- which is what hand-written code does.
    """
    naive = 0.0
    for _ in range(14):
        naive += 0.1
    assert naive != 1.4  # float arithmetic drifts...
    assert sum([0.1] * 14) != 1.4  # ...with or without compensated summation

    o = obs(
        input_addresses=[f"addr{i}" for i in range(14)],
        input_amounts=[0.1] * 14,  # floats on the way in
        output_addresses=["bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"],
        output_amounts=["1.39990000"],
    )
    assert o.total_input == Decimal("1.40000000")  # exact on the way out


def test_satoshi_conversion_is_exact():
    assert to_btc(150_000_000, "satoshi") == Decimal("1.50000000")
    assert to_btc(1, "satoshi") == Decimal("0.00000001")
    assert to_btc(2_100_000_000_000_000, "satoshi") == Decimal("21000000.00000000")


def test_amounts_quantized_to_satoshi():
    o = obs(input_amounts=["0.123456789"], output_amounts=["0.12"], output_addresses=["x"])
    assert o.input_amounts[0].as_tuple().exponent == -8


def test_totals_and_balance_error():
    o = obs()
    assert o.total_input == Decimal("0.50000000")
    assert o.total_output == Decimal("0.49990000")
    assert o.balance_error() == Decimal("0")


def test_negative_amount_rejected():
    with pytest.raises(ValidationError, match="negative amount"):
        obs(output_amounts=["-0.5"])


def test_negative_fee_rejected():
    with pytest.raises(ValidationError, match="negative fee"):
        obs(fee="-0.001")


# --------------------------------------------------------------------------- #
# timestamps                                                                   #
# --------------------------------------------------------------------------- #


def test_naive_timestamp_assumed_utc():
    o = obs(timestamp=datetime(2025, 3, 4, 9, 14, 22))
    assert o.timestamp.tzinfo is not None
    assert o.timestamp.utcoffset() == timedelta(0)


def test_offset_timestamp_normalized_to_utc():
    """A +05:30 timestamp must become the same instant expressed in UTC.

    Ordering across mixed-offset sources is what first-relay attribution rests
    on, so this cannot be left to chance.
    """
    ist = timezone(timedelta(hours=5, minutes=30))
    o = obs(timestamp=datetime(2025, 3, 4, 14, 44, 22, tzinfo=ist))
    assert o.timestamp == datetime(2025, 3, 4, 9, 14, 22, tzinfo=UTC)


# --------------------------------------------------------------------------- #
# txid and script type                                                         #
# --------------------------------------------------------------------------- #


def test_txid_lowercased():
    o = obs(txid="A" * 64)
    assert o.txid == "a" * 64


@pytest.mark.parametrize("bad", ["deadbeef", "z" * 64, "", "a" * 63, "a" * 65])
def test_malformed_txid_rejected(bad):
    with pytest.raises(ValidationError):
        obs(txid=bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("p2wpkh", ScriptType.P2WPKH),
        ("P2WPKH", ScriptType.P2WPKH),
        ("witness_v0_keyhash", ScriptType.P2WPKH),
        ("witness_v1_taproot", ScriptType.P2TR),
        ("pubkeyhash", ScriptType.P2PKH),
        ("something-nobody-has-seen", ScriptType.UNKNOWN),
        (None, ScriptType.UNKNOWN),
    ],
)
def test_script_type_coercion(raw, expected):
    assert ScriptType.coerce(raw) is expected


def test_script_enum_has_no_stray_members():
    """Guards against a helper dict in the Enum body becoming a member."""
    assert {m.value for m in ScriptType} == {
        "p2pkh", "p2sh", "p2wpkh", "p2wsh", "p2tr", "unknown"
    }


# --------------------------------------------------------------------------- #
# structural invariants                                                        #
# --------------------------------------------------------------------------- #


def test_input_arity_mismatch_rejected():
    with pytest.raises(ValidationError, match="input arity mismatch"):
        obs(input_addresses=["a", "b"], input_amounts=["1.0"])


def test_output_arity_mismatch_rejected():
    with pytest.raises(ValidationError, match="output arity mismatch"):
        obs(output_addresses=["a", "b"], output_amounts=["1.0"])


def test_no_outputs_rejected():
    with pytest.raises(ValidationError, match="no outputs"):
        obs(output_addresses=[], output_amounts=[])


def test_unknown_field_rejected():
    """extra='forbid' catches a mapping that produces a field nobody consumes."""
    with pytest.raises(ValidationError):
        obs(totally_unexpected="x")


def test_bad_ip_rejected():
    with pytest.raises(ValidationError):
        obs(src_ip="not.an.ip")


@pytest.mark.parametrize("port", [-1, 65536, 99999])
def test_out_of_range_port_rejected(port):
    with pytest.raises(ValidationError):
        obs(src_port=port)


def test_nonstandard_port_accepted():
    """Deviation from 8333 is a feature to model, never a validation error."""
    assert obs(dst_port=18333).dst_port == 18333


# --------------------------------------------------------------------------- #
# coercion helpers                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("packed", ["a|b|c", "a,b,c", "a;b;c"])
def test_delimited_address_cell_split(packed):
    """Flat CSV packs a list into one cell; all three common delimiters work."""
    o = obs(output_addresses=packed, output_amounts=["1.0", "2.0", "3.0"])
    assert o.output_addresses == ["a", "b", "c"]


def test_empty_addresses_give_coinbase():
    o = obs(input_addresses=[], input_amounts=[])
    assert o.is_coinbase
    assert o.n_inputs == 0


def test_raw_extra_defaults_empty_and_accepts_payload():
    assert obs().raw_extra == {}
    o = obs(raw_extra={"sensor": "01", "note": "kept, not dropped"})
    assert o.raw_extra["sensor"] == "01"


# --------------------------------------------------------------------------- #
# fixtures on disk                                                             #
# --------------------------------------------------------------------------- #


def test_sample_json_fixture_all_valid():
    """Every row of the committed canonical fixture must validate."""
    path = PATHS.samples / "observations.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    parsed = [TxObservation(**r) for r in rows]
    assert len(parsed) == 8
    # The same txid appears twice, relayed from two peers -- txid is a
    # blockchain fact, a row is a network observation.
    assert len({p.txid for p in parsed}) == 7
    assert sum(1 for p in parsed if p.is_coinbase) == 1


def test_sample_fixtures_exist():
    for name in (
        "observations.csv",
        "observations.json",
        "observations.xml",
        "observations_alt.json",
        "observations_bad.csv",
    ):
        assert (PATHS.samples / name).is_file(), f"missing fixture {name}"
