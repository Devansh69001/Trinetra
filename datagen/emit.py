"""Writers for the generated dataset.

The same observations are written to CSV, JSON and XML so all three parsers are
exercised against real volume rather than only against the hand-built fixtures.
Ground truth goes to separate files that the pipeline never reads.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from xml.sax.saxutils import escape

from datagen.generate import GenerationResult, Observation

COLUMNS = [
    "timestamp", "txid", "src_ip", "dst_ip", "src_port", "dst_port",
    "input_addresses", "input_amounts", "output_addresses", "output_amounts",
    "fee", "script_type",
]

LIST_FIELDS = ("input_addresses", "input_amounts", "output_addresses", "output_amounts")


def _row(obs: Observation) -> dict:
    return {
        "timestamp": obs.timestamp.isoformat(),
        "txid": obs.txid,
        "src_ip": obs.src_ip,
        "dst_ip": obs.dst_ip,
        "src_port": obs.src_port,
        "dst_port": obs.dst_port,
        "input_addresses": obs.input_addresses,
        "input_amounts": obs.input_amounts,
        "output_addresses": obs.output_addresses,
        "output_amounts": obs.output_amounts,
        "fee": obs.fee,
        "script_type": obs.script_type,
    }


def write_csv(result: GenerationResult, path: Path) -> None:
    """Flat CSV; lists collapse into pipe-delimited cells."""
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        for obs in result.observations:
            row = _row(obs)
            for f in LIST_FIELDS:
                row[f] = "|".join(row[f])
            writer.writerow(row)


def write_jsonl(result: GenerationResult, path: Path) -> None:
    """JSON Lines -- streams at any size, unlike one giant array."""
    with path.open("w", encoding="utf-8") as fh:
        for obs in result.observations:
            fh.write(json.dumps(_row(obs)) + "\n")


def write_xml(result: GenerationResult, path: Path) -> None:
    """XML with an <item> wrapper per list.

    Written by hand rather than through ElementTree: building a full DOM for a
    million records would exhaust memory, and the whole point of the XML reader
    is that it streams.
    """
    with path.open("w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="utf-8"?>\n<observations>\n')
        for obs in result.observations:
            row = _row(obs)
            fh.write("  <observation>\n")
            for key in COLUMNS:
                value = row[key]
                if key in LIST_FIELDS:
                    fh.write(f"    <{key}>\n")
                    for item in value:
                        fh.write(f"      <item>{escape(str(item))}</item>\n")
                    fh.write(f"    </{key}>\n")
                else:
                    fh.write(f"    <{key}>{escape(str(value))}</{key}>\n")
            fh.write("  </observation>\n")
        fh.write("</observations>\n")


def write_ground_truth(result: GenerationResult, out_dir: Path) -> None:
    """Write labels to files the pipeline never reads.

    Kept deliberately separate from the observable dataset so no unsupervised
    model can see the answer, and so the supervised split is controlled.
    """
    entities_path = out_dir / "ground_truth_entities.csv"
    with entities_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["entity_id", "profile", "label", "n_addresses", "n_ips", "tx_count"])
        for e in result.entities:
            w.writerow([
                e.entity_id, e.profile.value, e.label,
                len(e.addresses), len(result.entity_ips.get(e.entity_id, [])), e.tx_count,
            ])

    tx_path = out_dir / "ground_truth_transactions.csv"
    with tx_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["txid", "origin_entity", "typology", "n_inputs", "n_outputs", "total_output"])
        for t in result.transactions:
            w.writerow([
                t.txid, t.origin.entity_id, t.typology or "benign",
                len(t.input_addresses), len(t.output_addresses), f"{t.total_output:.8f}",
            ])

    # Address ownership, needed to score entity resolution against the truth
    # (adjusted Rand index in the Phase 2 exit gate).
    addr_path = out_dir / "ground_truth_addresses.csv"
    with addr_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["address", "entity_id", "label"])
        for e in result.entities:
            for addr in e.addresses:
                w.writerow([addr, e.entity_id, e.label])

    (out_dir / "generation_summary.json").write_text(
        json.dumps(result.stats, indent=2), encoding="utf-8"
    )


def write_all(result: GenerationResult, out_dir: Path, formats: tuple[str, ...]) -> dict[str, Path]:
    """Write every requested format plus ground truth. Returns paths written."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}

    if "csv" in formats:
        p = out_dir / "observations.csv"
        write_csv(result, p)
        written["csv"] = p
    if "json" in formats:
        p = out_dir / "observations.jsonl"
        write_jsonl(result, p)
        written["json"] = p
    if "xml" in formats:
        p = out_dir / "observations.xml"
        write_xml(result, p)
        written["xml"] = p

    write_ground_truth(result, out_dir)
    return written
