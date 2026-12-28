"""Format detection.

Extension first, then content. Content wins on disagreement: a file named
``.txt`` holding JSON is a nuisance, but a file named ``.json`` holding CSV is a
trap, and guessing from the name alone produces a confusing parse failure
several layers away from the actual cause.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from trinetra.ingest import csv_, json_, xml_
from trinetra.ingest.base import NumberedRecord, UnsupportedFormatError

_BY_EXTENSION = {
    ".csv": "csv",
    ".tsv": "csv",
    ".json": "json",
    ".jsonl": "json",
    ".ndjson": "json",
    ".xml": "xml",
}

_READERS = {
    "csv": csv_.read,
    "json": json_.read,
    "xml": xml_.read,
}


def _sniff_content(path: Path) -> str | None:
    """Identify a format from the first meaningful character."""
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
            while chunk := fh.read(4096):
                stripped = chunk.lstrip()
                if not stripped:
                    continue
                first = stripped[0]
                if first in "[{":
                    return "json"
                if first == "<":
                    return "xml"
                return "csv"
    except OSError:
        return None
    return None


def detect_format(path: Path) -> str:
    """Return ``'csv'``, ``'json'`` or ``'xml'``.

    Raises :class:`UnsupportedFormatError` if neither the extension nor the
    content identifies a supported format.
    """
    if not path.is_file():
        raise UnsupportedFormatError(f"not a file: {path}")

    by_ext = _BY_EXTENSION.get(path.suffix.lower())
    by_content = _sniff_content(path)

    if by_content:
        return by_content
    if by_ext:
        return by_ext
    raise UnsupportedFormatError(
        f"cannot determine format of {path.name} (supported: csv, json/jsonl, xml)"
    )


def read_records(path: Path, fmt: str | None = None) -> Iterator[NumberedRecord]:
    """Stream raw records from a file, detecting the format if not given."""
    fmt = fmt or detect_format(path)
    reader = _READERS.get(fmt)
    if reader is None:
        raise UnsupportedFormatError(f"no reader for format {fmt!r}")
    return reader(path)
