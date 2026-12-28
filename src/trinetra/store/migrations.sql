-- Trinetra schema (DuckDB, embedded single-file).
--
-- The central modelling decision is the split between `observations` and
-- `transactions`. A transaction is a blockchain fact and appears once. Seeing
-- that transaction relayed from a peer is a network observation, and the same
-- txid legitimately appears many times with different src_ip and timestamp.
-- Collapsing the two would destroy first-relay attribution, which is the basis
-- of the whole IP-to-wallet correlation layer.
--
-- Amounts are DECIMAL(18,8), never DOUBLE: 18 digits with 8 decimal places
-- holds the entire 21-million-BTC supply at exact satoshi precision.

CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL,
    note        VARCHAR
);

-- --------------------------------------------------------------------------
-- network layer
-- --------------------------------------------------------------------------

CREATE SEQUENCE IF NOT EXISTS seq_obs_id START 1;

CREATE TABLE IF NOT EXISTS observations (
    obs_id       BIGINT PRIMARY KEY DEFAULT nextval('seq_obs_id'),
    ts           TIMESTAMPTZ NOT NULL,
    txid         VARCHAR     NOT NULL,
    src_ip       VARCHAR     NOT NULL,
    dst_ip       VARCHAR     NOT NULL,
    src_port     USMALLINT,
    dst_port     USMALLINT,
    source_file  VARCHAR,
    -- source columns with no canonical home; kept so an evaluator can verify
    -- that ingest discarded nothing
    raw_extra    JSON
);

CREATE INDEX IF NOT EXISTS idx_obs_txid ON observations (txid);
CREATE INDEX IF NOT EXISTS idx_obs_src_ip ON observations (src_ip);
CREATE INDEX IF NOT EXISTS idx_obs_ts ON observations (ts);

-- --------------------------------------------------------------------------
-- blockchain layer
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS transactions (
    txid           VARCHAR PRIMARY KEY,
    -- earliest observation of this txid anywhere in the capture; the anchor
    -- for first-relay attribution
    first_seen     TIMESTAMPTZ NOT NULL,
    n_inputs       INTEGER NOT NULL,
    n_outputs      INTEGER NOT NULL,
    total_input    DECIMAL(18,8) NOT NULL,
    total_output   DECIMAL(18,8) NOT NULL,
    fee            DECIMAL(18,8) NOT NULL,
    script_type    VARCHAR,
    -- inputs - outputs - fee; non-zero means partial capture, recorded as a
    -- data-quality metric rather than treated as an error
    balance_error  DECIMAL(18,8) NOT NULL,
    is_coinbase    BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS tx_inputs (
    txid     VARCHAR NOT NULL,
    idx      INTEGER NOT NULL,
    address  VARCHAR NOT NULL,
    amount   DECIMAL(18,8) NOT NULL,
    PRIMARY KEY (txid, idx)
);

CREATE TABLE IF NOT EXISTS tx_outputs (
    txid     VARCHAR NOT NULL,
    idx      INTEGER NOT NULL,
    address  VARCHAR NOT NULL,
    amount   DECIMAL(18,8) NOT NULL,
    -- filled by the change-address heuristic in Phase 2; a score, not a flag
    change_score DOUBLE,
    PRIMARY KEY (txid, idx)
);

CREATE INDEX IF NOT EXISTS idx_txin_addr ON tx_inputs (address);
CREATE INDEX IF NOT EXISTS idx_txout_addr ON tx_outputs (address);

-- --------------------------------------------------------------------------
-- enrichment
-- --------------------------------------------------------------------------

-- Keyed by IP rather than denormalized onto every observation: a busy relay
-- appears in millions of rows but needs exactly one geo lookup.
CREATE TABLE IF NOT EXISTS ip_geo (
    ip            VARCHAR PRIMARY KEY,
    country       VARCHAR,
    city          VARCHAR,
    lat           DOUBLE,
    lon           DOUBLE,
    asn           INTEGER,
    asn_org       VARCHAR,
    is_anonymizer BOOLEAN DEFAULT FALSE,   -- Tor / VPN / hosting ASN
    -- the bundled GeoIP database is a dated snapshot; recording which one
    -- produced a row keeps the provenance honest
    geoip_db_version VARCHAR,
    resolved_at   TIMESTAMPTZ
);

-- --------------------------------------------------------------------------
-- provenance and chain of custody
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ingest_manifest (
    source_file       VARCHAR NOT NULL,
    sha256            VARCHAR NOT NULL,
    size_bytes        BIGINT  NOT NULL,
    format            VARCHAR NOT NULL,
    mapping           VARCHAR NOT NULL,
    ingested_at       TIMESTAMPTZ NOT NULL,
    rows_total        BIGINT NOT NULL,
    rows_accepted     BIGINT NOT NULL,
    rows_quarantined  BIGINT NOT NULL,
    PRIMARY KEY (sha256, ingested_at)
);

CREATE SEQUENCE IF NOT EXISTS seq_quarantine_id START 1;

CREATE TABLE IF NOT EXISTS quarantine (
    q_id         BIGINT PRIMARY KEY DEFAULT nextval('seq_quarantine_id'),
    source_file  VARCHAR NOT NULL,
    row_number   BIGINT  NOT NULL,
    reason       VARCHAR NOT NULL,
    raw          JSON
);

CREATE SEQUENCE IF NOT EXISTS seq_audit_id START 1;

-- Append-only. Nothing in the codebase issues UPDATE or DELETE against it.
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id   BIGINT PRIMARY KEY DEFAULT nextval('seq_audit_id'),
    ts         TIMESTAMPTZ NOT NULL,
    actor      VARCHAR NOT NULL,
    action     VARCHAR NOT NULL,
    target     VARCHAR,
    detail     JSON
);

-- --------------------------------------------------------------------------
-- entity resolution, features, alerts  (schema version 2)
-- --------------------------------------------------------------------------

-- Address -> entity, from the common-input-ownership heuristic.
-- A heuristic, not a fact: CoinJoin and other collaborative spending merge
-- unrelated parties, which is stated plainly in the write-up.
CREATE TABLE IF NOT EXISTS address_entity (
    address    VARCHAR PRIMARY KEY,
    entity_id  VARCHAR NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_addr_entity ON address_entity (entity_id);

-- Which entity originated a transaction, derived from its input addresses.
CREATE TABLE IF NOT EXISTS tx_entity (
    txid       VARCHAR PRIMARY KEY,
    entity_id  VARCHAR NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tx_entity ON tx_entity (entity_id);

-- IP <-> entity links, each carrying the evidence that produced it.
-- Never asserted as fact: NAT, VPN and Tor all break the association, so every
-- row carries a confidence and the transactions that support it.
CREATE TABLE IF NOT EXISTS ip_entity_link (
    ip            VARCHAR NOT NULL,
    entity_id     VARCHAR NOT NULL,
    evidence_type VARCHAR NOT NULL,
    observations  INTEGER NOT NULL,
    confidence    DOUBLE  NOT NULL,
    PRIMARY KEY (ip, entity_id, evidence_type)
);
CREATE INDEX IF NOT EXISTS idx_ipel_entity ON ip_entity_link (entity_id);

-- NOTE: entity_features is intentionally NOT declared here.
--
-- It is a derived table whose columns are defined by FEATURE_COLUMNS in
-- features/assemble.py, and `featurize` rebuilds it with CREATE OR REPLACE.
-- Declaring it here as well created a second source of truth that silently
-- drifted every time a feature was added.

CREATE SEQUENCE IF NOT EXISTS seq_alert_id START 1;

CREATE TABLE IF NOT EXISTS alerts (
    alert_id    BIGINT PRIMARY KEY DEFAULT nextval('seq_alert_id'),
    entity_id   VARCHAR NOT NULL,
    risk_score  DOUBLE  NOT NULL,   -- 0-100
    raw_score   DOUBLE  NOT NULL,   -- model-native score, kept for calibration work
    model       VARCHAR NOT NULL,
    rank        INTEGER NOT NULL,
    top_factors VARCHAR,            -- JSON: the features that drove the score
    created_at  TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_entity ON alerts (entity_id);

-- --------------------------------------------------------------------------
-- entity graph metrics  (schema version 3)
-- --------------------------------------------------------------------------

-- Structural position of each entity in the payment graph. Separate from
-- entity_features because it is computed by a different stage over a different
-- data structure, and keeping it separate means the graph can be rebuilt
-- without recomputing every behavioural feature.
CREATE TABLE IF NOT EXISTS entity_graph (
    entity_id        VARCHAR PRIMARY KEY,
    in_degree        INTEGER,
    out_degree       INTEGER,
    -- >1 fans out (a splitter), <1 fans in (a collector). The two layering
    -- shapes that per-entity statistics cannot distinguish.
    degree_ratio     DOUBLE,
    in_value         DOUBLE,
    out_value        DOUBLE,
    value_throughput DOUBLE,
    pagerank         DOUBLE,
    core_number      INTEGER,
    clustering_coeff DOUBLE,
    betweenness      DOUBLE,
    community_size   INTEGER
);

-- --------------------------------------------------------------------------
-- case management, analyst feedback, watchlists  (schema version 4)
-- --------------------------------------------------------------------------

-- Where each flagged entity sits in an investigation. Separate from `alerts`
-- because an alert is a model output that is rewritten on every scoring run,
-- while a triage decision is a human judgement that must survive one.
CREATE TABLE IF NOT EXISTS case_state (
    entity_id  VARCHAR PRIMARY KEY,
    -- new -> triaging -> escalated | confirmed | false_positive
    state      VARCHAR NOT NULL DEFAULT 'new',
    assignee   VARCHAR,
    priority   VARCHAR,
    updated_at TIMESTAMPTZ NOT NULL,
    updated_by VARCHAR NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_state ON case_state (state);

CREATE SEQUENCE IF NOT EXISTS seq_case_note START 1;

-- Append-only. Notes are never edited or deleted: an investigative record that
-- can be quietly rewritten is not a record.
CREATE TABLE IF NOT EXISTS case_note (
    note_id    BIGINT PRIMARY KEY DEFAULT nextval('seq_case_note'),
    entity_id  VARCHAR NOT NULL,
    author     VARCHAR NOT NULL,
    body       VARCHAR NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_note_entity ON case_note (entity_id);

-- Analyst verdicts, kept apart from the generator's ground truth so the two can
-- never be confused. Ground truth is what the simulation injected; this is what
-- a human concluded, and only this kind exists in a real deployment.
CREATE TABLE IF NOT EXISTS analyst_feedback (
    entity_id  VARCHAR PRIMARY KEY,
    label      INTEGER NOT NULL,   -- 1 illicit, 0 benign
    author     VARCHAR NOT NULL,
    source     VARCHAR NOT NULL,   -- triage | review | import
    created_at TIMESTAMPTZ NOT NULL
);

-- Standing interest in an identifier, independent of any model score. An
-- investigator often arrives already knowing one address or IP matters.
CREATE TABLE IF NOT EXISTS watchlist (
    kind     VARCHAR NOT NULL,     -- entity | address | ip | asn | country
    value    VARCHAR NOT NULL,
    label    VARCHAR,
    added_by VARCHAR NOT NULL,
    added_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (kind, value)
);

-- A named filter over the alert queue, so a line of enquiry can be re-run
-- tomorrow against new data rather than reconstructed from memory.
CREATE TABLE IF NOT EXISTS saved_query (
    name        VARCHAR PRIMARY KEY,
    description VARCHAR,
    filters     JSON NOT NULL,
    created_by  VARCHAR NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL
);

-- --------------------------------------------------------------------------
-- predicted typology on alerts  (schema version 5)
-- --------------------------------------------------------------------------

-- The supervised model is multi-class: it says which pattern an entity most
-- resembles, not only that it is illicit. Nullable, because the isolation
-- forest and the feedback retrain have no typology to give.
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS typology VARCHAR;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS typology_prob DOUBLE;
