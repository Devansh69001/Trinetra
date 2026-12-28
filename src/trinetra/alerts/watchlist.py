"""Watchlists and saved queries.

Both exist because an investigation does not start from the model's opinion. An
analyst usually arrives already holding something — an address from a seizure, an
IP from a warrant, a country from an intelligence report — and needs the system
to tell them where it turns up. That is the opposite direction of travel from
the alert queue, and it needs its own path.

A watchlist entry is deliberately *not* a scoring input. Feeding it back into the
model would make the ranking self-fulfilling: an analyst adds an address, the
model scores it higher, and the resulting alert is then read as corroboration.
Matches are surfaced alongside the score and left for a human to weigh.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from trinetra.store.duckdb_store import Store

#: What can be watched. Each maps to a specific lookup in `matches()`.
KINDS = ("entity", "address", "ip", "asn", "country")


class WatchlistError(ValueError):
    """Unknown kind, or a malformed saved query."""


@dataclass
class Match:
    kind: str
    value: str
    label: str | None
    entity_id: str
    risk_score: float | None
    rank: int | None
    detail: str


def add(store: Store, kind: str, value: str, *, label: str | None = None,
        actor: str = "analyst") -> None:
    if kind not in KINDS:
        raise WatchlistError(f"unknown kind {kind!r}; expected one of {', '.join(KINDS)}")
    value = value.strip()
    if not value:
        raise WatchlistError("value cannot be empty")
    store.con.execute("DELETE FROM watchlist WHERE kind = ? AND value = ?", [kind, value])
    store.con.execute(
        "INSERT INTO watchlist (kind, value, label, added_by, added_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [kind, value, label, actor, datetime.now(UTC)],
    )
    store.audit("cli", "watchlist_add", target=f"{kind}:{value}", label=label)


def remove(store: Store, kind: str, value: str) -> bool:
    existed = bool(
        store.con.execute(
            "SELECT 1 FROM watchlist WHERE kind = ? AND value = ?", [kind, value]
        ).fetchone()
    )
    store.con.execute("DELETE FROM watchlist WHERE kind = ? AND value = ?", [kind, value])
    if existed:
        store.audit("cli", "watchlist_remove", target=f"{kind}:{value}")
    return existed


def entries(store: Store) -> list[dict]:
    return [
        {"kind": r[0], "value": r[1], "label": r[2], "added_by": r[3],
         "added_at": r[4].isoformat()}
        for r in store.con.execute(
            "SELECT kind, value, label, added_by, added_at FROM watchlist "
            "ORDER BY kind, value"
        ).fetchall()
    ]


#: One lookup per kind. Each resolves a watched identifier to the entities it
#: touches, plus a human-readable reason the match fired.
_LOOKUPS: dict[str, str] = {
    "entity": """
        SELECT f.entity_id AS entity_id, 'watched entity' AS detail
        FROM entity_features f WHERE f.entity_id = ?
    """,
    "address": """
        SELECT ae.entity_id AS entity_id,
               'controls address ' || ae.address AS detail
        FROM address_entity ae WHERE ae.address = ?
    """,
    "ip": """
        SELECT l.entity_id AS entity_id,
               'relayed from ' || l.ip || ' (' || l.evidence_type
                   || ', confidence ' || round(l.confidence, 2) || ')' AS detail
        FROM ip_entity_link l WHERE l.ip = ?
    """,
    "asn": """
        SELECT DISTINCT l.entity_id AS entity_id,
               'relayed via AS' || CAST(g.asn AS VARCHAR) || ' '
                   || coalesce(g.asn_org, '') AS detail
        FROM ip_entity_link l JOIN ip_geo g ON g.ip = l.ip
        WHERE CAST(g.asn AS VARCHAR) = ?
    """,
    "country": """
        SELECT DISTINCT l.entity_id AS entity_id,
               'relayed from ' || g.country AS detail
        FROM ip_entity_link l JOIN ip_geo g ON g.ip = l.ip
        WHERE g.country = ?
    """,
}


def matches(store: Store, *, limit_per_entry: int = 25) -> list[Match]:
    """Every entity currently touched by something on a watchlist."""
    out: list[Match] = []
    for entry in entries(store):
        rows = store.con.execute(
            f"""
            WITH hit AS ({_LOOKUPS[entry["kind"]]})
            SELECT h.entity_id, h.detail, a.risk_score, a.rank
            FROM hit h LEFT JOIN alerts a ON a.entity_id = h.entity_id
            ORDER BY a.rank NULLS LAST
            LIMIT ?
            """,
            [entry["value"], limit_per_entry],
        ).fetchall()
        for entity_id, detail, score, rank in rows:
            out.append(Match(
                kind=entry["kind"], value=entry["value"], label=entry["label"],
                entity_id=entity_id,
                risk_score=float(score) if score is not None else None,
                rank=int(rank) if rank is not None else None,
                detail=detail,
            ))
    # Watched things that the model also ranked come first; unranked matches are
    # still shown, because a watchlist hit matters whether or not the model
    # agreed it should.
    out.sort(key=lambda m: (m.rank is None, m.rank or 0))
    return out


# --------------------------------------------------------------------------- #
# saved queries                                                                #
# --------------------------------------------------------------------------- #
#: Filters a saved query may carry. Constrained to a known set so a saved query
#: is data rather than arbitrary SQL -- a stored query that can run anything is
#: an injection vector wearing a friendly name.
FILTER_COLUMNS = {
    "min_risk": ("a.risk_score >= ?", float),
    "max_risk": ("a.risk_score <= ?", float),
    "min_tx": ("f.tx_count >= ?", int),
    "min_countries": ("f.distinct_countries >= ?", int),
    "min_anonymizer": ("f.anonymizer_frac >= ?", float),
    "state": ("coalesce(c.state, 'new') = ?", str),
    "assignee": ("c.assignee = ?", str),
}


def save_query(store: Store, name: str, filters: dict, *, description: str = "",
               actor: str = "analyst") -> None:
    unknown = set(filters) - set(FILTER_COLUMNS)
    if unknown:
        raise WatchlistError(
            f"unknown filter(s): {', '.join(sorted(unknown))}. "
            f"Allowed: {', '.join(sorted(FILTER_COLUMNS))}"
        )
    for key, value in filters.items():
        _, caster = FILTER_COLUMNS[key]
        try:
            caster(value)
        except (TypeError, ValueError) as exc:
            raise WatchlistError(f"filter {key!r} expects {caster.__name__}") from exc

    store.con.execute("DELETE FROM saved_query WHERE name = ?", [name])
    store.con.execute(
        "INSERT INTO saved_query (name, description, filters, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [name, description, json.dumps(filters), actor, datetime.now(UTC)],
    )
    store.audit("cli", "query_save", target=name, filters=filters)


def saved_queries(store: Store) -> list[dict]:
    return [
        {"name": r[0], "description": r[1], "filters": json.loads(r[2]),
         "created_by": r[3], "created_at": r[4].isoformat()}
        for r in store.con.execute(
            "SELECT name, description, filters, created_by, created_at "
            "FROM saved_query ORDER BY name"
        ).fetchall()
    ]


def run_query(store: Store, name: str, *, limit: int = 100) -> list[dict]:
    row = store.con.execute(
        "SELECT filters FROM saved_query WHERE name = ?", [name]
    ).fetchone()
    if not row:
        raise WatchlistError(f"no saved query named {name!r}")
    return run_filters(store, json.loads(row[0]), limit=limit)


def run_filters(store: Store, filters: dict, *, limit: int = 100) -> list[dict]:
    clauses, params = [], []
    for key, value in filters.items():
        if key not in FILTER_COLUMNS:
            raise WatchlistError(f"unknown filter {key!r}")
        sql, caster = FILTER_COLUMNS[key]
        clauses.append(sql)
        params.append(caster(value))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    rows = store.con.execute(
        f"""
        SELECT a.rank, a.entity_id, a.risk_score, f.tx_count, f.total_out,
               f.distinct_countries, f.anonymizer_frac, coalesce(c.state, 'new')
        FROM alerts a
        LEFT JOIN entity_features f ON f.entity_id = a.entity_id
        LEFT JOIN case_state c ON c.entity_id = a.entity_id
        {where}
        ORDER BY a.rank
        LIMIT ?
        """,
        [*params, limit],
    ).fetchall()
    return [
        {"rank": r[0], "entity_id": r[1], "risk_score": float(r[2]),
         "tx_count": r[3], "total_out": float(r[4]) if r[4] is not None else None,
         "distinct_countries": r[5],
         "anonymizer_frac": float(r[6]) if r[6] is not None else None,
         "state": r[7]}
        for r in rows
    ]
