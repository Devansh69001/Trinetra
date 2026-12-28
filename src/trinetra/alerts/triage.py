"""Case management: triage states, assignment, notes, and analyst verdicts.

An alert is a model output. A case is what a human decided about it. Keeping
them in separate tables is the point of this module: `alerts` is rewritten
wholesale by every scoring run, and if triage decisions lived there, re-running
`trinetra score` would silently erase an afternoon of analyst work.

The state machine is deliberately small. Five states cover what an investigator
actually does with a lead, and anything finer would be process modelling nobody
asked for:

    new -> triaging -> escalated
                    -> confirmed
                    -> false_positive

`confirmed` and `false_positive` are terminal *and* informative: reaching either
records an analyst verdict in `analyst_feedback`, which is what closes the loop
back into training. That is the only way labels enter the system outside the
synthetic generator, and it is kept in its own table so a real verdict can never
be mistaken for a simulated one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from trinetra.store.duckdb_store import Store

#: The full state machine. Ordered from "untouched" to "closed" so a queue can
#: be sorted by it meaningfully.
STATES = ("new", "triaging", "escalated", "confirmed", "false_positive")

#: Reaching one of these is an analyst verdict, and writes a training label.
VERDICT_STATES = {"confirmed": 1, "false_positive": 0}

#: Adjudicated. Hidden from the working queue by default -- the model ranks
#: label-blind, so a dismissed entity can and does resurface near the top.
CLOSED_STATES = frozenset({"confirmed", "false_positive"})

PRIORITIES = ("low", "normal", "high", "urgent")


class TriageError(ValueError):
    """A rejected state transition or unknown entity."""


@dataclass
class Case:
    entity_id: str
    state: str = "new"
    assignee: str | None = None
    priority: str | None = None
    updated_at: datetime | None = None
    updated_by: str = ""
    notes: list[dict] = field(default_factory=list)
    risk_score: float | None = None
    rank: int | None = None

    def to_dict(self) -> dict:
        return {
            "entity_id": self.entity_id,
            "state": self.state,
            "assignee": self.assignee,
            "priority": self.priority,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "updated_by": self.updated_by,
            "risk_score": self.risk_score,
            "rank": self.rank,
            "notes": self.notes,
        }


def _now() -> datetime:
    return datetime.now(UTC)


def _entity_exists(store: Store, entity_id: str) -> bool:
    """Guard against triaging a typo.

    Checked against `entity_features` rather than `alerts`: an analyst may
    legitimately open a case on an entity the model never flagged, which is
    exactly the kind of lead worth recording.
    """
    return bool(
        store.con.execute(
            "SELECT 1 FROM entity_features WHERE entity_id = ? LIMIT 1", [entity_id]
        ).fetchone()
    )


def get(store: Store, entity_id: str) -> Case:
    """Current case for an entity, with its notes. Absent rows read as `new`."""
    row = store.con.execute(
        "SELECT entity_id, state, assignee, priority, updated_at, updated_by "
        "FROM case_state WHERE entity_id = ?",
        [entity_id],
    ).fetchone()

    case = Case(entity_id=entity_id)
    if row:
        case = Case(entity_id=row[0], state=row[1], assignee=row[2], priority=row[3],
                    updated_at=row[4], updated_by=row[5])

    case.notes = [
        {"note_id": n[0], "author": n[1], "body": n[2], "created_at": n[3].isoformat()}
        for n in store.con.execute(
            "SELECT note_id, author, body, created_at FROM case_note "
            "WHERE entity_id = ? ORDER BY note_id",
            [entity_id],
        ).fetchall()
    ]

    score = store.con.execute(
        "SELECT risk_score, rank FROM alerts WHERE entity_id = ?", [entity_id]
    ).fetchone()
    if score:
        case.risk_score, case.rank = float(score[0]), int(score[1])
    return case


def set_state(
    store: Store,
    entity_id: str,
    state: str,
    *,
    actor: str = "analyst",
    assignee: str | None = None,
    priority: str | None = None,
    note: str | None = None,
) -> Case:
    """Move a case, optionally assigning it and attaching a note.

    Any transition is permitted. A real investigation reopens things, hands them
    back, and changes its mind, and a state machine that forbids that would be
    worked around rather than followed -- the audit log is what makes the
    history legible, not a restrictive graph.
    """
    if state not in STATES:
        raise TriageError(f"unknown state {state!r}; expected one of {', '.join(STATES)}")
    if priority is not None and priority not in PRIORITIES:
        raise TriageError(f"unknown priority {priority!r}")
    if not _entity_exists(store, entity_id):
        raise TriageError(f"unknown entity {entity_id!r}")

    previous = get(store, entity_id)
    now = _now()

    # Carry forward whatever this call did not set, so assigning does not clear
    # a priority and vice versa.
    assignee = assignee if assignee is not None else previous.assignee
    priority = priority if priority is not None else previous.priority

    store.con.execute("DELETE FROM case_state WHERE entity_id = ?", [entity_id])
    store.con.execute(
        "INSERT INTO case_state (entity_id, state, assignee, priority, updated_at, "
        "updated_by) VALUES (?, ?, ?, ?, ?, ?)",
        [entity_id, state, assignee, priority, now, actor],
    )

    if note:
        add_note(store, entity_id, note, author=actor)

    # A terminal verdict is training signal. Recording it here rather than in a
    # separate step means an analyst cannot close a case and forget to teach the
    # model what they concluded.
    if state in VERDICT_STATES:
        record_feedback(store, entity_id, VERDICT_STATES[state], author=actor,
                        source="triage")

    store.audit("cli", "triage", target=entity_id, state=state,
                previous=previous.state, assignee=assignee, priority=priority)
    return get(store, entity_id)


def add_note(store: Store, entity_id: str, body: str, *, author: str = "analyst") -> int:
    if not body.strip():
        raise TriageError("a note cannot be empty")
    if not _entity_exists(store, entity_id):
        raise TriageError(f"unknown entity {entity_id!r}")
    store.con.execute(
        "INSERT INTO case_note (entity_id, author, body, created_at) VALUES (?, ?, ?, ?)",
        [entity_id, author, body.strip(), _now()],
    )
    note_id = store.con.execute(
        "SELECT max(note_id) FROM case_note WHERE entity_id = ?", [entity_id]
    ).fetchone()[0]
    store.audit("cli", "case_note", target=entity_id, note_id=note_id)
    return int(note_id)


def record_feedback(
    store: Store, entity_id: str, label: int, *, author: str = "analyst",
    source: str = "review",
) -> None:
    """Store an analyst verdict. Re-labelling overwrites; the audit log keeps both."""
    if label not in (0, 1):
        raise TriageError("label must be 1 (illicit) or 0 (benign)")
    previous = store.con.execute(
        "SELECT label FROM analyst_feedback WHERE entity_id = ?", [entity_id]
    ).fetchone()
    store.con.execute("DELETE FROM analyst_feedback WHERE entity_id = ?", [entity_id])
    store.con.execute(
        "INSERT INTO analyst_feedback (entity_id, label, author, source, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [entity_id, label, author, source, _now()],
    )
    store.audit("cli", "feedback", target=entity_id, label=label,
                previous=previous[0] if previous else None, source=source)


def queue(store: Store, *, state: str | None = None, assignee: str | None = None,
          limit: int = 50) -> list[Case]:
    """Open cases, worst first. Unopened alerts appear as implicit `new` cases."""
    where, params = [], []
    if state:
        where.append("coalesce(c.state, 'new') = ?")
        params.append(state)
    if assignee:
        where.append("c.assignee = ?")
        params.append(assignee)
    clause = f"WHERE {' AND '.join(where)}" if where else ""

    rows = store.con.execute(
        f"""
        SELECT a.entity_id, coalesce(c.state, 'new'), c.assignee, c.priority,
               c.updated_at, coalesce(c.updated_by, ''), a.risk_score, a.rank
        FROM alerts a
        LEFT JOIN case_state c ON c.entity_id = a.entity_id
        {clause}
        ORDER BY a.rank
        LIMIT ?
        """,
        [*params, limit],
    ).fetchall()
    return [
        Case(entity_id=r[0], state=r[1], assignee=r[2], priority=r[3], updated_at=r[4],
             updated_by=r[5], risk_score=float(r[6]), rank=int(r[7]))
        for r in rows
    ]


def summary(store: Store) -> dict:
    """Counts by state, plus how much of the queue has been looked at at all."""
    counts = dict(
        store.con.execute(
            "SELECT state, count(*) FROM case_state GROUP BY state"
        ).fetchall()
    )
    total_alerts = store.con.execute("SELECT count(*) FROM alerts").fetchone()[0]
    touched = sum(counts.values())
    labelled = store.con.execute(
        "SELECT count(*) FROM analyst_feedback"
    ).fetchone()[0]
    return {
        "alerts": total_alerts,
        "untouched": max(total_alerts - touched, 0),
        "by_state": {s: int(counts.get(s, 0)) for s in STATES},
        "analyst_labels": int(labelled),
        "notes": int(
            store.con.execute("SELECT count(*) FROM case_note").fetchone()[0]
        ),
    }


def export_feedback(store: Store) -> list[dict]:
    return [
        {"entity_id": r[0], "label": int(r[1]), "author": r[2], "source": r[3],
         "created_at": r[4].isoformat()}
        for r in store.con.execute(
            "SELECT entity_id, label, author, source, created_at "
            "FROM analyst_feedback ORDER BY created_at"
        ).fetchall()
    ]


def import_feedback(store: Store, rows: list[dict], *, author: str = "import") -> int:
    """Load verdicts from a file, so labelling can happen away from this machine."""
    n = 0
    for row in rows:
        entity_id = str(row["entity_id"])
        label = int(row["label"])
        if _entity_exists(store, entity_id):
            record_feedback(store, entity_id, label, author=author, source="import")
            n += 1
    return n


def _json(value) -> str:
    return json.dumps(value, default=str)
