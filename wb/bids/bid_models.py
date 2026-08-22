"""Bid automation models, constants, and shared pure helpers."""

from dataclasses import dataclass
from datetime import datetime
import math
from typing import Any
from zoneinfo import ZoneInfo

from wb.budget.budget_models import STATUS_ACTIVE, STATUS_PAUSED

SEARCH_RULE_NAME = "search_keyword_bid_1.0"
RECOMMENDATION_RULE_NAME = "recommendation_bid_1.0"

DEFAULT_RULES = {
    "monitor_interval_seconds": 1800,
    "dayparting_enabled": True,
    "dayparting_low_traffic_start_hour": 1,
    "dayparting_low_traffic_end_hour": 6,
    "dayparting_transition_start_hour": 6,
    "dayparting_transition_end_hour": 9,
    "dayparting_low_traffic_search_max_band": "R61",
    "dayparting_transition_b_max_band": "R61",
    "dayparting_recommendation_low_traffic_no_increase": True,
    "keyword_min_bid": 350,
    "keyword_non_ab_high_bid_threshold": 1500,
    "keyword_min_views_to_change": 100,
    "keyword_cooldown_seconds": 5400,
    "keyword_daily_change_limit": 6,
    "keyword_daily_normal_change_limit": 2,
    "keyword_daily_safety_change_limit": 1,
    "keyword_daily_hard_write_limit": 3,
    "keyword_early_adjustment_min_delta": 200,
    "keyword_early_adjustment_min_pct": 20,
    "keyword_early_adjustment_initial_min_delta": 500,
    "keyword_early_adjustment_initial_min_pct": 50,
    "keyword_min_delta_to_change": 5,
    "keyword_write_delay_seconds": 5,
    "keyword_b_r76_min_score": 70,
    "keyword_c_r61_min_score": 55,
    "keyword_effect_enabled": True,
    "keyword_effect_min_observation_hours": 6,
    "keyword_effect_formal_hours": 12,
    "keyword_effect_max_observation_hours": 24,
    "keyword_effect_min_hours": 24,
    "keyword_effect_strong_clicks": 20,
    "keyword_effect_inconclusive_hours": 48,
    "keyword_effect_lockout_hours": 48,
    "keyword_legacy_rebaseline_batch_size": 25,
    "keyword_effect_min_clicks": 10,
    "keyword_effect_a_r76_min_clicks": 20,
    "keyword_effect_a_r76_cart_grace_min_atbs": 2,
    "keyword_effect_b_r76_min_clicks": 15,
    "keyword_effect_c_r61_min_clicks": 12,
    "keyword_effect_d_r50_min_clicks": 20,
    "keyword_disable_enabled": True,
    "keyword_disable_min_views": 300,
    "keyword_disable_min_clicks": 20,
    "keyword_disable_history_days": 30,
    "keyword_disable_high_spend_min": 220,
    "keyword_disable_medium_spend_min": 125,
    "keyword_disable_e_score_max": 30,
    "keyword_disable_e_min_clicks": 15,
    "keyword_disable_e_bypass_observation_lock": True,
    "keyword_disable_d_min_clicks": 20,
    "keyword_disable_c_min_clicks": 20,
    "keyword_disable_c_high_spend_min": 500,
    "keyword_disable_high_r50_threshold": 440,
    "keyword_disable_high_r50_min_success_actions": 6,
    "keyword_zero_order_bid_cap_enabled": True,
    "keyword_zero_order_bid_cap_min_clicks": 10,
    "keyword_zero_order_bid_cap_min_spend": 125,
    "keyword_semantic_mismatch_disable_enabled": True,
    "keyword_semantic_mismatch_phrases": [],
    "recommendation_step": 30,
    "recommendation_max_step": 60,
    "recommendation_min_bid": 50,
    "recommendation_cooldown_seconds": 7200,
    "recommendation_daily_change_limit": 0,
    "recommendation_observation_enabled": True,
    "recommendation_observation_checkpoint_12_hours": 12,
    "recommendation_observation_checkpoint_24_hours": 24,
    "recommendation_observation_extension_hours": 24,
    "recommendation_observation_max_total_hours": 72,
    "recommendation_observation_max_extensions": 2,
    "recommendation_observation_retest_cooldown_hours": 24,
    "recommendation_observation_min_views_12h": 300,
    "recommendation_observation_min_clicks_12h": 10,
    "recommendation_observation_min_views_24h": 500,
    "recommendation_observation_min_clicks_24h": 20,
    "recommendation_observation_min_atbs_24h": 2,
    "recommendation_observation_max_search_actions": 3,
    "recommendation_observation_severe_min_spend": 100,
    "recommendation_observation_severe_spend_ratio": 1.30,
    "recommendation_observation_ctr_floor_ratio": 0.75,
    "recommendation_observation_cost_ratio": 1.25,
    "recommendation_observation_no_traffic_ratio": 1.05,
    "recommendation_observation_traffic_gain_ratio": 1.15,
    "recommendation_observation_traffic_loss_ratio": 0.75,
    "recommendation_observation_spend_saving_ratio": 0.90,
    "recommendation_observation_retention_ratio": 0.85,
    "recent_days": 7,
    "max_history_days": 30,
    "verify_delays_seconds": [10, 20, 30],
}


@dataclass
class CampaignContext:
    campaign_id: int
    configured_name: str
    api_name: str
    advert: dict[str, Any]
    nm_id: int
    status: int | None
    search_bid: float | None
    recommendation_bid: float | None


@dataclass
class KeywordPlan:
    campaign_id: int
    campaign_name: str
    nm_id: int
    keyword: str
    state: str
    current_bid: float | None
    bid_source: str
    target_bid: int | None
    delta: float | None
    score: float | None
    grade: str | None
    decision: str
    reason: str
    r50: float | None
    r61: float | None
    r76: float | None
    search_competitive: float | None
    search_leader: float | None
    search_top2: float | None
    stats: dict[str, Any]


@dataclass
class RecommendationPlan:
    campaign_id: int
    campaign_name: str
    nm_id: int
    current_bid: float | None
    target_bid: int | None
    delta: float | None
    decision: str
    reason: str
    stats: dict[str, Any]


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def bid_rules(config: dict[str, Any]) -> dict[str, Any]:
    overrides = config.get("bid_automation", {})
    rules = deep_merge(DEFAULT_RULES, overrides)
    split_keys = {
        "keyword_daily_normal_change_limit",
        "keyword_daily_safety_change_limit",
        "keyword_daily_hard_write_limit",
    }
    rules["_keyword_split_limits_configured"] = split_keys.issubset(overrides)
    return rules


def enabled_campaigns(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in config.get("campaigns", []) if item.get("enabled", True)]


def selected_campaigns(config: dict[str, Any], selected_ids: set[int]) -> list[dict[str, Any]]:
    campaigns = enabled_campaigns(config)
    if selected_ids:
        campaigns = [item for item in campaigns if int(item["id"]) in selected_ids]
    return campaigns


def today_string(timezone: ZoneInfo) -> str:
    return datetime.now(timezone).strftime("%Y-%m-%d")


def hour_in_window(hour: int, start_hour: int, end_hour: int) -> bool:
    hour %= 24
    start_hour %= 24
    end_hour %= 24
    if start_hour == end_hour:
        return False
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


def bid_daypart(now: datetime | None, rules: dict[str, Any]) -> dict[str, Any]:
    if now is None or not bool(rules.get("dayparting_enabled", False)):
        return {"enabled": False, "period": "normal", "hour": None}

    hour = now.hour
    if hour_in_window(
        hour,
        int(rules["dayparting_low_traffic_start_hour"]),
        int(rules["dayparting_low_traffic_end_hour"]),
    ):
        period = "low_traffic"
    elif hour_in_window(
        hour,
        int(rules["dayparting_transition_start_hour"]),
        int(rules["dayparting_transition_end_hour"]),
    ):
        period = "transition"
    else:
        period = "normal"

    return {"enabled": True, "period": period, "hour": hour}


def rub_from_kopecks(value: Any) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    return round(float(value) / 100, 2)


def bid_buffer(recommendation: float | None) -> float | None:
    if recommendation is None:
        return None
    return min(10.0, max(5.0, recommendation * 0.01))


def round_to_5(value: float) -> int:
    return int(round(value / 5) * 5)


def ceil_to_5(value: float) -> int:
    return int(math.ceil(value / 5) * 5)


def floor_to_5(value: float) -> int:
    return int(math.floor(value / 5) * 5)


def pct(num: float, den: float) -> float:
    return num / den * 100 if den else 0.0


def div(num: float, den: float) -> float | None:
    return num / den if den else None


def percentile(values: list[float | None], p: float) -> float | None:
    clean = sorted(value for value in values if value is not None)
    if not clean:
        return None
    if len(clean) == 1:
        return clean[0]
    index = (len(clean) - 1) * p
    low = int(index)
    high = min(low + 1, len(clean) - 1)
    frac = index - low
    return clean[low] * (1 - frac) + clean[high] * frac


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def normalized(value: float | None, p25: float | None, p75: float | None, reverse: bool = False) -> float:
    if value is None or p25 is None or p75 is None or p25 == p75:
        return 50.0
    raw = (value - p25) / (p75 - p25) * 50 + 25
    if reverse:
        raw = 100 - raw
    return clamp(raw)


__all__ = [
    "STATUS_ACTIVE",
    "STATUS_PAUSED",
    "SEARCH_RULE_NAME",
    "RECOMMENDATION_RULE_NAME",
    "DEFAULT_RULES",
    "CampaignContext",
    "KeywordPlan",
    "RecommendationPlan",
    "deep_merge",
    "bid_rules",
    "enabled_campaigns",
    "selected_campaigns",
    "today_string",
    "hour_in_window",
    "bid_daypart",
    "rub_from_kopecks",
    "bid_buffer",
    "round_to_5",
    "ceil_to_5",
    "floor_to_5",
    "pct",
    "div",
    "percentile",
    "clamp",
    "normalized",
]
