"""CSV / TSV reader.

Streams with :class:`csv.DictReader`, so memory use is flat regardless of file
size -- a 10M-row capture reads the same way a 50-row fixture does.

Delimiter and dialect are sniffed rather than assumed. A source that turns out
to be semicolon- or tab-separated is common enough that failing on it would be
an avoidable dead end at evaluation time.
"""

from __future__ import annotations

import csv
import sys
from collections.abc import Iterator
from pathlib import Path

from trinetra.ingest.base import NumberedRecord

# Address and script columns can be long once a list is packed into one cell.
# The default limit (131_072) is reachable on a wide consolidation, and the
# resulting error is opaque, so raise it up front.
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

_SNIFF_BYTES = 64 * 1024


def _sniff_dialect(path: Path) -> type[csv.Dialect] | csv.Dialect:
    """Detect the delimiter, falling back to a comma."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(_SNIFF_BYTES)
    if not sample:
        return csv.excel
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        # Sniffer fails on single-column files and some quoting styles; a comma
        # is the right guess and a wrong guess surfaces immediately as a
        # missing-field validation error rather than silent corruption.
        return csv.excel


def read(path: Path) -> Iterator[NumberedRecord]:
    """Yield ``(row_number, record)`` for each data row."""
    dialect = _sniff_dialect(path)
    # utf-8-sig strips a BOM, which Excel-exported CSVs carry and which would
    # otherwise corrupt the first column's name.
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, dialect=dialect)
        for row_number, row in enumerate(reader, start=1):
            # A short row leaves None values; a long one collects the surplus
            # under the None key. Drop that key and let validation report the
            # missing fields by name.
            row.pop(None, None)
            yield row_number, dict(row)
