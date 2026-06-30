CREATE TABLE IF NOT EXISTS action_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    action_type TEXT NOT NULL,
    source TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    scope_type TEXT,
    scope_id TEXT,
    campaign_id INTEGER,
    nm_id INTEGER,
    placement TEXT,
    norm_query TEXT,
    previous_value_json TEXT,
    requested_value_json TEXT,
    reason TEXT,
    rule_name TEXT,
    dry_run TEXT NOT NULL,
    requires_approval TEXT NOT NULL,
    approval_status TEXT NOT NULL,
    idempotency_key TEXT,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_request_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    event_type TEXT NOT NULL,
    status TEXT NOT NULL,
    actor TEXT,
    message TEXT,
    payload_json TEXT
);

CREATE TABLE IF NOT EXISTS action_verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_request_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    verification_status TEXT NOT NULL,
    final_value_json TEXT,
    verification_json TEXT,
    error_message TEXT
);
