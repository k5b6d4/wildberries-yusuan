CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at TEXT NOT NULL,
    date TEXT NOT NULL,
    campaign_id INTEGER NOT NULL,
    configured_name TEXT,
    api_name TEXT,
    status INTEGER,
    skus TEXT,
    nm_ids TEXT,
    quantity INTEGER,
    quantity_full INTEGER,
    budget_total REAL,
    spend REAL,
    order_sum REAL,
    orders INTEGER,
    views INTEGER,
    ctr REAL,
    spend_share_pct REAL,
    decision TEXT,
    blockers TEXT,
    dry_run TEXT
);

CREATE TABLE IF NOT EXISTS daily_campaign_history (
    checked_at TEXT NOT NULL,
    date TEXT NOT NULL,
    campaign_id INTEGER NOT NULL,
    configured_name TEXT,
    api_name TEXT,
    status INTEGER,
    skus TEXT,
    nm_ids TEXT,
    quantity INTEGER,
    quantity_full INTEGER,
    budget_total REAL,
    spend REAL,
    order_sum REAL,
    orders INTEGER,
    views INTEGER,
    ctr REAL,
    spend_share_pct REAL,
    decision TEXT,
    blockers TEXT,
    dry_run TEXT,
    PRIMARY KEY (date, campaign_id)
);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_date TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    campaign_id INTEGER NOT NULL,
    campaign_name TEXT,
    action TEXT NOT NULL,
    amount REAL,
    dry_run TEXT,
    success TEXT,
    message TEXT
);

CREATE TABLE IF NOT EXISTS system_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checked_at TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL
);
