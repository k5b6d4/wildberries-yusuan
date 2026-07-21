CREATE TABLE IF NOT EXISTS keyword_rank_history (
    campaign_id INTEGER NOT NULL,
    nm_id INTEGER NOT NULL,
    stat_date TEXT NOT NULL,
    norm_query TEXT NOT NULL,
    avg_position REAL NOT NULL,
    views INTEGER NOT NULL,
    clicks INTEGER NOT NULL,
    atbs INTEGER NOT NULL,
    orders INTEGER NOT NULL,
    shks INTEGER NOT NULL,
    spend REAL NOT NULL,
    collected_at TEXT NOT NULL,
    PRIMARY KEY (campaign_id, nm_id, stat_date, norm_query)
);

CREATE INDEX IF NOT EXISTS idx_keyword_rank_history_keyword_date
ON keyword_rank_history(campaign_id, nm_id, norm_query, stat_date);

CREATE TABLE IF NOT EXISTS keyword_experiments (
    test_id TEXT PRIMARY KEY,
    campaign_id INTEGER NOT NULL,
    nm_id INTEGER NOT NULL,
    norm_query TEXT NOT NULL,
    normalized_keyword TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'active', 'awaiting_review', 'closed')),
    hypothesis TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT,
    expires_at TEXT,
    closed_at TEXT,
    created_by TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_keyword_experiments_scope_status
ON keyword_experiments(campaign_id, nm_id, normalized_keyword, status);

CREATE UNIQUE INDEX IF NOT EXISTS uq_keyword_experiments_active_scope
ON keyword_experiments(campaign_id, nm_id, normalized_keyword)
WHERE status IN ('active', 'awaiting_review');

CREATE TABLE IF NOT EXISTS keyword_experiment_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    test_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    stat_date TEXT NOT NULL,
    source_collected_at TEXT,
    campaign_id INTEGER NOT NULL,
    nm_id INTEGER NOT NULL,
    placement TEXT NOT NULL,
    norm_query TEXT NOT NULL,
    normalized_keyword TEXT NOT NULL,
    current_bid REAL,
    avg_position REAL,
    views INTEGER,
    clicks INTEGER,
    atbs INTEGER,
    orders INTEGER,
    spend REAL,
    data_quality TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_keyword_experiment_snapshot_stat_date
ON keyword_experiment_snapshots(
    test_id, campaign_id, nm_id, placement, normalized_keyword, stat_date
);

CREATE INDEX IF NOT EXISTS idx_keyword_experiment_snapshots_scope_captured
ON keyword_experiment_snapshots(
    campaign_id, nm_id, placement, normalized_keyword, captured_at
);
