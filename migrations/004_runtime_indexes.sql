CREATE INDEX IF NOT EXISTS idx_actions_topup_daily
ON actions(action_date, action, dry_run, campaign_id);

CREATE INDEX IF NOT EXISTS idx_actions_topup_recent
ON actions(campaign_id, action, dry_run, checked_at);

CREATE INDEX IF NOT EXISTS idx_daily_campaign_history_campaign_checked
ON daily_campaign_history(campaign_id, checked_at);

CREATE INDEX IF NOT EXISTS idx_bid_actions_daily_scope
ON bid_actions(action_date, rule_name, campaign_id, nm_id, placement, norm_query, dry_run);

CREATE INDEX IF NOT EXISTS idx_bid_actions_recent_scope
ON bid_actions(rule_name, campaign_id, nm_id, placement, norm_query, dry_run, checked_at);

CREATE INDEX IF NOT EXISTS idx_bid_checks_context_checked
ON bid_checks(rule_name, campaign_id, nm_id, placement, norm_query, checked_at, dry_run);
