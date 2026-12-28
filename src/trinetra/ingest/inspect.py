"""Profile an unfamiliar file and draft a field mapping for it.

This is the answer to being handed a dataset nobody has seen before: profile it,
adjust the emitted YAML, ingest. It turns "their schema is different" from a
code change into a five-minute edit, which is the whole point of the mapping
layer existing.

The suggestions are heuristics and are meant to be reviewed, not trusted. They
are printed as a commented draft precisely so a human reads them before use.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from trinetra.ingest.detect import detect_format, read_records
from trinetra.ingest.mapping import _leaf_items

#: Candidate source names per canonical field, in rough order of confidence.
#: Compiled from the vocabularies used by Bitcoin Core's RPC, common explorers,
#: and packet-capture exports.
_ALIASES: dict[str, tuple[str, ...]] = {
    "timestamp": ("timestamp", "ts", "time", "seenat", "datetime", "date", "blocktime", "firstseen", "capturedat"),
    "txid": ("txid", "txhash", "transactionid", "txnid", "hash", "transactionhash"),
    "src_ip": ("srcip", "sourceip", "remoteaddr", "peerip", "fromip", "ipsrc", "sourceaddress"),
    "dst_ip": ("dstip", "destip", "destinationip", "localaddr", "toip", "ipdst", "destinationaddress"),
    "src_port": ("srcport", "sport", "sourceport", "remoteport"),
    "dst_port": ("dstport", "dport", "destport", "destinationport", "localport"),
    "input_addresses": ("inputaddresses", "inputaddress", "inaddr", "addrin", "vinaddr", "inputsaddr", "inputs"),
    "output_addresses": ("outputaddresses", "outputaddress", "outaddr", "addrout", "voutaddr", "outputsaddr", "outputs"),
    "input_amounts": ("inputamounts", "inputamount", "inputvalues", "invalue", "valuein", "inputsvalue", "inputvaluesat"),
    "output_amounts": ("outputamounts", "outputamount", "outputvalues", "outvalue", "valueout", "outputsvalue"),
    "fee": ("fee", "feesat", "txfee", "minerfee", "feepaid"),
    "script_type": ("scripttype", "script", "spkkind", "scriptpubkeytype", "outputtype", "addresstype"),
}

#: Fields whose values are BTC amounts, for unit inference.
_AMOUNT_FIELDS = {"input_amounts", "output_amounts", "fee"}

#: Fields that are lists in the canonical schema.
_LIST_FIELDS = {"input_addresses", "output_addresses", "input_amounts", "output_amounts"}


def _normalize(name: str) -> str:
    """Strip separators and case so `value_sat`, `valueSat`, `VALUE-SAT` match."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


@dataclass
class ColumnProfile:
    """What was observed about one source path."""

    path: str
    samples: list[Any] = field(default_factory=list)
    present: int = 0
    total: int = 0
    is_list: bool = False

    @property
    def fill_rate(self) -> float:
        return self.present / self.total if self.total else 0.0

    @property
    def leaf_name(self) -> str:
        return self.path.split(".")[-1].removesuffix("[]")

    def python_type(self) -> str:
        kinds = Counter()
        for value in self.samples:
            probe = value[0] if isinstance(value, list) and value else value
            if isinstance(probe, bool):
                kinds["bool"] += 1
            elif isinstance(probe, int):
                kinds["int"] += 1
            elif isinstance(probe, float):
                kinds["float"] += 1
            elif isinstance(probe, str):
                kinds["str"] += 1
        return kinds.most_common(1)[0][0] if kinds else "unknown"

    def looks_like_epoch(self) -> bool:
        """Integers in a plausible Unix-seconds range (2001-2038)."""
        numeric = [v for v in self.samples if isinstance(v, int | float) and not isinstance(v, bool)]
        if not numeric:
            return False
        return all(1_000_000_000 <= v <= 2_200_000_000 for v in numeric)

    def looks_like_satoshi(self) -> bool:
        """Large integers, or a name that says so.

        A BTC amount held as an integer is necessarily satoshis -- 0.5 BTC has
        no integer representation otherwise.
        """
        if "sat" in _normalize(self.leaf_name):
            return True
        flat: list[Any] = []
        for value in self.samples:
            flat.extend(value if isinstance(value, list) else [value])
        numeric = [v for v in flat if isinstance(v, int | float) and not isinstance(v, bool)]
        if not numeric:
            return False
        return all(isinstance(v, int) for v in numeric) and any(v > 1000 for v in numeric)


def profile(path: Path, limit: int = 200) -> tuple[str, dict[str, ColumnProfile]]:
    """Read up to ``limit`` records and summarize every leaf path found."""
    fmt = detect_format(path)
    profiles: dict[str, ColumnProfile] = {}
    total = 0

    for _row, record in read_records(path, fmt):
        total += 1
        for leaf_path, value in _leaf_items(record):
            prof = profiles.setdefault(leaf_path, ColumnProfile(path=leaf_path))
            prof.total = total
            if value not in (None, "", [], {}):
                prof.present += 1
                if len(prof.samples) < 10:
                    prof.samples.append(value)
                if isinstance(value, list):
                    prof.is_list = True
        if total >= limit:
            break

    for prof in profiles.values():
        prof.total = total
    return fmt, profiles


def suggest(profiles: dict[str, ColumnProfile]) -> dict[str, ColumnProfile]:
    """Match source paths to canonical fields by name similarity."""
    suggestions: dict[str, ColumnProfile] = {}
    taken: set[str] = set()

    for canonical, aliases in _ALIASES.items():
        best: tuple[int, ColumnProfile] | None = None
        for prof in profiles.values():
            if prof.path in taken:
                continue
            norm_leaf = _normalize(prof.leaf_name)
            norm_full = _normalize(prof.path)
            for rank, alias in enumerate(aliases):
                score = 0
                if norm_leaf == alias:
                    score = 1000 - rank
                elif norm_full.endswith(alias):
                    score = 800 - rank
                elif alias in norm_full:
                    score = 500 - rank
                # An "addr"/"value" leaf inside a list named inputs/outputs is
                # the nested idiom: inputs[].addr rather than a flat column.
                elif canonical in _LIST_FIELDS and "[]" in prof.path:
                    stem = canonical.split("_")[0]  # input / output
                    leaf_kind = "addr" if "addresses" in canonical else "value"
                    if stem in norm_full and leaf_kind in norm_leaf:
                        score = 700
                # A path that is never populated is a poor match however well
                # its name scores. Without this, a source whose only empty list
                # is `inputs: []` (a coinbase record) lets the bare `inputs`
                # path exact-match and outrank the real `inputs[].addr`, which
                # then silently falls through to raw_extra.
                if score and prof.present == 0:
                    score //= 10

                if score and (best is None or score > best[0]):
                    best = (score, prof)
        if best is not None:
            suggestions[canonical] = best[1]
            taken.add(best[1].path)

    return suggestions


def render_mapping(
    path: Path, fmt: str, profiles: dict[str, ColumnProfile], suggestions: dict[str, ColumnProfile]
) -> str:
    """Emit a draft YAML mapping for review."""
    lines = [
        f"# Draft mapping for {path.name} (detected format: {fmt})",
        "#",
        "# GENERATED BY `trinetra inspect` -- REVIEW BEFORE USE.",
        "# Field matching is by name similarity and is frequently wrong for",
        "# ambiguous columns. Check every 'from' against the profile printed",
        "# alongside this draft.",
        "",
        "version: 1",
        f"source: {path.stem}",
        "unmapped: keep",
        "",
        "fields:",
    ]

    for canonical in _ALIASES:
        prof = suggestions.get(canonical)
        if prof is None:
            lines.append(f"  # {canonical}: NOT FOUND -- set this by hand")
            continue

        opts: list[str] = [f'from: "{prof.path}"']
        if canonical == "timestamp":
            opts.append("type: datetime")
            if prof.looks_like_epoch():
                opts.append("format: epoch_seconds")
            opts.append("tz: UTC")
        elif canonical in {"src_port", "dst_port"}:
            opts.append("type: int")
            if canonical == "dst_port":
                opts.append("default: 8333")
        elif canonical in _AMOUNT_FIELDS:
            opts.append("type: list[decimal]" if canonical in _LIST_FIELDS else "type: decimal")
            opts.append(f"unit: {'satoshi' if prof.looks_like_satoshi() else 'btc'}")
        elif canonical in _LIST_FIELDS:
            opts.append("type: list")
            if not prof.is_list and prof.python_type() == "str":
                opts.append('delimiter: "|"')

        lines.append(f"  {canonical}:")
        for opt in opts:
            lines.append(f"    {opt}")

    unmapped = [p for p in profiles if p not in {s.path for s in suggestions.values()}]
    if unmapped:
        lines += [
            "",
            "# Unmapped source paths (preserved in raw_extra because unmapped: keep):",
            *[f"#   {p}" for p in sorted(unmapped)],
        ]
    return "\n".join(lines) + "\n"
