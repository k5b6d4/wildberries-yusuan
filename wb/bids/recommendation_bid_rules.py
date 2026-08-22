"""Recommendation placement bid rules."""

from datetime import datetime, timedelta
import json
import sqlite3
from typing import Any

from wb.bids.bid_api import campaign_stats_summary
from wb.bids.bid_models import (
    CampaignContext,
    RECOMMENDATION_RULE_NAME,
    RecommendationPlan,
    bid_daypart,
    round_to_5,
)
from wb.bids.recommendation_observation import (
    inconclusive_retest_block_reason,
    observation_window_key,
    recommendation_observation_plan,
)
from wb.storage.bid_sqlite_store import (
    active_recommendation_observation,
    daily_bid_action_count,
    last_recommendation_action,
    log_bid_check,
    recent_bid_action,
)


def recommendation_stats_windows(
    ctx: CampaignContext,
    rules: dict[str, Any],
    now: datetime,
) -> tuple[datetime, datetime]:
    """Return the unchanged history/recent windows used by the bid rule."""

    created_raw = (ctx.advert.get("timestamps") or {}).get("created")
    try:
        created_at = datetime.fromisoformat(created_raw).astimezone(now.tzinfo) if created_raw else now
    except ValueError:
        created_at = now
    start = max(created_at, now - timedelta(days=int(rules["max_history_days"]) - 1))
    recent_start = now - timedelta(days=int(rules["recent_days"]) - 1)
    return start, recent_start


def recommendation_plan_for_context(
    token: str,
    ctx: CampaignContext,
    rules: dict[str, Any],
    db: sqlite3.Connection,
    now: datetime,
    day: str,
    prefetched_stats: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> RecommendationPlan:
    current_bid = ctx.recommendation_bid
    start, recent_start = recommendation_stats_windows(ctx, rules, now)
    history_key = (start.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d"))
    recent_key = (recent_start.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d"))
    observation = (
        active_recommendation_observation(db, ctx.campaign_id, ctx.nm_id)
        if bool(rules.get("recommendation_observation_enabled", False))
        else None
    )
    observation_key = (
        observation_window_key(observation, now)
        if observation is not None
        else (now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d"))
    )
    long_stats = (
        prefetched_stats[history_key]
        if prefetched_stats is not None and history_key in prefetched_stats
        else campaign_stats_summary(token, ctx.campaign_id, start, now)
    )
    recent_stats = (
        prefetched_stats[recent_key]
        if prefetched_stats is not None and recent_key in prefetched_stats
        else campaign_stats_summary(token, ctx.campaign_id, recent_start, now)
    )
    observation_stats = (
        prefetched_stats[observation_key]
        if prefetched_stats is not None and observation_key in prefetched_stats
        else campaign_stats_summary(
            token,
            ctx.campaign_id,
            datetime.fromisoformat(observation_key[0]).replace(tzinfo=now.tzinfo),
            now,
        )
    )
    stats = {
        "history": {"from": start.strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d"), "metrics": long_stats},
        "recent": {"from": recent_start.strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d"), "metrics": recent_stats},
        "stats_split": "not_validated",
        "observation_source": {
            "from": observation_key[0],
            "to": observation_key[1],
            "metrics": observation_stats,
        },
    }
    daypart = bid_daypart(now, rules)
    stats["daypart"] = daypart

    if current_bid is None:
        return RecommendationPlan(
            ctx.campaign_id,
            ctx.api_name or ctx.configured_name,
            ctx.nm_id,
            current_bid,
            None,
            None,
            "hold",
            "recommendation_bid_missing",
            stats,
    )

    daily_limit = int(rules["recommendation_daily_change_limit"])
    if daily_limit <= 0:
        return RecommendationPlan(
            ctx.campaign_id,
            ctx.api_name or ctx.configured_name,
            ctx.nm_id,
            current_bid,
            None,
            None,
            "hold",
            "recommendation_daily_change_limit_disabled",
            stats,
        )

    if observation is not None:
        return recommendation_observation_plan(
            ctx,
            rules,
            db,
            observation,
            now,
            day,
            observation_stats,
            stats,
        )
    retest_block = inconclusive_retest_block_reason(db, ctx, rules, now)
    if retest_block:
        return RecommendationPlan(
            ctx.campaign_id,
            ctx.api_name or ctx.configured_name,
            ctx.nm_id,
            current_bid,
            None,
            None,
            "hold",
            retest_block,
            stats,
        )
    if daily_bid_action_count(
        db,
        RECOMMENDATION_RULE_NAME,
        day,
        ctx.campaign_id,
        ctx.nm_id,
        "recommendations",
        None,
    ) >= daily_limit:
        return RecommendationPlan(
            ctx.campaign_id,
            ctx.api_name or ctx.configured_name,
            ctx.nm_id,
            current_bid,
            None,
            None,
            "hold",
            "daily_change_limit",
            stats,
        )

    if recent_bid_action(
        db,
        RECOMMENDATION_RULE_NAME,
        ctx.campaign_id,
        ctx.nm_id,
        "recommendations",
        None,
        now,
        int(rules["recommendation_cooldown_seconds"]),
    ):
        return RecommendationPlan(
            ctx.campaign_id,
            ctx.api_name or ctx.configured_name,
            ctx.nm_id,
            current_bid,
            None,
            None,
            "hold",
            "cooldown",
            stats,
        )

    last_action = last_recommendation_action(db, ctx.campaign_id, ctx.nm_id)
    step = min(float(rules["recommendation_step"]), float(rules["recommendation_max_step"]))
    if last_action and (float(last_action["delta"] or 0) > 0):
        direction = -1
        reason = "controlled_experiment_decrease_no_placement_split"
    else:
        direction = 1
        reason = "controlled_experiment_increase_no_placement_split"

    if (
        direction > 0
        and daypart.get("period") == "low_traffic"
        and bool(rules.get("dayparting_recommendation_low_traffic_no_increase", False))
    ):
        return RecommendationPlan(
            ctx.campaign_id,
            ctx.api_name or ctx.configured_name,
            ctx.nm_id,
            current_bid,
            None,
            None,
            "hold",
            "daypart_low_traffic_no_increase",
            stats,
        )
    if direction < 0 and daypart.get("period") == "low_traffic":
        reason += "|daypart_low_traffic_decrease_allowed"

    target_bid = round_to_5(current_bid + direction * step)
    if target_bid < int(rules["recommendation_min_bid"]):
        target_bid = int(rules["recommendation_min_bid"])
        reason += "|min_bid_floor"
    delta = target_bid - current_bid
    if abs(delta) < 1:
        return RecommendationPlan(
            ctx.campaign_id,
            ctx.api_name or ctx.configured_name,
            ctx.nm_id,
            current_bid,
            None,
            None,
            "hold",
            "already_near_target",
            stats,
        )

    return RecommendationPlan(
        ctx.campaign_id,
        ctx.api_name or ctx.configured_name,
        ctx.nm_id,
        current_bid,
        int(target_bid),
        delta,
        "change",
        reason,
        stats,
    )


def log_recommendation_plan(
    db: sqlite3.Connection,
    plan: RecommendationPlan,
    now: datetime,
    day: str,
    apply_changes: bool,
) -> None:
    log_bid_check(
        db,
        {
            "checked_at": now.isoformat(timespec="seconds"),
            "date": day,
            "rule_name": RECOMMENDATION_RULE_NAME,
            "campaign_id": plan.campaign_id,
            "campaign_name": plan.campaign_name,
            "nm_id": plan.nm_id,
            "placement": "recommendations",
            "norm_query": "",
            "state": "",
            "current_bid": plan.current_bid,
            "target_bid": plan.target_bid,
            "delta": plan.delta,
            "score": "",
            "grade": "",
            "decision": plan.decision,
            "reason": plan.reason,
            "stats_json": json.dumps(plan.stats, ensure_ascii=False),
            "dry_run": str(not apply_changes).lower(),
        },
    )


__all__ = [
    "recommendation_plan_for_context",
    "recommendation_stats_windows",
    "log_recommendation_plan",
]
