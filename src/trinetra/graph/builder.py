"""Entity transaction graph: construction and structural metrics.

Nodes are resolved entities; a directed edge A -> B means A produced an output
paid to an address B controls. Edges carry the number of transactions and the
value moved.

Why this layer earns its place: the feature set up to this point describes each
entity *in isolation* -- how much it moves, how often, from how many IPs. That
is blind to shape. A layering fan-out and a mining pool both have high out-degree
and high volume; what separates them is the structure of the neighbourhood
around them. The first evaluation showed exactly this gap -- fan-out recall 25%,
fan-in 0%, while temporally-distinctive typologies like mixers scored 75%.

The graph is built at entity level rather than address level deliberately. An
address-level graph has hundreds of thousands of nodes, most of them singletons
with one edge, and its structural metrics describe the clustering heuristics'
output more than they describe behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass

import networkx as nx
import pyarrow as pa

from trinetra.store.duckdb_store import Store

#: Betweenness is O(V*E) exactly. On a graph this size that is minutes, so it is
#: estimated from a sample of source nodes -- the ranking is what matters, not
#: the absolute values.
_BETWEENNESS_SAMPLES = 320

#: Per-entity graph metric columns, in the order the table declares them.
GRAPH_COLUMNS = (
    "in_degree", "out_degree", "degree_ratio", "in_value", "out_value",
    "value_throughput", "pagerank", "core_number", "clustering_coeff",
    "betweenness", "community_size",
)


@dataclass
class GraphStats:
    nodes: int = 0
    edges: int = 0
    components: int = 0
    largest_component: int = 0
    communities: int = 0
    mean_degree: float = 0.0
    density: float = 0.0


#: Minimum transactions for an entity to be a graph node.
#:
#: Most clusters are a single never-spent address with one inbound edge. They
#: inflate the node count by two orders of magnitude, contribute no structure,
#: and are never scored -- but they dominate the cost of betweenness and
#: Louvain, which is what turned a 500k-row graph build into a ten-minute
#: operation. Restricting the graph to entities that are actually scored makes
#: it both far faster and more meaningful.
MIN_TX_FOR_NODE = 2


def build_entity_graph(store: Store) -> nx.DiGraph:
    """Construct the directed entity-to-entity payment graph."""
    rows = store.con.execute(
        f"""
        WITH active AS (
            SELECT entity_id FROM tx_entity
            GROUP BY entity_id HAVING count(*) >= {MIN_TX_FOR_NODE}
        )
        SELECT te.entity_id            AS src,
               ae.entity_id            AS dst,
               count(DISTINCT o.txid)  AS txns,
               sum(o.amount)::DOUBLE   AS value
        FROM tx_entity te
        JOIN tx_outputs o      ON o.txid = te.txid
        JOIN address_entity ae ON ae.address = o.address
        JOIN active a_src      ON a_src.entity_id = te.entity_id
        JOIN active a_dst      ON a_dst.entity_id = ae.entity_id
        WHERE ae.entity_id <> te.entity_id
        GROUP BY te.entity_id, ae.entity_id
        -- Explicit ordering is load-bearing, not cosmetic. SQL does not promise
        -- an order for GROUP BY, so node insertion order into the graph varied
        -- between platforms; Louvain is seeded but partitions depend on
        -- insertion order, and the same seed produced 9 communities on Windows
        -- and 7 under WSL. A demo that cannot be reproduced is not a demo.
        ORDER BY src, dst
        """
    ).fetchall()

    g = nx.DiGraph()
    for src, dst, txns, value in rows:
        g.add_edge(src, dst, txns=int(txns), value=float(value or 0.0))
    return g


def compute_metrics(g: nx.DiGraph) -> tuple[dict[str, dict], GraphStats]:
    """Structural metrics per node, plus a summary of the graph itself."""
    stats = GraphStats(nodes=g.number_of_nodes(), edges=g.number_of_edges())
    if stats.nodes == 0:
        return {}, stats

    undirected = g.to_undirected()
    components = list(nx.connected_components(undirected))
    stats.components = len(components)
    stats.largest_component = max((len(c) for c in components), default=0)
    stats.mean_degree = 2 * stats.edges / stats.nodes
    stats.density = nx.density(g)

    pagerank = nx.pagerank(g, alpha=0.85, weight="txns")

    # k-core needs a simple graph without self-loops.
    simple = nx.Graph(undirected)
    simple.remove_edges_from(nx.selfloop_edges(simple))
    core = nx.core_number(simple)
    clustering = nx.clustering(simple)

    k = min(_BETWEENNESS_SAMPLES, stats.nodes)
    betweenness = nx.betweenness_centrality(simple, k=k, seed=42, normalized=True)

    # Louvain finds densely-connected groups -- an entity's community and its
    # size say something no per-entity statistic can: whether it sits inside a
    # tight cluster of mutual counterparties or on the periphery.
    communities = nx.community.louvain_communities(simple, seed=42)
    stats.communities = len(communities)
    community_of: dict[str, int] = {}
    community_size: dict[str, int] = {}
    for idx, members in enumerate(communities):
        for node in members:
            community_of[node] = idx
            community_size[node] = len(members)

    metrics: dict[str, dict] = {}
    for node in g.nodes:
        in_deg = g.in_degree(node)
        out_deg = g.out_degree(node)
        in_value = sum(d.get("value", 0.0) for _u, _v, d in g.in_edges(node, data=True))
        out_value = sum(d.get("value", 0.0) for _u, _v, d in g.out_edges(node, data=True))
        metrics[node] = {
            "in_degree": in_deg,
            "out_degree": out_deg,
            # Above 1 the entity fans out (a splitter); below 1 it fans in (a
            # collector). These are the two layering shapes the isolated
            # features could not see.
            "degree_ratio": (out_deg / in_deg) if in_deg else float(out_deg),
            "in_value": in_value,
            "out_value": out_value,
            "value_throughput": (out_value / in_value) if in_value > 0 else 0.0,
            "pagerank": pagerank.get(node, 0.0),
            "core_number": core.get(node, 0),
            "clustering_coeff": clustering.get(node, 0.0),
            "betweenness": betweenness.get(node, 0.0),
            "community_size": community_size.get(node, 1),
        }
    return metrics, stats


def persist(store: Store, metrics: dict[str, dict]) -> int:
    """Write per-entity graph metrics to ``entity_graph``."""
    if not metrics:
        return 0

    ids = list(metrics)
    int_cols = ("in_degree", "out_degree", "core_number", "community_size")
    float_cols = (
        "degree_ratio", "in_value", "out_value", "value_throughput",
        "pagerank", "clustering_coeff", "betweenness",
    )

    columns: dict[str, pa.Array] = {"entity_id": pa.array(ids, pa.string())}
    for name in GRAPH_COLUMNS:
        values = [metrics[i][name] for i in ids]
        if name in int_cols:
            columns[name] = pa.array([int(v) for v in values], pa.int32())
        else:
            columns[name] = pa.array([float(v) for v in values], pa.float64())
    assert set(int_cols) | set(float_cols) == set(GRAPH_COLUMNS)
    table = pa.table(columns)

    # DELETE must commit before the INSERT: DuckDB's ART index cannot remove and
    # re-add the same key inside one transaction.
    store.con.execute("DELETE FROM entity_graph")
    with store.transaction() as c:
        c.register("_batch_graph", table)
        c.execute("INSERT INTO entity_graph SELECT * FROM _batch_graph")
    store.con.unregister("_batch_graph")
    return len(ids)


def build(store: Store) -> GraphStats:
    """Build the graph, compute metrics, and persist them."""
    g = build_entity_graph(store)
    metrics, stats = compute_metrics(g)
    persist(store, metrics)
    store.audit(
        "cli", "graph-build", target="entity_graph",
        nodes=stats.nodes, edges=stats.edges, communities=stats.communities,
    )
    return stats


def neighborhood(store: Store, node: str, depth: int = 2, limit: int = 300) -> dict:
    """Bounded k-hop neighbourhood around one entity.

    Bounded on purpose. The full graph is never returned to a client: rendering
    tens of thousands of nodes helps no investigator and locks up the browser.
    """
    g = build_entity_graph(store)
    if node not in g:
        return {"root": node, "nodes": [], "edges": []}

    undirected = g.to_undirected()
    seen = {node}
    frontier = {node}
    for _ in range(depth):
        nxt: set[str] = set()
        for n in frontier:
            nxt.update(undirected.neighbors(n))
        frontier = nxt - seen
        seen.update(frontier)
        if len(seen) >= limit:
            break

    keep = list(seen)[:limit]
    sub = g.subgraph(keep)
    return {
        "root": node,
        "nodes": [{"id": n, "root": n == node} for n in sub.nodes],
        "edges": [
            {"source": u, "target": v, "txns": d.get("txns", 0), "value": d.get("value", 0.0)}
            for u, v, d in sub.edges(data=True)
        ],
    }
