"""Emit the committed test fixtures in data/samples/.

All four files are generated from the single SAMPLE literal below so that the
canonical CSV, JSON and XML are provably the same data. Hand-transcribing them
would eventually let a discrepancy creep in, and the parser-equivalence test
would then be asserting something false.

These fixtures are independent of datagen/ on purpose: they must be able to
catch a bug in the generator rather than inherit it.

Run:  python scripts/make_samples.py
"""

from __future__ import annotations

import csv
import json
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "samples"


def _txid(n: int) -> str:
    """Deterministic, well-formed 64-hex txid."""
    return f"{n:04x}" * 16


# Eight observations chosen to exercise the cases that break naive parsers.
SAMPLE: list[dict] = [
    # 1. Ordinary payment: one input, a payment output plus a change output.
    {
        "timestamp": "2025-03-04T09:14:22+00:00",
        "txid": _txid(1),
        "src_ip": "203.0.113.17",
        "dst_ip": "198.51.100.4",
        "src_port": 51022,
        "dst_port": 8333,
        "input_addresses": ["bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"],
        "input_amounts": ["0.50000000"],
        "output_addresses": [
            "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4",
            "bc1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qccfmv3",
        ],
        "output_amounts": ["0.12000000", "0.37990000"],
        "fee": "0.00010000",
        "script_type": "p2wpkh",
    },
    # 2. The SAME transaction seen relayed from a different peer 3 seconds later.
    #    txid is deliberately not unique across rows -- first-relay attribution
    #    depends on exactly this.
    {
        "timestamp": "2025-03-04T09:14:25+00:00",
        "txid": _txid(1),
        "src_ip": "192.0.2.88",
        "dst_ip": "198.51.100.4",
        "src_port": 8333,
        "dst_port": 8333,
        "input_addresses": ["bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"],
        "input_amounts": ["0.50000000"],
        "output_addresses": [
            "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4",
            "bc1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3qccfmv3",
        ],
        "output_amounts": ["0.12000000", "0.37990000"],
        "fee": "0.00010000",
        "script_type": "p2wpkh",
    },
    # 3. Consolidation: three inputs into one output. Feeds common-input-ownership.
    {
        "timestamp": "2025-03-04T11:02:47+00:00",
        "txid": _txid(2),
        "src_ip": "203.0.113.201",
        "dst_ip": "198.51.100.4",
        "src_port": 49771,
        "dst_port": 8333,
        "input_addresses": [
            "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa",
            "1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2",
            "1FeexV6bAHb8ybZjqQMjJrcCrHGW9sb6uF",
        ],
        "input_amounts": ["1.20000000", "0.85000000", "2.05000000"],
        "output_addresses": ["3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLy"],
        "output_amounts": ["4.09950000"],
        "fee": "0.00050000",
        "script_type": "p2pkh",
    },
    # 4. Coinbase: no inputs. Must be excluded from CIOH clustering.
    {
        "timestamp": "2025-03-04T11:30:00+00:00",
        "txid": _txid(3),
        "src_ip": "198.51.100.77",
        "dst_ip": "198.51.100.4",
        "src_port": 8333,
        "dst_port": 8333,
        "input_addresses": [],
        "input_amounts": [],
        "output_addresses": ["bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh"],
        "output_amounts": ["3.12500000"],
        "fee": "0.00000000",
        "script_type": "p2wpkh",
    },
    # 5. Non-standard destination port -- a modelled network feature.
    {
        "timestamp": "2025-03-04T13:45:10+00:00",
        "txid": _txid(4),
        "src_ip": "203.0.113.55",
        "dst_ip": "198.51.100.4",
        "src_port": 40221,
        "dst_port": 18333,
        "input_addresses": ["bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh"],
        "input_amounts": ["3.12500000"],
        "output_addresses": ["bc1q9d4ywgfnd8h43da5tpcxcn6ajv590cg6d3tg6axemvljvt2k76zs50tv4q"],
        "output_amounts": ["3.12480000"],
        "fee": "0.00020000",
        "script_type": "p2wsh",
    },
    # 6. Taproot, expressed in Bitcoin Core's RPC vocabulary rather than "p2tr".
    #    ScriptType.coerce must normalize it without a mapping entry.
    {
        "timestamp": "2025-03-04T15:20:33+00:00",
        "txid": _txid(5),
        "src_ip": "192.0.2.150",
        "dst_ip": "198.51.100.4",
        "src_port": 55310,
        "dst_port": 8333,
        "input_addresses": ["bc1p5cyxnuxmeuwuvkwfem96l5m68fd2ck37usz5h0"],
        "input_amounts": ["0.75000000"],
        "output_addresses": ["bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqzk5jj0"],
        "output_amounts": ["0.74985000"],
        "fee": "0.00015000",
        "script_type": "witness_v1_taproot",
    },
    # 7. Fan-out: one input split across five fresh addresses (layering shape).
    {
        "timestamp": "2025-03-04T16:05:02+00:00",
        "txid": _txid(6),
        "src_ip": "203.0.113.240",
        "dst_ip": "198.51.100.4",
        "src_port": 33445,
        "dst_port": 8333,
        "input_addresses": ["3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLy"],
        "input_amounts": ["4.09950000"],
        "output_addresses": [
            "bc1q0sqzfp3zj42u0perxr6jahhu4y03uw4dypk6hd",
            "bc1qhx8v0kxlp2ejlxr8lqvycqfd3nyxm7c2sq0m4h",
            "bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h",
            "bc1qw3jvz9x8ktm5ct2g0dfy0vs0dqzk8tqzr7wnem",
            "bc1qc7slrfxkknqcq2jevvvkdgvrt8080852dfjewde450xdlk4ugp7szw5tk9",
        ],
        "output_amounts": ["0.81000000", "0.81000000", "0.81000000", "0.81000000", "0.84920000"],
        "fee": "0.00030000",
        "script_type": "p2wpkh",
    },
    # 8. Legacy base58 with an uppercase script vocabulary.
    {
        "timestamp": "2025-03-04T18:55:41+00:00",
        "txid": _txid(7),
        "src_ip": "192.0.2.33",
        "dst_ip": "198.51.100.4",
        "src_port": 61200,
        "dst_port": 8333,
        "input_addresses": ["1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2"],
        "input_amounts": ["0.85000000"],
        "output_addresses": ["1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "1FeexV6bAHb8ybZjqQMjJrcCrHGW9sb6uF"],
        "output_amounts": ["0.40000000", "0.44975000"],
        "fee": "0.00025000",
        "script_type": "P2PKH",
    },
]

LIST_FIELDS = ("input_addresses", "output_addresses", "input_amounts", "output_amounts")
COLUMNS = [
    "timestamp", "txid", "src_ip", "dst_ip", "src_port", "dst_port",
    "input_addresses", "input_amounts", "output_addresses", "output_amounts",
    "fee", "script_type",
]


def write_csv(path: Path) -> None:
    """Flat CSV: lists collapse into pipe-delimited cells."""
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        for rec in SAMPLE:
            row = dict(rec)
            for f in LIST_FIELDS:
                row[f] = "|".join(row[f])
            w.writerow(row)


def write_json(path: Path) -> None:
    """JSON: real lists, ISO timestamps, BTC decimals as strings."""
    path.write_text(json.dumps(SAMPLE, indent=2), encoding="utf-8")


def write_xml(path: Path) -> None:
    """XML: repeated child elements rather than delimited text."""
    root = ET.Element("observations")
    for rec in SAMPLE:
        obs = ET.SubElement(root, "observation")
        for key in COLUMNS:
            val = rec[key]
            if key in LIST_FIELDS:
                container = ET.SubElement(obs, key)
                for item in val:
                    ET.SubElement(container, "item").text = str(item)
            else:
                ET.SubElement(obs, key).text = str(val)
    ET.indent(root, space="  ")
    path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))


def write_alt_json(path: Path) -> None:
    """The same data under a hostile schema.

    Renamed keys, nested peer/meta objects, integer satoshis, epoch-second
    timestamps, and Core's script vocabulary. Ingesting this through
    example_alt.yaml must reproduce the canonical records exactly.
    """
    def sats(btc: str) -> int:
        # Decimal string -> integer satoshis without touching float.
        whole, _, frac = btc.partition(".")
        return int(whole) * 100_000_000 + int(frac.ljust(8, "0")[:8])

    core_vocab = {
        "p2pkh": "pubkeyhash",
        "p2sh": "scripthash",
        "p2wpkh": "witness_v0_keyhash",
        "p2wsh": "witness_v0_scripthash",
        "p2tr": "witness_v1_taproot",
        "witness_v1_taproot": "witness_v1_taproot",
    }

    out = []
    for rec in SAMPLE:
        ts = datetime.fromisoformat(rec["timestamp"]).astimezone(UTC)
        out.append({
            "tx_hash": rec["txid"],
            "meta": {"seen_at": int(ts.timestamp()), "capture": "sensor-01"},
            "peer": {
                "remote_addr": rec["src_ip"],
                "local_addr": rec["dst_ip"],
                "remote_port": rec["src_port"],
                "local_port": rec["dst_port"],
            },
            "inputs": [
                {"addr": a, "value_sat": sats(v)}
                for a, v in zip(rec["input_addresses"], rec["input_amounts"], strict=False)
            ],
            "outputs": [
                {"addr": a, "value_sat": sats(v)}
                for a, v in zip(rec["output_addresses"], rec["output_amounts"], strict=False)
            ],
            "fee_sat": sats(rec["fee"]),
            "spk_kind": core_vocab.get(rec["script_type"].lower(), rec["script_type"].lower()),
        })
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")


def write_bad_csv(path: Path) -> None:
    """Rows that must be quarantined, each for a different documented reason.

    Kept in a separate file so the equivalence fixtures stay clean.
    """
    rows = [
        # arity mismatch: two output addresses, one amount
        ["2025-03-04T09:00:00+00:00", _txid(90), "203.0.113.1", "198.51.100.4", "8333", "8333",
         "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "1.00000000",
         "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4|1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa",
         "0.50000000", "0.00010000", "p2wpkh"],
        # malformed txid (too short)
        ["2025-03-04T09:01:00+00:00", "deadbeef", "203.0.113.2", "198.51.100.4", "8333", "8333",
         "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "1.00000000",
         "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "0.99990000", "0.00010000", "p2wpkh"],
        # no outputs at all
        ["2025-03-04T09:02:00+00:00", _txid(92), "203.0.113.3", "198.51.100.4", "8333", "8333",
         "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "1.00000000", "", "", "0.00010000", "p2wpkh"],
        # negative amount
        ["2025-03-04T09:03:00+00:00", _txid(93), "203.0.113.4", "198.51.100.4", "8333", "8333",
         "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "1.00000000",
         "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "-0.50000000", "0.00010000", "p2wpkh"],
        # unparseable IP
        ["2025-03-04T09:04:00+00:00", _txid(94), "not.an.ip", "198.51.100.4", "8333", "8333",
         "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "1.00000000",
         "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "0.99990000", "0.00010000", "p2wpkh"],
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        w.writerows(rows)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUT / "observations.csv")
    write_json(OUT / "observations.json")
    write_xml(OUT / "observations.xml")
    write_alt_json(OUT / "observations_alt.json")
    write_bad_csv(OUT / "observations_bad.csv")
    for p in sorted(OUT.iterdir()):
        print(f"  {p.name:<28} {p.stat().st_size:>7,} bytes")


if __name__ == "__main__":
    main()
