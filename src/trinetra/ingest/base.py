"""Shared types for the source readers.

Readers are deliberately dumb: each one streams a file and yields raw
``(row_number, dict)`` pairs in whatever shape the source happened to use. They
do not know about the canonical schema, mappings, units, or validation.

Everything downstream of that -- field mapping, coercion, validation,
quarantine -- happens once in :mod:`trinetra.ingest.pipeline`, rather than three
times in three readers that would inevitably drift apart.

Row numbers are 1-based and count records, not physical lines, so a quarantine
message points at the record a human would count to in the file.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

#: One record exactly as it appeared in the source.
RawRecord = dict[str, Any]

#: ``(row_number, record)``, 1-based.
NumberedRecord = tuple[int, RawRecord]


class Reader(Protocol):
    """Streams raw records from one file."""

    def __call__(self, path: Path) -> Iterator[NumberedRecord]:  # pragma: no cover - protocol
        ...


class UnsupportedFormatError(Exception):
    """The file's format could not be determined, or has no reader."""
