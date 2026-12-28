"""Per-entity feature engineering.

Computed in SQL rather than pulled into Python. Aggregating hundreds of
thousands of rows into per-entity vectors is exactly what an analytical database
is built for, and DuckDB does it in one pass over columnar data.

Ground-truth labels are deliberately absent from the output table. They live in
a separate file so that no unsupervised model can see them, and so the
supervised split in Phase 4 stays under explicit control.
"""

from __future__ import annotations

from trinetra.models.sequence import TEMPORAL_COLUMNS as _SEQUENCE_COLUMNS
from trinetra.store.duckdb_store import Store

#: Feature columns in the order the models consume them.
FEATURE_COLUMNS = [
    "tx_count", "n_addresses", "address_reuse_rate",
    "total_out", "mean_out", "std_out", "max_out",
    "mean_n_inputs", "mean_n_outputs", "max_n_outputs", "fanout_ratio",
    "mean_fee_rate", "round_amount_frac",
    "distinct_ips", "distinct_asns", "distinct_countries",
    "anonymizer_frac", "nonstandard_port_frac",
    "active_days", "tx_per_active_day", "hour_entropy", "burstiness",
    "mean_interarrival_h",
    # Typology-shaped features. The generic volume/degree statistics above rank
    # exchanges by size; these encode the *shapes* the typologies actually make.
    "out_amount_cv", "fresh_output_ratio", "self_output_ratio",
    "consolidation_ratio", "peel_ratio", "counterparties_per_tx",
    # Graph position. Everything above describes an entity in isolation, which
    # is blind to shape: a layering fan-out and a mining pool look alike on
    # volume and degree alone. These describe where the entity sits in the
    # payment graph, which is what separates them.
    "g_in_degree", "g_out_degree", "g_degree_ratio", "g_value_throughput",
    "g_pagerank", "g_core_number", "g_clustering_coeff", "g_betweenness",
    "g_community_size",
    # Windowed network behaviour, from first-relay origins only. The whole-window
    # averages above cannot see a burst; these can.
    "origin_ip_churn", "max_countries_1h", "max_asns_1h",
    "country_switch_rate", "min_cross_country_gap_s", "first_relay_concentration",
    # Destination side. The PS lists dst_ip as a core field and it was stored
    # without ever being read. Where an originator *sends* is a different
    # signal from where it sends *from*: an entity that always hands its
    # transactions to one specific peer is using a private relay or a service
    # node, which is not what a wallet on the public network does.
    "distinct_dst_ips", "dst_concentration", "dst_asn_diversity",
    # Inbound side. Every feature above is computed over the transactions an
    # entity *originates*, because tx_entity attributes a transaction to its
    # sender. That left the receiving side unseen -- and receiving is what a
    # collection operation does. Ransomware is many unique victims paying a
    # near-identical demand into fresh addresses; a darknet vendor is many
    # buyers paying varied prices. From the sending side the two look alike.
    "in_payments", "in_payers", "in_payer_uniqueness", "in_amount_cv",
    "collection_ratio",
    # Learned graph representation. The hand-written graph statistics above
    # describe a node's position; these describe the shape of its neighbourhood,
    # and that difference is worth +0.15 PR-AUC -- by a wide margin the largest
    # single gain measured in this project.
    *[f"emb_{d:02d}" for d in range(16)],
    # Temporal rhythm, from a linear autoencoder solved in closed form. The
    # scalar temporal features above (entropy, burstiness, interarrival) each
    # summarise one axis; these measure how far an entity's whole activity
    # *shape* sits from the population's -- separately for when it transacts and
    # for how it bursts, because those are different investigative leads.
    *_SEQUENCE_COLUMNS,
]

#: Embedding width. Kept in one place because the feature list, the SQL and the
#: ablation group all have to agree, and a mismatch surfaces as an opaque
#: column-count error rather than anything diagnosable.
EMBEDDING_DIMS = 16

_FEATURE_SQL = """
WITH tx AS (
    SELECT te.entity_id, t.*
    FROM tx_entity te JOIN transactions t ON t.txid = te.txid
),
blockchain AS (
    SELECT entity_id,
           count(*)                                  AS tx_count,
           sum(total_output)::DOUBLE                 AS total_out,
           avg(total_output)::DOUBLE                 AS mean_out,
           coalesce(stddev_samp(total_output), 0)::DOUBLE AS std_out,
           max(total_output)::DOUBLE                 AS max_out,
           avg(n_inputs)::DOUBLE                     AS mean_n_inputs,
           avg(n_outputs)::DOUBLE                    AS mean_n_outputs,
           max(n_outputs)                            AS max_n_outputs,
           avg(CASE WHEN total_output > 0 THEN fee / total_output ELSE 0 END)::DOUBLE
                                                     AS mean_fee_rate
    FROM tx GROUP BY entity_id
),
addr AS (
    SELECT entity_id, count(*) AS n_addresses
    FROM address_entity GROUP BY entity_id
),
-- Reuse: how often an input address is spent more than once. A wallet that
-- derives a fresh address for every spend scores 0; one that reuses heavily
-- approaches 1.
reuse AS (
    SELECT ae.entity_id,
           1.0 - (count(DISTINCT i.address)::DOUBLE / nullif(count(*), 0)) AS address_reuse_rate
    FROM tx_inputs i JOIN address_entity ae ON ae.address = i.address
    GROUP BY ae.entity_id
),
-- Round output amounts suggest deliberate payments rather than change.
rounds AS (
    SELECT te.entity_id,
           avg(CASE WHEN o.amount = round(o.amount, 2) THEN 1.0 ELSE 0.0 END)
               AS round_amount_frac,
           -- Coefficient of variation of output amounts. A mixer moves uniform
           -- denominations, so its CV collapses toward zero; ordinary spending
           -- is far more varied.
           (coalesce(stddev_samp(o.amount), 0) / nullif(avg(o.amount), 0))::DOUBLE
               AS out_amount_cv
    FROM tx_outputs o JOIN tx_entity te ON te.txid = o.txid
    GROUP BY te.entity_id
),
-- Where an entity's outputs go. Paying overwhelmingly to addresses that have
-- never been seen before is the layering/ransomware signature; paying largely
-- back to itself is the peeling-chain signature.
-- "Fresh" means never spent from: the address appears as an output somewhere
-- and as an input nowhere. It was originally defined as "has no entity", which
-- was identically false -- cluster_addresses registers every output address as
-- at least a singleton -- so the feature was zero for every entity and had
-- contributed nothing to any model since it was written. Found when a rule
-- written against it could never fire.
spent AS (
    SELECT DISTINCT address FROM tx_inputs
),
out_dest AS (
    SELECT te.entity_id,
           avg(CASE WHEN sp.address IS NULL THEN 1.0 ELSE 0.0 END) AS fresh_output_ratio,
           avg(CASE WHEN ae.entity_id = te.entity_id THEN 1.0 ELSE 0.0 END) AS self_output_ratio,
           count(DISTINCT ae.entity_id)::DOUBLE / nullif(count(DISTINCT o.txid), 0)
               AS counterparties_per_tx
    FROM tx_outputs o
    JOIN tx_entity te ON te.txid = o.txid
    LEFT JOIN address_entity ae ON ae.address = o.address
    LEFT JOIN spent sp ON sp.address = o.address
    GROUP BY te.entity_id
),
-- Transaction shapes: many-in/one-out is consolidation (fan-in, cash-out prep);
-- one-in/two-out is the peel.
shapes AS (
    SELECT entity_id,
           avg(CASE WHEN n_inputs >= 5 AND n_outputs = 1 THEN 1.0 ELSE 0.0 END)
               AS consolidation_ratio,
           avg(CASE WHEN n_inputs = 1 AND n_outputs = 2 THEN 1.0 ELSE 0.0 END)
               AS peel_ratio
    FROM tx GROUP BY entity_id
),
-- Network layer, restricted to FIRST-RELAY observations.
--
-- The earliest peer to announce a transaction is the likely originator; the
-- rest are random peers from a global pool that re-broadcast it. Aggregating
-- over all of them measured the relay network's topology rather than the
-- entity's behaviour -- every entity appeared to relay from ~9 countries, so
-- the features were near-constant and the ablation correctly found they added
-- nothing. Restricted to origins the same statistic averages 1.3 countries,
-- with genuine outliers at 37.
first_relay AS (
    SELECT txid, src_ip, ts,
           row_number() OVER (PARTITION BY txid ORDER BY ts, src_ip) AS rn
    FROM observations
),
origin AS (
    SELECT te.entity_id,
           fr.ts,
           fr.src_ip,
           g.country,
           g.asn,
           coalesce(g.is_anonymizer, FALSE) AS is_anon,
           o.dst_port,
           o.dst_ip,
           gd.asn AS dst_asn
    FROM first_relay fr
    JOIN tx_entity te   ON te.txid = fr.txid
    JOIN observations o ON o.txid = fr.txid AND o.src_ip = fr.src_ip AND o.ts = fr.ts
    LEFT JOIN ip_geo g  ON g.ip = fr.src_ip
    LEFT JOIN ip_geo gd ON gd.ip = o.dst_ip
    WHERE fr.rn = 1
),
net AS (
    SELECT entity_id,
           count(DISTINCT src_ip)                                  AS distinct_ips,
           count(DISTINCT asn)                                     AS distinct_asns,
           count(DISTINCT country)                                 AS distinct_countries,
           avg(CASE WHEN is_anon THEN 1.0 ELSE 0.0 END)            AS anonymizer_frac,
           avg(CASE WHEN dst_port <> 8333 THEN 1.0 ELSE 0.0 END)   AS nonstandard_port_frac,
           count(DISTINCT src_ip)::DOUBLE / nullif(count(*), 0)    AS origin_ip_churn,
           count(DISTINCT dst_ip)                                  AS distinct_dst_ips,
           count(DISTINCT dst_asn)                                 AS dst_asn_diversity
    FROM origin GROUP BY entity_id
),
-- Share of first relays handed to the single commonest destination peer.
dst_top AS (
    SELECT entity_id, dst_ip, count(*) AS n,
           row_number() OVER (PARTITION BY entity_id ORDER BY count(*) DESC, dst_ip) AS rn
    FROM origin GROUP BY entity_id, dst_ip
),
dst_conc AS (
    SELECT d.entity_id, d.n::DOUBLE / nullif(tot.n, 0) AS dst_concentration
    FROM dst_top d
    JOIN (SELECT entity_id, count(*) AS n FROM origin GROUP BY entity_id) tot
      ON tot.entity_id = d.entity_id
    WHERE d.rn = 1
),
-- Burst features. A whole-window average cannot distinguish an entity that
-- used three countries across a fortnight from one that used three inside ten
-- minutes -- and the second is the entire "rapid cross-border" signature.
-- Hour buckets approximate a sliding window at a fraction of the cost.
hourly_net AS (
    SELECT entity_id, date_trunc('hour', ts) AS h,
           count(DISTINCT country) AS c, count(DISTINCT asn) AS a
    FROM origin GROUP BY entity_id, h
),
bursts AS (
    SELECT entity_id, max(c) AS max_countries_1h, max(a) AS max_asns_1h
    FROM hourly_net GROUP BY entity_id
),
-- How often, and how fast, the origin country changes between consecutive
-- transactions. The minimum gap is the sharpest cross-border signal there is:
-- one entity relaying from two countries ninety seconds apart is not travelling.
switches AS (
    SELECT entity_id,
           avg(CASE WHEN country IS DISTINCT FROM prev_country THEN 1.0 ELSE 0.0 END)
               AS country_switch_rate,
           min(CASE WHEN country IS DISTINCT FROM prev_country THEN gap END)
               AS min_cross_country_gap_s
    FROM (
        SELECT entity_id, country,
               lag(country) OVER (PARTITION BY entity_id ORDER BY ts) AS prev_country,
               epoch(ts) - epoch(lag(ts) OVER (PARTITION BY entity_id ORDER BY ts)) AS gap
        FROM origin
    )
    WHERE prev_country IS NOT NULL
    GROUP BY entity_id
),
-- Share of an entity's transactions led by its single most frequent origin IP.
-- A settled node scores near 1; an entity hopping between hosts scores low.
concentration AS (
    SELECT entity_id, max(n)::DOUBLE / nullif(sum(n), 0) AS first_relay_concentration
    FROM (SELECT entity_id, src_ip, count(*) AS n FROM origin GROUP BY entity_id, src_ip)
    GROUP BY entity_id
),
-- Inbound payments: outputs landing on an entity's addresses in transactions
-- another entity originated. Self-transfers (change, consolidation) are not
-- payments received and are excluded.
inbound AS (
    SELECT ae.entity_id, te.entity_id AS payer, o.amount::DOUBLE AS amount
    FROM tx_outputs o
    JOIN address_entity ae ON ae.address = o.address
    JOIN tx_entity te      ON te.txid = o.txid
    WHERE te.entity_id <> ae.entity_id
),
inflow AS (
    SELECT entity_id,
           count(*)                                         AS in_payments,
           count(DISTINCT payer)                            AS in_payers,
           -- 1.0 when every payment comes from a different payer: victims and
           -- buyers pay once, a trading counterparty pays again and again.
           count(DISTINCT payer)::DOUBLE / nullif(count(*), 0) AS in_payer_uniqueness,
           -- A ransom demand is one price; goods are many. Near zero is the
           -- fixed-demand signature.
           (coalesce(stddev_samp(amount), 0) / nullif(avg(amount), 0))::DOUBLE
                                                            AS in_amount_cv
    FROM inbound GROUP BY entity_id
),
-- Temporal shape: how spread out and how bursty the activity is.
hourly AS (
    SELECT entity_id, extract(hour FROM first_seen) AS hr, count(*) AS c
    FROM tx GROUP BY entity_id, hr
),
hour_entropy AS (
    SELECT entity_id, -sum(p * ln(p)) AS hour_entropy
    FROM (SELECT entity_id, c::DOUBLE / sum(c) OVER (PARTITION BY entity_id) AS p FROM hourly)
    WHERE p > 0
    GROUP BY entity_id
),
daily AS (
    SELECT entity_id, date_trunc('day', first_seen) AS d, count(*) AS c
    FROM tx GROUP BY entity_id, d
),
daily_stats AS (
    SELECT entity_id,
           count(*)                                        AS active_days,
           avg(c)::DOUBLE                                  AS tx_per_active_day,
           -- Fano factor: variance over mean. 1.0 is Poisson; higher is bursty.
           (coalesce(var_samp(c), 0) / nullif(avg(c), 0))::DOUBLE AS burstiness
    FROM daily GROUP BY entity_id
),
gaps AS (
    SELECT entity_id,
           avg(gap_seconds) / 3600.0 AS mean_interarrival_h
    FROM (
        SELECT entity_id,
               epoch(first_seen) - epoch(lag(first_seen) OVER (
                   PARTITION BY entity_id ORDER BY first_seen)) AS gap_seconds
        FROM tx
    )
    WHERE gap_seconds IS NOT NULL
    GROUP BY entity_id
)
SELECT b.entity_id,
       b.tx_count,
       coalesce(a.n_addresses, 0)              AS n_addresses,
       coalesce(r.address_reuse_rate, 0)       AS address_reuse_rate,
       b.total_out, b.mean_out, b.std_out, b.max_out,
       b.mean_n_inputs, b.mean_n_outputs, b.max_n_outputs,
       b.mean_n_outputs / nullif(b.mean_n_inputs, 0) AS fanout_ratio,
       b.mean_fee_rate,
       coalesce(ro.round_amount_frac, 0)       AS round_amount_frac,
       coalesce(n.distinct_ips, 0)             AS distinct_ips,
       coalesce(n.distinct_asns, 0)            AS distinct_asns,
       coalesce(n.distinct_countries, 0)       AS distinct_countries,
       coalesce(n.anonymizer_frac, 0)          AS anonymizer_frac,
       coalesce(n.nonstandard_port_frac, 0)    AS nonstandard_port_frac,
       coalesce(d.active_days, 0)              AS active_days,
       coalesce(d.tx_per_active_day, 0)        AS tx_per_active_day,
       coalesce(h.hour_entropy, 0)             AS hour_entropy,
       coalesce(d.burstiness, 0)               AS burstiness,
       coalesce(g.mean_interarrival_h, 0)      AS mean_interarrival_h,
       coalesce(ro.out_amount_cv, 0)           AS out_amount_cv,
       coalesce(od.fresh_output_ratio, 0)      AS fresh_output_ratio,
       coalesce(od.self_output_ratio, 0)       AS self_output_ratio,
       coalesce(sh.consolidation_ratio, 0)     AS consolidation_ratio,
       coalesce(sh.peel_ratio, 0)              AS peel_ratio,
       coalesce(od.counterparties_per_tx, 0)   AS counterparties_per_tx,
       coalesce(gr.in_degree, 0)               AS g_in_degree,
       coalesce(gr.out_degree, 0)              AS g_out_degree,
       coalesce(gr.degree_ratio, 0)            AS g_degree_ratio,
       coalesce(gr.value_throughput, 0)        AS g_value_throughput,
       coalesce(gr.pagerank, 0)                AS g_pagerank,
       coalesce(gr.core_number, 0)             AS g_core_number,
       coalesce(gr.clustering_coeff, 0)        AS g_clustering_coeff,
       coalesce(gr.betweenness, 0)             AS g_betweenness,
       coalesce(gr.community_size, 1)          AS g_community_size,
       coalesce(n.origin_ip_churn, 0)          AS origin_ip_churn,
       coalesce(bu.max_countries_1h, 0)        AS max_countries_1h,
       coalesce(bu.max_asns_1h, 0)             AS max_asns_1h,
       coalesce(sw.country_switch_rate, 0)     AS country_switch_rate,
       -- Never switched country => no cross-border behaviour at all. A large
       -- sentinel says that plainly; a 0 would read as "switched instantly".
       coalesce(sw.min_cross_country_gap_s, 1000000) AS min_cross_country_gap_s,
       coalesce(co.first_relay_concentration, 1)     AS first_relay_concentration,
       coalesce(n.distinct_dst_ips, 0)              AS distinct_dst_ips,
       coalesce(dc.dst_concentration, 0)            AS dst_concentration,
       coalesce(n.dst_asn_diversity, 0)             AS dst_asn_diversity,
       coalesce(inf.in_payments, 0)                 AS in_payments,
       coalesce(inf.in_payers, 0)                   AS in_payers,
       coalesce(inf.in_payer_uniqueness, 0)         AS in_payer_uniqueness,
       coalesce(inf.in_amount_cv, 0)                AS in_amount_cv,
       -- Share of an entity's activity that is receiving. A collection point
       -- receives far more than it sends.
       coalesce(inf.in_payments, 0)::DOUBLE
           / (coalesce(inf.in_payments, 0) + b.tx_count) AS collection_ratio,
       coalesce(em.emb_00, 0)                    AS emb_00,
       coalesce(em.emb_01, 0)                    AS emb_01,
       coalesce(em.emb_02, 0)                    AS emb_02,
       coalesce(em.emb_03, 0)                    AS emb_03,
       coalesce(em.emb_04, 0)                    AS emb_04,
       coalesce(em.emb_05, 0)                    AS emb_05,
       coalesce(em.emb_06, 0)                    AS emb_06,
       coalesce(em.emb_07, 0)                    AS emb_07,
       coalesce(em.emb_08, 0)                    AS emb_08,
       coalesce(em.emb_09, 0)                    AS emb_09,
       coalesce(em.emb_10, 0)                    AS emb_10,
       coalesce(em.emb_11, 0)                    AS emb_11,
       coalesce(em.emb_12, 0)                    AS emb_12,
       coalesce(em.emb_13, 0)                    AS emb_13,
       coalesce(em.emb_14, 0)                    AS emb_14,
       coalesce(em.emb_15, 0)                    AS emb_15,
       coalesce(tp.temporal_recon_error, 0)      AS temporal_recon_error,
       coalesce(tp.temporal_recon_hod, 0)        AS temporal_recon_hod,
       coalesce(tp.temporal_recon_seq, 0)        AS temporal_recon_seq,
       coalesce(tp.burst_peak_ratio, 0)          AS burst_peak_ratio,
       coalesce(tp.dormancy_frac, 0)             AS dormancy_frac
FROM blockchain b
LEFT JOIN addr a         ON a.entity_id = b.entity_id
LEFT JOIN reuse r        ON r.entity_id = b.entity_id
LEFT JOIN rounds ro      ON ro.entity_id = b.entity_id
LEFT JOIN net n          ON n.entity_id = b.entity_id
LEFT JOIN hour_entropy h ON h.entity_id = b.entity_id
LEFT JOIN daily_stats d  ON d.entity_id = b.entity_id
LEFT JOIN gaps g         ON g.entity_id = b.entity_id
LEFT JOIN out_dest od    ON od.entity_id = b.entity_id
LEFT JOIN shapes sh      ON sh.entity_id = b.entity_id
LEFT JOIN entity_graph gr ON gr.entity_id = b.entity_id
LEFT JOIN bursts bu      ON bu.entity_id = b.entity_id
LEFT JOIN switches sw    ON sw.entity_id = b.entity_id
LEFT JOIN concentration co ON co.entity_id = b.entity_id
LEFT JOIN dst_conc dc    ON dc.entity_id = b.entity_id
LEFT JOIN inflow inf     ON inf.entity_id = b.entity_id
LEFT JOIN entity_embedding em ON em.entity_id = b.entity_id
LEFT JOIN entity_temporal tp ON tp.entity_id = b.entity_id
"""


def build_features(
    store: Store, min_transactions: int = 2, min_received: int = 3,
) -> dict:
    """Materialize per-entity features into ``entity_features``.

    An entity is scored if it sent at least ``min_transactions`` transactions
    *or* received at least ``min_received`` payments. A single sent transaction
    gives no variance, no interarrival gap and no temporal shape, and scoring
    such entities would flood the queue with ones about which nothing is known.

    The received half of the floor is what lets a collection point in. The floor
    used to count sent transactions only, and a ransomware collection -- dozens
    of victims paying per-victim addresses, swept once -- sends exactly one: the
    consolidation. Every such cluster was excluded before any model saw it,
    which is why ransomware sat at two of 34 under every model and feature set.
    Three payments is the least that gives the received-amount statistics more
    than a pair to describe.
    """
    con = store.con

    # A fresh database has no embedding table yet, and the feature query LEFT
    # JOINs it. Create an empty stand-in so `featurize` works before `embed` has
    # ever run -- the columns simply come back as zeros.
    cols = ", ".join(f"emb_{d:02d} DOUBLE" for d in range(EMBEDDING_DIMS))
    con.execute(f"CREATE TABLE IF NOT EXISTS entity_embedding (entity_id VARCHAR, {cols})")

    tcols = ", ".join(f"{c} DOUBLE" for c in _SEQUENCE_COLUMNS)
    con.execute(f"CREATE TABLE IF NOT EXISTS entity_temporal (entity_id VARCHAR, {tcols})")

    # Recreated from the query rather than declared in migrations.sql and filled
    # by INSERT. This table is a derived artifact whose shape is defined by
    # FEATURE_COLUMNS, so a hand-maintained DDL is a second source of truth that
    # drifts the moment a feature is added -- which it did, twice, each time
    # surfacing as an opaque "table has N columns but M values were supplied".
    # CREATE OR REPLACE makes drift structurally impossible.
    con.execute(
        f"CREATE OR REPLACE TABLE entity_features AS "
        f"SELECT * FROM ({_FEATURE_SQL}) "
        f"WHERE tx_count >= {int(min_transactions)} OR in_payments >= {int(min_received)}"
    )

    total = con.execute("SELECT count(*) FROM entity_features").fetchone()[0]

    # A NaN or infinity here would silently poison the scaler and every model
    # downstream, so it is checked rather than assumed.
    checks = " OR ".join(f"NOT isfinite({c})" for c in FEATURE_COLUMNS)
    bad = con.execute(f"SELECT count(*) FROM entity_features WHERE {checks}").fetchone()[0]

    store.audit("cli", "featurize", target="entity_features", entities=total, non_finite=bad)
    return {
        "entities": total,
        "features": len(FEATURE_COLUMNS),
        "non_finite_rows": bad,
        "min_transactions": min_transactions,
        "min_received": min_received,
    }
