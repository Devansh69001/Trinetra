"""Graph embeddings via biased random walks and PPMI factorization.

Node2Vec learns a vector per node such that nodes appearing in similar
neighbourhoods get similar vectors. That captures structure no hand-written
graph statistic does: degree and PageRank describe a node's *position*, an
embedding describes the *shape of the company it keeps*.

**Implemented as PPMI + truncated SVD rather than skip-gram SGD.** Levy &
Goldberg (2014) showed that skip-gram with negative sampling implicitly
factorizes a shifted positive pointwise mutual information matrix, so the two
are closely related -- and this route needs no gensim (broken against
scipy>=1.13 on Python 3.12) and no torch (a ~200 MB addition to an offline
wheelhouse). For a graph of a few thousand nodes it is also faster and exactly
deterministic, which the demo requires.

The walks are Node2Vec's biased variety: `p` controls how readily a walk
backtracks, `q` whether it explores outward (structural roles) or stays local
(communities). Defaults lean outward, because the useful question here is which
entities occupy similar structural roles, not which sit in the same community --
community membership is already a feature.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import dataclass

import numpy as np

from trinetra.config import DEFAULT_SEED
from trinetra.store.duckdb_store import Store

#: Walk parameters. Modest by the standards of the literature because the graph
#: has thousands of nodes rather than millions.
WALKS_PER_NODE = 10
WALK_LENGTH = 40
WINDOW = 5
DIMENSIONS = 16

#: Return parameter. >1 discourages immediately walking back where we came from.
P_RETURN = 1.0
#: In-out parameter. <1 biases outward (structural exploration, roles);
#: >1 keeps walks local (community structure).
Q_INOUT = 0.5

#: Shared empty set, so the hot loop never allocates one.
_EMPTY: frozenset[str] = frozenset()


@dataclass
class EmbeddingResult:
    nodes: int = 0
    dimensions: int = 0
    walks: int = 0
    explained_variance: float = 0.0


def _biased_walks(
    adjacency: dict[str, list[str]],
    neighbour_sets: dict[str, set[str]],
    rng: random.Random,
    *,
    walks_per_node: int,
    length: int,
    p: float,
    q: float,
) -> list[list[str]]:
    """Generate second-order biased random walks.

    Second-order because the transition depends on where the walk came from, not
    only where it is -- that is what lets `p` and `q` express "go back",
    "stay local" and "venture outward" as distinct behaviours.
    """
    nodes = sorted(adjacency)  # sorted so the walk order is reproducible
    inv_p, inv_q = 1.0 / p, 1.0 / q
    walks: list[list[str]] = []

    for _ in range(walks_per_node):
        for start in nodes:
            walk = [start]
            while len(walk) < length:
                current = walk[-1]
                neighbours = adjacency.get(current)
                if not neighbours:
                    break
                if len(walk) == 1:
                    walk.append(rng.choice(neighbours))
                    continue

                previous = walk[-2]
                # Set membership, not list scan. As a list this is O(degree)
                # inside the innermost loop of every step of every walk -- at
                # mean degree 23 over 58k walks that was roughly a billion
                # comparisons and took five and a half minutes.
                prev_neighbours = neighbour_sets.get(previous, _EMPTY)
                weights = [
                    inv_p if candidate == previous
                    else 1.0 if candidate in prev_neighbours
                    else inv_q
                    for candidate in neighbours
                ]
                walk.append(rng.choices(neighbours, weights=weights, k=1)[0])
            walks.append(walk)
    return walks


def _ppmi_embeddings(
    walks: list[list[str]], nodes: list[str], *, window: int, dims: int, seed: int
) -> tuple[np.ndarray, float]:
    """Co-occurrence -> positive PMI -> truncated SVD."""
    from scipy.sparse import coo_matrix
    from sklearn.decomposition import TruncatedSVD

    index = {n: i for i, n in enumerate(nodes)}
    pair_counts: Counter[tuple[int, int]] = Counter()

    for walk in walks:
        ids = [index[n] for n in walk if n in index]
        for pos, centre in enumerate(ids):
            lo = max(0, pos - window)
            hi = min(len(ids), pos + window + 1)
            for other in ids[lo:pos] + ids[pos + 1 : hi]:
                pair_counts[(centre, other)] += 1

    if not pair_counts:
        return np.zeros((len(nodes), dims)), 0.0

    rows = np.fromiter((r for r, _ in pair_counts), dtype=np.int32, count=len(pair_counts))
    cols = np.fromiter((c for _, c in pair_counts), dtype=np.int32, count=len(pair_counts))
    vals = np.fromiter(pair_counts.values(), dtype=np.float64, count=len(pair_counts))

    total = vals.sum()
    row_sum = np.bincount(rows, weights=vals, minlength=len(nodes))
    col_sum = np.bincount(cols, weights=vals, minlength=len(nodes))

    # PMI = log( p(i,j) / (p(i) p(j)) ), clipped at zero. Negative PMI is
    # notoriously unstable for rare pairs, and clipping is what makes the matrix
    # sparse enough to factorize cheaply.
    with np.errstate(divide="ignore", invalid="ignore"):
        pmi = np.log((vals * total) / (row_sum[rows] * col_sum[cols]))
    pmi = np.nan_to_num(pmi, nan=0.0, posinf=0.0, neginf=0.0)
    positive = np.maximum(pmi, 0.0)

    matrix = coo_matrix((positive, (rows, cols)), shape=(len(nodes), len(nodes))).tocsr()
    components = min(dims, max(1, min(matrix.shape) - 1))
    svd = TruncatedSVD(n_components=components, random_state=seed)
    embeddings = svd.fit_transform(matrix)
    return embeddings, float(svd.explained_variance_ratio_.sum())


def build_embeddings(
    store: Store,
    *,
    seed: int = DEFAULT_SEED,
    dims: int = DIMENSIONS,
    walks_per_node: int = WALKS_PER_NODE,
    length: int = WALK_LENGTH,
) -> tuple[list[str], np.ndarray, EmbeddingResult]:
    """Embed every entity in the payment graph."""
    from trinetra.graph.builder import build_entity_graph

    graph = build_entity_graph(store)
    undirected = graph.to_undirected()

    adjacency: dict[str, list[str]] = defaultdict(list)
    neighbour_sets: dict[str, set[str]] = {}
    for node in sorted(undirected.nodes):
        neighbours = sorted(undirected.neighbors(node))
        adjacency[node] = neighbours
        neighbour_sets[node] = set(neighbours)

    nodes = sorted(adjacency)
    if not nodes:
        return [], np.zeros((0, dims)), EmbeddingResult()

    rng = random.Random(seed)
    walks = _biased_walks(
        adjacency, neighbour_sets, rng,
        walks_per_node=walks_per_node, length=length, p=P_RETURN, q=Q_INOUT,
    )
    embeddings, explained = _ppmi_embeddings(
        walks, nodes, window=WINDOW, dims=dims, seed=seed
    )

    result = EmbeddingResult(
        nodes=len(nodes),
        dimensions=embeddings.shape[1],
        walks=len(walks),
        explained_variance=explained,
    )
    store.audit(
        "cli", "embed", target="entity_graph",
        nodes=result.nodes, dims=result.dimensions, walks=result.walks,
    )
    return nodes, embeddings, result


def persist(store: Store, nodes: list[str], embeddings: np.ndarray) -> None:
    """Store embeddings as one row per entity, one column per dimension."""
    import pyarrow as pa

    if not nodes:
        return
    dims = embeddings.shape[1]
    cols = {"entity_id": pa.array(nodes, pa.string())}
    for d in range(dims):
        cols[f"emb_{d:02d}"] = pa.array(embeddings[:, d].astype(float), pa.float64())

    store.con.execute("DROP TABLE IF EXISTS entity_embedding")
    with store.transaction() as c:
        c.register("_batch_emb", pa.table(cols))
        c.execute("CREATE TABLE entity_embedding AS SELECT * FROM _batch_emb")
    store.con.unregister("_batch_emb")
