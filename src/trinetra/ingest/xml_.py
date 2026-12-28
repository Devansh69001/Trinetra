"""XML reader, streaming.

Uses ``iterparse`` and clears each record element once consumed, so memory stays
flat instead of building a full DOM of the capture.

Element-to-dict conversion follows the two idioms real XML uses for lists:

* a wrapper element containing repeated children --
  ``<input_addresses><item>a</item><item>b</item></input_addresses>``
* repeated siblings -- ``<addr>a</addr><addr>b</addr>``

Both collapse to a Python list, so the mapping layer sees the same shape it
would get from JSON and needs no XML-specific rules.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from trinetra.ingest.base import NumberedRecord

#: Record-level element names recognized without configuration.
_RECORD_TAGS = {"observation", "record", "row", "transaction", "tx", "item", "entry"}


def _element_to_value(elem: ET.Element) -> Any:
    """Convert one element into a scalar, list, or dict."""
    children = list(elem)
    if not children:
        text = (elem.text or "").strip()
        return text

    # Group children by tag so repeated siblings become a list.
    grouped: dict[str, list[Any]] = {}
    for child in children:
        grouped.setdefault(child.tag, []).append(_element_to_value(child))

    # A wrapper whose children all share one tag is a list, not an object.
    if len(grouped) == 1:
        (only_tag, values), = grouped.items()
        if len(values) > 1 or only_tag in {"item", "value", "entry"}:
            return values

    return {tag: (vals[0] if len(vals) == 1 else vals) for tag, vals in grouped.items()}


def _detect_record_tag(path: Path) -> str:
    """Find the element that represents one record.

    In the conventional ``<root><record/><record/></root>`` shape the first
    start event is the root and the second is the record, so no configuration
    or tag whitelist is needed. ``_RECORD_TAGS`` is only a fallback for a
    document whose root is itself the single record.
    """
    events = ET.iterparse(str(path), events=("start",))
    try:
        for index, (_event, elem) in enumerate(events):
            if index == 1:
                return elem.tag
            if index > 1:  # pragma: no cover - defensive
                break
    finally:
        # Release the parser's file handle rather than waiting for GC; on
        # Windows an open handle blocks the caller from reopening the file.
        del events
    return "observation"


def read(path: Path) -> Iterator[NumberedRecord]:
    """Yield ``(row_number, record)`` for each record element."""
    record_tag = _detect_record_tag(path)

    row = 0
    context = ET.iterparse(str(path), events=("end",))
    for _event, elem in context:
        if elem.tag != record_tag:
            continue
        value = _element_to_value(elem)
        if isinstance(value, dict):
            row += 1
            yield row, value
        # Release the parsed subtree; without this the "streaming" parser
        # accumulates the entire document in memory anyway.
        elem.clear()
