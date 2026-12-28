"""``trinetra`` command line interface.

Every pipeline stage gets its own verb, and every stage reads from and writes to
disk. Two consequences, both deliberate:

* Any layer can be demonstrated on its own if a later layer is broken -- there is
  no point at which a failure in the dashboard makes the detection engine
  undemonstrable.
* The pipeline is restartable. Re-running ``featurize`` does not re-run twenty
  minutes of ingest.

Commands not yet implemented exit with a message naming the phase that builds
them, so ``--help`` is an accurate map of the project at all times.
"""

from __future__ import annotations

from pathlib import Path

import typer

from trinetra import __version__
from trinetra.config import DEFAULT_MAPPING, DEFAULT_SEED, PATHS

app = typer.Typer(
    name="trinetra",
    help="Trinetra -- AI-powered monitoring & analysis of Bitcoin transaction traffic (SIH26146).",
    add_completion=False,
    no_args_is_help=True,
)

graph_app = typer.Typer(help="Build and query the entity/transaction graph.", no_args_is_help=True)
app.add_typer(graph_app, name="graph")


def _todo(phase: str, what: str) -> None:
    """Fail loudly and informatively for a stage that is scaffolded but unbuilt."""
    typer.secho(f"not implemented yet: {what}", fg=typer.colors.YELLOW, bold=True)
    typer.secho(f"  scheduled in {phase} (see the project plan)", fg=typer.colors.YELLOW)
    raise typer.Exit(code=2)


# invoke_without_command lets `--version` run on its own. Without it the group
# rejects the invocation with "Missing command" before the callback is reached,
# so the flag was silently unusable.
@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", help="Print version and exit."),
) -> None:
    if version:
        typer.echo(f"Trinetra {__version__}")
        raise typer.Exit()
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


# --------------------------------------------------------------------------- #
# Phase 1 -- synthetic data + ingest                                           #
# --------------------------------------------------------------------------- #


@app.command()
def gen(
    rows: int = typer.Option(100_000, help="Approximate number of observation rows."),
    seed: int = typer.Option(DEFAULT_SEED, help="RNG seed; identical seeds give identical output."),
    out: Path = typer.Option(PATHS.generated, help="Output directory."),
    formats: str = typer.Option("csv,json,xml", help="Comma-separated output formats."),
    typology_rate: float = typer.Option(0.03, help="Fraction of entities given an illicit typology."),
    days: int = typer.Option(14, help="Length of the simulated capture window."),
) -> None:
    """Generate the synthetic dataset plus its separate ground-truth labels."""
    from datagen.emit import write_all
    from datagen.generate import generate

    wanted = tuple(f.strip().lower() for f in formats.split(",") if f.strip())
    typer.secho(f"simulating {rows:,} observations over {days} days (seed {seed})...", bold=True)

    result = generate(rows=rows, seed=seed, days=days, typology_rate=typology_rate)
    written = write_all(result, out, wanted)

    s = result.stats
    typer.echo("")
    typer.secho("population", bold=True)
    typer.echo(f"  entities            {s['entities']:,}")
    typer.echo(f"  addresses           {s['addresses']:,}")
    typer.echo(f"  distinct source IPs {s['distinct_ips']:,}")
    typer.echo("")
    typer.secho("dataset", bold=True)
    typer.echo(f"  observations        {s['rows']:,}")
    typer.echo(f"  transactions        {s['transactions']:,}")
    typer.echo("")
    typer.secho("injected typologies (ground truth, held separately)", bold=True)
    for name, count in sorted(s["typology_counts"].items(), key=lambda kv: -kv[1]):
        if count:
            typer.secho(f"  {name:<24} {count:>4} entities", fg=typer.colors.YELLOW)
    prevalence = s["labelled_entities"] / s["entities"] if s["entities"] else 0
    typer.echo(f"  {'total':<24} {s['labelled_entities']:>4} entities ({prevalence:.1%} of population)")
    typer.echo(f"  {'illicit transactions':<24} {s['illicit_transactions']:>4}")

    typer.echo("")
    for fmt, path in written.items():
        typer.secho(f"  {fmt:<5} {path}  ({path.stat().st_size / 1e6:.1f} MB)", fg=typer.colors.GREEN)
    typer.secho(f"  truth {out / 'ground_truth_entities.csv'} (+ transactions, addresses)", fg=typer.colors.GREEN)


@app.command()
def inspect(
    file: Path = typer.Argument(..., help="A CSV / JSON / XML file to profile."),
    limit: int = typer.Option(200, help="Records to sample when profiling."),
    out: Path | None = typer.Option(None, help="Write the draft mapping to a file."),
) -> None:
    """Profile an unfamiliar file and draft a field mapping for it.

    This is the answer to being handed a dataset whose schema you have never
    seen: inspect it, adjust the emitted mapping, ingest. No code changes.
    """
    from trinetra.ingest.inspect import profile, render_mapping, suggest

    fmt, profiles = profile(file, limit=limit)
    suggestions = suggest(profiles)
    matched = {p.path: c for c, p in suggestions.items()}

    typer.secho(f"{file.name}  format={fmt}  paths={len(profiles)}", bold=True)
    typer.echo("")
    typer.echo(f"  {'source path':<34} {'type':<8} {'fill':>5}  {'->':<2} canonical")
    typer.echo(f"  {'-' * 34} {'-' * 8} {'-' * 5}  {'-' * 2} {'-' * 18}")
    for path_str in sorted(profiles):
        prof = profiles[path_str]
        canonical = matched.get(path_str, "")
        colour = typer.colors.GREEN if canonical else typer.colors.YELLOW
        typer.secho(
            f"  {path_str:<34} {prof.python_type():<8} {prof.fill_rate:>4.0%}  "
            f"{'->' if canonical else '  '} {canonical or '(raw_extra)'}",
            fg=colour,
        )

    missing = [c for c in ("timestamp", "txid", "src_ip", "output_addresses") if c not in suggestions]
    if missing:
        typer.echo("")
        typer.secho(f"could not match required fields: {', '.join(missing)}", fg=typer.colors.RED)

    draft = render_mapping(file, fmt, profiles, suggestions)
    if out:
        out.write_text(draft, encoding="utf-8")
        typer.echo("")
        typer.secho(f"draft mapping written to {out}", fg=typer.colors.GREEN)
        typer.echo("review it, then: trinetra ingest <file> --mapping " + str(out))
    else:
        typer.echo("")
        typer.echo(draft)


@app.command()
def ingest(
    files: list[Path] = typer.Argument(..., help="Files to ingest (CSV / JSON / XML)."),
    mapping: Path = typer.Option(DEFAULT_MAPPING, help="YAML field mapping to apply."),
    batch_size: int = typer.Option(50_000, help="Rows per write batch."),
    allow_duplicate: bool = typer.Option(
        False, help="Re-ingest a file whose content hash was already loaded."
    ),
) -> None:
    """Parse, validate, and load source files into DuckDB."""
    from trinetra.ingest.mapping import FieldMapping, MappingError
    from trinetra.ingest.pipeline import ingest_file
    from trinetra.store.duckdb_store import open_store

    try:
        field_mapping = FieldMapping.load(mapping)
    except MappingError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc

    missing = [f for f in files if not f.is_file()]
    if missing:
        for f in missing:
            typer.secho(f"not found: {f}", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    PATHS.ensure()
    store = open_store()
    total_rows = total_ok = total_quar = 0

    try:
        for path in files:
            stats = ingest_file(
                path,
                store,
                field_mapping,
                batch_size=batch_size,
                allow_duplicate=allow_duplicate,
            )
            if stats.skipped_duplicate:
                typer.secho(
                    f"  {path.name}: already ingested (sha256 {stats.sha256[:12]}) -- skipped",
                    fg=typer.colors.YELLOW,
                )
                continue

            total_rows += stats.rows_total
            total_ok += stats.rows_accepted
            total_quar += stats.rows_quarantined

            colour = typer.colors.GREEN if stats.rows_quarantined == 0 else typer.colors.YELLOW
            typer.secho(
                f"  {path.name}: {stats.rows_accepted}/{stats.rows_total} rows "
                f"({stats.acceptance_rate:.1%}), {stats.transactions_new} new transactions",
                fg=colour,
            )
            for reason, count in sorted(stats.reasons.items(), key=lambda kv: -kv[1])[:5]:
                typer.secho(f"      {count:>6} quarantined: {reason}", fg=typer.colors.YELLOW)

        typer.echo("")
        counts = store.table_counts()
        typer.secho(
            f"database: {counts['observations']:,} observations, "
            f"{counts['transactions']:,} transactions, "
            f"{counts['quarantine']:,} quarantined",
            bold=True,
        )
        if total_quar:
            typer.secho(
                f"note: {total_quar:,} of {total_rows:,} rows quarantined "
                f"-- inspect with: SELECT reason, count(*) FROM quarantine GROUP BY 1",
                fg=typer.colors.YELLOW,
            )
    finally:
        store.close()


@app.command()
def enrich(
    dry_run: bool = typer.Option(False, help="Report resolution coverage without writing."),
) -> None:
    """Attach offline GeoIP country / city / ASN data to observed IPs."""
    from trinetra.enrich.geoip import enrich as run_enrich
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        stats = run_enrich(store, dry_run=dry_run)
    except FileNotFoundError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()

    if stats.distinct_ips == 0:
        typer.secho("no new IPs to resolve", fg=typer.colors.YELLOW)
        return

    typer.secho(f"resolved {stats.distinct_ips:,} distinct source IPs", bold=True)
    country_colour = typer.colors.GREEN if stats.country_rate > 0.95 else typer.colors.YELLOW
    typer.secho(f"  country   {stats.resolved_country:,} ({stats.country_rate:.1%})", fg=country_colour)
    typer.secho(f"  ASN       {stats.resolved_asn:,} ({stats.asn_rate:.1%})", fg=country_colour)
    typer.echo(f"  countries {stats.countries}")
    typer.secho(
        f"  anonymiser ASNs {stats.anonymiser:,} "
        f"({stats.anonymiser / stats.distinct_ips:.1%}) -- a feature, not a verdict",
        fg=typer.colors.YELLOW,
    )
    if dry_run:
        typer.secho("dry run -- nothing written", fg=typer.colors.YELLOW)


# --------------------------------------------------------------------------- #
# Phase 2 -- entity resolution + graph                                         #
# --------------------------------------------------------------------------- #


@app.command()
def cluster(
    score_against: Path | None = typer.Option(
        None, "--score-against", help="ground_truth_addresses.csv, to report clustering quality."
    ),
) -> None:
    """Group addresses into entities (common-input-ownership + first-relay IP links)."""
    from trinetra.entity.cioh import cluster_addresses, cluster_quality
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        stats = cluster_addresses(store)
        typer.secho("entity resolution", bold=True)
        typer.echo(f"  addresses clustered   {stats.addresses:,}")
        typer.echo(f"  entities discovered   {stats.entities:,}")
        typer.echo(f"  largest entity        {stats.largest_entity:,} addresses")
        typer.echo(f"  mean addr/entity      {stats.mean_addresses_per_entity:.1f}")
        typer.echo(f"  change-output links   {stats.change_links:,}")
        typer.echo(f"  transactions attributed {stats.transactions_attributed:,}")
        typer.secho(f"  IP<->entity links       {stats.ip_links:,} (first-relay evidence)", fg=typer.colors.GREEN)

        if score_against:
            quality = cluster_quality(store, score_against)
            typer.echo("")
            typer.secho("clustering quality vs ground truth", bold=True)
            for k, v in quality.items():
                typer.echo(f"  {k:<22} {v}")
    finally:
        store.close()


@app.command()
def correlate() -> None:
    """Link IPs to entities via first-relay attribution.

    Re-runs only the IP correlation step. `cluster` already does this as part of
    entity resolution, because the links are keyed on cluster ids that do not
    exist until clustering has run -- this verb exists to redo the attribution
    after tuning it, without paying for a full re-cluster.
    """
    from trinetra.entity.cioh import attribute_ips
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        n_entities = store.con.execute(
            "SELECT count(*) FROM tx_entity"
        ).fetchone()[0]
        if not n_entities:
            typer.secho(
                "no entity assignments found -- run `trinetra cluster` first",
                fg=typer.colors.RED,
            )
            raise typer.Exit(code=1)

        links = attribute_ips(store)
        rows = store.con.execute(
            "SELECT count(DISTINCT ip), count(DISTINCT entity_id), avg(confidence), "
            "max(confidence) FROM ip_entity_link"
        ).fetchone()
    finally:
        store.close()

    typer.secho("IP <-> entity correlation", bold=True)
    typer.echo(f"  links written      {links:,}")
    typer.echo(f"  distinct IPs       {rows[0]:,}")
    typer.echo(f"  distinct entities  {rows[1]:,}")
    typer.echo(f"  mean confidence    {rows[2]:.3f}")
    typer.echo(f"  max confidence     {rows[3]:.3f}")
    typer.secho(
        "  evidence: first-relay. NAT, VPN and Tor break this association -- "
        "a link is evidence, never an identification.",
        fg=typer.colors.YELLOW,
    )


@graph_app.command("build")
def graph_build() -> None:
    """Materialize the heterogeneous graph and its structural metrics."""
    from trinetra.graph.builder import build
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        stats = build(store)
    finally:
        store.close()

    typer.secho("entity graph", bold=True)
    typer.echo(f"  nodes              {stats.nodes:,}")
    typer.echo(f"  edges              {stats.edges:,}")
    typer.echo(f"  mean degree        {stats.mean_degree:.2f}")
    typer.echo(f"  density            {stats.density:.5f}")
    typer.echo(f"  components         {stats.components:,}")
    typer.echo(f"  largest component  {stats.largest_component:,}")
    typer.secho(f"  communities        {stats.communities:,} (Louvain)", fg=typer.colors.GREEN)


@graph_app.command("neighborhood")
def graph_neighborhood(
    node: str = typer.Argument(..., help="Entity id, address, txid, or IP."),
    depth: int = typer.Option(2, help="Hops to expand."),
    limit: int = typer.Option(300, help="Maximum nodes returned."),
) -> None:
    """Expand the k-hop neighborhood around a node.

    The full graph is never rendered -- link analysis is always a bounded
    neighborhood with an explicit node cap, which is what keeps the dashboard
    usable past ten thousand nodes.
    """
    from trinetra.graph.builder import neighborhood as expand
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        result = expand(store, node, depth=depth, limit=limit)
    finally:
        store.close()

    if not result["nodes"]:
        typer.secho(f"no such node in the entity graph: {node}", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    typer.secho(f"{node}  depth={depth}", bold=True)
    typer.echo(f"  nodes {len(result['nodes']):,}   edges {len(result['edges']):,}")
    typer.echo("")
    for e in sorted(result["edges"], key=lambda e: -e["value"])[:20]:
        arrow = "->" if e["source"] == node else "<-" if e["target"] == node else "  "
        other = e["target"] if e["source"] == node else e["source"]
        typer.echo(f"  {arrow} {other}   {e['txns']:>4} txns   {e['value']:>12.4f} BTC")


# --------------------------------------------------------------------------- #
# Phase 3-4 -- features, models, explanations                                  #
# --------------------------------------------------------------------------- #


@app.command()
def featurize() -> None:
    """Compute the blockchain / network / graph / temporal / behavioural features."""
    from trinetra.features.assemble import build_features
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        result = build_features(store)
    finally:
        store.close()
    typer.secho("feature store", bold=True)
    typer.echo(f"  entities with features {result['entities']:,}")
    typer.echo(f"  features per entity    {result['features']}")
    colour = typer.colors.GREEN if result["non_finite_rows"] == 0 else typer.colors.RED
    typer.secho(f"  non-finite values      {result['non_finite_rows']}", fg=colour)


@app.command()
def train(
    model: str = typer.Option("all", help="iforest | autoencoder | xgboost | all."),
    seed: int = typer.Option(DEFAULT_SEED),
) -> None:
    """Train the detection models. Splits are by entity; see the module docstring."""
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        if model in ("iforest", "all"):
            from trinetra.models.iforest import score_entities

            r = score_entities(store, seed=seed)
            typer.secho(f"isolation forest: scored {r['entities_scored']:,} entities", fg=typer.colors.GREEN)

        if model in ("xgboost", "supervised", "all"):
            from trinetra.models.supervised import train as train_supervised

            r = train_supervised(store, seed=seed)
            typer.echo("")
            typer.secho("supervised classifier", bold=True)
            typer.echo(f"  entities        {r.entities:,}")
            typer.echo(f"  positives       {r.positives}  (base rate {r.base_rate:.2%})")
            typer.echo(f"  folds           {r.folds}  stratified, entity-level")
            typer.secho(
                f"  PR-AUC          {r.pr_auc_mean:.4f} +/- {r.pr_auc_std:.4f}"
                f"   (random = {r.base_rate:.4f})",
                fg=typer.colors.GREEN if r.pr_auc_mean > r.base_rate * 3 else typer.colors.YELLOW,
            )
            typer.echo(f"  ROC-AUC         {r.roc_auc_mean:.4f}")

            if r.per_typology_recall:
                typer.echo("")
                typer.secho("  out-of-fold recall by typology", bold=True)
                for name, rec in r.per_typology_recall.items():
                    colour = typer.colors.GREEN if rec >= 0.5 else typer.colors.YELLOW
                    typer.secho(f"    {name:<24} {rec:.0%}", fg=colour)

            typer.echo("")
            typer.secho("  most important features", bold=True)
            for name, imp in r.top_features[:8]:
                typer.echo(f"    {name:<26} {imp:.4f}")

            typer.echo("")
            typer.secho(f"  model saved to {r.model_path}", fg=typer.colors.GREEN)
            if r.warning:
                typer.echo("")
                typer.secho(f"  WARNING: {r.warning}", fg=typer.colors.RED)
            typer.secho(
                "  labels come from the synthetic generator; these measure pattern "
                "recovery, not real-world accuracy",
                fg=typer.colors.YELLOW,
            )
    finally:
        store.close()


@app.command()
def embed(
    dims: int = typer.Option(16, help="Embedding dimensions."),
    walks: int = typer.Option(10, help="Random walks started per node."),
) -> None:
    """Learn graph embeddings for every entity (Node2Vec-style)."""
    from trinetra.models.node2vec import build_embeddings, persist
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        nodes, embeddings, r = build_embeddings(store, dims=dims, walks_per_node=walks)
        if not nodes:
            typer.secho("entity graph is empty -- run `trinetra graph build` first", fg=typer.colors.RED)
            raise typer.Exit(code=1)
        persist(store, nodes, embeddings)
    finally:
        store.close()

    typer.secho("graph embeddings", bold=True)
    typer.echo(f"  entities embedded   {r.nodes:,}")
    typer.echo(f"  dimensions          {r.dimensions}")
    typer.echo(f"  random walks        {r.walks:,}")
    typer.secho(f"  variance explained  {r.explained_variance:.1%}", fg=typer.colors.GREEN)
    typer.secho(
        "  biased walks -> PPMI -> truncated SVD; equivalent in spirit to skip-gram "
        "but deterministic and dependency-free",
        fg=typer.colors.BRIGHT_BLACK,
    )


@app.command()
def sequence(
    components: int = typer.Option(8, help="Latent dimensions of the autoencoder."),
) -> None:
    """Profile each entity's activity rhythm with a temporal autoencoder."""
    from trinetra.models.sequence import fit, persist
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        entities, features, r = fit(store, n_components=components)
        if not entities:
            typer.secho(
                "no transaction activity to profile -- run `trinetra cluster` first",
                fg=typer.colors.RED,
            )
            raise typer.Exit(code=1)
        persist(store, entities, features)
    finally:
        store.close()

    typer.secho("temporal autoencoder", bold=True)
    typer.echo(f"  entities profiled   {r.entities:,}")
    typer.echo(f"  latent dimensions   {r.components}")
    typer.echo(f"  variance retained   {r.explained_variance:.1%}")
    typer.secho(f"  mean recon. error   {r.mean_error:.4f}", fg=typer.colors.GREEN)
    typer.secho(
        "  linear autoencoder solved in closed form -- PCA is its global optimum "
        "(Baldi & Hornik 1989), so no SGD and no torch",
        fg=typer.colors.BRIGHT_BLACK,
    )


@app.command()
def discover(
    min_cluster_size: int = typer.Option(15, help="Smallest group worth calling a cluster."),
) -> None:
    """Cluster entities by behaviour and profile each group.

    Unsupervised, and deliberately so: a supervised model can only find
    typologies somebody already labelled. This is the mechanism that can surface
    a pattern nobody has named yet.
    """
    from trinetra.models.clustering import discover as run_discover
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        r = run_discover(store, min_cluster_size=min_cluster_size)
    finally:
        store.close()

    typer.secho("behavioural clustering (HDBSCAN)", bold=True)
    typer.echo(f"  entities        {r.entities:,}")
    typer.echo(f"  clusters found  {r.clusters}")
    typer.echo(
        f"  unclustered     {r.noise:,} ({r.noise_share:.1%}) "
        f"-- ordinary entities belonging to no distinct group"
    )
    typer.echo("")
    typer.secho("  discovered groups", bold=True)
    typer.echo(f"    {'id':>3} {'size':>6} {'risk':>6}  {'actor type':>22}  signature")
    for p in r.profiles[:12]:
        colour = typer.colors.GREEN if p.profile_purity >= 0.7 else typer.colors.WHITE
        actor = f"{p.dominant_profile[:15]} {p.profile_purity:.0%}" if p.dominant_profile else ""
        typer.secho(
            f"    {p.cluster_id:>3} {p.size:>6} {p.mean_risk:>6.1f}  {actor:>22}  {p.describe()}",
            fg=colour,
        )
    typer.echo("")
    typer.secho(
        "  what this finds, and what it does not:", bold=True
    )
    typer.echo(
        "    Clustering separates actor archetypes -- exchanges, mining pools, markets --"
    )
    typer.echo(
        "    but not illicit typologies. A typology is a behaviour overlay on an actor"
    )
    typer.echo(
        "    type, so a layering operation clusters with the wallets it resembles."
    )
    typer.secho(
        "    Ground truth is attached after the fact, for description only; it plays "
        "no part in forming the groups.",
        fg=typer.colors.BRIGHT_BLACK,
    )


@app.command()
def fuse(
    top_k: int = typer.Option(200, help="How many entities to raise as alerts."),
) -> None:
    """Order by the supervised model and calibrate its score into a real probability."""
    from trinetra.models.fusion import fuse as run_fuse
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        r = run_fuse(store, top_k=top_k)
    finally:
        store.close()

    typer.secho("score fusion + calibration", bold=True)
    typer.echo(f"  entities            {r.entities:,}")
    typer.echo(f"  alerts written      {r.alerts_written:,}")
    typer.echo("  ordered by          supervised probability; isolation forest breaks ties")
    typer.echo("")
    typer.secho("  calibration (Brier score, lower is better)", bold=True)
    improved = r.brier_after < r.brier_before
    typer.secho(
        f"    before {r.brier_before:.5f}  ->  after {r.brier_after:.5f}",
        fg=typer.colors.GREEN if improved else typer.colors.YELLOW,
    )
    if r.calibration_bins:
        typer.echo("")
        typer.secho("  reliability -- does the number mean what it says?", bold=True)
        typer.echo(f"    {'range':<10} {'n':>6} {'predicted':>10} {'observed':>9}")
        for b in r.calibration_bins:
            gap = abs(b["predicted"] - b["observed"])
            typer.secho(
                f"    {b['range']:<10} {b['n']:>6} {b['predicted']:>10.3f} {b['observed']:>9.3f}",
                fg=typer.colors.GREEN if gap < 0.15 else typer.colors.YELLOW,
            )
    typer.echo("")
    typer.secho(
        "  risk_score is now a calibrated probability: 80 means roughly 80 of "
        "every 100 entities scoring there are illicit",
        fg=typer.colors.GREEN,
    )


@app.command()
def score(
    top_k: int = typer.Option(200, help="How many entities to raise as alerts."),
) -> None:
    """Run the ensemble and write ranked, fused risk scores."""
    from trinetra.models.iforest import score_entities
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        result = score_entities(store, top_k=top_k)
        typer.secho("scoring", bold=True)
        typer.echo(f"  model            {result['model']}")
        typer.echo(f"  entities scored  {result['entities_scored']:,}")
        typer.echo(f"  alerts written   {result['alerts_written']:,}")
        typer.echo("")
        typer.secho("top 10 by risk score", bold=True)
        rows = store.con.execute(
            "SELECT rank, entity_id, risk_score, top_factors FROM alerts ORDER BY rank LIMIT 10"
        ).fetchall()
        import json as _json

        for rank, entity_id, risk, factors in rows:
            drivers = ", ".join(
                f"{f['feature']} {f['direction']}" for f in _json.loads(factors or "[]")[:3]
            )
            typer.secho(f"  {rank:>3}. {entity_id}  risk {risk:5.1f}   {drivers}", fg=typer.colors.YELLOW)
        typer.echo("")
        typer.secho(
            "risk_score is a rank percentile, not a probability -- calibration "
            "arrives with the supervised model",
            fg=typer.colors.YELLOW,
        )
    finally:
        store.close()


@app.command("eval")
def evaluate(
    truth: Path = typer.Option(
        PATHS.generated, help="Directory holding the generator's ground-truth label files."
    ),
    out: Path | None = typer.Option(
        None, help="Write the metrics to a JSON report (for the write-up)."
    ),
    ablation: bool = typer.Option(False, help="Emit the rules/ML/graph/network ablation table."),
) -> None:
    """Evaluate against ground truth: PR-AUC per typology, Precision@k."""
    from trinetra.models.evaluate import evaluate as run_eval
    from trinetra.models.evaluate import write_report
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        try:
            result = run_eval(store, truth)
        except FileNotFoundError as exc:
            typer.secho(str(exc), fg=typer.colors.RED, bold=True)
            raise typer.Exit(code=1) from exc
    finally:
        store.close()

    typer.secho(f"evaluation -- {result.model or 'no model'}", bold=True)
    typer.echo(f"  scored entities   {result.scored_entities:,}")
    typer.echo(
        f"  illicit (truth)   {result.illicit_entities}  "
        f"base rate {result.base_rate:.2%}"
    )
    typer.echo("")

    typer.secho("  ranked retrieval", bold=True)
    typer.echo(f"    {'k':>5}  {'hits':>5}  {'precision':>10}  {'recall':>8}  {'lift':>6}")
    for k in sorted(result.precision_at_k):
        lift = result.lift_at_k[k]
        colour = (
            typer.colors.GREEN if lift >= 3
            else typer.colors.YELLOW if lift >= 1.5
            else typer.colors.RED
        )
        typer.secho(
            f"    {k:>5}  {result.hits_at_k[k]:>5}  {result.precision_at_k[k]:>9.1%}  "
            f"{result.recall_at_k[k]:>7.1%}  {lift:>5.2f}x",
            fg=colour,
        )
    typer.echo("")
    typer.echo(f"  PR-AUC  {result.pr_auc:.4f}      ROC-AUC {result.roc_auc:.4f}")
    typer.secho(
        f"  (a random ranker scores PR-AUC {result.base_rate:.4f} at this base rate)",
        fg=typer.colors.BRIGHT_BLACK,
    )

    if result.per_typology:
        typer.echo("")
        typer.secho("  per typology", bold=True)
        for name, bucket in result.per_typology.items():
            caught = next(v for k, v in bucket.items() if k.startswith("caught_at_"))
            colour = typer.colors.GREEN if bucket["recall"] >= 0.5 else typer.colors.YELLOW
            typer.secho(
                f"    {name:<24} {caught}/{bucket['entities']} caught "
                f"({bucket['recall']:.0%})",
                fg=colour,
            )

    if result.clustering:
        typer.echo("")
        typer.secho("  entity resolution", bold=True)
        for key in ("adjusted_rand_index", "adjusted_rand_index_spendable", "unlinkable_share"):
            if key in result.clustering:
                typer.echo(f"    {key:<32} {result.clustering[key]}")

    # The ablation is computed *before* the report is written. It used to run
    # after, so the table was printed and then discarded -- nothing
    # machine-readable ever held it, and the dashboard's metrics endpoint found
    # an empty list where the most interesting result in the project should be.
    table: list[dict] | None = None
    comparison: dict | None = None
    if ablation:
        from trinetra.models.evaluate import compare_models, run_ablation
        from trinetra.store.duckdb_store import open_store as _open

        store2 = _open()
        try:
            table = run_ablation(store2, truth)
            comparison = compare_models(store2, truth)
        finally:
            store2.close()

    if out:
        write_report(result, out, ablation=table, model_comparison=comparison)
        typer.echo("")
        typer.secho(f"  report written to {out}", fg=typer.colors.GREEN)

    if table is not None:
        typer.echo("")
        typer.secho("  ablation -- does each layer earn its place?", bold=True)

        typer.echo(
            f"    {'feature set':<18} {'n':>4} {'runs':>5}  {'PR-AUC':>18}  {'delta':>8}  verdict"
        )
        for row in table:
            delta = row["delta"]
            stderr = row["pr_auc_stderr"]
            if delta is None:
                verdict, colour, delta_s = "baseline", typer.colors.WHITE, "     --"
            else:
                # An effect is only claimed when it clears twice the combined
                # standard error. Anything smaller is indistinguishable from
                # noise, and calling it an improvement would be dishonest.
                threshold = 2 * stderr
                if delta > threshold:
                    verdict, colour = "helps", typer.colors.GREEN
                elif delta < -threshold:
                    verdict, colour = "hurts", typer.colors.RED
                else:
                    verdict, colour = "no measurable effect", typer.colors.YELLOW
                delta_s = f"{delta:+.4f}"
            typer.secho(
                f"    {row['step']:<18} {row['features']:>4} {row['runs']:>5}  "
                f"{row['pr_auc']:>7.4f} +/- {stderr:.4f}  {delta_s:>8}  {verdict}",
                fg=colour,
            )
        typer.secho(
            "    +/- is the standard error of the mean over repeated stratified CV; "
            "a verdict is only given when the delta clears 2 SE",
            fg=typer.colors.BRIGHT_BLACK,
        )

        # Aggregate PR-AUC averages a targeted feature group across five
        # typologies it was never built for. This asks the question that
        # actually matters per group.
        typs = sorted({t for row in table for t in row.get("per_typology_ap", {})})
        if typs:
            typer.echo("")
            typer.secho("    one-vs-rest average precision, by typology", bold=True)
            header = "    " + f"{'feature set':<18}" + "".join(f"{t[:13]:>15}" for t in typs)
            typer.echo(header)
            for row in table:
                aps = row.get("per_typology_ap", {})
                line = f"    {row['step']:<18}" + "".join(
                    f"{aps.get(t, 0):>15.3f}" for t in typs
                )
                typer.echo(line)
            typer.secho(
                "    read down a column: does adding that group help the typology "
                "it was designed for?",
                fg=typer.colors.BRIGHT_BLACK,
            )

    if comparison is not None:
        c = comparison
        typer.echo("")
        typer.secho("  model -- multi-class against the binary model it replaced", bold=True)
        typer.echo(f"    binary (v1)        {c['binary_v1']['pr_auc']:.4f} +/- "
                   f"{c['binary_v1']['pr_auc_stderr']:.4f}")
        typer.echo(f"    multi-class (v2)   {c['multiclass_v2']['pr_auc']:.4f} +/- "
                   f"{c['multiclass_v2']['pr_auc_stderr']:.4f}")
        colour = {"helps": typer.colors.GREEN, "hurts": typer.colors.RED}.get(
            c["verdict"], typer.colors.YELLOW)
        typer.secho(f"    paired delta       {c['delta']:+.4f} +/- {c['delta_stderr']:.4f}  "
                    f"{c['verdict']}  ({c['runs']} identical folds)", fg=colour)


def factors_are_shap(model: str | None) -> bool:
    """Whether an alert's ``top_factors`` are TreeSHAP contributions.

    The supervised, fused and retrained models all write SHAP values, each from
    a final XGBoost fit. Matching on "xgboost" alone labelled the default
    fused_v1 queue's SHAP values as median deviations. Only the isolation
    forest writes median deviations.
    """
    return (model or "").startswith(("xgboost", "fused", "feedback"))


@app.command()
def explain(
    alert_id: str = typer.Argument(..., help="Alert to explain."),
) -> None:
    """Explain one alert: SHAP attribution, evidence subgraph, counterfactual."""
    import json as _json

    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        row = store.con.execute(
            "SELECT a.entity_id, a.rank, a.risk_score, a.model, a.top_factors, "
            "a.typology, a.typology_prob "
            "FROM alerts a WHERE a.entity_id = ? OR CAST(a.alert_id AS VARCHAR) = ? "
            "OR CAST(a.rank AS VARCHAR) = ?",
            [alert_id, alert_id, alert_id],
        ).fetchone()
        if row is None:
            typer.secho(
                f"no alert matching {alert_id!r} (try an entity id, alert id or rank)",
                fg=typer.colors.RED,
            )
            raise typer.Exit(code=1)

        entity_id, rank, risk, model, factors_json, typology, typology_prob = row
        factors = _json.loads(factors_json or "[]")

        feats = store.con.execute(
            "SELECT * FROM entity_features WHERE entity_id = ?", [entity_id]
        ).fetchone()
        feat_names = [d[0] for d in store.con.description]
        features = dict(zip(feat_names, feats, strict=True)) if feats else {}

        ips = store.con.execute(
            "SELECT l.ip, l.observations, l.confidence, g.country, g.asn_org, g.is_anonymizer "
            "FROM ip_entity_link l LEFT JOIN ip_geo g ON g.ip = l.ip "
            "WHERE l.entity_id = ? ORDER BY l.confidence DESC LIMIT 5",
            [entity_id],
        ).fetchall()

        txs = store.con.execute(
            "SELECT t.txid, t.first_seen, t.n_inputs, t.n_outputs, t.total_output "
            "FROM tx_entity te JOIN transactions t ON t.txid = te.txid "
            "WHERE te.entity_id = ? ORDER BY t.total_output DESC LIMIT 5",
            [entity_id],
        ).fetchall()
    finally:
        store.close()

    supervised = factors_are_shap(model)

    typer.secho(f"{entity_id}   rank #{rank}   risk {risk:.1f}", bold=True)
    typer.echo(f"  model  {model}")
    if typology:
        # The multi-class model's own reading of which injected pattern this
        # most resembles -- a lead on what to look for, not a finding.
        typer.echo(f"  resembles  {typology.replace('_', ' ')}  (p {typology_prob:.2f})")
    typer.echo("")

    typer.secho(
        "  attribution" if supervised else "  indicators",
        bold=True,
    )
    for f in factors:
        arrow = "up  " if f["direction"] == "high" else "down"
        typer.secho(
            f"    {f['feature']:<28} {arrow}  {f['z']:+.4f}",
            fg=typer.colors.RED if f["direction"] == "high" else typer.colors.BLUE,
        )
    typer.secho(
        (f"    TreeSHAP contributions to its resemblance to {typology.replace('_', ' ')}"
         if typology else "    TreeSHAP contributions to this entity's score")
        if supervised
        else "    deviation from the population median -- not a model attribution",
        fg=typer.colors.BRIGHT_BLACK,
    )

    # Which hand-written rules also fire. Shown alongside SHAP because the two
    # answer different questions: SHAP says what moved *this model's* score,
    # a rule says what a human would have flagged without any model at all.
    # Where both agree the lead is stronger; where the model flags and no rule
    # does, that is the interaction-only signal the ablation measures.
    from trinetra.models.rules import explain_rules
    from trinetra.store.duckdb_store import Store

    # Read-only: a second read-write open would re-run migrate() and, before
    # the fast path existed, doubled this command's runtime.
    _s = Store(read_only=True)
    try:
        fired_rules = explain_rules(_s, entity_id)
    finally:
        _s.close()

    if fired_rules:
        typer.echo("")
        typer.secho("  rules that also fire", bold=True)
        for r in fired_rules:
            typer.echo(f"    {r['rule']:<22} {r['feature']} = {r['value']:.3f} "
                       f"(threshold {r['threshold']})  -> {r['targets']}")
            typer.secho(f"      {r['rationale']}", fg=typer.colors.BRIGHT_BLACK)
    else:
        typer.echo("")
        typer.secho("  no hand-written rule fires -- the model is seeing an interaction "
                    "a threshold cannot express", fg=typer.colors.BRIGHT_BLACK)

    if features:
        typer.echo("")
        typer.secho("  behaviour", bold=True)
        for k in ("tx_count", "n_addresses", "total_out", "mean_n_outputs",
                  "distinct_countries", "max_countries_1h", "anonymizer_frac"):
            if k in features and features[k] is not None:
                typer.echo(f"    {k:<28} {features[k]}")

    if ips:
        typer.echo("")
        typer.secho("  network attribution (first-relay evidence)", bold=True)
        for ip, obs, conf, country, org, anon in ips:
            flag = " [anonymiser ASN]" if anon else ""
            typer.echo(
                f"    {ip:<16} {country or '--':<3} conf {conf:.2f}  "
                f"{obs:>4} obs  {(org or '')[:26]}{flag}"
            )
        typer.secho(
            "    NAT, VPN and Tor break this association -- evidence, not identification",
            fg=typer.colors.YELLOW,
        )

    if txs:
        typer.echo("")
        typer.secho("  largest transactions", bold=True)
        for txid, seen, nin, nout, total in txs:
            typer.echo(
                f"    {txid[:24]}  {str(seen)[:16]}  {nin:>3} in / {nout:>3} out  "
                f"{float(total):>12.4f} BTC"
            )

    typer.echo("")
    typer.secho(
        "  labels come from the synthetic generator; a score measures pattern "
        "recovery, not real-world guilt",
        fg=typer.colors.YELLOW,
    )


# --------------------------------------------------------------------------- #
# Phase 5 -- serving                                                           #
# --------------------------------------------------------------------------- #


@app.command()
def export(
    entity: str = typer.Argument(..., help="Entity id, or a rank from the alert queue."),
    out: Path = typer.Option(Path("exports"), help="Directory to write the bundle into."),
) -> None:
    """Export an investigative evidence bundle for one flagged entity."""
    from trinetra.alerts.export import export as run_export
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        entity_id = entity
        if entity.isdigit():
            row = store.con.execute(
                "SELECT entity_id FROM alerts WHERE rank = ?", [int(entity)]
            ).fetchone()
            if row:
                entity_id = row[0]
        try:
            written = run_export(store, entity_id, out)
        except LookupError as exc:
            typer.secho(str(exc), fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
    finally:
        store.close()

    typer.secho(f"evidence bundle for {entity_id}", bold=True)
    for kind, path in written.items():
        size = path.stat().st_size
        typer.secho(f"  {kind:<5} {path}  ({size / 1024:.1f} KB)", fg=typer.colors.GREEN)
    typer.echo("")
    typer.echo("  PDF is the filing copy -- fixed layout, entity id and page number on")
    typer.echo("  every sheet. HTML is for reading now, JSON for a case-management system.")
    typer.secho(
        "  All three carry the SHA-256 of every source file, the model version, the "
        "GeoIP database vintage, and the limitations of the evidence.",
        fg=typer.colors.BRIGHT_BLACK,
    )


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind address. Loopback only by default."),
    port: int = typer.Option(8000),
    reload: bool = typer.Option(False, help="Auto-reload on source changes (development)."),
) -> None:
    """Serve the API and the pre-built dashboard from a single process."""
    import uvicorn

    typer.secho(f"Trinetra dashboard -> http://{host}:{port}", bold=True)
    typer.echo("  API docs at /api/docs   (loopback only; no auth, no network surface)")
    uvicorn.run("trinetra.api.main:app", host=host, port=port, reload=reload, log_level="warning")


@app.command()
def pipeline(
    rows: int = typer.Option(100_000, help="Rows to generate if no data exists."),
    seed: int = typer.Option(DEFAULT_SEED),
    days: int = typer.Option(14, help="Length of the simulated capture window."),
    reset: bool = typer.Option(True, help="Start from an empty database, for a reproducible run."),
    skip_gen: bool = typer.Option(False, help="Reuse the existing generated dataset."),
    supervised: bool = typer.Option(True, help="Also train the supervised classifier."),
    top_k: int = typer.Option(200, help="How many entities to raise as alerts."),
) -> None:
    """Run every stage end to end, from generation to calibrated alerts.

    gen, ingest, enrich, cluster, graph, embed, sequence, featurize, score,
    train, fuse, discover -- in that order, because each consumes what the
    previous one wrote.

    Makes no network calls, which is what lets `make offline-check` run this
    inside a network-isolated namespace as proof of offline operation.
    """
    from trinetra.pipeline import run as run_pipeline

    typer.secho("Trinetra pipeline", bold=True)
    typer.secho(
        "  no network access is required or attempted", fg=typer.colors.BRIGHT_BLACK
    )
    typer.echo("")

    def announce(stage: str) -> None:
        typer.secho(f"  running {stage} ...", fg=typer.colors.BRIGHT_BLACK)

    result = run_pipeline(
        rows=rows, seed=seed, days=days, reset=reset, skip_gen=skip_gen,
        supervised=supervised, top_k=top_k, on_stage=announce,
    )

    typer.echo(f"  {'stage':<12} {'seconds':>9}   detail")
    typer.echo(f"  {'-' * 12} {'-' * 9}   {'-' * 46}")
    for s in result.stages:
        colour = typer.colors.YELLOW if s.skipped else typer.colors.WHITE
        typer.secho(f"  {s.name:<12} {s.seconds:>9.2f}   {s.detail}", fg=colour)
    typer.echo(f"  {'-' * 12} {'-' * 9}")
    typer.secho(f"  {'total':<12} {result.total_seconds:>9.2f}", bold=True)

    typer.echo("")
    typer.secho("  pipeline complete -- run `trinetra serve` for the dashboard", fg=typer.colors.GREEN)


# --------------------------------------------------------------------------- #
# diagnostics -- available from Phase 0                                        #
# --------------------------------------------------------------------------- #


@app.command()
def info() -> None:
    """Show resolved paths and which prerequisites are present.

    Deliberately the first working command: on an unfamiliar machine the first
    question is always whether the environment is intact.
    """
    from trinetra.config import GEOIP_ASN_DB, GEOIP_CITY_DB

    typer.secho(f"Trinetra {__version__}", bold=True)
    typer.echo(f"  root          {PATHS.root}")
    typer.echo(f"  database      {PATHS.db}")
    typer.echo(f"  mappings      {PATHS.mappings}")
    typer.echo(f"  models        {PATHS.models}")

    typer.echo("")
    typer.secho("prerequisites", bold=True)
    checks: list[tuple[str, bool, str]] = [
        ("default mapping", DEFAULT_MAPPING.exists(), str(DEFAULT_MAPPING.name)),
        ("geoip city db", GEOIP_CITY_DB.exists(), str(GEOIP_CITY_DB.name)),
        ("geoip asn db", GEOIP_ASN_DB.exists(), str(GEOIP_ASN_DB.name)),
        ("database", PATHS.db.exists(), str(PATHS.db.name)),
        ("frontend build", PATHS.frontend_dist.exists(), "frontend/dist"),
    ]
    for label, ok, detail in checks:
        mark = "ok     " if ok else "missing"
        colour = typer.colors.GREEN if ok else typer.colors.YELLOW
        typer.secho(f"  [{mark}] {label:<16} {detail}", fg=colour)

    typer.echo("")
    typer.secho("python packages", bold=True)
    for pkg in ("pydantic", "duckdb", "pyarrow", "networkx", "sklearn",
                "xgboost", "shap", "geoip2", "fastapi"):
        try:
            __import__(pkg)
            typer.secho(f"  [ok     ] {pkg}", fg=typer.colors.GREEN)
        except ImportError:
            typer.secho(f"  [missing] {pkg}", fg=typer.colors.YELLOW)



# --------------------------------------------------------------------------- #
# Phase 7 -- case management, watchlists, analyst feedback                     #
# --------------------------------------------------------------------------- #

case_app = typer.Typer(help="Triage flagged entities: states, assignment, notes.",
                       no_args_is_help=True)
app.add_typer(case_app, name="case")

watch_app = typer.Typer(help="Watchlists: identifiers you care about regardless of score.",
                        no_args_is_help=True)
app.add_typer(watch_app, name="watch")

query_app = typer.Typer(help="Saved queries over the alert queue.", no_args_is_help=True)
app.add_typer(query_app, name="query")


_STATE_COLOURS = {
    "new": typer.colors.WHITE,
    "triaging": typer.colors.CYAN,
    "escalated": typer.colors.RED,
    "confirmed": typer.colors.MAGENTA,
    "false_positive": typer.colors.BRIGHT_BLACK,
}


@case_app.command("list")
def case_list(
    state: str | None = typer.Option(None, help="Filter by triage state."),
    assignee: str | None = typer.Option(None, help="Filter by assignee."),
    limit: int = typer.Option(25, help="Rows to show."),
    show_closed: bool = typer.Option(
        False, "--all", help="Include cases already confirmed or dismissed."
    ),
) -> None:
    """Show the triage queue.

    Adjudicated cases are hidden by default. The model ranks label-blind and is
    right to -- out-of-fold scores must never see their own label -- so an entity
    dismissed as a false positive can still rank highly. Showing it again every
    morning is how an analyst stops trusting the queue.
    """
    from trinetra.alerts.triage import CLOSED_STATES, queue, summary
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        rows = queue(store, state=state, assignee=assignee,
                     limit=limit if show_closed or state else limit * 3)
        if not show_closed and not state:
            rows = [c for c in rows if c.state not in CLOSED_STATES][:limit]
        stats = summary(store)
    finally:
        store.close()

    typer.secho("triage queue", bold=True)
    typer.echo(f"  {'#':>4}  {'entity':<12} {'risk':>6}  {'state':<15} {'assignee':<12} priority")
    for c in rows:
        typer.secho(
            f"  {c.rank:>4}  {c.entity_id:<12} {c.risk_score:>6.1f}  "
            f"{c.state:<15} {(c.assignee or '-'):<12} {c.priority or '-'}",
            fg=_STATE_COLOURS.get(c.state, typer.colors.WHITE),
        )
    typer.echo("")
    by = stats["by_state"]
    typer.echo(f"  {stats['alerts']} alerts | {stats['untouched']} untouched | "
               f"{by['escalated']} escalated | {by['confirmed']} confirmed | "
               f"{by['false_positive']} false positive")
    typer.secho(f"  {stats['analyst_labels']} analyst labels | {stats['notes']} notes",
                fg=typer.colors.BRIGHT_BLACK)


@case_app.command("show")
def case_show(entity: str = typer.Argument(..., help="Entity id.")) -> None:
    """Show one case with its full note history."""
    from trinetra.alerts.triage import get
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        case = get(store, entity)
    finally:
        store.close()

    typer.secho(f"case {case.entity_id}", bold=True)
    typer.echo(f"  state       {case.state}")
    typer.echo(f"  assignee    {case.assignee or '-'}")
    typer.echo(f"  priority    {case.priority or '-'}")
    if case.risk_score is not None:
        typer.echo(f"  risk        {case.risk_score:.1f}  (rank {case.rank})")
    if case.updated_at:
        typer.echo(f"  updated     {case.updated_at:%Y-%m-%d %H:%M} by {case.updated_by}")
    typer.echo("")
    if case.notes:
        typer.secho("  notes", bold=True)
        for n in case.notes:
            typer.echo(f"    [{n['created_at'][:16]}] {n['author']}: {n['body']}")
    else:
        typer.secho("  no notes", fg=typer.colors.BRIGHT_BLACK)


@case_app.command("set")
def case_set(
    entity: str = typer.Argument(..., help="Entity id."),
    state: str = typer.Argument(..., help="new | triaging | escalated | confirmed | false_positive"),
    assign: str | None = typer.Option(None, help="Assign to an analyst."),
    priority: str | None = typer.Option(None, help="low | normal | high | urgent"),
    note: str | None = typer.Option(None, help="Attach a note with the change."),
    actor: str = typer.Option("analyst", help="Who is making the change."),
) -> None:
    """Move a case through triage.

    Closing as `confirmed` or `false_positive` also records an analyst label,
    which is what `trinetra retrain` learns from.
    """
    from trinetra.alerts.triage import VERDICT_STATES, TriageError, set_state
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        case = set_state(store, entity, state, actor=actor, assignee=assign,
                         priority=priority, note=note)
    except TriageError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()

    typer.secho(f"{case.entity_id} -> {case.state}", bold=True,
                fg=_STATE_COLOURS.get(case.state, typer.colors.WHITE))
    if case.assignee:
        typer.echo(f"  assigned to {case.assignee}")
    if state in VERDICT_STATES:
        typer.secho("  analyst label recorded -- `trinetra retrain` will use it",
                    fg=typer.colors.GREEN)


@case_app.command("note")
def case_note(
    entity: str = typer.Argument(..., help="Entity id."),
    body: str = typer.Argument(..., help="Note text."),
    actor: str = typer.Option("analyst", help="Author."),
) -> None:
    """Append a note. Notes are never edited or deleted."""
    from trinetra.alerts.triage import TriageError, add_note
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        note_id = add_note(store, entity, body, author=actor)
    except TriageError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()
    typer.secho(f"note {note_id} added to {entity}", fg=typer.colors.GREEN)


@app.command()
def feedback(
    entity: str = typer.Argument(..., help="Entity id."),
    illicit: bool = typer.Option(False, "--illicit", help="Confirmed illicit."),
    benign: bool = typer.Option(False, "--benign", help="Confirmed benign."),
    actor: str = typer.Option("analyst", help="Who decided."),
) -> None:
    """Record an analyst verdict without moving the case."""
    from trinetra.alerts.triage import TriageError, record_feedback
    from trinetra.store.duckdb_store import open_store

    if illicit == benign:
        typer.secho("pass exactly one of --illicit or --benign", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    store = open_store()
    try:
        record_feedback(store, entity, 1 if illicit else 0, author=actor)
    except TriageError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()
    typer.secho(f"{entity} labelled {'illicit' if illicit else 'benign'}",
                fg=typer.colors.GREEN)


@app.command()
def review(
    limit: int = typer.Option(10, help="How many to propose."),
    weight: float = typer.Option(0.65, help="Uncertainty vs. risk blend, 0-1."),
) -> None:
    """Propose what to review next -- where a label would teach the model most."""
    from trinetra.models.feedback import next_for_review
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        items = next_for_review(store, limit=limit, uncertainty_weight=weight)
    finally:
        store.close()

    if not items:
        typer.secho("nothing left to review -- every alert has a label",
                    fg=typer.colors.GREEN)
        return

    typer.secho("suggested for review", bold=True)
    typer.echo(f"  {'entity':<12} {'risk':>6} {'uncert':>7} {'value':>7}  why")
    for i in items:
        typer.echo(f"  {i.entity_id:<12} {i.risk_score:>6.1f} {i.uncertainty:>7.2f} "
                   f"{i.value:>7.2f}  {i.reason}")
    typer.secho(
        "\n  Uncertainty sampling: a label near the decision boundary moves it, "
        "one at 0.99 mostly confirms what the model already encoded.",
        fg=typer.colors.BRIGHT_BLACK,
    )


@app.command()
def retrain(
    truth: Path = typer.Option(PATHS.generated, help="Ground-truth directory."),
    top_k: int = typer.Option(200, help="Alerts to keep."),
) -> None:
    """Retrain the supervised leg with analyst labels folded in."""
    from trinetra.models.feedback import retrain as run_retrain
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        r = run_retrain(store, truth, top_k=top_k)
    except RuntimeError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()

    typer.secho("retrained with analyst feedback", bold=True)
    typer.echo(f"  analyst labels    {r.analyst_labels}")
    typer.echo(f"  synthetic labels  {r.synthetic_labels}")
    typer.echo(f"  CV PR-AUC         {r.pr_auc_mean:.4f} +/- {r.pr_auc_std:.4f}")
    typer.echo("")
    typer.secho("  how far the queue moved", bold=True)
    typer.echo(f"    mean rank shift  {r.rank_shift_mean:.1f}")
    typer.echo(f"    max rank shift   {r.rank_shift_max}")
    if r.entered_top_50:
        typer.secho(f"    entered top 50   {', '.join(r.entered_top_50[:8])}",
                    fg=typer.colors.GREEN)
    if r.left_top_50:
        typer.secho(f"    left top 50      {', '.join(r.left_top_50[:8])}",
                    fg=typer.colors.YELLOW)
    typer.secho(
        "\n  This reports movement, not improvement. With no human-labelled "
        "holdout there is nothing honest to measure improvement against.",
        fg=typer.colors.BRIGHT_BLACK,
    )


@watch_app.command("add")
def watch_add(
    kind: str = typer.Argument(..., help="entity | address | ip | asn | country"),
    value: str = typer.Argument(..., help="The identifier to watch."),
    label: str | None = typer.Option(None, help="Why it is watched."),
) -> None:
    """Add an identifier to the watchlist."""
    from trinetra.alerts.watchlist import WatchlistError, add
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        add(store, kind, value, label=label)
    except WatchlistError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()
    typer.secho(f"watching {kind} {value}", fg=typer.colors.GREEN)


@watch_app.command("rm")
def watch_rm(
    kind: str = typer.Argument(...),
    value: str = typer.Argument(...),
) -> None:
    """Stop watching an identifier."""
    from trinetra.alerts.watchlist import remove
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        gone = remove(store, kind, value)
    finally:
        store.close()
    if gone:
        typer.secho(f"removed {kind} {value}", fg=typer.colors.GREEN)
    else:
        typer.secho(f"{kind} {value} was not on the watchlist", fg=typer.colors.YELLOW)


@watch_app.command("list")
def watch_list() -> None:
    """Show the watchlist and everything it currently matches."""
    from trinetra.alerts.watchlist import entries, matches
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        rows = entries(store)
        hits = matches(store)
    finally:
        store.close()

    if not rows:
        typer.secho("watchlist is empty", fg=typer.colors.YELLOW)
        return

    typer.secho("watchlist", bold=True)
    for e in rows:
        typer.echo(f"  {e['kind']:<8} {e['value']:<24} {e['label'] or ''}")

    typer.echo("")
    typer.secho(f"matches ({len(hits)})", bold=True)
    for m in hits[:30]:
        rank = f"#{m.rank}" if m.rank else "unranked"
        score = f"{m.risk_score:.1f}" if m.risk_score is not None else "  -"
        typer.echo(f"  {rank:>9} {m.entity_id:<12} {score:>5}  {m.detail}")
    typer.secho(
        "\n  A watchlist hit is evidence for a human, never an input to the score "
        "-- feeding it back would make the ranking self-fulfilling.",
        fg=typer.colors.BRIGHT_BLACK,
    )


@query_app.command("save")
def query_save(
    name: str = typer.Argument(..., help="Name for the query."),
    filters: str = typer.Argument(..., help='JSON, e.g. \'{"min_risk": 80}\''),
    description: str = typer.Option("", help="What this query is for."),
) -> None:
    """Save a named filter over the alert queue."""
    import json as _json

    from trinetra.alerts.watchlist import WatchlistError, save_query
    from trinetra.store.duckdb_store import open_store

    try:
        parsed = _json.loads(filters)
    except ValueError as exc:
        typer.secho(f"filters must be JSON: {exc}", fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    store = open_store()
    try:
        save_query(store, name, parsed, description=description)
    except WatchlistError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()
    typer.secho(f"saved query {name!r}", fg=typer.colors.GREEN)


@query_app.command("list")
def query_list() -> None:
    """List saved queries."""
    from trinetra.alerts.watchlist import saved_queries
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        rows = saved_queries(store)
    finally:
        store.close()
    if not rows:
        typer.secho("no saved queries", fg=typer.colors.YELLOW)
        return
    typer.secho("saved queries", bold=True)
    for q in rows:
        typer.echo(f"  {q['name']:<20} {q['filters']}")
        if q["description"]:
            typer.secho(f"    {q['description']}", fg=typer.colors.BRIGHT_BLACK)


@query_app.command("run")
def query_run(
    name: str = typer.Argument(..., help="Saved query name."),
    limit: int = typer.Option(25, help="Rows to show."),
) -> None:
    """Run a saved query against the current alert queue."""
    from trinetra.alerts.watchlist import WatchlistError, run_query
    from trinetra.store.duckdb_store import open_store

    store = open_store()
    try:
        rows = run_query(store, name, limit=limit)
    except WatchlistError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, bold=True)
        raise typer.Exit(code=1) from exc
    finally:
        store.close()

    typer.secho(f"{name} -- {len(rows)} match(es)", bold=True)
    typer.echo(f"  {'#':>4}  {'entity':<12} {'risk':>6} {'txs':>6} {'countries':>10}  state")
    for r in rows:
        typer.echo(f"  {r['rank']:>4}  {r['entity_id']:<12} {r['risk_score']:>6.1f} "
                   f"{r['tx_count'] or 0:>6} {r['distinct_countries'] or 0:>10}  {r['state']}")

if __name__ == "__main__":
    app()
