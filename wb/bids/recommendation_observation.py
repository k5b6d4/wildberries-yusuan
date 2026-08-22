"""Post-write observation windows for recommendation-placement bids."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import sqlite3
from typing import Any

from wb.bids.bid_models import (
    CampaignContext,
    RECOMMENDATION_RULE_NAME,
    RecommendationPlan,
    STATUS_ACTIVE,
)
from wb.storage.bid_sqlite_store import (
    active_recommendation_observation,
    active_recommendation_observations,
    complete_expired_recommendation_observation,
    complete_recommendation_observation,
    daily_bid_action_count,
    extend_recommendation_observation,
    latest_recommendation_observation,
    recent_bid_action,
    search_bid_action_count_since,
    start_recommendation_observation,
    update_recommendation_observation,
)

METRIC_KEYS = ("views", "clicks", "atbs", "orders", "shks", "spend")


def _parse_observation_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _align_observation_time(value: datetime | None, now: datetime) -> datetime | None:
    if value is None or value.tzinfo is not None or now.tzinfo is None:
        return value
    return value.replace(tzinfo=now.tzinfo)


def sweep_expired_recommendation_observations(
    db: sqlite3.Connection,
    rules: dict[str, Any],
    now: datetime,
    *,
    valid_scopes: set[tuple[int, int]] | None = None,
    inspected_campaign_ids: set[int] | None = None,
) -> list[int]:
    """Idempotently close expired test observations that cannot be evaluated.

    This is deliberately local-only: it scans persisted observations even when
    no active campaign context exists and changes only their terminal state.
    ``valid_scopes`` is populated by the bid service after its current campaign
    status read. A campaign outside ``inspected_campaign_ids`` is not treated
    as unavailable merely because this invocation filtered it out.
    """

    max_total_hours = float(rules["recommendation_observation_max_total_hours"])
    closed: list[int] = []
    for observation in active_recommendation_observations(db):
        if str(observation["mode"]) != "test":
            continue
        started_at = _align_observation_time(_parse_observation_time(observation["started_at"]), now)
        next_evaluation_at = _align_observation_time(
            _parse_observation_time(observation["next_evaluation_at"]), now
        )
        elapsed_hours = (
            (now - started_at).total_seconds() / 3600
            if started_at is not None
            else max_total_hours
        )
        scope = (int(observation["campaign_id"]), int(observation["nm_id"]))
        max_duration_expired = elapsed_hours >= max_total_hours
        next_evaluation_expired = next_evaluation_at is not None and next_evaluation_at <= now
        inspected = inspected_campaign_ids is not None and scope[0] in inspected_campaign_ids
        cannot_continue = inspected and valid_scopes is not None and scope not in valid_scopes
        if not max_duration_expired and not (next_evaluation_expired and cannot_continue):
            continue
        if complete_expired_recommendation_observation(
            db,
            int(observation["id"]),
            completed_at=now,
            decision="inconclusive_hold",
            reason="inactive_campaign_observation_expired",
        ):
            closed.append(int(observation["id"]))
    return closed


def _metrics(value: Any) -> dict[str, float]:
    source = value if isinstance(value, dict) else {}
    return {key: max(0.0, float(source.get(key) or 0)) for key in METRIC_KEYS}


def _subtract(current: dict[str, float], baseline: dict[str, float]) -> dict[str, float]:
    return {key: max(0.0, current[key] - baseline[key]) for key in METRIC_KEYS}


def _rate(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator > 0 else 0.0


def _relative(current: float, baseline: float) -> float | None:
    if baseline <= 0:
        return None
    return current / baseline


def _recent_day_count(recent: dict[str, Any]) -> int:
    try:
        start = datetime.fromisoformat(str(recent["from"])).date()
        end = datetime.fromisoformat(str(recent["to"])).date()
        return max(1, (end - start).days + 1)
    except (KeyError, TypeError, ValueError):
        return 7


def observation_window_key(observation: sqlite3.Row, now: datetime) -> tuple[str, str]:
    started_at = datetime.fromisoformat(str(observation["started_at"]))
    return started_at.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d")


def observation_baseline(plan: RecommendationPlan, now: datetime) -> dict[str, Any]:
    source = plan.stats.get("observation_source") or {}
    return {
        "source_from": source.get("from") or now.strftime("%Y-%m-%d"),
        "source_collected_at": now.isoformat(timespec="seconds"),
        "window_metrics": _metrics(source.get("metrics")),
        "recent": plan.stats.get("recent") or {},
        "stats_split": plan.stats.get("stats_split", "not_validated"),
    }


def start_observation_after_write(
    db: sqlite3.Connection,
    *,
    action_id: int,
    plan: RecommendationPlan,
    rules: dict[str, Any],
    now: datetime,
) -> int:
    active = active_recommendation_observation(db, plan.campaign_id, plan.nm_id)
    is_rollback = "recommendation_observation_" in plan.reason and "rollback" in plan.reason
    if active is not None:
        complete_recommendation_observation(
            db,
            int(active["id"]),
            completed_at=now,
            latest_stats=plan.stats.get("observation") or {},
            data_quality=str(active["data_quality"]),
            decision="rolled_back" if is_rollback else "superseded",
            reason=plan.reason,
        )

    checkpoint_12 = now + timedelta(hours=float(rules["recommendation_observation_checkpoint_12_hours"]))
    checkpoint_24 = now + timedelta(hours=float(rules["recommendation_observation_checkpoint_24_hours"]))
    return start_recommendation_observation(
        db,
        action_id=action_id,
        campaign_id=plan.campaign_id,
        nm_id=plan.nm_id,
        mode="stabilization" if is_rollback else "test",
        started_at=now,
        checkpoint_12_at=checkpoint_12,
        checkpoint_24_at=checkpoint_24,
        previous_bid=float(plan.current_bid),
        observed_bid=float(plan.target_bid),
        baseline_stats=observation_baseline(plan, now),
        data_quality="medium",
        reason=plan.reason,
    )


def _hold(
    ctx: CampaignContext,
    reason: str,
    stats: dict[str, Any],
) -> RecommendationPlan:
    return RecommendationPlan(
        ctx.campaign_id,
        ctx.api_name or ctx.configured_name,
        ctx.nm_id,
        ctx.recommendation_bid,
        None,
        None,
        "hold",
        reason,
        stats,
    )


def _rollback(
    ctx: CampaignContext,
    observation: sqlite3.Row,
    reason: str,
    stats: dict[str, Any],
) -> RecommendationPlan:
    target = int(round(float(observation["previous_bid"])))
    current = float(ctx.recommendation_bid or 0)
    if abs(target - current) < 1:
        return _hold(ctx, "recommendation_observation_already_reverted", stats)
    return RecommendationPlan(
        ctx.campaign_id,
        ctx.api_name or ctx.configured_name,
        ctx.nm_id,
        current,
        target,
        target - current,
        "change",
        reason,
        stats,
    )


def _write_guard_reason(
    db: sqlite3.Connection,
    ctx: CampaignContext,
    rules: dict[str, Any],
    now: datetime,
    day: str,
) -> str | None:
    daily_limit = int(rules["recommendation_daily_change_limit"])
    if daily_limit <= 0:
        return "recommendation_observation_rollback_disabled"
    if daily_bid_action_count(
        db,
        RECOMMENDATION_RULE_NAME,
        day,
        ctx.campaign_id,
        ctx.nm_id,
        "recommendations",
        None,
    ) >= daily_limit:
        return "recommendation_observation_rollback_daily_limit"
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
        return "recommendation_observation_rollback_cooldown"
    return None


def _evaluation_stats(
    db: sqlite3.Connection,
    ctx: CampaignContext,
    rules: dict[str, Any],
    observation: sqlite3.Row,
    now: datetime,
    current_window_metrics: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    started_at = datetime.fromisoformat(str(observation["started_at"]))
    baseline = json.loads(str(observation["baseline_stats_json"]))
    baseline_window = _metrics(baseline.get("window_metrics"))
    current_window = _metrics(current_window_metrics)
    post = _subtract(current_window, baseline_window)
    recent = baseline.get("recent") or {}
    recent_metrics = _metrics(recent.get("metrics"))
    elapsed_hours = max(0.01, (now - started_at).total_seconds() / 3600)
    recent_days = _recent_day_count(recent)
    expected = {
        key: recent_metrics[key] / recent_days / 24 * elapsed_hours
        for key in METRIC_KEYS
    }
    search_actions = search_bid_action_count_since(db, ctx.campaign_id, ctx.nm_id, started_at)

    baseline_ctr = _rate(recent_metrics["clicks"], recent_metrics["views"])
    post_ctr = _rate(post["clicks"], post["views"])
    baseline_cpc = _rate(recent_metrics["spend"], recent_metrics["clicks"])
    post_cpc = _rate(post["spend"], post["clicks"])
    baseline_atb_rate = _rate(recent_metrics["atbs"], recent_metrics["clicks"])
    post_atb_rate = _rate(post["atbs"], post["clicks"])
    baseline_order_rate = _rate(recent_metrics["orders"], recent_metrics["clicks"])
    post_order_rate = _rate(post["orders"], post["clicks"])

    if ctx.status != STATUS_ACTIVE:
        quality = "low"
        quality_reason = "campaign_not_active"
    elif search_actions > int(rules["recommendation_observation_max_search_actions"]):
        quality = "low"
        quality_reason = "search_changes_confounded"
    else:
        quality = "medium"
        quality_reason = "campaign_stats_not_placement_split"

    evaluation = {
        "elapsed_hours": round(elapsed_hours, 2),
        "post_change": post,
        "expected_from_recent_baseline": expected,
        "rates": {
            "baseline_ctr": baseline_ctr,
            "post_ctr": post_ctr,
            "ctr_ratio": _relative(post_ctr, baseline_ctr),
            "baseline_cpc": baseline_cpc,
            "post_cpc": post_cpc,
            "cpc_ratio": _relative(post_cpc, baseline_cpc),
            "baseline_atb_rate": baseline_atb_rate,
            "post_atb_rate": post_atb_rate,
            "atb_rate_ratio": _relative(post_atb_rate, baseline_atb_rate),
            "baseline_order_rate": baseline_order_rate,
            "post_order_rate": post_order_rate,
            "order_rate_ratio": _relative(post_order_rate, baseline_order_rate),
            "traffic_ratio": _relative(post["views"], expected["views"]),
            "spend_ratio": _relative(post["spend"], expected["spend"]),
        },
        "search_action_count": search_actions,
        "data_quality": quality,
        "data_quality_reason": quality_reason,
        "stats_split": "not_validated",
    }
    return evaluation, quality


def _severe_deterioration(evaluation: dict[str, Any], rules: dict[str, Any]) -> bool:
    post = evaluation["post_change"]
    rates = evaluation["rates"]
    spend_ratio = rates.get("spend_ratio")
    ctr_ratio = rates.get("ctr_ratio")
    cpc_ratio = rates.get("cpc_ratio")
    no_conversion = post["atbs"] <= 0 and post["orders"] <= 0
    enough_spend = post["spend"] >= float(rules["recommendation_observation_severe_min_spend"])
    wasted_clicks = (
        post["clicks"] >= int(rules["recommendation_observation_min_clicks_12h"])
        and no_conversion
        and enough_spend
        and spend_ratio is not None
        and spend_ratio >= float(rules["recommendation_observation_severe_spend_ratio"])
    )
    ctr_collapse = (
        post["views"] >= int(rules["recommendation_observation_min_views_12h"])
        and ctr_ratio is not None
        and ctr_ratio <= float(rules["recommendation_observation_ctr_floor_ratio"])
    )
    cost_spike = (
        no_conversion
        and enough_spend
        and cpc_ratio is not None
        and cpc_ratio >= float(rules["recommendation_observation_cost_ratio"])
        and spend_ratio is not None
        and spend_ratio >= float(rules["recommendation_observation_severe_spend_ratio"])
    )
    return wasted_clicks or ctr_collapse or cost_spike


def _complete_inconclusive(
    db: sqlite3.Connection,
    ctx: CampaignContext,
    observation: sqlite3.Row,
    now: datetime,
    evaluation: dict[str, Any],
    quality: str,
    stats: dict[str, Any],
) -> RecommendationPlan:
    reason = "recommendation_observation_max_duration_inconclusive"
    complete_recommendation_observation(
        db,
        int(observation["id"]),
        completed_at=now,
        latest_stats=evaluation,
        data_quality=quality,
        decision="inconclusive_hold",
        reason=reason,
    )
    return _hold(ctx, reason, stats)


def inconclusive_retest_block_reason(
    db: sqlite3.Connection,
    ctx: CampaignContext,
    rules: dict[str, Any],
    now: datetime,
) -> str | None:
    latest = latest_recommendation_observation(db, ctx.campaign_id, ctx.nm_id)
    if latest is None or str(latest["reason"] or "") != "recommendation_observation_max_duration_inconclusive":
        return None
    completed_at_raw = str(latest["completed_at"] or "")
    if not completed_at_raw:
        return "recommendation_observation_inconclusive_retest_cooldown"
    completed_at = datetime.fromisoformat(completed_at_raw)
    recovered = (
        str(latest["data_quality"] or "") == "low"
        and ctx.status == STATUS_ACTIVE
        and search_bid_action_count_since(db, ctx.campaign_id, ctx.nm_id, completed_at)
        <= int(rules["recommendation_observation_max_search_actions"])
    )
    if recovered:
        return None
    cooldown = timedelta(hours=float(rules["recommendation_observation_retest_cooldown_hours"]))
    if now - completed_at < cooldown:
        return "recommendation_observation_inconclusive_retest_cooldown"
    return None


def recommendation_observation_plan(
    ctx: CampaignContext,
    rules: dict[str, Any],
    db: sqlite3.Connection,
    observation: sqlite3.Row,
    now: datetime,
    day: str,
    current_window_metrics: dict[str, Any],
    stats: dict[str, Any],
) -> RecommendationPlan:
    started_at = datetime.fromisoformat(str(observation["started_at"]))
    checkpoint_12 = datetime.fromisoformat(str(observation["checkpoint_12_at"]))
    checkpoint_24 = datetime.fromisoformat(str(observation["checkpoint_24_at"]))
    evaluation, quality = _evaluation_stats(db, ctx, rules, observation, now, current_window_metrics)
    stats["observation"] = evaluation

    if ctx.recommendation_bid is None or abs(float(ctx.recommendation_bid) - float(observation["observed_bid"])) >= 1:
        complete_recommendation_observation(
            db,
            int(observation["id"]),
            completed_at=now,
            latest_stats=evaluation,
            data_quality=quality,
            decision="external_bid_change",
            reason="recommendation_observation_external_bid_change",
        )
        return _hold(ctx, "recommendation_observation_external_bid_change", stats)

    max_total_hours = float(rules["recommendation_observation_max_total_hours"])
    max_extensions = int(rules["recommendation_observation_max_extensions"])
    elapsed_total_hours = max(0.0, (now - started_at).total_seconds() / 3600)
    if str(observation["mode"]) == "test" and elapsed_total_hours >= max_total_hours:
        return _complete_inconclusive(db, ctx, observation, now, evaluation, quality, stats)

    if now < checkpoint_12:
        update_recommendation_observation(
            db,
            int(observation["id"]),
            latest_stats=evaluation,
            data_quality=quality,
            decision="locked",
            reason="recommendation_observation_locked_before_12h",
        )
        return _hold(ctx, "recommendation_observation_locked_before_12h", stats)

    if observation["checkpoint_12_checked_at"] is None:
        severe = quality != "low" and str(observation["mode"]) == "test" and _severe_deterioration(evaluation, rules)
        update_recommendation_observation(
            db,
            int(observation["id"]),
            latest_stats=evaluation,
            data_quality=quality,
            decision="rollback_pending" if severe else "observing_to_24h",
            reason=(
                "recommendation_observation_12h_severe_rollback"
                if severe
                else "recommendation_observation_12h_continue"
            ),
            checkpoint_12_checked_at=now,
        )
        if severe:
            guard = _write_guard_reason(db, ctx, rules, now, day)
            if guard:
                return _hold(ctx, guard, stats)
            return _rollback(ctx, observation, "recommendation_observation_12h_severe_rollback", stats)

    if str(observation["decision"]) == "rollback_pending":
        guard = _write_guard_reason(db, ctx, rules, now, day)
        if guard:
            return _hold(ctx, guard, stats)
        pending_reason = str(observation["reason"] or "recommendation_observation_24h_rollback")
        return _rollback(ctx, observation, pending_reason, stats)

    if now < checkpoint_24:
        extension_count = int(observation["extension_count"] or 0)
        if extension_count >= 2:
            reason = "recommendation_observation_extended_to_72h"
        elif extension_count == 1:
            reason = "recommendation_observation_extended_to_48h"
        else:
            reason = "recommendation_observation_locked_until_24h"
        return _hold(ctx, reason, stats)

    if str(observation["mode"]) == "stabilization":
        complete_recommendation_observation(
            db,
            int(observation["id"]),
            completed_at=now,
            latest_stats=evaluation,
            data_quality=quality,
            decision="stabilized",
            reason="recommendation_observation_24h_stabilized",
        )
        return _hold(ctx, "recommendation_observation_24h_stabilized", stats)

    post = evaluation["post_change"]
    enough_sample = (
        (
            post["views"] >= int(rules["recommendation_observation_min_views_24h"])
            and post["clicks"] >= int(rules["recommendation_observation_min_clicks_24h"])
        )
        or post["atbs"] >= int(rules["recommendation_observation_min_atbs_24h"])
        or post["orders"] >= 1
    )
    if quality == "low" or not enough_sample:
        extension_count = int(observation["extension_count"] or 0)
        if extension_count >= max_extensions:
            return _complete_inconclusive(db, ctx, observation, now, evaluation, quality, stats)
        extension_number = extension_count + 1
        target_hour = min(24 * (extension_number + 1), int(max_total_hours))
        next_checkpoint = started_at + timedelta(hours=target_hour)
        reason = f"recommendation_observation_extended_to_{target_hour}h"
        extend_recommendation_observation(
            db,
            int(observation["id"]),
            checkpoint_24_at=next_checkpoint,
            latest_stats=evaluation,
            data_quality=quality,
            reason=reason,
        )
        return _hold(ctx, reason, stats)

    rates = evaluation["rates"]
    traffic_ratio = rates.get("traffic_ratio")
    spend_ratio = rates.get("spend_ratio")
    ctr_ratio = rates.get("ctr_ratio")
    atb_ratio = rates.get("atb_rate_ratio")
    order_ratio = rates.get("order_rate_ratio")
    direction = int(observation["direction"])
    retention = float(rules["recommendation_observation_retention_ratio"])

    should_rollback = False
    keep_effective = False
    if direction > 0:
        should_rollback = _severe_deterioration(evaluation, rules) or (
            traffic_ratio is not None
            and traffic_ratio < float(rules["recommendation_observation_no_traffic_ratio"])
            and spend_ratio is not None
            and spend_ratio >= 1.0
        )
        keep_effective = (
            traffic_ratio is not None
            and traffic_ratio >= float(rules["recommendation_observation_traffic_gain_ratio"])
            and (ctr_ratio is None or ctr_ratio >= retention)
            and (
                post["orders"] >= 1
                or post["atbs"] >= int(rules["recommendation_observation_min_atbs_24h"])
                or atb_ratio is None
                or atb_ratio >= retention
            )
        )
    else:
        conversion_lost = (
            (atb_ratio is not None and atb_ratio < retention)
            or (order_ratio is not None and order_ratio < retention)
        )
        should_rollback = (
            traffic_ratio is not None
            and traffic_ratio <= float(rules["recommendation_observation_traffic_loss_ratio"])
            and conversion_lost
        )
        keep_effective = (
            spend_ratio is not None
            and spend_ratio <= float(rules["recommendation_observation_spend_saving_ratio"])
            and traffic_ratio is not None
            and traffic_ratio >= retention
            and not conversion_lost
        )

    if should_rollback:
        update_recommendation_observation(
            db,
            int(observation["id"]),
            latest_stats=evaluation,
            data_quality=quality,
            decision="rollback_pending",
            reason="recommendation_observation_24h_rollback",
        )
        guard = _write_guard_reason(db, ctx, rules, now, day)
        if guard:
            return _hold(ctx, guard, stats)
        return _rollback(ctx, observation, "recommendation_observation_24h_rollback", stats)

    if keep_effective:
        complete_recommendation_observation(
            db,
            int(observation["id"]),
            completed_at=now,
            latest_stats=evaluation,
            data_quality=quality,
            decision="keep_effective",
            reason="recommendation_observation_24h_keep_effective",
        )
        return _hold(ctx, "recommendation_observation_24h_keep_effective", stats)

    extension_count = int(observation["extension_count"] or 0)
    if extension_count >= max_extensions:
        return _complete_inconclusive(db, ctx, observation, now, evaluation, quality, stats)
    extension_number = extension_count + 1
    target_hour = min(24 * (extension_number + 1), int(max_total_hours))
    next_checkpoint = started_at + timedelta(hours=target_hour)
    extension_reason = f"recommendation_observation_extended_to_{target_hour}h"
    extend_recommendation_observation(
        db,
        int(observation["id"]),
        checkpoint_24_at=next_checkpoint,
        latest_stats=evaluation,
        data_quality=quality,
        reason=extension_reason,
    )
    return _hold(ctx, extension_reason, stats)


__all__ = [
    "observation_window_key",
    "observation_baseline",
    "start_observation_after_write",
    "recommendation_observation_plan",
    "inconclusive_retest_block_reason",
]
