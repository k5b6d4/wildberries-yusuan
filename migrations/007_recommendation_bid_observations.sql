CREATE TABLE IF NOT EXISTS recommendation_bid_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id INTEGER NOT NULL UNIQUE,
    campaign_id INTEGER NOT NULL,
    nm_id INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'completed')),
    mode TEXT NOT NULL CHECK (mode IN ('test', 'stabilization')),
    started_at TEXT NOT NULL,
    checkpoint_12_at TEXT NOT NULL,
    checkpoint_24_at TEXT NOT NULL,
    checkpoint_12_checked_at TEXT,
    next_evaluation_at TEXT NOT NULL,
    previous_bid REAL NOT NULL,
    observed_bid REAL NOT NULL,
    direction INTEGER NOT NULL,
    baseline_stats_json TEXT NOT NULL,
    latest_stats_json TEXT,
    data_quality TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    extension_count INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_recommendation_bid_observations_active_scope
ON recommendation_bid_observations(campaign_id, nm_id)
WHERE status = 'active';

CREATE INDEX IF NOT EXISTS idx_recommendation_bid_observations_scope_started
ON recommendation_bid_observations(campaign_id, nm_id, started_at);
