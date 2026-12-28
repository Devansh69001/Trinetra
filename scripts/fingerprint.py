"""Fingerprint the pipeline's derived state, for comparing two runs.

Counts are not enough. Two runs once agreed on every count -- 661,917
addresses, 5,821 nodes, 67,500 edges -- and disagreed on the labelling, which
is why they produced 20 Louvain communities against 17. This hashes the actual
address -> entity_id mapping, the graph metrics, and the final alert ordering:
the things that have to be identical for "reproducible" to mean anything.

Usage:
    python scripts/fingerprint.py [label]          # print
    python scripts/fingerprint.py A > a.txt; ...; python scripts/fingerprint.py B > b.txt
    diff <(cut -d' ' -f2- a.txt) <(cut -d' ' -f2- b.txt)
"""

from __future__ import annotations

import hashlib
import sys

from trinetra.store.duckdb_store import Store


def sha(rows) -> str:
    return hashlib.sha256(repr(rows).encode()).hexdigest()[:24]


def main() -> int:
    label = sys.argv[1] if len(sys.argv) > 1 else "RUN"
    s = Store(read_only=True)
    try:
        q = s.con.execute
        addr = q("SELECT address, entity_id FROM address_entity ORDER BY address").fetchall()
        txe = q("SELECT txid, entity_id FROM tx_entity ORDER BY txid").fetchall()
        graph = q(
            "SELECT entity_id, community_size, pagerank, betweenness, core_number "
            "FROM entity_graph ORDER BY entity_id"
        ).fetchall()
        feats = q(
            "SELECT entity_id, tx_count, fresh_output_ratio, dst_concentration, emb_00 "
            "FROM entity_features ORDER BY entity_id"
        ).fetchall()
        alerts = q("SELECT entity_id, rank, risk_score FROM alerts ORDER BY rank").fetchall()
        clusters = q(
            "SELECT entity_id, behaviour_cluster FROM entity_cluster ORDER BY entity_id"
        ).fetchall()
    finally:
        s.close()

    print(f"{label} address_entity = {sha(addr)}  ({len(addr):,} rows)")
    print(f"{label} tx_entity      = {sha(txe)}")
    print(f"{label} entity_graph   = {sha(graph)}")
    print(f"{label} features       = {sha(feats)}")
    print(f"{label} alert_order    = {sha(alerts)}")
    print(f"{label} clusters       = {sha(clusters)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
