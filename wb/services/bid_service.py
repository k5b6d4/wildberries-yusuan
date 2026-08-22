"""Bid service orchestration.

This layer is the stable business entrypoint for web/api/jobs. It preserves the
current bid monitor behavior while keeping CLI concerns in `wb.bids`.
"""

from collections import defaultdict
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from wb.bids.bid_actions import apply_keyword_plans, apply_recommendation_plan
from wb.bids.bid_api import campaign_contexts, campaign_stats_summaries
from wb.bids.bid_models import (
    RECOMMENDATION_RULE_NAME,
    SEARCH_RULE_NAME,
    STATUS_ACTIVE,
    STATUS_PAUSED,
    bid_rules,
    today_string,
)
from wb.bids.recommendation_bid_rules import (
    log_recommendation_plan,
    recommendation_plan_for_context,
    recommendation_stats_windows,
)
from wb.bids.recommendation_observation import sweep_expired_recommendation_observations
from wb.bids.search_keyword_bid_rules import keyword_plans_for_context, log_keyword_plans
from wb.storage.bid_sqlite_store import log_bid_check
from wb.storage.bid_sqlite_store import active_recommendation_observation


def _prefetch_recommendation_stats(
    token: str,
    contexts: list[Any],
    rules: dict[str, Any],
    now: datetime,
    db: sqlite3.Connection | None = None,
) -> dict[int, dict[tuple[str, str], dict[str, Any]]]:
    """Aggregate identical fullstats windows without changing bid decisions."""

    grouped_ids: dict[tuple[str, str], set[int]] = defaultdict(set)
    window_bounds: dict[tuple[str, str], tuple[datetime, datetime]] = {}
    for ctx in contexts:
        history_start, recent_start = recommendation_stats_windows(ctx, rules, now)
        starts = [history_start, recent_start, now]
        if db is not None and bool(rules.get("recommendation_observation_enabled", False)):
            observation = active_recommendation_observation(db, ctx.campaign_id, ctx.nm_id)
            if observation is not None:
                starts.append(datetime.fromisoformat(str(observation["started_at"])))
        for start in starts:
            key = (start.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d"))
            grouped_ids[key].add(ctx.campaign_id)
            window_bounds.setdefault(key, (start, now))

    prefetched: dict[int, dict[tuple[str, str], dict[str, Any]]] = defaultdict(dict)
    for key, campaign_ids in grouped_ids.items():
        start, end = window_bounds[key]
        summaries = campaign_stats_summaries(token, campaign_ids, start, end)
        for campaign_id in campaign_ids:
            prefetched[campaign_id][key] = summaries[campaign_id]
    return dict(prefetched)


def run_bid_check_once(
    config: dict[str, Any],
    token: str,
    root: Path,
    db: sqlite3.Connection,
    selected_ids: set[int],
    apply_changes: bool,
    run_search: bool,
    run_recommendations: bool,
) -> None:
    rules = bid_rules(config)
    timezone = ZoneInfo(config.get("timezone", "Europe/Moscow"))
    now = datetime.now(timezone)
    day = today_string(timezone)
    contexts = campaign_contexts(config, token, selected_ids)
    if apply_changes and not selected_ids and not config.get("bid_automation", {}).get("allow_apply_all_campaigns", False):
        raise SystemExit("--apply requires --campaign-id unless bid_automation.allow_apply_all_campaigns=true")

    inspected_campaign_ids = {
        int(item["id"])
        for item in config.get("campaigns", [])
        if item.get("enabled", True) and (not selected_ids or int(item["id"]) in selected_ids)
    }
    recommendation_enabled_campaign_ids = {
        int(item["id"])
        for item in config.get("campaigns", [])
        if item.get("enabled", True)
        and item.get("bid_recommendations_enabled", True)
        and (not selected_ids or int(item["id"]) in selected_ids)
    }
    valid_recommendation_scopes = {
        (ctx.campaign_id, ctx.nm_id)
        for ctx in contexts
        if ctx.status == STATUS_ACTIVE
        and ctx.campaign_id in recommendation_enabled_campaign_ids
        and (ctx.advert.get("settings") or {}).get("placements", {}).get("recommendations")
    }
    swept_observation_ids = sweep_expired_recommendation_observations(
        db,
        rules,
        now,
        valid_scopes=valid_recommendation_scopes,
        inspected_campaign_ids=inspected_campaign_ids,
    )
    if swept_observation_ids:
        print(f"recommendation observation sweep: closed={len(swept_observation_ids)}")

    recommendation_contexts = [
        ctx
        for ctx in contexts
        if ctx.status in {STATUS_ACTIVE, STATUS_PAUSED}
        and ctx.campaign_id in recommendation_enabled_campaign_ids
        and (ctx.advert.get("settings") or {}).get("placements", {}).get("recommendations")
    ]
    prefetched_recommendation_stats = (
        _prefetch_recommendation_stats(token, recommendation_contexts, rules, now, db)
        if run_recommendations and recommendation_contexts
        else {}
    )

    for ctx in contexts:
        if ctx.status not in {STATUS_ACTIVE, STATUS_PAUSED}:
            continue
        if run_search and (ctx.advert.get("settings") or {}).get("placements", {}).get("search"):
            try:
                plans = keyword_plans_for_context(token, ctx, rules, db, now, day)
                log_keyword_plans(db, plans, now, day, apply_changes)
                if apply_changes:
                    apply_keyword_plans(db, token, ctx, plans, rules, now, day)
                change_count = len([plan for plan in plans if plan.decision == "change"])
                print(f"{ctx.campaign_id}/{ctx.nm_id}: search checked, changes={change_count}, apply={apply_changes}")
            except Exception as exc:
                log_bid_check(
                    db,
                    {
                        "checked_at": now.isoformat(timespec="seconds"),
                        "date": day,
                        "rule_name": SEARCH_RULE_NAME,
                        "campaign_id": ctx.campaign_id,
                        "campaign_name": ctx.api_name or ctx.configured_name,
                        "nm_id": ctx.nm_id,
                        "placement": "search",
                        "decision": "error",
                        "reason": str(exc),
                        "dry_run": str(not apply_changes).lower(),
                    },
                )
                print(f"{ctx.campaign_id}/{ctx.nm_id}: search error: {exc}")

        if (
            run_recommendations
            and ctx.campaign_id in recommendation_enabled_campaign_ids
            and (ctx.advert.get("settings") or {}).get("placements", {}).get("recommendations")
        ):
            plan = recommendation_plan_for_context(
                token,
                ctx,
                rules,
                db,
                now,
                day,
                prefetched_recommendation_stats.get(ctx.campaign_id),
            )
            log_recommendation_plan(db, plan, now, day, apply_changes)
            if apply_changes:
                apply_recommendation_plan(db, token, plan, rules, now, day)
            print(f"{ctx.campaign_id}/{ctx.nm_id}: recommendations {plan.decision}, apply={apply_changes}")


check_once = run_bid_check_once

__all__ = ["run_bid_check_once", "check_once"]
