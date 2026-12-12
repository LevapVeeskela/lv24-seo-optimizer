-- lv24-seo storage schema (Wave 2).
--
-- Contract:
--   * every DDL statement is idempotent (`IF NOT EXISTS`), so `initialize()` may run on every
--     process start and on both fresh and existing databases;
--   * timestamps are ISO-8601 UTC strings (`2026-11-10T09:30:00+00:00`) and reporting days are
--     `YYYY-MM-DD` strings, so text comparison equals chronological comparison;
--   * JSON columns hold compact, key-sorted JSON (`sort_keys=True, separators=(",", ":")`);
--   * no foreign keys on purpose: a metrics row may legitimately arrive before the property it
--     belongs to, and Wave 3 crawls write pages/issues independently of provider sync order.
--
-- The tables, column names and primary keys below are the stable interface. Add a migration
-- instead of renaming anything once user data exists.

-- Schema migrations ledger. Applied by `store.db.migrate()` in version order; every row is
-- append-only so a half-applied upgrade can resume instead of re-running DDL.
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER NOT NULL PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);

-- Window aggregates (F14): non-daily provider rows keyed by their real window.
-- `metric_daily` holds only true per-day rows (queries with a `date` dimension);
-- everything else lands here so a weekly aggregate dated at its end can never
-- overwrite (or be overwritten by) a daily row again. Rows written before this
-- table existed stay in `metric_daily` with accuracy='legacy_unknown_granularity':
-- their window is unrecoverable, so daily reads exclude them unless explicitly requested.
CREATE TABLE IF NOT EXISTS metric_windows (
    property_id TEXT NOT NULL,
    source      TEXT NOT NULL,
    start       TEXT NOT NULL,
    "end"       TEXT NOT NULL,
    "scope"     TEXT NOT NULL,
    "key"       TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       REAL NOT NULL,
    accuracy    TEXT,
    PRIMARY KEY (property_id, source, start, "end", "scope", "key", metric)
);

CREATE INDEX IF NOT EXISTS idx_metric_windows_end
    ON metric_windows (property_id, "end");

CREATE TABLE IF NOT EXISTS properties (
    provider      TEXT NOT NULL,
    property_id   TEXT NOT NULL,
    display_name  TEXT NOT NULL,
    host_id       TEXT,
    counter_id    TEXT,
    verified      INTEGER NOT NULL DEFAULT 1,
    config_json   TEXT,
    PRIMARY KEY (provider, property_id)
);

CREATE TABLE IF NOT EXISTS metric_daily (
    property_id TEXT NOT NULL,
    source      TEXT NOT NULL,
    "date"      TEXT NOT NULL,
    "scope"     TEXT NOT NULL,
    "key"       TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       REAL NOT NULL,
    accuracy    TEXT,
    PRIMARY KEY (property_id, source, "date", "scope", "key", metric)
);

CREATE INDEX IF NOT EXISTS idx_metric_daily_date
    ON metric_daily (property_id, "date");

CREATE INDEX IF NOT EXISTS idx_metric_daily_metric
    ON metric_daily (property_id, metric, "date");

CREATE TABLE IF NOT EXISTS pages (
    property_id TEXT NOT NULL,
    url         TEXT NOT NULL,
    status      INTEGER NOT NULL,
    index_state TEXT,
    canonical   TEXT,
    title_hash  TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (property_id, url)
);

CREATE INDEX IF NOT EXISTS idx_pages_index_state
    ON pages (property_id, index_state);

CREATE INDEX IF NOT EXISTS idx_pages_last_seen
    ON pages (property_id, last_seen);

CREATE TABLE IF NOT EXISTS crawl_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    start_url   TEXT,
    started_at  TEXT,
    finished_at TEXT,
    urls        INTEGER NOT NULL DEFAULT 0,
    errors      INTEGER NOT NULL DEFAULT 0,
    status      TEXT
);

CREATE INDEX IF NOT EXISTS idx_crawl_runs_started
    ON crawl_runs (started_at);

CREATE TABLE IF NOT EXISTS issues (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id     TEXT NOT NULL,
    severity    TEXT NOT NULL,
    property_id TEXT NOT NULL,
    url         TEXT NOT NULL,
    detail_json TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'open',
    UNIQUE (rule_id, property_id, url)
);

CREATE INDEX IF NOT EXISTS idx_issues_state
    ON issues (property_id, state, severity);

CREATE INDEX IF NOT EXISTS idx_issues_last_seen
    ON issues (property_id, last_seen);

CREATE TABLE IF NOT EXISTS snapshots (
    kind         TEXT NOT NULL,
    property_id  TEXT NOT NULL,
    period       TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    payload_gz   BLOB NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (kind, property_id, period)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_property_period
    ON snapshots (property_id, period);

CREATE TABLE IF NOT EXISTS sends (
    kind         TEXT NOT NULL,
    property_id  TEXT NOT NULL,
    period       TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    channel      TEXT NOT NULL,
    sent_at      TEXT NOT NULL,
    status       TEXT NOT NULL,
    PRIMARY KEY (kind, property_id, period, channel, content_hash)
);

CREATE INDEX IF NOT EXISTS idx_sends_property_period
    ON sends (property_id, period);

CREATE TABLE IF NOT EXISTS bot_daily (
    property_id TEXT NOT NULL,
    "date"      TEXT NOT NULL,
    bot         TEXT NOT NULL,
    status      TEXT NOT NULL,
    hits        INTEGER NOT NULL DEFAULT 0,
    bytes       INTEGER NOT NULL DEFAULT 0,
    p95_ms      REAL,
    PRIMARY KEY (property_id, "date", bot, status)
);

CREATE INDEX IF NOT EXISTS idx_bot_daily_date
    ON bot_daily (property_id, "date");

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    property_id TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    stats_json  TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_kind_property
    ON runs (kind, property_id, started_at);

-- Finding/task lifecycle (F2/F7): a finding becomes a task that is triaged, fixed and
-- verified. `(kind, property_id, url, rule_id)` is the natural key, so a re-run of a crawl
-- or a decay scan never duplicates a task. `state` is a closed set: the repository validates
-- transitions, and the CHECK keeps raw SQL from inventing a state the CLI cannot explain.
CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    property_id  TEXT NOT NULL,
    url          TEXT NOT NULL,
    rule_id      TEXT NOT NULL,
    state        TEXT NOT NULL DEFAULT 'open'
                 CHECK (state IN ('open', 'in_progress', 'verified', 'dismissed')),
    payload_json TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    UNIQUE (kind, property_id, url, rule_id)
);

CREATE INDEX IF NOT EXISTS idx_tasks_property_state
    ON tasks (property_id, state, updated_at);

CREATE INDEX IF NOT EXISTS idx_tasks_kind_state
    ON tasks (kind, state, updated_at);

-- Provider-reported indexing events (0.7.0): one row per URL, event name and day. The table is
-- append-only in spirit -- an event is a fact a provider reported, so a replay must neither
-- duplicate it nor move its first sighting. `(provider, property_id, url, event, event_date)` is
-- the natural key; `first_seen` never moves and `last_seen` only advances. `detail_json` keeps
-- the provider payload compact so the digest can explain an event without a second API call.
CREATE TABLE IF NOT EXISTS indexing_events (
    provider    TEXT NOT NULL,
    property_id TEXT NOT NULL,
    url         TEXT NOT NULL,
    event       TEXT NOT NULL,
    event_date  TEXT NOT NULL,
    detail_json TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    UNIQUE (provider, property_id, url, event, event_date)
);

CREATE INDEX IF NOT EXISTS idx_indexing_events_property_date
    ON indexing_events (property_id, event_date);

CREATE INDEX IF NOT EXISTS idx_indexing_events_property_url
    ON indexing_events (property_id, url, event_date);

-- Quota-aware indexing automation (v5). This is deliberately separate from
-- `indexing_events`: an event is what a provider reported, while `indexing_state` is the
-- engine's own queue position and submission/check history for one URL. `detail_json` keeps
-- the provider evidence (verdict, task id, error code) without inventing a column per provider.
CREATE TABLE IF NOT EXISTS indexing_state (
    provider          TEXT NOT NULL,
    property_id       TEXT NOT NULL,
    url               TEXT NOT NULL,
    first_seen        TEXT NOT NULL,
    last_submitted_at TEXT,
    last_checked_at   TEXT,
    submit_status     TEXT NOT NULL DEFAULT 'not_submitted'
                      CHECK (submit_status IN
                             ('not_submitted', 'accepted', 'already_queued', 'skipped', 'error')),
    index_status      TEXT NOT NULL DEFAULT 'unknown'
                      CHECK (index_status IN ('indexed', 'not_indexed', 'crawled', 'unknown')),
    coverage_state    TEXT,
    http_status       INTEGER,
    last_crawled_at   TEXT,
    next_check_at     TEXT,
    detail_json       TEXT,
    UNIQUE (provider, property_id, url)
);

CREATE INDEX IF NOT EXISTS idx_indexing_state_provider_check
    ON indexing_state (provider, property_id, next_check_at);

CREATE INDEX IF NOT EXISTS idx_indexing_state_provider_status
    ON indexing_state (provider, property_id, index_status);

CREATE TABLE IF NOT EXISTS indexing_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    provider          TEXT NOT NULL,
    planned           INTEGER NOT NULL DEFAULT 0,
    submitted         INTEGER NOT NULL DEFAULT 0,
    checked           INTEGER NOT NULL DEFAULT 0,
    skipped           INTEGER NOT NULL DEFAULT 0,
    quota_before_json TEXT,
    quota_after_json  TEXT,
    status            TEXT NOT NULL,
    detail_json       TEXT
);

CREATE INDEX IF NOT EXISTS idx_indexing_runs_provider_started
    ON indexing_runs (provider, started_at);

CREATE INDEX IF NOT EXISTS idx_indexing_runs_started
    ON indexing_runs (started_at);

-- Local daily caps. GSC URL Inspection and IndexNow expose no remaining-count endpoint, so
-- the engine counts its own calls per UTC day. `kind` is `inspect` or `submit`.
CREATE TABLE IF NOT EXISTS quota_usage (
    provider    TEXT NOT NULL,
    property_id TEXT NOT NULL,
    day         TEXT NOT NULL,
    kind        TEXT NOT NULL,
    used        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (provider, property_id, day, kind)
);

-- Schema 6: isolated GSC collection evidence and pre-v6 archive.
CREATE TABLE IF NOT EXISTS gsc_datasets (
    dataset_id    TEXT PRIMARY KEY NOT NULL,
    property_id   TEXT NOT NULL,
    identity_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gsc_datasets_property ON gsc_datasets(property_id);
CREATE TABLE IF NOT EXISTS gsc_collections (
    collection_id TEXT PRIMARY KEY NOT NULL,
    dataset_id    TEXT NOT NULL REFERENCES gsc_datasets(dataset_id),
    start         TEXT NOT NULL,
    "end"         TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    coverage      TEXT NOT NULL CHECK (coverage IN ('truncated', 'provider_limited')),
    metadata_json TEXT NOT NULL,
    rows_json     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gsc_collections_window
    ON gsc_collections(dataset_id, start, "end", fetched_at DESC);
CREATE TABLE IF NOT EXISTS gsc_legacy_metrics (
    property_id TEXT NOT NULL,
    granularity TEXT NOT NULL CHECK (granularity IN ('daily', 'window')),
    start       TEXT NOT NULL,
    "end"       TEXT NOT NULL,
    "scope"     TEXT NOT NULL,
    "key"       TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       REAL NOT NULL,
    accuracy    TEXT,
    context     TEXT NOT NULL DEFAULT 'legacy_unknown_context'
                CHECK (context = 'legacy_unknown_context'),
    PRIMARY KEY (property_id, granularity, start, "end", "scope", "key", metric)
);

-- Schema 7: operator-attested reconciliation audit.
CREATE TABLE IF NOT EXISTS write_reconciliations (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    kind             TEXT NOT NULL,
    property_id      TEXT NOT NULL,
    period           TEXT NOT NULL,
    content_hash     TEXT NOT NULL,
    claimed_at       TEXT NOT NULL,
    previous_status  TEXT NOT NULL CHECK (previous_status IN ('pending','unknown_outcome')),
    resolution       TEXT NOT NULL CHECK (resolution IN ('confirmed_applied','confirmed_not_applied')),
    evidence_ref     TEXT NOT NULL,
    reconciled_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_write_reconciliations_target
    ON write_reconciliations(kind, property_id, reconciled_at);

-- Schema 8: durable indexing attempt evidence.
CREATE TABLE IF NOT EXISTS indexing_attempts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    property_id  TEXT NOT NULL,
    period       TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    claimed_at   TEXT NOT NULL,
    UNIQUE (kind, property_id, period, content_hash, claimed_at)
);
CREATE TABLE IF NOT EXISTS indexing_attempt_items (
    attempt_id INTEGER NOT NULL REFERENCES indexing_attempts(id),
    ordinal    INTEGER NOT NULL CHECK (ordinal >= 0),
    url        TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN (
        'planned', 'dispatching', 'accepted', 'already_queued', 'unknown_outcome'
    )),
    started_at TEXT,
    finished_at TEXT,
    error_code TEXT,
    task_id TEXT,
    quota_remainder INTEGER,
    PRIMARY KEY (attempt_id, ordinal),
    UNIQUE (attempt_id, url)
);

-- Schema 9: append-only item reconciliation evidence.
CREATE TABLE IF NOT EXISTS indexing_item_reconciliations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    url TEXT NOT NULL,
    previous_status TEXT NOT NULL
        CHECK (previous_status IN ('planned','dispatching','unknown_outcome')),
    resolution TEXT NOT NULL
        CHECK (resolution IN ('confirmed_applied','confirmed_not_applied')),
    evidence_ref TEXT NOT NULL,
    reconciled_at TEXT NOT NULL,
    UNIQUE (attempt_id, ordinal),
    FOREIGN KEY (attempt_id, ordinal) REFERENCES indexing_attempt_items(attempt_id, ordinal),
    CHECK (previous_status != 'planned' OR resolution = 'confirmed_not_applied')
);

-- Schema 10: sealed recovery manifests.
CREATE TABLE IF NOT EXISTS indexing_recovery_settlements (
    attempt_id INTEGER PRIMARY KEY REFERENCES indexing_attempts(id),
    snapshot_hash TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('all_applied','all_no_effect','mixed_held')),
    evidence_ref TEXT NOT NULL,
    settled_at TEXT NOT NULL
);

-- Schema 11: atomic recovery handoffs.
CREATE TABLE IF NOT EXISTS indexing_recovery_handoffs (
    source_attempt_id INTEGER PRIMARY KEY REFERENCES indexing_recovery_settlements(attempt_id),
    successor_attempt_id INTEGER NOT NULL UNIQUE REFERENCES indexing_attempts(id),
    snapshot_hash TEXT NOT NULL,
    successor_period TEXT NOT NULL,
    successor_hash TEXT NOT NULL,
    transferred_at TEXT NOT NULL,
    CHECK (source_attempt_id != successor_attempt_id)
);

-- Schema 12: durable report delivery attempts.
CREATE TABLE IF NOT EXISTS report_delivery_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    property_id TEXT NOT NULL,
    period TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('email','telegram')),
    status TEXT NOT NULL CHECK (status IN ('pending','sent','unknown_outcome','failed_safe')),
    claimed_at TEXT NOT NULL,
    finished_at TEXT,
    reconciled_from TEXT,
    reconciled_at TEXT,
    evidence_ref TEXT
);
CREATE INDEX IF NOT EXISTS idx_report_delivery_scope
ON report_delivery_attempts (kind, property_id, channel, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_report_delivery_unresolved
ON report_delivery_attempts (kind, property_id, channel)
WHERE status IN ('pending','unknown_outcome');

-- Schema 13: explicit evidence-bound finding resolution receipts.
CREATE TABLE IF NOT EXISTS finding_resolution_events (
    plan_sha256 TEXT PRIMARY KEY NOT NULL,
    issue_id INTEGER NOT NULL,
    task_id INTEGER,
    previous_run_id INTEGER NOT NULL,
    current_run_id INTEGER NOT NULL,
    plan_json TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    UNIQUE (issue_id, current_run_id),
    CHECK (previous_run_id < current_run_id)
);
CREATE INDEX IF NOT EXISTS idx_finding_resolution_history
ON finding_resolution_events (issue_id, current_run_id DESC);

-- Schema 14: persistent execution job identity and lease ledger.
CREATE TABLE IF NOT EXISTS execution_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('crawl')),
    request_sha256 TEXT NOT NULL CHECK (length(request_sha256)=64),
    state TEXT NOT NULL CHECK (state IN ('queued','running','cancel_requested','cancelled','succeeded','failed')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    lease_until INTEGER,
    owner_sha256 TEXT,
    cancel_requested_at INTEGER,
    finished_at INTEGER,
    CHECK ((state IN ('running','cancel_requested')) = (owner_sha256 IS NOT NULL)),
    CHECK ((owner_sha256 IS NULL) = (lease_until IS NULL)),
    CHECK ((state IN ('cancelled','succeeded','failed')) = (finished_at IS NOT NULL)),
    CHECK (state != 'cancel_requested' OR cancel_requested_at IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_execution_jobs_active
ON execution_jobs(kind,request_sha256)
WHERE state IN ('queued','running','cancel_requested');
CREATE INDEX IF NOT EXISTS idx_execution_jobs_queue ON execution_jobs(state,id);

-- Schema 15: atomic execution-job to crawl-run link.
CREATE TABLE IF NOT EXISTS execution_job_runs (
    job_id INTEGER PRIMARY KEY REFERENCES execution_jobs(id) ON DELETE RESTRICT,
    run_id INTEGER NOT NULL UNIQUE REFERENCES runs(id) ON DELETE RESTRICT
);

-- Schema 16: bounded managed crawl checkpoint counters.
CREATE TABLE IF NOT EXISTS execution_job_progress (
    job_id INTEGER PRIMARY KEY REFERENCES execution_jobs(id) ON DELETE RESTRICT,
    phase INTEGER NOT NULL CHECK (phase BETWEEN 0 AND 2),
    observed_pages INTEGER NOT NULL CHECK (observed_pages BETWEEN 0 AND 1000),
    http_requests INTEGER NOT NULL CHECK (http_requests >= 0),
    updated_at INTEGER NOT NULL
);

-- Schema 17: exact worker lifetime guard binding and reconciliation audit.
CREATE TABLE IF NOT EXISTS execution_job_guards (
    job_id INTEGER PRIMARY KEY REFERENCES execution_jobs(id) ON DELETE RESTRICT,
    owner_sha256 TEXT NOT NULL CHECK (length(owner_sha256)=64),
    workspace_identity TEXT NOT NULL,
    guard_identity TEXT NOT NULL,
    reconciled_at INTEGER
);
