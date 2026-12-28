"""YAML field mappings: the layer that decouples parsers from source schemas.

No parser in this package ever refers to a source column by name. They resolve
every field through a :class:`FieldMapping` loaded from ``config/mappings/``.

The reason is practical rather than aesthetic. The dataset actually handed over
at evaluation will not have the column names we invented -- it will be nested
differently, or use satoshis, or epoch timestamps, or Bitcoin Core's script
vocabulary. With the mapping layer that is a new YAML file. Without it, it is
an edit to three parsers and every feature module, under time pressure.

Path syntax
-----------
``from`` accepts:

* ``fee``                -- a top-level key
* ``meta.seen_at``       -- dotted traversal into nested objects
* ``inputs[].addr``      -- walk a list, pulling one field from each element

The last form is what collapses nested JSON/XML objects into the flat parallel
lists the canonical schema uses, and it is why one mechanism can serve CSV,
JSON and XML rather than three bespoke ones.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import InvalidOperation
from pathlib import Path
from typing import Any

import yaml

from trinetra.schemas import to_btc

#: Delimiters tried when a flat CSV packs a list into a single cell and the
#: mapping does not name one explicitly.
_DEFAULT_DELIMITERS = ("|", ",", ";")


class MappingError(Exception):
    """A mapping file is malformed, or a record cannot be coerced under it.

    Carries the field name so the quarantine reason names the culprit rather
    than saying only that something failed.
    """


@dataclass(frozen=True)
class FieldSpec:
    """One canonical field's extraction and coercion rules."""

    canonical: str
    source_path: str
    type: str = "str"
    unit: str = "btc"
    tz: str = "UTC"
    format: str | None = None
    delimiter: str | None = None
    default: Any = None
    enum_map: dict[str, str] = field(default_factory=dict)

    @property
    def path_parts(self) -> list[str]:
        return self.source_path.split(".")

    @property
    def root_key(self) -> str:
        """Top-level source key this field consumes.

        Used to decide what counts as unmapped, so ``raw_extra`` does not
        redundantly repeat data that was already mapped.
        """
        return self.path_parts[0].removesuffix("[]")


def _resolve_path(data: Any, parts: list[str]) -> Any:
    """Walk a dotted/bracketed path. Returns None for anything missing.

    Missing is deliberately not an error here: a field may be legitimately
    absent and carry a ``default``, and required-ness is enforced later by the
    Pydantic schema, which produces a better message than this function could.
    """
    if not parts:
        return data
    head, rest = parts[0], parts[1:]

    if head.endswith("[]"):
        key = head[:-2]
        seq = data.get(key) if isinstance(data, dict) else None
        if seq is None:
            return None
        if not isinstance(seq, list | tuple):
            seq = [seq]
        return [_resolve_path(item, rest) for item in seq]

    if not isinstance(data, dict):
        return None
    value = data.get(head)
    return _resolve_path(value, rest) if rest else value


def _leaf_items(data: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """Flatten a record into ``(dotted_path, value)`` leaves.

    Used to work out what a mapping did *not* consume. Doing this at leaf level
    rather than by top-level key matters for nested sources: if a mapping reads
    ``meta.seen_at``, the sibling ``meta.capture`` is still unmapped and must be
    preserved. Treating the whole ``meta`` object as consumed would drop it
    silently, which is exactly the promise ``unmapped: keep`` makes.

    Lists of objects collapse to one entry per leaf key, matching the ``[]``
    path syntax, so ``inputs[].addr`` lines up with what the mapping consumed.
    """
    if isinstance(data, dict):
        out: list[tuple[str, Any]] = []
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            out.extend(_leaf_items(value, path))
        return out

    if isinstance(data, list | tuple):
        if data and all(isinstance(item, dict) for item in data):
            merged: dict[str, list[Any]] = {}
            for item in data:
                for path, value in _leaf_items(item, f"{prefix}[]"):
                    merged.setdefault(path, []).append(value)
            return list(merged.items())
        return [(prefix, list(data))]

    return [(prefix, data)]


def _split_packed(value: str, delimiter: str | None) -> list[str]:
    """Split a delimited cell into a list.

    With an explicit delimiter, use only that one -- guessing would corrupt
    values that legitimately contain another delimiter. Without one, fall back
    to sniffing, which is what makes an unfamiliar CSV work on first contact.
    """
    if delimiter:
        parts = value.split(delimiter)
    else:
        for candidate in _DEFAULT_DELIMITERS:
            if candidate in value:
                parts = value.split(candidate)
                break
        else:
            parts = [value]
    return [p.strip() for p in parts if p.strip()]


def _as_list(value: Any, spec: FieldSpec) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        return _split_packed(value, spec.delimiter)
    if isinstance(value, list | tuple):
        # A "[]" path yields a list already; drop holes from absent keys.
        return [v for v in value if v is not None]
    return [value]


def _coerce_datetime(value: Any, spec: FieldSpec) -> datetime:
    if isinstance(value, datetime):
        dt = value
    elif spec.format == "epoch_seconds":
        dt = datetime.fromtimestamp(int(float(value)), tz=UTC)
    elif spec.format == "epoch_millis":
        dt = datetime.fromtimestamp(int(float(value)) / 1000, tz=UTC)
    elif spec.format:
        dt = datetime.strptime(str(value), spec.format)
    else:
        text = str(value).strip()
        # Python's fromisoformat rejects the trailing "Z" before 3.11.
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))

    if dt.tzinfo is None:
        # Naive input is assumed to be in the mapping's declared zone. Only UTC
        # is supported: pulling in a full tz database would add an offline
        # dependency for a case the datasets here do not present.
        if spec.tz.upper() != "UTC":
            raise MappingError(
                f"{spec.canonical}: tz '{spec.tz}' is not supported; supply tz-aware "
                f"timestamps or set tz: UTC"
            )
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _coerce(value: Any, spec: FieldSpec) -> Any:
    """Apply one field's declared type conversion."""
    if value is None or value == "":
        value = spec.default
    if value is None:
        return None

    kind = spec.type.lower()
    try:
        if kind == "datetime":
            return _coerce_datetime(value, spec)
        if kind == "int":
            return int(float(str(value).strip()))
        if kind == "float":
            return float(value)
        if kind == "decimal":
            return to_btc(value, spec.unit)
        if kind == "list":
            return _as_list(value, spec)
        if kind in {"list[decimal]", "list[decimal]".replace(" ", "")}:
            return [to_btc(v, spec.unit) for v in _as_list(value, spec)]
        if kind == "list[int]":
            return [int(float(v)) for v in _as_list(value, spec)]
    except MappingError:
        raise
    except (ValueError, TypeError, ArithmeticError, InvalidOperation, OverflowError) as exc:
        raise MappingError(f"{spec.canonical}: cannot coerce {value!r} to {spec.type} ({exc})") from exc

    text = str(value).strip()
    if spec.enum_map:
        return spec.enum_map.get(text.lower(), text)
    return text


class FieldMapping:
    """A loaded mapping file, ready to convert source records."""

    def __init__(
        self,
        specs: dict[str, FieldSpec],
        *,
        unmapped: str = "keep",
        source: str = "unknown",
        version: int = 1,
        name: str = "<inline>",
    ) -> None:
        self.specs = specs
        self.unmapped = unmapped
        self.source = source
        self.version = version
        self.name = name

    # ------------------------------------------------------------------ #
    # loading                                                             #
    # ------------------------------------------------------------------ #

    @classmethod
    def from_dict(cls, data: dict[str, Any], name: str = "<inline>") -> FieldMapping:
        if not isinstance(data, dict):
            raise MappingError(f"{name}: mapping must be a YAML object")

        raw_fields = data.get("fields")
        if not isinstance(raw_fields, dict) or not raw_fields:
            raise MappingError(f"{name}: mapping has no 'fields' section")

        unmapped = str(data.get("unmapped", "keep")).lower()
        if unmapped not in {"keep", "drop"}:
            raise MappingError(f"{name}: 'unmapped' must be 'keep' or 'drop', got {unmapped!r}")

        specs: dict[str, FieldSpec] = {}
        for canonical, rule in raw_fields.items():
            # Shorthand: `txid: tx_hash` is equivalent to `{from: tx_hash}`.
            if isinstance(rule, str):
                rule = {"from": rule}
            if not isinstance(rule, dict):
                raise MappingError(f"{name}: field '{canonical}' must be a string or an object")

            source_path = rule.get("from")
            if not source_path:
                raise MappingError(f"{name}: field '{canonical}' is missing 'from'")

            enum_map = {str(k).lower(): str(v) for k, v in (rule.get("enum_map") or {}).items()}
            specs[canonical] = FieldSpec(
                canonical=canonical,
                source_path=str(source_path),
                type=str(rule.get("type", "str")),
                unit=str(rule.get("unit", "btc")),
                tz=str(rule.get("tz", "UTC")),
                format=rule.get("format"),
                delimiter=rule.get("delimiter"),
                default=rule.get("default"),
                enum_map=enum_map,
            )

        return cls(
            specs,
            unmapped=unmapped,
            source=str(data.get("source", "unknown")),
            version=int(data.get("version", 1)),
            name=name,
        )

    @classmethod
    def load(cls, path: Path) -> FieldMapping:
        if not path.is_file():
            raise MappingError(f"mapping file not found: {path}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise MappingError(f"{path.name}: invalid YAML ({exc})") from exc
        return cls.from_dict(data, name=path.name)

    # ------------------------------------------------------------------ #
    # application                                                         #
    # ------------------------------------------------------------------ #

    @property
    def consumed_keys(self) -> set[str]:
        """Top-level source keys touched by this mapping."""
        return {spec.root_key for spec in self.specs.values()}

    @property
    def consumed_paths(self) -> set[str]:
        """Exact source paths this mapping reads.

        Compared against leaf paths rather than root keys, so a sibling of a
        mapped nested field is correctly recognized as unmapped.
        """
        return {spec.source_path for spec in self.specs.values()}

    def apply(self, record: dict[str, Any]) -> dict[str, Any]:
        """Convert one source record into canonical ``TxObservation`` kwargs.

        Returns kwargs rather than a model instance: validation belongs to the
        schema, and the ingest loop needs the raw dict to put in quarantine when
        validation fails.
        """
        out: dict[str, Any] = {}
        for canonical, spec in self.specs.items():
            value = _resolve_path(record, spec.path_parts)
            coerced = _coerce(value, spec)
            if coerced is not None:
                out[canonical] = coerced

        if self.unmapped == "keep":
            consumed = self.consumed_paths
            extra = {
                path: value
                for path, value in _leaf_items(record)
                if path not in consumed and value not in (None, "", [], {})
            }
            if extra:
                out["raw_extra"] = extra

        return out

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"FieldMapping(name={self.name!r}, source={self.source!r}, fields={len(self.specs)})"
