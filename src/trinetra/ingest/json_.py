"""JSON reader, streaming.

Handles three shapes, because real sources use all of them:

* **JSON array** -- ``[{...}, {...}]``. Parsed incrementally with
  ``JSONDecoder.raw_decode`` over a sliding buffer rather than ``json.load``,
  so a multi-gigabyte capture does not have to fit in memory. This is the
  difference between "streaming" being true and being a claim in a README.
* **JSON Lines** -- one object per line. The preferred shape for bulk data, and
  what the generator emits at large row counts.
* **Single object** -- one record, mostly useful for hand-written probes.

The shape is detected from the first non-whitespace byte, not the extension:
``.json`` files containing JSONL are common.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

from trinetra.ingest.base import NumberedRecord

_CHUNK = 1 << 20  # 1 MiB


def _peek_first_char(path: Path) -> str:
    with path.open("r", encoding="utf-8-sig") as fh:
        while chunk := fh.read(4096):
            stripped = chunk.lstrip()
            if stripped:
                return stripped[0]
    return ""


def _stream_array(fh: IO[str]) -> Iterator[NumberedRecord]:
    """Yield each object of a top-level JSON array without loading the whole file."""
    decoder = json.JSONDecoder()
    buf = fh.read(_CHUNK).lstrip()
    if not buf.startswith("["):
        raise ValueError("expected a JSON array")
    buf = buf[1:]

    row = 0
    while True:
        buf = buf.lstrip()
        while buf[:1] == ",":
            buf = buf[1:].lstrip()

        if buf[:1] == "]":
            return
        if not buf:
            more = fh.read(_CHUNK)
            if not more:
                return
            buf += more
            continue

        try:
            obj, end = decoder.raw_decode(buf)
        except json.JSONDecodeError:
            # Most likely the object straddles the buffer boundary. Pull more
            # and retry; only give up once the file is genuinely exhausted.
            more = fh.read(_CHUNK)
            if not more:
                raise
            buf += more
            continue

        row += 1
        yield row, obj
        buf = buf[end:]


def _stream_lines(fh: IO[str]) -> Iterator[NumberedRecord]:
    """Yield each object of a JSON Lines file."""
    row = 0
    for line in fh:
        line = line.strip().rstrip(",")
        if not line:
            continue
        row += 1
        yield row, json.loads(line)


def read(path: Path) -> Iterator[NumberedRecord]:
    """Yield ``(row_number, record)`` for each object in the file."""
    first = _peek_first_char(path)

    with path.open("r", encoding="utf-8-sig") as fh:
        if first == "[":
            yield from _stream_array(fh)
            return
        if first == "{":
            # Either JSONL, or one pretty-printed object spanning many lines.
            # Try line mode first and fall back rather than guessing on shape.
            try:
                yield from _stream_lines(fh)
                return
            except json.JSONDecodeError:
                pass

    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return
    data: Any = json.loads(text)
    if isinstance(data, list):
        yield from enumerate(data, start=1)
    else:
        yield 1, data
