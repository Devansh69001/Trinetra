"""End-to-end pipeline runner.

Every stage already exists as its own CLI verb and its own library function.
This module chains them, times each one, and reports the total -- which is what
``make demo`` and ``make offline-check`` need, and what produces the scale
benchmark the write-up asks for without a separate benchmarking script.

**Nothing here touches the network.** That is the whole point of
``make offline-check``, which runs this inside a network-isolated namespace:
GeoIP reads bundled ``.mmdb`` files, models load from ``models/``, and no stage
resolves a hostname. If a future stage needs a network it must be optional and
skipped here, or the offline claim stops being true.

Stages call library functions directly rather than shelling out to the CLI, so a
failure raises with a real traceback instead of an exit code.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from trinetra.config import DEFAULT_SEED, PATHS


@dataclass
class StageResult:
    name: str
    seconds: float
    detail: str = ""
    skipped: bool = False


@dataclass
class PipelineResult:
    stages: list[StageResult] = field(default_factory=list)
    total_seconds: float = 0.0

    def add(self, name: str, seconds: float, detail: str = "", skipped: bool = False) -> None:
        self.stages.append(StageResult(name, seconds, detail, skipped))


def _timed(fn: Callable[[], str]) -> tuple[float, str]:
    start = time.perf_counter()
    detail = fn()
    return time.perf_counter() - start, detail


def run(
    *,
    rows: int = 100_000,
    seed: int = DEFAULT_SEED,
    days: int = 14,
    reset: bool = False,
    skip_gen: bool = False,
    supervised: bool = True,
    top_k: int = 200,
    on_stage: Callable[[str], None] | None = None,
) -> PipelineResult:
    """Run every stage in order and return per-stage timings."""
    from trinetra.entity.cioh import cluster_addresses
    from trinetra.features.assemble import build_features
    from trinetra.graph.builder import build as build_graph
    from trinetra.ingest.mapping import FieldMapping
    from trinetra.ingest.pipeline import ingest_file
    from trinetra.models.iforest import score_entities
    from trinetra.store.duckdb_store import open_store

    result = PipelineResult()
    announce = on_stage or (lambda _s: None)
    PATHS.ensure()

    # A reproducible demo needs a known starting state. Without this the second
    # run silently skips ingest (the file hash is already in the manifest) and
    # the operator is left wondering why nothing changed.
    if reset and PATHS.db.exists():
        PATHS.db.unlink()
        wal = PATHS.db.with_suffix(PATHS.db.suffix + ".wal")
        if wal.exists():
            wal.unlink()

    csv_path = PATHS.generated / "observations.csv"

    # ---- generate ---------------------------------------------------------
    if skip_gen and csv_path.is_file():
        result.add("generate", 0.0, f"reusing {csv_path.name}", skipped=True)
    else:
        announce("generate")

        def _gen() -> str:
            from datagen.emit import write_all
            from datagen.generate import generate

            gen = generate(rows=rows, seed=seed, days=days)
            write_all(gen, PATHS.generated, ("csv", "json", "xml"))
            s = gen.stats
            return (
                f"{s['rows']:,} observations, {s['transactions']:,} transactions, "
                f"{s['labelled_entities']} illicit entities"
            )

        secs, detail = _timed(_gen)
        result.add("generate", secs, detail)

    store = open_store()
    try:
        # ---- ingest -------------------------------------------------------
        announce("ingest")

        def _ingest() -> str:
            mapping = FieldMapping.load(PATHS.mappings / "default.yaml")
            stats = ingest_file(csv_path, store, mapping, allow_duplicate=True)
            return (
                f"{stats.rows_accepted:,}/{stats.rows_total:,} rows, "
                f"{stats.rows_quarantined:,} quarantined"
            )

        secs, detail = _timed(_ingest)
        result.add("ingest", secs, detail)

        # ---- enrich -------------------------------------------------------
        announce("enrich")

        def _enrich() -> str:
            from trinetra.enrich.geoip import enrich

            try:
                st = enrich(store)
            except FileNotFoundError:
                # Missing GeoIP is a setup problem, not a pipeline failure. Geo
                # features degrade to zero and everything downstream still runs,
                # which keeps the demo working on a machine that has not fetched
                # the databases yet.
                return "SKIPPED - GeoIP databases absent (see data/geoip/MANIFEST.txt)"
            return (
                f"{st.distinct_ips:,} IPs, {st.countries} countries, "
                f"{st.resolved_asn:,} with ASN"
            )

        secs, detail = _timed(_enrich)
        result.add("enrich", secs, detail, skipped=detail.startswith("SKIPPED"))

        # ---- entity resolution --------------------------------------------
        announce("cluster")

        def _cluster() -> str:
            st = cluster_addresses(store)
            return (
                f"{st.entities:,} clusters from {st.addresses:,} addresses, "
                f"{st.ip_links:,} IP links"
            )

        secs, detail = _timed(_cluster)
        result.add("cluster", secs, detail)

        # ---- graph --------------------------------------------------------
        announce("graph")

        def _graph() -> str:
            st = build_graph(store)
            return f"{st.nodes:,} nodes, {st.edges:,} edges, {st.communities} communities"

        secs, detail = _timed(_graph)
        result.add("graph", secs, detail)

        # ---- graph embeddings ---------------------------------------------
        announce("embed")

        def _embed() -> str:
            from trinetra.models.node2vec import build_embeddings, persist

            nodes, embeddings, r = build_embeddings(store, seed=seed)
            if not nodes:
                return "SKIPPED - empty entity graph"
            persist(store, nodes, embeddings)
            return f"{r.nodes:,} entities x {r.dimensions} dims from {r.walks:,} walks"

        secs, detail = _timed(_embed)
        result.add("embed", secs, detail, skipped=detail.startswith("SKIPPED"))

        # ---- temporal autoencoder -----------------------------------------
        announce("sequence")

        def _sequence() -> str:
            from trinetra.models.sequence import fit as fit_sequence
            from trinetra.models.sequence import persist as persist_sequence

            entities, features, r = fit_sequence(store, seed=seed)
            if not entities:
                return "SKIPPED - no transaction activity to profile"
            persist_sequence(store, entities, features)
            return r.describe()

        secs, detail = _timed(_sequence)
        result.add("sequence", secs, detail, skipped=detail.startswith("SKIPPED"))

        # ---- features -----------------------------------------------------
        announce("featurize")

        def _features() -> str:
            r = build_features(store)
            return f"{r['entities']:,} entities x {r['features']} features"

        secs, detail = _timed(_features)
        result.add("featurize", secs, detail)

        # ---- models -------------------------------------------------------
        announce("score")

        def _iforest() -> str:
            r = score_entities(store, seed=seed, top_k=top_k)
            return f"isolation forest over {r['entities_scored']:,} entities"

        secs, detail = _timed(_iforest)
        result.add("score", secs, detail)

        if supervised:
            announce("train")

            def _supervised() -> str:
                from trinetra.models.supervised import train as train_sup

                truth = PATHS.generated / "ground_truth_addresses.csv"
                if not truth.is_file():
                    return "SKIPPED - no ground truth to train against"
                r = train_sup(store, PATHS.generated, seed=seed, top_k=top_k)
                return (
                    f"{r.positives} positives, CV PR-AUC "
                    f"{r.pr_auc_mean:.4f} +/- {r.pr_auc_std:.4f}"
                )

            secs, detail = _timed(_supervised)
            result.add("train", secs, detail, skipped=detail.startswith("SKIPPED"))

            # ---- fusion + calibration -------------------------------------
            #
            # Without this stage the alert queue carries a raw supervised score,
            # which is an index rather than a probability -- and the dashboard
            # would advertise a calibration panel with nothing behind it.
            announce("fuse")

            def _fuse() -> str:
                from trinetra.models.fusion import fuse

                truth = PATHS.generated / "ground_truth_addresses.csv"
                if not truth.is_file():
                    return "SKIPPED - no ground truth to calibrate against"
                r = fuse(store, truth_dir=PATHS.generated, top_k=top_k)
                return (
                    f"{r.alerts_written:,} alerts, Brier "
                    f"{r.brier_before:.4f} -> {r.brier_after:.4f}"
                )

            secs, detail = _timed(_fuse)
            result.add("fuse", secs, detail, skipped=detail.startswith("SKIPPED"))

        # ---- behavioural clustering ---------------------------------------
        #
        # The problem statement asks for entity *clustering* as a distinct
        # objective from anomaly detection, so this runs whether or not a
        # supervised model was trained: it is unsupervised and needs no labels.
        announce("discover")

        def _discover() -> str:
            from trinetra.models.clustering import discover

            truth = PATHS.generated / "ground_truth_entities.csv"
            r = discover(
                store,
                truth_dir=PATHS.generated if truth.is_file() else None,
                seed=seed,
            )
            return f"{r.clusters} behavioural clusters over {r.entities:,} entities"

        secs, detail = _timed(_discover)
        result.add("discover", secs, detail, skipped=detail.startswith("SKIPPED"))
    finally:
        store.close()

    result.total_seconds = sum(s.seconds for s in result.stages)
    return result


def dataset_size(path: Path | None = None) -> int:
    p = path or (PATHS.generated / "observations.csv")
    return p.stat().st_size if p.is_file() else 0
