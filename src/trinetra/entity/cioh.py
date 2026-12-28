"""Entity resolution and IP attribution.

Two heuristics, both producing *evidence* rather than assertions:

**Common-input-ownership.** Every input of a transaction is presumed controlled
by whoever signed it, so all input addresses of a transaction are unioned into
one entity. This is the standard first step in real chain analysis. It is also
defeated by CoinJoin and other collaborative spending, which merge unrelated
parties into one apparent entity -- stated in the write-up rather than glossed.

**First-relay attribution.** The earliest peer observed relaying a transaction
is the likely originator. Confidence rises with how many independent
transactions of the same entity that peer led, and falls when the peer leads
transactions for many different entities (a busy relay proves little; a rare one
proves a lot -- the same inverse-frequency logic as TF-IDF). NAT, VPN and Tor
all break the association, so a link is never treated as an identification.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

import pyarrow as pa

from trinetra.entity.unionfind import UnionFind
from trinetra.store.duckdb_store import Store


@dataclass
class ClusterStats:
    addresses: int = 0
    entities: int = 0
    largest_entity: int = 0
    transactions_attributed: int = 0
    ip_links: int = 0
    change_links: int = 0
    mean_addresses_per_entity: float = 0.0


def cluster_addresses(store: Store) -> ClusterStats:
    """Run common-input-ownership clustering and first-relay attribution."""
    con = store.con
    stats = ClusterStats()

    # ---- common-input-ownership -------------------------------------------
    uf = UnionFind()
    rows = con.execute(
        "SELECT txid, list(address ORDER BY address) FROM tx_inputs "
        "GROUP BY txid ORDER BY txid"
    ).fetchall()
    for _txid, addresses in rows:
        uf.union_all(list(addresses))

    # Outputs are added as singletons so an address that has only ever received
    # still exists as an entity and can be scored.
    for (address,) in con.execute(
        "SELECT DISTINCT address FROM tx_outputs ORDER BY address"
    ).fetchall():
        uf.add(address)

    stats.change_links = _apply_change_heuristic(store, uf)

    groups = uf.groups()
    stats.addresses = len(uf)
    stats.entities = len(groups)
    stats.largest_entity = max((len(v) for v in groups.values()), default=0)
    stats.mean_addresses_per_entity = stats.addresses / stats.entities if stats.entities else 0.0

    # Entity ids are derived from the cluster root via sorted(), which makes them
    # stable across runs *provided the roots are*. That proviso was missed
    # originally and the ids were not stable: Union-Find elects a root by size
    # and breaks ties on arrival order, and the query above used to group
    # without ordering. Two runs on identical data produced identical clusters
    # under different ids, which changed node insertion order downstream and
    # moved Louvain from 17 communities to 20. Both queries feeding the
    # structure are now fully ordered, so this comment is a fact rather than an
    # intention.
    roots = sorted(groups)
    root_to_id = {root: f"C{i:06d}" for i, root in enumerate(roots)}

    addr_rows = [(addr, root_to_id[root]) for root, members in groups.items() for addr in members]
    addr_table = pa.table(
        {
            "address": pa.array([r[0] for r in addr_rows], pa.string()),
            "entity_id": pa.array([r[1] for r in addr_rows], pa.string()),
        }
    )

    # The DELETE must commit before the INSERT. DuckDB's ART index cannot
    # handle removing and re-adding the same key inside one transaction -- a
    # documented index limitation -- and a full recompute re-inserts almost
    # every address, so every key collides.
    con.execute("DELETE FROM address_entity")
    with store.transaction() as c:
        c.register("_batch_ae", addr_table)
        c.execute("INSERT INTO address_entity SELECT address, entity_id FROM _batch_ae")
    con.unregister("_batch_ae")

    # ---- transaction -> originating entity --------------------------------
    con.execute("DELETE FROM tx_entity")
    with store.transaction() as c:
        c.execute(
            """
            INSERT INTO tx_entity (txid, entity_id)
            SELECT i.txid, min(ae.entity_id)
            FROM tx_inputs i
            JOIN address_entity ae ON ae.address = i.address
            GROUP BY i.txid
            """
        )
    stats.transactions_attributed = con.execute("SELECT count(*) FROM tx_entity").fetchone()[0]

    stats.ip_links = attribute_ips(store)

    store.audit(
        "cli", "cluster", target="address_entity",
        addresses=stats.addresses, entities=stats.entities,
        largest_entity=stats.largest_entity, ip_links=stats.ip_links,
    )
    return stats


def _apply_change_heuristic(store: Store, uf: UnionFind) -> int:
    """Union likely change outputs back into the spending entity.

    Common-input-ownership alone barely clusters anything on realistic data:
    outputs outnumber inputs several to one, so most addresses are received and
    never co-spent, and each stays a singleton. Real chain analysis pairs it
    with change detection, which is what actually grows clusters.

    An output is treated as change when, in one transaction:

    * its address has never been seen before (a freshly derived change address),
    * it is the *only* such output (two fresh outputs are ambiguous), and
    * its amount is not a round number (people pay round amounts; change is
      whatever is left over).

    Every one of these is defeasible -- a payment to a brand-new address with an
    awkward amount looks identical -- so this is scored evidence, not proof, and
    a wrong merge propagates. That is precisely why the write-up reports
    clustering quality against ground truth rather than asserting correctness.
    """
    con = store.con
    rows = con.execute(
        """
        SELECT t.txid,
               list(o.address ORDER BY o.idx) AS out_addrs,
               list(o.amount ORDER BY o.idx)  AS out_amounts,
               any_value(t.first_seen)        AS first_seen
        FROM transactions t
        JOIN tx_outputs o ON o.txid = t.txid
        GROUP BY t.txid
        ORDER BY any_value(t.first_seen), t.txid
        """
    ).fetchall()

    inputs_by_tx: dict[str, list[str]] = {}
    for txid, addrs in con.execute(
        "SELECT txid, list(address ORDER BY address) FROM tx_inputs "
        "GROUP BY txid ORDER BY txid"
    ).fetchall():
        inputs_by_tx[txid] = list(addrs)

    seen: set[str] = set()
    linked = 0

    for txid, out_addrs, out_amounts, _first_seen in rows:
        out_addrs = list(out_addrs)
        inputs = inputs_by_tx.get(txid)

        # Restricted to the classic two-output payment: one payment, one change.
        # Allowing any transaction with a single never-seen output was far too
        # permissive -- a payment to a brand-new counterparty address is
        # indistinguishable from change under that rule, and because union-find
        # merges are transitive, each false link welds two entities together
        # permanently. On a densely co-spending dataset the errors chained into
        # a single component holding 531 of 583 true entities and destroyed the
        # clustering entirely. False merges are the dominant failure mode of
        # address clustering, so this stays conservative on purpose: missing a
        # real change output costs recall, inventing one costs everything.
        if inputs and len(out_addrs) == 2:
            fresh = [
                (addr, amt)
                for addr, amt in zip(out_addrs, out_amounts, strict=True)
                if addr not in seen
            ]
            others = [
                amt
                for addr, amt in zip(out_addrs, out_amounts, strict=True)
                if addr in seen
            ]
            if len(fresh) == 1 and others:
                addr, amount = fresh[0]
                # Two corroborating conditions, not one: the candidate must look
                # like change (an awkward left-over amount) AND its sibling must
                # look like a deliberate payment (a round figure).
                candidate_is_awkward = int(amount.scaleb(8)) % 1_000_000 != 0
                sibling_is_round = int(others[0].scaleb(8)) % 1_000_000 == 0
                if candidate_is_awkward and sibling_is_round:
                    uf.union(inputs[0], addr)
                    linked += 1

        seen.update(out_addrs)
        seen.update(inputs or ())

    return linked


def attribute_ips(store: Store) -> int:
    """Link IPs to entities from first-relay evidence.

    The confidence blends two things: how many of the entity's transactions this
    peer led, and how specific the peer is to that entity. A peer that leads
    transactions for fifty different entities is a relay, not an origin.
    """
    con = store.con

    con.execute("DELETE FROM ip_entity_link")
    rows = con.execute(
        """
        WITH first_relay AS (
            SELECT txid, src_ip,
                   row_number() OVER (PARTITION BY txid ORDER BY ts, src_ip) AS rn
            FROM observations
        ),
        leader AS (
            SELECT f.txid, f.src_ip, te.entity_id
            FROM first_relay f
            JOIN tx_entity te ON te.txid = f.txid
            WHERE f.rn = 1
        ),
        pair AS (
            SELECT src_ip, entity_id, count(*) AS observations
            FROM leader GROUP BY src_ip, entity_id
        ),
        ip_total AS (
            SELECT src_ip, count(DISTINCT entity_id) AS entity_spread,
                   sum(observations) AS ip_observations
            FROM pair GROUP BY src_ip
        ),
        entity_total AS (
            SELECT entity_id, sum(observations) AS entity_observations
            FROM pair GROUP BY entity_id
        )
        SELECT p.src_ip, p.entity_id, p.observations,
               p.observations::DOUBLE / e.entity_observations AS share_of_entity,
               t.entity_spread
        FROM pair p
        JOIN ip_total t ON t.src_ip = p.src_ip
        JOIN entity_total e ON e.entity_id = p.entity_id
        """
    ).fetchall()

    links = []
    for ip, entity_id, observations, share, spread in rows:
        # Inverse-frequency weighting: specificity collapses as a peer leads for
        # more entities. log keeps a peer seen for 2 entities from being
        # discarded outright.
        specificity = 1.0 / (1.0 + math.log1p(max(spread - 1, 0)))
        # Repeated independent sightings raise confidence, with diminishing
        # returns -- one sighting is weak evidence, ten is not ten times stronger.
        support = 1.0 - math.exp(-observations / 3.0)
        confidence = round(min(0.99, share * specificity * support), 4)
        if confidence >= 0.01:
            links.append((ip, entity_id, "first_relay", int(observations), confidence))

    if not links:
        return 0

    table = pa.table(
        {
            "ip": pa.array([r[0] for r in links], pa.string()),
            "entity_id": pa.array([r[1] for r in links], pa.string()),
            "evidence_type": pa.array([r[2] for r in links], pa.string()),
            "observations": pa.array([r[3] for r in links], pa.int32()),
            "confidence": pa.array([r[4] for r in links], pa.float64()),
        }
    )
    with store.transaction() as c:
        c.register("_batch_link", table)
        c.execute("INSERT INTO ip_entity_link SELECT * FROM _batch_link ON CONFLICT DO NOTHING")
    con.unregister("_batch_link")
    return len(links)


def cluster_quality(store: Store, truth_csv) -> dict:
    """Compare discovered entities against ground truth, if it is available.

    Reported as adjusted Rand index over addresses. Kept separate from the
    pipeline: ground truth is evaluation input, never a pipeline input.
    """
    import csv

    from sklearn.metrics import adjusted_rand_score

    truth: dict[str, str] = {}
    with open(truth_csv, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            truth[row["address"]] = row["entity_id"]

    pred_rows = store.con.execute("SELECT address, entity_id FROM address_entity").fetchall()
    pairs = [(truth[a], p) for a, p in pred_rows if a in truth]
    if not pairs:
        return {"matched_addresses": 0}

    # Addresses that were spent at least once. Only these carry any co-spend
    # evidence, so only these are linkable even in principle.
    spendable = {
        row[0] for row in store.con.execute("SELECT DISTINCT address FROM tx_inputs").fetchall()
    }
    linkable = [(truth[a], p) for a, p in pred_rows if a in truth and a in spendable]

    out = {
        "matched_addresses": len(pairs),
        "adjusted_rand_index": round(
            adjusted_rand_score([t for t, _ in pairs], [p for _, p in pairs]), 4
        ),
        "true_entities": len({t for t, _ in pairs}),
        "predicted_entities": len({p for _, p in pairs}),
        "computed_at": datetime.now(UTC).isoformat(),
    }

    # The headline figure above is bounded below its true ceiling: it scores
    # every address, including ones that were received once and never spent.
    # Those have no co-spend evidence whatsoever, so no algorithm could link
    # them -- the limit is the evidence, not the method. The restricted figure
    # measures the heuristics on the addresses they can actually reason about.
    # Both are reported; quoting only the flattering one would be dishonest.
    if linkable:
        out["spendable_addresses"] = len(linkable)
        out["adjusted_rand_index_spendable"] = round(
            adjusted_rand_score([t for t, _ in linkable], [p for _, p in linkable]), 4
        )
        out["unlinkable_share"] = round(1 - len(linkable) / len(pairs), 4)
    return out
