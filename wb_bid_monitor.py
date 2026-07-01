"""Backward-compatible entrypoint for the WB bid monitor.

The implementation now lives under `wb/bids/` as part of the staged
architecture refactor. This root file remains the stable command used by
existing docs and scripts.
"""

from wb.bids.bid_actions import (
    apply_keyword_plans,
    apply_recommendation_plan,
    set_keyword_minus,
    set_keyword_bids,
    set_recommendation_bid,
    verify_keyword_disabled,
    verify_keyword_bids,
    verify_recommendation_bid,
)
from wb.bids.bid_api import (
    campaign_contexts,
    campaign_stats_summary,
    collect_keyword_stats,
    get_adverts,
    get_bid_recommendations,
    get_keyword_bids,
    get_keyword_minus,
    get_normquery_list,
)
from wb.bids.bid_models import (
    DEFAULT_RULES,
    RECOMMENDATION_RULE_NAME,
    SEARCH_RULE_NAME,
    STATUS_ACTIVE,
    STATUS_PAUSED,
    CampaignContext,
    KeywordPlan,
    RecommendationPlan,
    bid_buffer,
    bid_rules,
    ceil_to_5,
    clamp,
    deep_merge,
    div,
    enabled_campaigns,
    floor_to_5,
    normalized,
    pct,
    percentile,
    round_to_5,
    rub_from_kopecks,
    selected_campaigns,
    today_string,
)
from wb.bids.bid_monitor import check_once, main, parse_campaign_ids
from wb.bids.recommendation_bid_rules import (
    log_recommendation_plan,
    recommendation_plan_for_context,
)
from wb.bids.search_keyword_bid_rules import (
    assess_bid_effect,
    base_recommendations,
    grade_target,
    keyword_plans_for_context,
    log_keyword_plans,
    rec_value,
    score_bid_effect,
    score_keywords,
    should_disable_keyword,
    target_from_recommendation,
)
from wb.core.config_loader import load_config
from wb.core.process_lock import SingleInstanceLock
from wb.core.security import load_dotenv
from wb.core.wb_api_client import ADVERT_API, ApiError, request_json
from wb.storage.bid_sqlite_store import (
    daily_bid_action_count,
    init_bid_db,
    last_recommendation_action,
    log_bid_action,
    log_bid_check,
    recent_bid_action,
)

__all__ = [
    "ADVERT_API",
    "ApiError",
    "CampaignContext",
    "DEFAULT_RULES",
    "KeywordPlan",
    "RECOMMENDATION_RULE_NAME",
    "RecommendationPlan",
    "SEARCH_RULE_NAME",
    "STATUS_ACTIVE",
    "STATUS_PAUSED",
    "SingleInstanceLock",
    "apply_keyword_plans",
    "apply_recommendation_plan",
    "assess_bid_effect",
    "base_recommendations",
    "bid_buffer",
    "bid_rules",
    "campaign_contexts",
    "campaign_stats_summary",
    "ceil_to_5",
    "check_once",
    "clamp",
    "collect_keyword_stats",
    "daily_bid_action_count",
    "deep_merge",
    "div",
    "enabled_campaigns",
    "floor_to_5",
    "get_adverts",
    "get_bid_recommendations",
    "get_keyword_bids",
    "get_keyword_minus",
    "get_normquery_list",
    "grade_target",
    "init_bid_db",
    "keyword_plans_for_context",
    "last_recommendation_action",
    "load_config",
    "load_dotenv",
    "log_bid_action",
    "log_bid_check",
    "log_keyword_plans",
    "log_recommendation_plan",
    "main",
    "normalized",
    "parse_campaign_ids",
    "pct",
    "percentile",
    "rec_value",
    "recent_bid_action",
    "recommendation_plan_for_context",
    "request_json",
    "round_to_5",
    "rub_from_kopecks",
    "score_keywords",
    "score_bid_effect",
    "selected_campaigns",
    "set_keyword_bids",
    "set_keyword_minus",
    "set_recommendation_bid",
    "should_disable_keyword",
    "target_from_recommendation",
    "today_string",
    "verify_keyword_bids",
    "verify_keyword_disabled",
    "verify_recommendation_bid",
]


if __name__ == "__main__":
    main()
