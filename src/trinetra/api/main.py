"""FastAPI application: JSON API plus the dashboard, from one process.

Binds to loopback only. There is no authentication because there is no network
surface -- this is a single-analyst offline tool, and adding a login screen
would be security theatre rather than security.

The endpoints here are the durable part of the interface. The interim static
dashboard and the React SPA that replaces it in Phase 5 both consume exactly
this API, so replacing the front end costs nothing on the server side.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from trinetra import __version__
from trinetra.config import PATHS
from trinetra.store.duckdb_store import Store

app = FastAPI(title="Trinetra", version=__version__, docs_url="/api/docs")

STATIC_DIR = PATHS.root / "frontend" / "static"


def _store() -> Store:
    """Read-only connection per request.

    DuckDB allows one writer; opening read-only keeps the API from ever blocking
    a pipeline run, so the dashboard stays usable while data is being ingested.
    """
    return Store(read_only=True)


def _json_safe(value: Any) -> Any:
    """Make a DuckDB value JSON-representable.

    ``Decimal`` is the case that matters. JSON has no decimal type, so it would
    otherwise serialize as a *string* and every arithmetic operation in the
    client silently breaks -- which is exactly what happened: the transaction
    table called ``.toFixed()`` on what it assumed was a number and blanked the
    page.

    Converting to float is lossless here, which is worth stating because it
    looks like it should not be: the entire 21-million-BTC supply is 2.1e15
    satoshis, comfortably inside float64's 9e15 exact-integer range. Exactness
    still lives in the database, where the arithmetic actually happens; this is
    a presentation boundary.
    """
    if isinstance(value, Decimal):
        return float(value)
    return value


def _rows(cur) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    return [
        {k: _json_safe(v) for k, v in zip(cols, row, strict=True)} for row in cur.fetchall()
    ]


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "version": __version__}


@app.get("/api/stats")
def stats() -> dict:
    """Headline counts for the overview strip."""
    with _store() as s:
        counts = s.table_counts()
        geo = s.con.execute(
            "SELECT count(DISTINCT country) FROM ip_geo WHERE country IS NOT NULL"
        ).fetchone()[0]
        anon = s.con.execute(
            "SELECT count(*) FROM ip_geo WHERE is_anonymizer"
        ).fetchone()[0]
        manifest = _rows(
            s.con.execute(
                "SELECT source_file, format, rows_total, rows_accepted, rows_quarantined, "
                "sha256, ingested_at FROM ingest_manifest ORDER BY ingested_at DESC LIMIT 5"
            )
        )
        model = s.con.execute("SELECT any_value(model) FROM alerts").fetchone()[0]
        return {
            "observations": counts.get("observations", 0),
            "transactions": counts.get("transactions", 0),
            "addresses": counts.get("address_entity", 0),
            # Clusters holding more than one address. A cluster of a single
            # never-spent address is an unresolved address, not a resolved
            # entity, and counting those as "entities" produced a headline
            # figure larger than the address count it came from.
            "entities": s.con.execute(
                "SELECT count(*) FROM (SELECT entity_id FROM address_entity "
                "GROUP BY entity_id HAVING count(*) > 1)"
            ).fetchone()[0],
            "unresolved_addresses": s.con.execute(
                "SELECT count(*) FROM (SELECT entity_id FROM address_entity "
                "GROUP BY entity_id HAVING count(*) = 1)"
            ).fetchone()[0],
            "entities_scored": counts.get("entity_features", 0),
            "alerts": counts.get("alerts", 0),
            "ip_links": counts.get("ip_entity_link", 0),
            "distinct_ips": counts.get("ip_geo", 0),
            "countries": geo,
            "anonymizer_ips": anon,
            "quarantined": counts.get("quarantine", 0),
            "model": model,
            "manifest": manifest,
        }


@app.get("/api/alerts")
def alerts(limit: int = 100, offset: int = 0) -> dict:
    with _store() as s:
        rows = _rows(
            s.con.execute(
                """
                SELECT a.rank, a.entity_id, a.risk_score, a.model, a.top_factors,
                       a.typology, a.typology_prob,
                       f.tx_count, f.total_out, f.distinct_ips, f.distinct_countries,
                       f.anonymizer_frac, f.n_addresses
                FROM alerts a
                LEFT JOIN entity_features f ON f.entity_id = a.entity_id
                ORDER BY a.rank LIMIT ? OFFSET ?
                """,
                [limit, offset],
            )
        )
        for r in rows:
            r["top_factors"] = json.loads(r["top_factors"] or "[]")
        total = s.con.execute("SELECT count(*) FROM alerts").fetchone()[0]
        return {"total": total, "alerts": rows}


@app.get("/api/entity/{entity_id}")
def entity(entity_id: str) -> dict:
    with _store() as s:
        feat = _rows(
            s.con.execute("SELECT * FROM entity_features WHERE entity_id = ?", [entity_id])
        )
        if not feat:
            raise HTTPException(status_code=404, detail=f"unknown entity {entity_id}")

        alert = _rows(s.con.execute("SELECT * FROM alerts WHERE entity_id = ?", [entity_id]))
        if alert:
            alert[0]["top_factors"] = json.loads(alert[0]["top_factors"] or "[]")

        # Every IP link carries the evidence that produced it, so the panel can
        # show why the association exists rather than just asserting it.
        ips = _rows(
            s.con.execute(
                """
                SELECT l.ip, l.evidence_type, l.observations, l.confidence,
                       g.country, g.city, g.asn, g.asn_org, g.is_anonymizer
                FROM ip_entity_link l
                LEFT JOIN ip_geo g ON g.ip = l.ip
                WHERE l.entity_id = ?
                ORDER BY l.confidence DESC LIMIT 25
                """,
                [entity_id],
            )
        )
        txs = _rows(
            s.con.execute(
                """
                SELECT t.txid, t.first_seen, t.n_inputs, t.n_outputs,
                       t.total_output, t.fee, t.script_type
                FROM tx_entity te JOIN transactions t ON t.txid = te.txid
                WHERE te.entity_id = ?
                ORDER BY t.first_seen DESC LIMIT 25
                """,
                [entity_id],
            )
        )
        addresses = [
            r["address"]
            for r in _rows(
                s.con.execute(
                    "SELECT address FROM address_entity WHERE entity_id = ? LIMIT 20",
                    [entity_id],
                )
            )
        ]
        return {
            "entity_id": entity_id,
            "features": feat[0],
            "alert": alert[0] if alert else None,
            "ips": ips,
            "transactions": txs,
            "addresses": addresses,
        }


@app.get("/api/graph/{entity_id}")
def graph(entity_id: str, limit: int = 60) -> dict:
    """A bounded neighbourhood around one entity.

    The full graph is never returned. Link analysis is always a capped k-hop
    neighbourhood -- rendering a hundred thousand nodes helps nobody and would
    lock up the browser.
    """
    with _store() as s:
        nodes: dict[str, dict] = {entity_id: {"id": entity_id, "type": "entity", "root": True}}
        edges: list[dict] = []

        counterparties = s.con.execute(
            """
            SELECT ae.entity_id AS other, count(*) AS n, sum(o.amount)::DOUBLE AS value
            FROM tx_entity te
            JOIN tx_outputs o ON o.txid = te.txid
            JOIN address_entity ae ON ae.address = o.address
            WHERE te.entity_id = ? AND ae.entity_id <> ?
            GROUP BY ae.entity_id ORDER BY n DESC, other LIMIT ?
            """,
            [entity_id, entity_id, limit],
        ).fetchall()
        for other, n, value in counterparties:
            nodes.setdefault(other, {"id": other, "type": "entity"})
            edges.append({
                "source": entity_id, "target": other, "kind": "pays",
                "weight": int(n), "value": round(float(value or 0), 4),
            })

        # Who paid this entity. The neighbourhood used to follow money out
        # only, so a collection point -- dozens of victims paying in, one sweep
        # out -- drew as a single edge, and "who paid this address", the first
        # question an investigator asks, had no answer on screen.
        payers = s.con.execute(
            """
            SELECT te.entity_id AS other, count(DISTINCT o.txid) AS n,
                   sum(o.amount)::DOUBLE AS value
            FROM tx_outputs o
            JOIN address_entity ae ON ae.address = o.address
            JOIN tx_entity te      ON te.txid = o.txid
            WHERE ae.entity_id = ? AND te.entity_id <> ?
            GROUP BY te.entity_id ORDER BY n DESC, other LIMIT ?
            """,
            [entity_id, entity_id, limit],
        ).fetchall()
        for other, n, value in payers:
            nodes.setdefault(other, {"id": other, "type": "entity"})
            edges.append({
                "source": other, "target": entity_id, "kind": "pays",
                "weight": int(n), "value": round(float(value or 0), 4),
            })

        ips = s.con.execute(
            """
            SELECT l.ip, l.confidence, g.country, g.is_anonymizer
            FROM ip_entity_link l LEFT JOIN ip_geo g ON g.ip = l.ip
            WHERE l.entity_id = ? ORDER BY l.confidence DESC LIMIT 12
            """,
            [entity_id],
        ).fetchall()
        for ip, confidence, country, is_anon in ips:
            nodes[ip] = {
                "id": ip, "type": "ip", "country": country,
                "anonymizer": bool(is_anon),
            }
            edges.append({
                "source": ip, "target": entity_id, "kind": "relayed",
                "confidence": round(float(confidence), 3),
            })

        return {"root": entity_id, "nodes": list(nodes.values()), "edges": edges}


@app.get("/api/overview/distribution")
def risk_distribution() -> dict:
    """Risk scores bucketed for the overview histogram."""
    with _store() as s:
        rows = _rows(
            s.con.execute(
                """
                SELECT (floor(risk_score / 5) * 5)::INTEGER AS bucket, count(*) AS count
                FROM alerts GROUP BY bucket ORDER BY bucket
                """
            )
        )
        return {"buckets": rows}


@app.get("/api/overview/timeline")
def timeline() -> dict:
    """Daily transaction and observation volume."""
    with _store() as s:
        return {
            "days": _rows(
                s.con.execute(
                    """
                    SELECT strftime(date_trunc('day', ts), '%Y-%m-%d') AS day,
                           count(*)                    AS observations,
                           count(DISTINCT txid)        AS transactions
                    FROM observations GROUP BY day ORDER BY day
                    """
                )
            )
        }


@app.get("/api/overview/scripts")
def script_mix() -> dict:
    with _store() as s:
        return {
            "scripts": _rows(
                s.con.execute(
                    "SELECT script_type, count(*) AS count FROM transactions "
                    "GROUP BY script_type ORDER BY count DESC"
                )
            )
        }


@app.get("/api/geo/relays")
def geo_relays() -> dict:
    """Relay origins by country, for the offline map.

    Countries are returned as ISO alpha-2 codes; the frontend maps them onto
    bundled Natural Earth polygons. Six small island and city states in our data
    have no shape in the 110m dataset -- they are returned anyway and listed
    beside the map rather than silently dropped.
    """
    with _store() as s:
        return {
            "countries": _rows(
                s.con.execute(
                    """
                    SELECT g.country,
                           count(DISTINCT g.ip)  AS ips,
                           count(*)              AS observations,
                           sum(CASE WHEN g.is_anonymizer THEN 1 ELSE 0 END) AS anonymizer_obs
                    FROM observations o JOIN ip_geo g ON g.ip = o.src_ip
                    WHERE g.country IS NOT NULL
                    GROUP BY g.country ORDER BY observations DESC
                    """
                )
            )
        }


@app.get("/api/entities/search")
def entity_search(q: str, limit: int = 20) -> dict:
    """Look up an entity by its id, or by any address it controls."""
    with _store() as s:
        term = q.strip()
        by_entity = _rows(
            s.con.execute(
                "SELECT entity_id, tx_count, total_out, distinct_ips FROM entity_features "
                "WHERE entity_id ILIKE ? ORDER BY entity_id LIMIT ?",
                [f"%{term}%", limit],
            )
        )
        by_address = _rows(
            s.con.execute(
                "SELECT ae.address, ae.entity_id FROM address_entity ae "
                "WHERE ae.address ILIKE ? LIMIT ?",
                [f"%{term}%", limit],
            )
        )
        return {"entities": by_entity, "addresses": by_address}


@app.get("/api/quarantine")
def quarantine() -> dict:
    with _store() as s:
        return {
            "reasons": _rows(
                s.con.execute(
                    "SELECT reason, count(*) AS count FROM quarantine "
                    "GROUP BY reason ORDER BY count DESC LIMIT 20"
                )
            )
        }


@app.get("/api/audit")
def audit() -> dict:
    """The chain-of-custody trail: who ran what, against which data, when."""
    with _store() as s:
        rows = _rows(
            s.con.execute(
                "SELECT ts, actor, action, target, detail FROM audit_log "
                "ORDER BY audit_id DESC LIMIT 30"
            )
        )
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
        return {"events": rows}


#: Evaluation artifacts, newest-relevant first. These are written by
#: ``trinetra eval --out`` rather than computed per request: the ablation runs
#: 5x5 repeated cross-validation over six feature sets and takes minutes, which
#: is not something an HTTP handler should ever attempt.
_EVAL_DIR = PATHS.root / "docs" / "ppt-assets"


@app.get("/api/model/metrics")
def model_metrics() -> dict:
    """Detection quality, measured, with the negative results included.

    This endpoint exists because the honest version of the story is the more
    persuasive one and it was previously buried in a markdown file. The
    dashboard can now show what the model *fails* at -- fan-in recall, the
    feature groups that measurably do nothing -- next to what it succeeds at.
    """
    latest = _EVAL_DIR / "eval-final.json"
    if not latest.is_file():
        raise HTTPException(404, "no evaluation artifact -- run `trinetra eval --out`")

    payload = json.loads(latest.read_text(encoding="utf-8"))

    # Whichever artifact actually carries an ablation, newest first. A fixed
    # filename was wrong: the ablation lands in whatever file the last
    # `eval --ablation --out` was pointed at, and eval-ablation.json is simply
    # an older report that predates the ablation ever being persisted.
    if "ablation" not in payload:
        for candidate in sorted(
            _EVAL_DIR.glob("eval-*.json"), key=lambda f: f.stat().st_mtime, reverse=True
        ):
            try:
                ab = json.loads(candidate.read_text(encoding="utf-8")).get("ablation")
            except (OSError, ValueError):
                continue
            if ab:
                payload["ablation"] = ab
                payload["ablation_source"] = candidate.name
                break

    payload["cross_validated"] = _cross_validated(payload.get("scored_entities"))

    return payload


def _cross_validated(scored_entities: int | None) -> dict:
    """The supervised leg's cross-validated PR-AUC, as `train` recorded it.

    The evaluation artifact's own ``pr_auc`` ranks the 200-alert queue with
    every unflagged entity scored zero -- a legitimate operational measure, but
    it sat alone on the dashboard's headline tile while every document led with
    the cross-validated figure, so the two read as a contradiction.

    The two artifacts are written by different commands, so they are paired
    only when they describe the same scored population; a mismatch is reported
    rather than silently served as if it belonged with the rest of the page.
    """
    manifest = PATHS.models / "manifest.json"
    if not manifest.is_file():
        return {"available": False, "reason": "no trained model -- run `trinetra train`"}
    try:
        m = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"available": False, "reason": "models/manifest.json is unreadable"}
    if "cv_pr_auc_mean" not in m:
        return {"available": False, "reason": "manifest records no cross-validated score"}
    if scored_entities is not None and m.get("entities") != scored_entities:
        return {
            "available": False,
            "reason": f"trained on {m.get('entities')} entities, evaluated on "
                      f"{scored_entities} -- re-run `trinetra train` and `trinetra eval`",
        }
    return {
        "available": True,
        "model": m.get("model"),
        "pr_auc_mean": m["cv_pr_auc_mean"],
        "pr_auc_std": m.get("cv_pr_auc_std"),
        "trained_at": m.get("trained_at"),
    }


@app.get("/api/model/calibration")
def model_calibration() -> dict:
    """Reliability of the displayed probability, as measured when it was fitted.

    A risk score nobody has calibrated is an index, not a probability, and
    presenting one as the other is the quiet way an investigative tool starts
    lying.

    These bins are read from the artifact `fuse` writes rather than recomputed
    here, and the distinction matters: the `alerts` table holds only the
    top-ranked entities, so a Brier score computed from it is measured over a
    deliberately high-risk subset and comes out roughly five times the model's
    actual value. Serving that under the label "Brier" would be exactly the
    error this panel is meant to expose.
    """
    artifact = PATHS.models / "fused_v1.json"
    if not artifact.is_file():
        raise HTTPException(404, "no calibrated model -- run `trinetra fuse`")

    payload = json.loads(artifact.read_text(encoding="utf-8"))
    return {
        "model": payload.get("model"),
        "computed_at": payload.get("computed_at"),
        "entities": payload.get("entities"),
        "bins": payload.get("calibration_bins", []),
        "brier": payload.get("brier_after"),
        "brier_before": payload.get("brier_before"),
    }


@app.get("/api/clusters")
def clusters(limit: int = 40) -> dict:
    """Behavioural clusters -- the problem statement's "cluster entities".

    Distinct from entity resolution, which answers "which addresses are one
    wallet". This answers "which wallets behave alike", and is the only
    mechanism here that can surface a pattern nobody labelled.
    """
    with _store() as s:
        exists = s.con.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_name = 'entity_cluster'"
        ).fetchone()[0]
        if not exists:
            raise HTTPException(404, "no behavioural clusters -- run `trinetra discover`")

        return {
            "clusters": _rows(
                s.con.execute(
                    """
                    SELECT c.behaviour_cluster              AS cluster_id,
                           count(*)                          AS size,
                           avg(f.tx_count)                   AS mean_tx,
                           avg(f.total_out)                  AS mean_volume,
                           avg(f.distinct_countries)         AS mean_countries,
                           avg(f.burst_peak_ratio)           AS mean_burst
                    FROM entity_cluster c
                    JOIN entity_features f ON f.entity_id = c.entity_id
                    GROUP BY c.behaviour_cluster
                    ORDER BY size DESC
                    LIMIT ?
                    """,
                    [limit],
                )
            )
        }


# --------------------------------------------------------------------------- #
# case management, watchlists, analyst feedback                                #
# --------------------------------------------------------------------------- #
#
# These are the only endpoints that write. Everything else in this file reads,
# which is why the rest can share one read-only connection per request and these
# cannot -- DuckDB permits a single writer, so a write here briefly takes the
# lock the pipeline also wants. That is acceptable for a single-analyst tool and
# would not be for a multi-user one; the trade is recorded rather than assumed.


def _write_store() -> Store:
    return Store(read_only=False)


@app.get("/api/cases")
def cases(state: str | None = None, assignee: str | None = None,
          limit: int = 100, include_closed: bool = False) -> dict:
    """The triage queue, with the analyst overlay on top of the model ranking."""
    from trinetra.alerts.triage import CLOSED_STATES, queue, summary

    with _store() as s:
        rows = queue(s, state=state, assignee=assignee,
                     limit=limit if (include_closed or state) else limit * 3)
        if not include_closed and not state:
            rows = [c for c in rows if c.state not in CLOSED_STATES][:limit]
        return {"summary": summary(s), "cases": [c.to_dict() for c in rows]}


@app.get("/api/case/{entity_id}")
def case_detail(entity_id: str) -> dict:
    from trinetra.alerts.triage import get

    with _store() as s:
        return get(s, entity_id).to_dict()


@app.post("/api/case/{entity_id}")
def case_update(entity_id: str, payload: dict) -> dict:
    """Move a case, and/or attach a note.

    A terminal state also records an analyst label -- see `alerts.triage`.
    """
    from trinetra.alerts.triage import TriageError, add_note, get, set_state

    actor = str(payload.get("actor") or "analyst")
    state = payload.get("state")
    note = payload.get("note")

    store = _write_store()
    try:
        if state:
            case = set_state(store, entity_id, str(state), actor=actor,
                             assignee=payload.get("assignee"),
                             priority=payload.get("priority"),
                             note=str(note) if note else None)
        elif note:
            add_note(store, entity_id, str(note), author=actor)
            case = get(store, entity_id)
        else:
            raise HTTPException(400, "provide at least a state or a note")
        return case.to_dict()
    except TriageError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        store.close()


@app.get("/api/review")
def review_queue(limit: int = 10) -> dict:
    """What to label next, by uncertainty blended with the model's own risk."""
    from trinetra.models.feedback import next_for_review

    with _store() as s:
        items = next_for_review(s, limit=limit)
        return {"items": [
            {"entity_id": i.entity_id, "risk_score": i.risk_score, "rank": i.rank,
             "uncertainty": i.uncertainty, "value": i.value, "state": i.state,
             "reason": i.reason}
            for i in items
        ]}


@app.get("/api/watchlist")
def watchlist_view(limit: int = 60) -> dict:
    """Watched identifiers and everything they currently touch."""
    from trinetra.alerts.watchlist import entries, matches

    with _store() as s:
        hits = matches(s)[:limit]
        return {
            "entries": entries(s),
            "matches": [
                {"kind": m.kind, "value": m.value, "label": m.label,
                 "entity_id": m.entity_id, "risk_score": m.risk_score,
                 "rank": m.rank, "detail": m.detail}
                for m in hits
            ],
        }


@app.post("/api/watchlist")
def watchlist_add(payload: dict) -> dict:
    from trinetra.alerts.watchlist import WatchlistError, add, entries

    store = _write_store()
    try:
        add(store, str(payload.get("kind", "")), str(payload.get("value", "")),
            label=payload.get("label"), actor=str(payload.get("actor") or "analyst"))
        return {"entries": entries(store)}
    except WatchlistError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        store.close()


@app.delete("/api/watchlist/{kind}/{value}")
def watchlist_remove(kind: str, value: str) -> dict:
    from trinetra.alerts.watchlist import entries, remove

    store = _write_store()
    try:
        removed = remove(store, kind, value)
        return {"removed": removed, "entries": entries(store)}
    finally:
        store.close()


@app.get("/api/queries")
def queries_list() -> dict:
    from trinetra.alerts.watchlist import saved_queries

    with _store() as s:
        return {"queries": saved_queries(s)}


@app.get("/api/queries/{name}")
def queries_run(name: str, limit: int = 100) -> dict:
    from trinetra.alerts.watchlist import WatchlistError, run_query

    with _store() as s:
        try:
            return {"name": name, "rows": run_query(s, name, limit=limit)}
        except WatchlistError as exc:
            raise HTTPException(404, str(exc)) from exc


DIST_DIR = PATHS.root / "frontend" / "dist"


@app.get("/")
def index():
    """Serve the React build when present, else the interim page.

    The fallback is deliberate: the interim dashboard keeps working until the
    SPA reaches parity, so a broken or missing frontend build can never leave
    the project without a demonstrable interface.
    """
    if (DIST_DIR / "index.html").is_file():
        return RedirectResponse(url="/app/")
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/legacy")
def legacy() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

if (DIST_DIR / "assets").is_dir():
    app.mount("/app/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="spa-assets")


@app.get("/app/{full_path:path}")
def spa(full_path: str):
    """Serve the SPA, falling back to index.html for client-side routes.

    ``StaticFiles(html=True)`` only serves index.html for directory paths, so a
    deep link like /app/alerts 404s under it. The router lives in the browser,
    so any path that is not a real file has to return the shell and let React
    resolve it -- otherwise refreshing the page breaks every view but the first.
    """
    candidate = DIST_DIR / full_path
    if full_path and candidate.is_file():
        return FileResponse(candidate)
    index_file = DIST_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    raise HTTPException(status_code=404, detail="frontend build not found; run npm run build")
