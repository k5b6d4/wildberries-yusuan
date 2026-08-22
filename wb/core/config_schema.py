"""Config schema validation.

Validation is used by runtime jobs, dashboard config writes, API helpers, and
tests so malformed config fails before budget or bid writes can be evaluated.
"""

from pathlib import Path
from typing import Any

from wb.core.config_loader import load_config

SENSITIVE_KEY_PARTS = ("token", "cookie", "password", "passwd", "secret")
SENSITIVE_KEY_NAMES = {"api_key", "access_key", "private_key", "secret_key"}

REQUIRED_RULE_KEYS = {
    "topup_amount",
    "budget_trigger_lt",
    "stock_min",
    "stock_skip_prefixes",
    "spend_share_lt_pct",
    "no_order_spend_plus_topup_lt",
    "recent_action_cooldown_seconds",
    "campaign_20m_topup_window_seconds",
    "campaign_20m_topup_count_limit",
    "campaign_1h_topup_window_seconds",
    "campaign_1h_topup_count_limit",
    "dedupe_same_sku_by_spend",
    "account_daily_topup_limit",
    "campaign_daily_topup_limit",
    "campaign_daily_topup_count_limit",
    "topup_verify_timeout_seconds",
    "topup_verify_interval_seconds",
    "start_verify_delays_seconds",
    "start_verify_confirm_attempts",
    "start_verify_confirm_interval_seconds",
    "heartbeat_stale_seconds",
}

OPTIONAL_RULE_DELAY_KEYS = {
    "adverts_stage_wait_seconds",
    "stats_stage_wait_seconds",
    "stock_stage_wait_seconds",
    "stock_cache_ttl_seconds",
    "budget_request_interval_seconds",
    "stats_recheck_wait_seconds",
    "action_request_interval_seconds",
}

OPTIONAL_BID_OBSERVATION_KEYS = {
    "keyword_effect_min_observation_hours",
    "keyword_effect_formal_hours",
    "keyword_effect_max_observation_hours",
    "keyword_effect_strong_clicks",
    "keyword_early_adjustment_initial_min_delta",
    "keyword_early_adjustment_initial_min_pct",
    "keyword_effect_inconclusive_hours",
    "keyword_legacy_rebaseline_batch_size",
    "keyword_non_ab_high_bid_threshold",
}

OPTIONAL_KEYWORD_SPLIT_LIMIT_KEYS = {
    "keyword_daily_normal_change_limit",
    "keyword_daily_safety_change_limit",
    "keyword_daily_hard_write_limit",
}

OPTIONAL_RECOMMENDATION_OBSERVATION_LIMIT_KEYS = {
    "recommendation_observation_max_total_hours",
    "recommendation_observation_max_extensions",
    "recommendation_observation_retest_cooldown_hours",
}

REQUIRED_BID_KEYS = {
    "monitor_interval_seconds",
    "allow_apply_all_campaigns",
    "dayparting_enabled",
    "dayparting_low_traffic_start_hour",
    "dayparting_low_traffic_end_hour",
    "dayparting_transition_start_hour",
    "dayparting_transition_end_hour",
    "dayparting_low_traffic_search_max_band",
    "dayparting_transition_b_max_band",
    "dayparting_recommendation_low_traffic_no_increase",
    "keyword_min_bid",
    "keyword_min_views_to_change",
    "keyword_cooldown_seconds",
    "keyword_daily_change_limit",
    "keyword_early_adjustment_min_delta",
    "keyword_early_adjustment_min_pct",
    "keyword_min_delta_to_change",
    "keyword_write_delay_seconds",
    "keyword_b_r76_min_score",
    "keyword_c_r61_min_score",
    "keyword_effect_enabled",
    "keyword_effect_min_hours",
    "keyword_effect_lockout_hours",
    "keyword_effect_min_clicks",
    "keyword_effect_a_r76_min_clicks",
    "keyword_effect_b_r76_min_clicks",
    "keyword_effect_c_r61_min_clicks",
    "keyword_effect_d_r50_min_clicks",
    "keyword_disable_enabled",
    "keyword_disable_min_views",
    "keyword_disable_min_clicks",
    "recommendation_step",
    "recommendation_max_step",
    "recommendation_min_bid",
    "recommendation_cooldown_seconds",
    "recommendation_daily_change_limit",
    "recommendation_observation_enabled",
    "recommendation_observation_checkpoint_12_hours",
    "recommendation_observation_checkpoint_24_hours",
    "recommendation_observation_extension_hours",
    "recommendation_observation_min_views_12h",
    "recommendation_observation_min_clicks_12h",
    "recommendation_observation_min_views_24h",
    "recommendation_observation_min_clicks_24h",
    "recommendation_observation_min_atbs_24h",
    "recommendation_observation_max_search_actions",
    "recommendation_observation_severe_min_spend",
    "recommendation_observation_severe_spend_ratio",
    "recommendation_observation_ctr_floor_ratio",
    "recommendation_observation_cost_ratio",
    "recommendation_observation_no_traffic_ratio",
    "recommendation_observation_traffic_gain_ratio",
    "recommendation_observation_traffic_loss_ratio",
    "recommendation_observation_spend_saving_ratio",
    "recommendation_observation_retention_ratio",
    "recent_days",
    "max_history_days",
    "verify_delays_seconds",
}


class ConfigValidationError(ValueError):
    pass


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ConfigValidationError(message)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _positive_number(value: Any, field: str, allow_zero: bool = False) -> None:
    _require(_is_number(value), f"{field} must be a number")
    if allow_zero:
        _require(value >= 0, f"{field} must be >= 0")
    else:
        _require(value > 0, f"{field} must be > 0")


def _positive_int(value: Any, field: str, allow_zero: bool = False) -> None:
    _require(isinstance(value, int) and not isinstance(value, bool), f"{field} must be an integer")
    if allow_zero:
        _require(value >= 0, f"{field} must be >= 0")
    else:
        _require(value > 0, f"{field} must be > 0")


def _hour(value: Any, field: str) -> None:
    _require(isinstance(value, int) and not isinstance(value, bool), f"{field} must be an integer")
    _require(0 <= value <= 23, f"{field} must be between 0 and 23")


def _bid_band(value: Any, field: str) -> None:
    _require(value in {"R50", "R61", "R76"}, f"{field} must be one of R50, R61, R76")


def _string_list(value: Any, field: str) -> None:
    _require(isinstance(value, list), f"{field} must be a list")
    _require(
        all(isinstance(item, str) and item.strip() for item in value),
        f"{field} must contain non-empty strings",
    )


def _check_sensitive_keys(value: Any, path: str = "config") -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            lowered = str(key).lower()
            if lowered in SENSITIVE_KEY_NAMES or any(part in lowered for part in SENSITIVE_KEY_PARTS):
                raise ConfigValidationError(f"{path}.{key} must not contain secrets in config")
            _check_sensitive_keys(nested, f"{path}.{key}")
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _check_sensitive_keys(nested, f"{path}[{index}]")


def validate_rules(rules: dict[str, Any]) -> None:
    missing = REQUIRED_RULE_KEYS - set(rules)
    _require(not missing, f"rules missing keys: {', '.join(sorted(missing))}")
    _positive_int(rules["topup_amount"], "rules.topup_amount")
    _positive_number(rules["budget_trigger_lt"], "rules.budget_trigger_lt", allow_zero=True)
    _positive_int(rules["stock_min"], "rules.stock_min", allow_zero=True)
    _require(isinstance(rules["stock_skip_prefixes"], list), "rules.stock_skip_prefixes must be a list")
    _require(all(isinstance(item, str) for item in rules["stock_skip_prefixes"]), "rules.stock_skip_prefixes must contain strings")
    _positive_number(rules["spend_share_lt_pct"], "rules.spend_share_lt_pct")
    _positive_number(rules["no_order_spend_plus_topup_lt"], "rules.no_order_spend_plus_topup_lt")
    _positive_int(rules["recent_action_cooldown_seconds"], "rules.recent_action_cooldown_seconds", allow_zero=True)
    _positive_int(rules["campaign_20m_topup_window_seconds"], "rules.campaign_20m_topup_window_seconds")
    _positive_int(rules["campaign_20m_topup_count_limit"], "rules.campaign_20m_topup_count_limit", allow_zero=True)
    _positive_int(rules["campaign_1h_topup_window_seconds"], "rules.campaign_1h_topup_window_seconds")
    _positive_int(rules["campaign_1h_topup_count_limit"], "rules.campaign_1h_topup_count_limit", allow_zero=True)
    _require(isinstance(rules["dedupe_same_sku_by_spend"], bool), "rules.dedupe_same_sku_by_spend must be boolean")
    _positive_number(rules["account_daily_topup_limit"], "rules.account_daily_topup_limit", allow_zero=True)
    _positive_number(rules["campaign_daily_topup_limit"], "rules.campaign_daily_topup_limit", allow_zero=True)
    _positive_int(rules["campaign_daily_topup_count_limit"], "rules.campaign_daily_topup_count_limit", allow_zero=True)
    _positive_int(rules["topup_verify_timeout_seconds"], "rules.topup_verify_timeout_seconds")
    _positive_int(rules["topup_verify_interval_seconds"], "rules.topup_verify_interval_seconds")
    _require(isinstance(rules["start_verify_delays_seconds"], list), "rules.start_verify_delays_seconds must be a list")
    for index, value in enumerate(rules["start_verify_delays_seconds"]):
        _positive_int(value, f"rules.start_verify_delays_seconds[{index}]", allow_zero=True)
    _positive_int(rules["start_verify_confirm_attempts"], "rules.start_verify_confirm_attempts")
    _positive_int(rules["start_verify_confirm_interval_seconds"], "rules.start_verify_confirm_interval_seconds")
    _positive_int(rules["heartbeat_stale_seconds"], "rules.heartbeat_stale_seconds")
    for key in OPTIONAL_RULE_DELAY_KEYS:
        if key in rules:
            _positive_number(rules[key], f"rules.{key}", allow_zero=True)


def validate_bid_automation(bid_automation: dict[str, Any]) -> None:
    missing = REQUIRED_BID_KEYS - set(bid_automation)
    _require(not missing, f"bid_automation missing keys: {', '.join(sorted(missing))}")
    _positive_int(bid_automation["monitor_interval_seconds"], "bid_automation.monitor_interval_seconds")
    _require(isinstance(bid_automation["allow_apply_all_campaigns"], bool), "bid_automation.allow_apply_all_campaigns must be boolean")
    _require(isinstance(bid_automation["dayparting_enabled"], bool), "bid_automation.dayparting_enabled must be boolean")
    _hour(bid_automation["dayparting_low_traffic_start_hour"], "bid_automation.dayparting_low_traffic_start_hour")
    _hour(bid_automation["dayparting_low_traffic_end_hour"], "bid_automation.dayparting_low_traffic_end_hour")
    _hour(bid_automation["dayparting_transition_start_hour"], "bid_automation.dayparting_transition_start_hour")
    _hour(bid_automation["dayparting_transition_end_hour"], "bid_automation.dayparting_transition_end_hour")
    _bid_band(bid_automation["dayparting_low_traffic_search_max_band"], "bid_automation.dayparting_low_traffic_search_max_band")
    _bid_band(bid_automation["dayparting_transition_b_max_band"], "bid_automation.dayparting_transition_b_max_band")
    _require(
        isinstance(bid_automation["dayparting_recommendation_low_traffic_no_increase"], bool),
        "bid_automation.dayparting_recommendation_low_traffic_no_increase must be boolean",
    )
    _positive_int(bid_automation["keyword_min_bid"], "bid_automation.keyword_min_bid")
    if "keyword_non_ab_high_bid_threshold" in bid_automation:
        _positive_int(
            bid_automation["keyword_non_ab_high_bid_threshold"],
            "bid_automation.keyword_non_ab_high_bid_threshold",
        )
    _positive_int(bid_automation["keyword_min_views_to_change"], "bid_automation.keyword_min_views_to_change", allow_zero=True)
    _positive_int(bid_automation["keyword_cooldown_seconds"], "bid_automation.keyword_cooldown_seconds", allow_zero=True)
    _positive_int(bid_automation["keyword_daily_change_limit"], "bid_automation.keyword_daily_change_limit", allow_zero=True)
    configured_split_limits = OPTIONAL_KEYWORD_SPLIT_LIMIT_KEYS & set(bid_automation)
    if configured_split_limits:
        missing_split_limits = OPTIONAL_KEYWORD_SPLIT_LIMIT_KEYS - set(bid_automation)
        _require(
            not missing_split_limits,
            "bid_automation split keyword limits must be configured together: "
            + ", ".join(sorted(missing_split_limits)),
        )
        for key in sorted(OPTIONAL_KEYWORD_SPLIT_LIMIT_KEYS):
            _positive_int(bid_automation[key], f"bid_automation.{key}", allow_zero=True)
        _require(
            bid_automation["keyword_daily_hard_write_limit"]
            >= bid_automation["keyword_daily_normal_change_limit"],
            "bid_automation.keyword_daily_hard_write_limit must be >= normal limit",
        )
        _require(
            bid_automation["keyword_daily_hard_write_limit"]
            >= bid_automation["keyword_daily_safety_change_limit"],
            "bid_automation.keyword_daily_hard_write_limit must be >= safety limit",
        )
    _positive_number(bid_automation["keyword_early_adjustment_min_delta"], "bid_automation.keyword_early_adjustment_min_delta", allow_zero=True)
    _positive_number(bid_automation["keyword_early_adjustment_min_pct"], "bid_automation.keyword_early_adjustment_min_pct", allow_zero=True)
    _positive_number(bid_automation["keyword_min_delta_to_change"], "bid_automation.keyword_min_delta_to_change", allow_zero=True)
    _positive_number(bid_automation["keyword_write_delay_seconds"], "bid_automation.keyword_write_delay_seconds", allow_zero=True)
    _positive_number(bid_automation["keyword_b_r76_min_score"], "bid_automation.keyword_b_r76_min_score", allow_zero=True)
    _positive_number(bid_automation["keyword_c_r61_min_score"], "bid_automation.keyword_c_r61_min_score", allow_zero=True)
    _require(isinstance(bid_automation["keyword_effect_enabled"], bool), "bid_automation.keyword_effect_enabled must be boolean")
    _positive_number(bid_automation["keyword_effect_min_hours"], "bid_automation.keyword_effect_min_hours", allow_zero=True)
    _positive_number(bid_automation["keyword_effect_lockout_hours"], "bid_automation.keyword_effect_lockout_hours", allow_zero=True)
    _positive_int(bid_automation["keyword_effect_min_clicks"], "bid_automation.keyword_effect_min_clicks", allow_zero=True)
    for key in OPTIONAL_BID_OBSERVATION_KEYS:
        if key not in bid_automation:
            continue
        if key in {"keyword_effect_strong_clicks", "keyword_legacy_rebaseline_batch_size"}:
            _positive_int(bid_automation[key], f"bid_automation.{key}", allow_zero=True)
        else:
            _positive_number(bid_automation[key], f"bid_automation.{key}", allow_zero=True)
    _positive_int(bid_automation["keyword_effect_a_r76_min_clicks"], "bid_automation.keyword_effect_a_r76_min_clicks", allow_zero=True)
    _positive_int(bid_automation["keyword_effect_b_r76_min_clicks"], "bid_automation.keyword_effect_b_r76_min_clicks", allow_zero=True)
    _positive_int(bid_automation["keyword_effect_c_r61_min_clicks"], "bid_automation.keyword_effect_c_r61_min_clicks", allow_zero=True)
    _positive_int(bid_automation["keyword_effect_d_r50_min_clicks"], "bid_automation.keyword_effect_d_r50_min_clicks", allow_zero=True)
    _require(isinstance(bid_automation["keyword_disable_enabled"], bool), "bid_automation.keyword_disable_enabled must be boolean")
    _positive_int(bid_automation["keyword_disable_min_views"], "bid_automation.keyword_disable_min_views", allow_zero=True)
    _positive_int(bid_automation["keyword_disable_min_clicks"], "bid_automation.keyword_disable_min_clicks", allow_zero=True)
    if "keyword_semantic_mismatch_disable_enabled" in bid_automation:
        _require(
            isinstance(bid_automation["keyword_semantic_mismatch_disable_enabled"], bool),
            "bid_automation.keyword_semantic_mismatch_disable_enabled must be boolean",
        )
    if "keyword_semantic_mismatch_phrases" in bid_automation:
        _string_list(
            bid_automation["keyword_semantic_mismatch_phrases"],
            "bid_automation.keyword_semantic_mismatch_phrases",
        )
    _positive_number(bid_automation["recommendation_step"], "bid_automation.recommendation_step", allow_zero=True)
    _positive_number(bid_automation["recommendation_max_step"], "bid_automation.recommendation_max_step", allow_zero=True)
    _positive_int(bid_automation["recommendation_min_bid"], "bid_automation.recommendation_min_bid")
    _positive_int(bid_automation["recommendation_cooldown_seconds"], "bid_automation.recommendation_cooldown_seconds", allow_zero=True)
    _positive_int(bid_automation["recommendation_daily_change_limit"], "bid_automation.recommendation_daily_change_limit", allow_zero=True)
    _require(
        isinstance(bid_automation["recommendation_observation_enabled"], bool),
        "bid_automation.recommendation_observation_enabled must be boolean",
    )
    for key in (
        "recommendation_observation_checkpoint_12_hours",
        "recommendation_observation_checkpoint_24_hours",
        "recommendation_observation_extension_hours",
    ):
        _positive_number(bid_automation[key], f"bid_automation.{key}")
    for key in sorted(OPTIONAL_RECOMMENDATION_OBSERVATION_LIMIT_KEYS):
        if key not in bid_automation:
            continue
        if key == "recommendation_observation_max_extensions":
            _positive_int(bid_automation[key], f"bid_automation.{key}", allow_zero=True)
        else:
            _positive_number(bid_automation[key], f"bid_automation.{key}", allow_zero=True)
    if "recommendation_observation_max_total_hours" in bid_automation:
        _require(
            bid_automation["recommendation_observation_max_total_hours"]
            >= bid_automation["recommendation_observation_checkpoint_24_hours"],
            "recommendation observation max duration must be >= the 24h checkpoint",
        )
    for key in (
        "recommendation_observation_min_views_12h",
        "recommendation_observation_min_clicks_12h",
        "recommendation_observation_min_views_24h",
        "recommendation_observation_min_clicks_24h",
        "recommendation_observation_min_atbs_24h",
        "recommendation_observation_max_search_actions",
    ):
        _positive_int(bid_automation[key], f"bid_automation.{key}", allow_zero=True)
    for key in (
        "recommendation_observation_severe_min_spend",
        "recommendation_observation_severe_spend_ratio",
        "recommendation_observation_ctr_floor_ratio",
        "recommendation_observation_cost_ratio",
        "recommendation_observation_no_traffic_ratio",
        "recommendation_observation_traffic_gain_ratio",
        "recommendation_observation_traffic_loss_ratio",
        "recommendation_observation_spend_saving_ratio",
        "recommendation_observation_retention_ratio",
    ):
        _positive_number(bid_automation[key], f"bid_automation.{key}", allow_zero=True)
    _require(
        bid_automation["recommendation_observation_checkpoint_12_hours"]
        < bid_automation["recommendation_observation_checkpoint_24_hours"],
        "recommendation observation 12h checkpoint must be before the 24h checkpoint",
    )
    _positive_int(bid_automation["recent_days"], "bid_automation.recent_days")
    _positive_int(bid_automation["max_history_days"], "bid_automation.max_history_days")
    _require(isinstance(bid_automation["verify_delays_seconds"], list), "bid_automation.verify_delays_seconds must be a list")
    for index, value in enumerate(bid_automation["verify_delays_seconds"]):
        _positive_int(value, f"bid_automation.verify_delays_seconds[{index}]", allow_zero=True)


def validate_campaigns(campaigns: list[Any]) -> None:
    seen: set[int] = set()
    for index, campaign in enumerate(campaigns):
        _require(isinstance(campaign, dict), f"campaigns[{index}] must be an object")
        _positive_int(campaign.get("id"), f"campaigns[{index}].id")
        campaign_id = int(campaign["id"])
        _require(campaign_id not in seen, f"duplicate campaign id: {campaign_id}")
        seen.add(campaign_id)
        _require(isinstance(campaign.get("name"), str) and campaign["name"].strip(), f"campaigns[{index}].name must be a non-empty string")
        _require(isinstance(campaign.get("auto_start_zero_budget"), bool), f"campaigns[{index}].auto_start_zero_budget must be boolean")
        if "enabled" in campaign:
            _require(isinstance(campaign["enabled"], bool), f"campaigns[{index}].enabled must be boolean")
        if "bid_recommendations_enabled" in campaign:
            _require(
                isinstance(campaign["bid_recommendations_enabled"], bool),
                f"campaigns[{index}].bid_recommendations_enabled must be boolean",
            )
        if "spend_share_lt_pct" in campaign:
            _positive_number(campaign["spend_share_lt_pct"], f"campaigns[{index}].spend_share_lt_pct")
        if "no_order_spend_limit" in campaign:
            _positive_number(campaign["no_order_spend_limit"], f"campaigns[{index}].no_order_spend_limit")
        if "stock_min" in campaign:
            _positive_int(campaign["stock_min"], f"campaigns[{index}].stock_min", allow_zero=True)
        if "skip_stock_check" in campaign:
            _require(
                isinstance(campaign["skip_stock_check"], bool),
                f"campaigns[{index}].skip_stock_check must be boolean",
            )


def validate_config(config: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(config, dict), "config must be an object")
    _check_sensitive_keys(config)
    _require(isinstance(config.get("dry_run"), bool), "dry_run must be boolean")
    _require(isinstance(config.get("timezone"), str) and config["timezone"], "timezone must be a non-empty string")
    _positive_int(config.get("check_interval_seconds"), "check_interval_seconds")
    _require(isinstance(config.get("rules"), dict), "rules must be an object")
    validate_rules(config["rules"])
    _require(isinstance(config.get("bid_automation"), dict), "bid_automation must be an object")
    validate_bid_automation(config["bid_automation"])
    _require(isinstance(config.get("campaigns"), list), "campaigns must be a list")
    validate_campaigns(config["campaigns"])
    return config


def load_validated_config(path: str | Path) -> dict[str, Any]:
    return validate_config(load_config(Path(path)))


__all__ = [
    "ConfigValidationError",
    "validate_config",
    "validate_rules",
    "validate_bid_automation",
    "validate_campaigns",
    "load_validated_config",
]
