CREATE TABLE IF NOT EXISTS keyword_experiment_cooldown_locks (
    test_id TEXT PRIMARY KEY,
    campaign_id INTEGER NOT NULL,
    nm_id INTEGER NOT NULL,
    norm_query TEXT NOT NULL,
    normalized_keyword TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('cooling')),
    reserved_at TEXT NOT NULL,
    eligible_at TEXT NOT NULL,
    last_action_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_keyword_experiment_cooldown_scope
ON keyword_experiment_cooldown_locks(campaign_id, nm_id, normalized_keyword)
WHERE status = 'cooling';
