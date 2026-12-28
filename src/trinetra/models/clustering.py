"""Behavioural clustering and typology discovery.

The problem statement asks the system to *cluster entities*, not only to score
them. That is a different question from detection: rather than "is this entity
illicit", it asks "what kinds of actor are present in this capture, and which
ones has nobody named yet".

The value is practical. A supervised model can only find typologies somebody
already labelled. Clustering surfaces coherent groups of behaviour regardless of
whether a label exists for them, which is the only mechanism here capable of
flagging a pattern the analyst has not seen before.

**HDBSCAN rather than k-means.** k-means demands a cluster count nobody knows,
forces every point into a cluster, and assumes convex blobs. Entity behaviour is
neither convex nor exhaustively clusterable -- most entities are ordinary and
belong to no interesting group. HDBSCAN infers the count, varies density, and
labels genuine outliers as noise rather than forcing them somewhere.

**PCA before clustering.** Distance in 44 correlated dimensions is dominated by
whichever features happen to be collinear. PCA decorrelates and drops the
low-variance tail. UMAP would likely separate better but adds a dependency to
the offline wheelhouse for a marginal gain, so it is deliberately not used.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np
import pyarrow as pa

from trinetra.config import DEFAULT_SEED, PATHS
from trinetra.features.assemble import FEATURE_COLUMNS
from trinetra.store.duckdb_store import Store

#: Components retained before clustering. Enough to keep the structure that
#: matters, few enough that distances stay meaningful.
N_COMPONENTS = 8

#: Smallest group worth calling a cluster. Below this a "cluster" is a handful
#: of entities that happen to be near each other, which is noise wearing a label.
MIN_CLUSTER_SIZE = 10


@dataclass
class ClusterProfile:
    cluster_id: int
    size: int
    #: Features furthest from the population median, which is what makes the
    #: cluster describable rather than just a number.
    signature: list[tuple[str, float]] = field(default_factory=list)
    dominant_label: str = ""
    label_purity: float = 0.0
    dominant_profile: str = ""
    profile_purity: float = 0.0
    mean_risk: float = 0.0

    def describe(self) -> str:
        parts = [f"{name} {'high' if z > 0 else 'low'}" for name, z in self.signature[:3]]
        return ", ".join(parts) if parts else "no distinguishing features"


@dataclass
class ClusteringResult:
    entities: int = 0
    clusters: int = 0
    noise: int = 0
    profiles: list[ClusterProfile] = field(default_factory=list)

    @property
    def noise_share(self) -> float:
        return self.noise / self.entities if self.entities else 0.0

    def to_dict(self) -> dict:
        return {
            "computed_at": datetime.now(UTC).isoformat(),
            "entities": self.entities,
            "clusters": self.clusters,
            "noise": self.noise,
            "noise_share": round(self.noise_share, 4),
            "profiles": [
                {
                    "cluster_id": p.cluster_id,
                    "size": p.size,
                    "signature": [(n, round(z, 3)) for n, z in p.signature],
                    "description": p.describe(),
                    "dominant_label": p.dominant_label,
                    "label_purity": round(p.label_purity, 3),
                    "dominant_profile": p.dominant_profile,
                    "profile_purity": round(p.profile_purity, 3),
                    "mean_risk": round(p.mean_risk, 2),
                }
                for p in self.profiles
            ],
        }


def discover(
    store: Store,
    *,
    truth_dir=None,
    seed: int = DEFAULT_SEED,
    min_cluster_size: int = MIN_CLUSTER_SIZE,
) -> ClusteringResult:
    """Cluster entities by behaviour and profile each group."""
    from collections import Counter

    from sklearn.cluster import HDBSCAN
    from sklearn.decomposition import PCA
    from sklearn.preprocessing import RobustScaler

    from trinetra.models.iforest import _LOG_FEATURES, _load_matrix

    entity_ids, x = _load_matrix(store)
    if not entity_ids:
        raise RuntimeError("entity_features is empty -- run `trinetra featurize` first")

    x = x.copy()
    for name in _LOG_FEATURES:
        if name in FEATURE_COLUMNS:
            col = FEATURE_COLUMNS.index(name)
            x[:, col] = np.log1p(np.clip(x[:, col], 0, None))

    scaled = RobustScaler().fit_transform(x)
    scaled = np.nan_to_num(scaled, nan=0.0, posinf=0.0, neginf=0.0)

    components = min(N_COMPONENTS, scaled.shape[1], max(scaled.shape[0] - 1, 1))
    reduced = PCA(n_components=components, random_state=seed).fit_transform(scaled)

    labels = HDBSCAN(
        min_cluster_size=min_cluster_size,
        min_samples=5,
        cluster_selection_method="eom",
    ).fit_predict(reduced)

    result = ClusteringResult(
        entities=len(entity_ids),
        clusters=len({c for c in labels if c >= 0}),
        noise=int((labels == -1).sum()),
    )

    # Ground truth is used only to *describe* discovered clusters after the
    # fact. It plays no part in forming them -- the whole point is that this
    # works without labels.
    truth_dir = truth_dir or PATHS.generated
    cluster_labels: dict[str, str] = {}
    cluster_profiles: dict[str, str] = {}
    try:
        from trinetra.models.evaluate import label_clusters, load_address_labels

        cluster_labels = label_clusters(store, load_address_labels(truth_dir))
        cluster_profiles = _label_by_profile(store, truth_dir)
    except FileNotFoundError:
        pass

    risk = {
        r[0]: r[1]
        for r in store.con.execute("SELECT entity_id, risk_score FROM alerts").fetchall()
    }

    median = np.median(scaled, axis=0)
    for cid in sorted({c for c in labels if c >= 0}):
        mask = labels == cid
        members = [entity_ids[i] for i in np.where(mask)[0]]
        deviation = scaled[mask].mean(axis=0) - median
        top = np.abs(deviation).argsort()[::-1][:5]

        profile = ClusterProfile(
            cluster_id=int(cid),
            size=int(mask.sum()),
            signature=[
                (FEATURE_COLUMNS[j], float(deviation[j]))
                for j in top
                if abs(deviation[j]) > 0.1
            ],
            mean_risk=float(np.mean([risk.get(m, 0.0) for m in members])),
        )
        if cluster_labels:
            counts = Counter(cluster_labels.get(m, "benign") for m in members)
            label, n = counts.most_common(1)[0]
            profile.dominant_label = label
            profile.label_purity = n / len(members)
        if cluster_profiles:
            counts = Counter(cluster_profiles.get(m, "?") for m in members)
            name, n = counts.most_common(1)[0]
            profile.dominant_profile = name
            profile.profile_purity = n / len(members)
        result.profiles.append(profile)

    result.profiles.sort(key=lambda p: -p.size)

    _persist(store, entity_ids, labels)
    store.audit(
        "cli", "discover", target="entity_cluster",
        clusters=result.clusters, noise=result.noise, entities=result.entities,
    )
    return result


def _label_by_profile(store: Store, truth_dir) -> dict[str, str]:
    """Map each discovered cluster to the actor profile it mostly contains.

    Reported alongside the typology label because the two answer different
    questions, and only one of them is what clustering actually finds: typology
    is a behaviour overlay on an actor type, so behavioural clustering separates
    exchanges from mining pools far more cleanly than it separates a layering
    operation from an ordinary wallet.
    """
    import csv as _csv
    from collections import Counter as _Counter
    from collections import defaultdict as _dd

    entities = truth_dir / "ground_truth_entities.csv"
    addresses = truth_dir / "ground_truth_addresses.csv"
    if not entities.is_file() or not addresses.is_file():
        return {}

    with entities.open(encoding="utf-8") as fh:
        by_entity = {r["entity_id"]: r["profile"] for r in _csv.DictReader(fh)}
    with addresses.open(encoding="utf-8") as fh:
        by_address = {
            r["address"]: by_entity.get(r["entity_id"], "?") for r in _csv.DictReader(fh)
        }

    members: dict[str, list[str]] = _dd(list)
    for cluster_id, address in store.con.execute(
        "SELECT entity_id, address FROM address_entity"
    ).fetchall():
        if address in by_address:
            members[cluster_id].append(by_address[address])
    return {c: _Counter(v).most_common(1)[0][0] for c, v in members.items() if v}


def _persist(store: Store, entity_ids: list[str], labels: np.ndarray) -> None:
    table = pa.table(
        {
            "entity_id": pa.array(entity_ids, pa.string()),
            "behaviour_cluster": pa.array([int(c) for c in labels], pa.int32()),
        }
    )
    store.con.execute(
        "CREATE TABLE IF NOT EXISTS entity_cluster ("
        "  entity_id VARCHAR PRIMARY KEY, behaviour_cluster INTEGER)"
    )
    store.con.execute("DELETE FROM entity_cluster")
    with store.transaction() as c:
        c.register("_batch_clust", table)
        c.execute("INSERT INTO entity_cluster SELECT * FROM _batch_clust")
    store.con.unregister("_batch_clust")
