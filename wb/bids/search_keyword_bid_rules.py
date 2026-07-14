"""Search keyword bid rules."""

from datetime import datetime, timedelta
import json
import re
import sqlite3
from typing import Any

from wb.bids.bid_api import (
    collect_keyword_stats,
    get_bid_recommendations,
    get_keyword_bids,
    get_normquery_list,
)
from wb.bids.bid_models import (
    CampaignContext,
    KeywordPlan,
    SEARCH_RULE_NAME,
    bid_buffer,
    bid_daypart,
    ceil_to_5,
    div,
    normalized,
    pct,
    percentile,
    rub_from_kopecks,
)
from wb.storage.bid_sqlite_store import (
    daily_bid_action_count,
    keyword_bid_check_at,
    last_keyword_bid_action,
    log_bid_check,
    recent_bid_action,
)

BAND_RANK = {"R50": 1, "R61": 2, "R76": 3}


def score_keywords(
    active_keywords: set[str],
    full_stats: dict[str, dict[str, float]],
    recent_stats: dict[str, dict[str, float]],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for keyword in active_keywords:
        full = full_stats[keyword]
        recent = recent_stats[keyword]
        row = {
            "keyword": keyword,
            "views": int(full["views"]),
            "clicks": int(full["clicks"]),
            "atbs": int(full["atbs"]),
            "orders": int(full["orders"]),
            "shks": int(full["shks"]),
            "spend": round(float(full["spend"]), 2),
            "ctr": pct(full["clicks"], full["views"]),
            "atb_rate": pct(full["atbs"], full["clicks"]),
            "order_cr": pct(full["orders"], full["clicks"]),
            "cpc": div(full["spend"], full["clicks"]),
            "recent_clicks": int(recent["clicks"]),
            "recent_atbs": int(recent["atbs"]),
            "recent_orders": int(recent["orders"]),
            "recent_spend": round(float(recent["spend"]), 2),
            "recent_atb_rate": pct(recent["atbs"], recent["clicks"]),
        }
        rows.append(row)

    rate_base = [row for row in rows if row["clicks"] >= 10]
    recent_base = [row for row in rows if row["recent_clicks"] >= 5]
    baselines = {
        "ctr": {
            "p25": percentile([row["ctr"] for row in rate_base], 0.25),
            "p75": percentile([row["ctr"] for row in rate_base], 0.75),
        },
        "atb_rate": {
            "p25": percentile([row["atb_rate"] for row in rate_base], 0.25),
            "p50": percentile([row["atb_rate"] for row in rate_base], 0.50),
            "p75": percentile([row["atb_rate"] for row in rate_base], 0.75),
        },
        "order_cr": {
            "p25": percentile([row["order_cr"] for row in rate_base], 0.25),
            "p75": percentile([row["order_cr"] for row in rate_base], 0.75),
        },
        "cpc": {
            "p25": percentile([row["cpc"] for row in rate_base], 0.25),
            "p75": percentile([row["cpc"] for row in rate_base], 0.75),
        },
        "spend_no_order": {
            "p75": percentile([row["spend"] for row in rows if row["orders"] == 0], 0.75),
        },
        "recent_atb_rate": {
            "p25": percentile([row["recent_atb_rate"] for row in recent_base], 0.25),
            "p75": percentile([row["recent_atb_rate"] for row in recent_base], 0.75),
        },
    }

    scored: dict[str, dict[str, Any]] = {}
    for row in rows:
        click_score = normalized(min(row["clicks"], 200), 10, 100)
        ctr_score = normalized(row["ctr"], baselines["ctr"]["p25"], baselines["ctr"]["p75"])
        atb_score = normalized(row["atb_rate"], baselines["atb_rate"]["p25"], baselines["atb_rate"]["p75"])
        order_score = normalized(row["order_cr"], baselines["order_cr"]["p25"], baselines["order_cr"]["p75"])
        cpc_score = normalized(row["cpc"], baselines["cpc"]["p25"], baselines["cpc"]["p75"], reverse=True)
        recent_score = normalized(
            row["recent_atb_rate"],
            baselines["recent_atb_rate"]["p25"],
            baselines["recent_atb_rate"]["p75"],
        )
        base_score = (
            0.10 * click_score
            + 0.15 * ctr_score
            + 0.25 * atb_score
            + 0.35 * order_score
            + 0.10 * cpc_score
            + 0.05 * recent_score
        )
        reliability = min(1.0, max(0.25, row["clicks"] / 30))
        bonus = 0.0
        if row["orders"] > 0:
            bonus += min(12.0, row["orders"] * 2.5)
        if row["recent_orders"] > 0:
            bonus += min(8.0, row["recent_orders"] * 3)
        no_order_p75 = baselines["spend_no_order"]["p75"]
        if row["orders"] == 0 and row["atbs"] == 0 and no_order_p75 is not None and row["spend"] >= no_order_p75:
            bonus -= 18
        if row["orders"] == 0 and row["recent_clicks"] >= 20 and row["recent_atbs"] == 0:
            bonus -= 12
        final_score = max(0.0, min(100.0, base_score * reliability + 50 * (1 - reliability) + bonus))
        if final_score >= 75:
            grade = "A"
        elif final_score >= 60:
            grade = "B"
        elif final_score >= 45:
            grade = "C"
        elif final_score >= 30:
            grade = "D"
        else:
            grade = "E"
        scored[row["keyword"]] = {**row, "score": round(final_score, 1), "grade": grade}

    return scored, baselines


def rec_value(rec: dict[str, Any], key: str) -> float | None:
    return rub_from_kopecks((rec.get(key) or {}).get("bidKopecks"))


def base_recommendations(base: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    competitive = rub_from_kopecks((base.get("competitiveBid") or {}).get("bidKopecks"))
    leader = rub_from_kopecks((base.get("leadersBid") or {}).get("bidKopecks"))
    top2 = rub_from_kopecks((base.get("top2") or {}).get("bidKopecks"))
    return competitive, leader, top2


def target_from_recommendation(value: float | None, rules: dict[str, Any]) -> tuple[int | None, list[str]]:
    if value is None:
        return None, []
    reason: list[str] = []
    buffer = bid_buffer(value) or 0
    target = ceil_to_5(value + buffer)
    if target < int(rules["keyword_min_bid"]):
        target = int(rules["keyword_min_bid"])
        reason.append("min_bid_floor")
    reason.append("direct_recommendation")
    return int(target), reason


def capped_band(band: str | None, max_band: str | None) -> str | None:
    if band not in BAND_RANK or max_band not in BAND_RANK:
        return band
    if BAND_RANK[band] > BAND_RANK[max_band]:
        return max_band
    return band


def apply_daypart_band_limit(
    grade: str,
    band: str | None,
    rules: dict[str, Any],
    now: datetime | None,
) -> tuple[str | None, list[str], dict[str, Any]]:
    daypart = bid_daypart(now, rules)
    period = daypart.get("period")
    if not daypart.get("enabled") or band not in BAND_RANK:
        return band, [], daypart

    if period == "low_traffic":
        max_band = str(rules["dayparting_low_traffic_search_max_band"])
        limited = capped_band(band, max_band)
        if limited != band:
            return limited, [f"daypart_low_traffic_cap_{band}_to_{limited}"], daypart
    elif period == "transition" and grade == "B":
        max_band = str(rules["dayparting_transition_b_max_band"])
        limited = capped_band(band, max_band)
        if limited != band:
            return limited, [f"daypart_transition_B_cap_{band}_to_{limited}"], daypart

    return band, [], daypart


def grade_target(
    score_row: dict[str, Any],
    rec: dict[str, Any],
    base: dict[str, Any],
    current_bid: float | None,
    rules: dict[str, Any],
    now: datetime | None = None,
) -> tuple[int | None, dict[str, Any]]:
    r50 = rec_value(rec, "reachMin")
    r61 = rec_value(rec, "reachMedium")
    r76 = rec_value(rec, "reachMax")
    search_competitive, search_leader, search_top2 = base_recommendations(base)
    grade = score_row["grade"]
    base_value: float | None = None
    band = None
    reason = []

    if grade == "A":
        base_value = r76
        band = "R76"
        reason.append("A_core")
        if base_value is None and score_row["recent_orders"] > 0:
            base_value = search_leader
            band = "search_leader"
            reason.append("fallback_search_leader")
    elif grade == "B":
        has_order_proof = score_row["recent_orders"] > 0 or score_row["orders"] >= 3
        strong_b = (
            score_row["score"] >= float(rules["keyword_b_r76_min_score"])
            and has_order_proof
        )
        if strong_b:
            base_value = r76
            band = "R76"
            reason.append("B_strong")
        else:
            base_value = r61
            band = "R61"
            reason.append("B_keep")
        if base_value is None:
            base_value = search_leader if strong_b and search_leader is not None else search_competitive
            band = "search_fallback"
            reason.append("fallback_search_level")
    elif grade == "C":
        cart_signal = score_row["atbs"] >= 3 or score_row["recent_atbs"] >= 1
        if score_row["score"] >= float(rules["keyword_c_r61_min_score"]) and cart_signal:
            base_value = r61
            band = "R61"
            reason.append("C_observe_cart_add")
        else:
            base_value = r50
            band = "R50"
            reason.append("C_observe")
        if base_value is None:
            base_value = search_competitive
            band = "search_competitive"
            reason.append("fallback_search_competitive")
    else:
        base_value = r50
        band = "R50"
        reason.append(f"{grade}_low_coverage")
        if base_value is None:
            base_value = float(rules["keyword_min_bid"])
            band = "min_bid"
            reason.append("fallback_min_bid")

    original_band = band
    limited_band, daypart_reason, daypart = apply_daypart_band_limit(grade, band, rules, now)
    if limited_band != band:
        base_value = {"R50": r50, "R61": r61, "R76": r76}.get(limited_band)
        band = limited_band
        reason.extend(daypart_reason)
        if base_value is None:
            base_value = search_competitive
            band = "search_competitive"
            reason.append(f"fallback_after_daypart_{limited_band}_missing")

    if base_value is None:
        return None, {
            "r50": r50,
            "r61": r61,
            "r76": r76,
            "search_competitive": search_competitive,
            "search_leader": search_leader,
            "search_top2": search_top2,
            "band": band,
            "daypart": daypart,
            "pre_daypart_band": original_band,
            "reason": "|".join(reason + ["missing_target"]),
        }

    target, target_reason = target_from_recommendation(base_value, rules)
    reason.extend(target_reason)

    return int(target), {
        "r50": r50,
        "r61": r61,
        "r76": r76,
        "search_competitive": search_competitive,
        "search_leader": search_leader,
        "search_top2": search_top2,
        "band": band,
        "daypart": daypart,
        "pre_daypart_band": original_band,
        "reason": "|".join(reason),
    }


def should_disable_keyword(score_row: dict[str, Any], rules: dict[str, Any]) -> bool:
    if not bool(rules.get("keyword_disable_enabled", False)):
        return False
    return (
        score_row["grade"] == "E"
        and score_row["views"] >= int(rules["keyword_disable_min_views"])
        and score_row["clicks"] >= int(rules["keyword_disable_min_clicks"])
        and score_row["atbs"] == 0
        and score_row["orders"] == 0
        and score_row["recent_atbs"] == 0
        and score_row["recent_orders"] == 0
    )


def normalize_keyword_for_match(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def phrase_matches_keyword(keyword: str, phrase: str) -> bool:
    normalized_keyword = normalize_keyword_for_match(keyword)
    normalized_phrase = normalize_keyword_for_match(phrase)
    if not normalized_keyword or not normalized_phrase:
        return False
    if normalized_keyword == normalized_phrase:
        return True
    return re.search(rf"(?<!\w){re.escape(normalized_phrase)}(?!\w)", normalized_keyword) is not None


def semantic_mismatch_phrase(keyword: str, rules: dict[str, Any]) -> str | None:
    if not bool(rules.get("keyword_disable_enabled", False)):
        return None
    if not bool(rules.get("keyword_semantic_mismatch_disable_enabled", False)):
        return None
    phrases = rules.get("keyword_semantic_mismatch_phrases") or []
    if not isinstance(phrases, list):
        return None
    for phrase in phrases:
        if isinstance(phrase, str) and phrase_matches_keyword(keyword, phrase):
            return normalize_keyword_for_match(phrase)
    return None


def row_value(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def parse_json_object(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        payload = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def metrics_from_check(row: Any) -> dict[str, Any]:
    payload = parse_json_object(row_value(row, "stats_json"))
    metrics = payload.get("metrics") or {}
    return metrics if isinstance(metrics, dict) else {}


def target_band_from_check(row: Any) -> str | None:
    payload = parse_json_object(row_value(row, "stats_json"))
    band = payload.get("target_band")
    return str(band) if band else None


def metric_number(metrics: dict[str, Any], key: str) -> float:
    value = metrics.get(key)
    return float(value) if isinstance(value, (int, float)) else 0.0


def metric_delta(current: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    clicks = max(0.0, metric_number(current, "clicks") - metric_number(before, "clicks"))
    views = max(0.0, metric_number(current, "views") - metric_number(before, "views"))
    atbs = max(0.0, metric_number(current, "atbs") - metric_number(before, "atbs"))
    orders = max(0.0, metric_number(current, "orders") - metric_number(before, "orders"))
    shks = max(0.0, metric_number(current, "shks") - metric_number(before, "shks"))
    spend = max(0.0, metric_number(current, "spend") - metric_number(before, "spend"))
    return {
        "views": int(views),
        "clicks": int(clicks),
        "atbs": int(atbs),
        "orders": int(orders),
        "shks": int(shks),
        "spend": round(spend, 2),
        "ctr": pct(clicks, views),
        "atb_rate": pct(atbs, clicks),
        "order_cr": pct(orders, clicks),
        "cpc": div(spend, clicks),
    }


def parse_action_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def score_bid_effect(post_metrics: dict[str, Any], action_metrics: dict[str, Any]) -> float:
    clicks = metric_number(post_metrics, "clicks")
    atbs = metric_number(post_metrics, "atbs")
    orders = metric_number(post_metrics, "orders")
    cpc = post_metrics.get("cpc")
    base_cpc = action_metrics.get("cpc")
    score = 50.0
    score += min(35.0, orders * 18)
    score += min(25.0, atbs * 6)
    if clicks >= 10 and orders == 0:
        score -= 15
    if clicks >= 10 and atbs == 0:
        score -= 20
    base_order_cr = metric_number(action_metrics, "order_cr")
    base_atb_rate = metric_number(action_metrics, "atb_rate")
    if clicks >= 10 and orders == 0 and base_order_cr >= 2:
        score -= 10
    if clicks >= 10 and base_atb_rate > 0 and metric_number(post_metrics, "atb_rate") < base_atb_rate * 0.5:
        score -= 10
    if (
        isinstance(cpc, (int, float))
        and isinstance(base_cpc, (int, float))
        and base_cpc > 0
        and cpc > base_cpc * 1.3
        and orders == 0
    ):
        score -= 10
    return round(max(0.0, min(100.0, score)), 1)


def observation_thresholds(rules: dict[str, Any]) -> dict[str, float | int]:
    min_hours = float(rules.get("keyword_effect_min_observation_hours", 6))
    formal_hours = float(rules.get("keyword_effect_formal_hours", 12))
    max_hours = float(rules.get("keyword_effect_max_observation_hours", rules.get("keyword_effect_min_hours", 24)))
    min_hours = max(0.0, min_hours)
    formal_hours = max(min_hours, formal_hours)
    max_hours = max(formal_hours, max_hours)
    return {
        "min_hours": min_hours,
        "formal_hours": formal_hours,
        "max_hours": max_hours,
        "min_clicks": int(rules["keyword_effect_min_clicks"]),
        "strong_clicks": int(rules.get("keyword_effect_strong_clicks", 20)),
    }


def observation_phase(hours_since: float, thresholds: dict[str, float | int]) -> str:
    if hours_since < float(thresholds["min_hours"]):
        return "0_6h"
    if hours_since < float(thresholds["formal_hours"]):
        return "6_12h"
    if hours_since < float(thresholds["max_hours"]):
        return "12_24h"
    return "24h_plus"


def early_adjustment_allowed(
    current_bid: float | None,
    delta: float | None,
    grade: str | None,
    rules: dict[str, Any],
    phase: str | None = None,
) -> bool:
    if current_bid is None or delta is None:
        return False
    if phase == "0_6h":
        early_delta = float(
            rules.get(
                "keyword_early_adjustment_initial_min_delta",
                rules["keyword_early_adjustment_min_delta"],
            )
        )
        early_pct = float(
            rules.get(
                "keyword_early_adjustment_initial_min_pct",
                rules["keyword_early_adjustment_min_pct"],
            )
        ) / 100
    else:
        early_delta = float(rules["keyword_early_adjustment_min_delta"])
        early_pct = float(rules["keyword_early_adjustment_min_pct"]) / 100
    if abs(delta) < early_delta or abs(delta) / max(current_bid, 1) < early_pct:
        return False
    return (grade in {"A", "B"} and delta > 0) or (grade in {"D", "E"} and delta < 0)


def effect_has_strong_signal(post_metrics: dict[str, Any], thresholds: dict[str, float | int]) -> bool:
    return (
        post_metrics["orders"] > 0
        or post_metrics["clicks"] >= int(thresholds["strong_clicks"])
    )


def assess_bid_effect(
    last_action: Any,
    action_metrics: dict[str, Any],
    action_band: str | None,
    current_metrics: dict[str, Any],
    grade: str,
    current_target_band: str | None,
    current_bid: float | None,
    target_bid: int | None,
    rules: dict[str, Any],
    now: datetime,
) -> dict[str, Any]:
    if not bool(rules.get("keyword_effect_enabled", False)):
        return {"status": "disabled"}
    if last_action is None:
        return {"status": "no_action_history"}

    action_time = parse_action_time(row_value(last_action, "checked_at"))
    if action_time is None:
        return {"status": "missing_action_time"}
    if action_time.tzinfo is None and now.tzinfo is not None:
        action_time = action_time.replace(tzinfo=now.tzinfo)
    hours_since = max(0.0, (now - action_time).total_seconds() / 3600)
    action_message = parse_json_object(row_value(last_action, "message"))
    action_reason = str(action_message.get("reason") or "")
    if (
        "effect_downshift" in action_reason
        and current_bid is not None
        and target_bid is not None
        and target_bid > current_bid
        and hours_since < float(rules["keyword_effect_lockout_hours"])
    ):
        return {
            "status": "lockout",
            "hours_since_action": round(hours_since, 2),
            "target_band_override": "current",
            "reason": "effect_lockout_after_downshift",
            "last_action_id": row_value(last_action, "id"),
            "last_action_reason": action_reason,
        }

    if not action_metrics:
        return {
            "status": "missing_action_snapshot",
            "hours_since_action": round(hours_since, 2),
            "last_action_id": row_value(last_action, "id"),
        }

    action_band = str(action_message.get("target_band") or action_band or current_target_band or "")
    post_metrics = metric_delta(current_metrics, action_metrics)
    effect_score = score_bid_effect(post_metrics, action_metrics)
    thresholds = observation_thresholds(rules)
    phase = observation_phase(hours_since, thresholds)
    strong_signal = effect_has_strong_signal(post_metrics, thresholds)
    result: dict[str, Any] = {
        "status": "observing",
        "score": effect_score,
        "hours_since_action": round(hours_since, 2),
        "observation_phase": phase,
        "lock_active": False,
        "strong_signal": strong_signal,
        "last_action_id": row_value(last_action, "id"),
        "last_action_at": row_value(last_action, "checked_at"),
        "last_previous_bid": row_value(last_action, "previous_bid"),
        "last_new_bid": row_value(last_action, "new_bid"),
        "last_action_band": action_band or None,
        "current_target_band": current_target_band,
        "post_metrics": post_metrics,
    }
    if hours_since < float(thresholds["min_hours"]):
        result["status"] = "pending_window"
        result["lock_active"] = True
        result["reason"] = "effect_observation_0_6h"
        return result
    if hours_since < float(thresholds["formal_hours"]) and not strong_signal:
        result["status"] = "pending_window"
        result["lock_active"] = True
        result["reason"] = "effect_observation_6_12h"
        return result
    if (
        hours_since < float(thresholds["max_hours"])
        and post_metrics["clicks"] < int(thresholds["min_clicks"])
        and not strong_signal
    ):
        result["status"] = "pending_window"
        result["lock_active"] = True
        result["reason"] = "effect_observation_12_24h"
        return result
    if post_metrics["clicks"] < int(thresholds["min_clicks"]) and not strong_signal:
        result["status"] = "low_sample"
        result["reason"] = "effect_low_sample_release"
        return result

    grade = grade or ""
    poor_r76 = effect_score < 40 or (post_metrics["orders"] == 0 and post_metrics["atbs"] <= 1)
    poor_no_order = effect_score < 45 or post_metrics["orders"] == 0
    poor_no_cart = effect_score < 40 or (post_metrics["orders"] == 0 and post_metrics["atbs"] == 0)
    if grade == "A" and action_band == "R76" and post_metrics["clicks"] >= int(rules["keyword_effect_a_r76_min_clicks"]) and poor_r76:
        result.update({"status": "downshift", "target_band_override": "R61", "reason": "effect_downshift_A_R76_to_R61"})
    elif grade == "B" and action_band == "R76" and post_metrics["clicks"] >= int(rules["keyword_effect_b_r76_min_clicks"]) and poor_no_order:
        result.update({"status": "downshift", "target_band_override": "R61", "reason": "effect_downshift_B_R76_to_R61"})
    elif grade == "C" and action_band == "R61" and post_metrics["clicks"] >= int(rules["keyword_effect_c_r61_min_clicks"]) and poor_no_cart:
        result.update({"status": "downshift", "target_band_override": "R50", "reason": "effect_downshift_C_R61_to_R50"})
    elif grade == "D" and action_band == "R50" and post_metrics["clicks"] >= int(rules["keyword_effect_d_r50_min_clicks"]) and poor_no_cart:
        result.update({"status": "waste_watch", "reason": "effect_D_R50_waste_watch"})
    elif grade == "E" and poor_no_cart:
        result.update({"status": "disable_watch", "reason": "effect_E_disable_watch"})
    elif effect_score >= 70 or post_metrics["orders"] > 0:
        result.update({"status": "effective", "reason": "effect_positive"})
    else:
        result.update({"status": "neutral", "reason": "effect_neutral"})
    return result


def target_for_band(band: str, meta: dict[str, Any], rules: dict[str, Any]) -> int | None:
    value_by_band = {
        "R50": meta.get("r50"),
        "R61": meta.get("r61"),
        "R76": meta.get("r76"),
    }
    target, _ = target_from_recommendation(value_by_band.get(band), rules)
    return target


def keyword_plans_for_context(
    token: str,
    ctx: CampaignContext,
    rules: dict[str, Any],
    db: sqlite3.Connection,
    now: datetime,
    day: str,
) -> list[KeywordPlan]:
    active, excluded = get_normquery_list(token, ctx.campaign_id, ctx.nm_id)
    keyword_bids = get_keyword_bids(token, ctx.campaign_id, ctx.nm_id)
    recommendations = get_bid_recommendations(token, ctx.campaign_id, ctx.nm_id)
    base = recommendations["base"]
    rec_by_keyword = recommendations["norm_queries"]

    end = now
    max_history_days = int(rules["max_history_days"])
    created_raw = (ctx.advert.get("timestamps") or {}).get("created")
    try:
        created_at = datetime.fromisoformat(created_raw).astimezone(now.tzinfo) if created_raw else now
    except ValueError:
        created_at = now
    start = max(created_at, now - timedelta(days=max_history_days - 1))
    recent_start = now - timedelta(days=int(rules["recent_days"]) - 1)
    full_stats = collect_keyword_stats(token, ctx.campaign_id, ctx.nm_id, active, start, end)
    recent_stats = collect_keyword_stats(token, ctx.campaign_id, ctx.nm_id, active, recent_start, end)
    scored, baselines = score_keywords(active, full_stats, recent_stats)
    atb_median = baselines.get("atb_rate", {}).get("p50")
    for row in scored.values():
        row["campaign_atb_median"] = atb_median

    plans: list[KeywordPlan] = []
    for keyword in sorted(active):
        score_row = scored[keyword]
        bid_row = keyword_bids.get(keyword)
        current_bid = float(bid_row["bid"]) if bid_row and bid_row.get("bid") is not None else ctx.search_bid
        bid_source = "keyword" if bid_row else "search_default"
        target_bid, meta = grade_target(score_row, rec_by_keyword.get(keyword) or {}, base, current_bid, rules, now=now)
        decision = "hold"
        reason = meta["reason"]
        current_metrics = {k: score_row.get(k) for k in [
            "views",
            "clicks",
            "atbs",
            "orders",
            "shks",
            "spend",
            "ctr",
            "atb_rate",
            "order_cr",
            "cpc",
            "recent_clicks",
            "recent_atbs",
            "recent_orders",
            "recent_spend",
        ]}
        last_action = last_keyword_bid_action(db, ctx.campaign_id, ctx.nm_id, keyword)
        action_check = None
        if last_action is not None:
            action_check = keyword_bid_check_at(
                db,
                ctx.campaign_id,
                ctx.nm_id,
                keyword,
                str(row_value(last_action, "checked_at")),
            )
        bid_effect = assess_bid_effect(
            last_action,
            metrics_from_check(action_check),
            target_band_from_check(action_check),
            current_metrics,
            score_row["grade"],
            meta.get("band"),
            current_bid,
            target_bid,
            rules,
            now,
        )
        override_band = bid_effect.get("target_band_override")
        if override_band == "current" and current_bid is not None:
            target_bid = int(round(current_bid))
            reason += f"|{bid_effect.get('reason')}"
        elif override_band in {"R50", "R61", "R76"}:
            override_target = target_for_band(str(override_band), meta, rules)
            if override_target is not None:
                target_bid = override_target
                meta["band"] = str(override_band)
                reason += f"|{bid_effect.get('reason')}"
            else:
                reason += f"|effect_missing_{override_band}_target"
        elif bid_effect.get("reason") and bid_effect.get("status") in {
            "waste_watch",
            "disable_watch",
            "effective",
            "neutral",
            "low_sample",
        }:
            reason += f"|{bid_effect.get('reason')}"
        delta = None if target_bid is None or current_bid is None else target_bid - current_bid
        effect_lock_active = bool(bid_effect.get("lock_active"))
        effect_lock_reason = str(bid_effect.get("reason") or "effect_observation_lock")
        effect_observation_phase = str(bid_effect.get("observation_phase") or "")
        effect_early_allowed = effect_lock_active and early_adjustment_allowed(
            current_bid,
            delta,
            score_row["grade"],
            rules,
            effect_observation_phase,
        )
        mismatch_phrase = semantic_mismatch_phrase(keyword, rules)
        if mismatch_phrase:
            decision = "disable"
            target_bid = None
            delta = None
            reason += f"|semantic_mismatch_force_disable:{mismatch_phrase}"
        elif should_disable_keyword(score_row, rules):
            reason += "|auto_disable_candidate"
            if effect_lock_active:
                reason += f"|{effect_lock_reason}"
            elif daily_bid_action_count(
                db,
                SEARCH_RULE_NAME,
                day,
                ctx.campaign_id,
                ctx.nm_id,
                "search",
                keyword,
            ) >= int(rules["keyword_daily_change_limit"]):
                reason += "|daily_change_limit"
            else:
                recent = recent_bid_action(
                    db,
                    SEARCH_RULE_NAME,
                    ctx.campaign_id,
                    ctx.nm_id,
                    "search",
                    keyword,
                    now,
                    int(rules["keyword_cooldown_seconds"]),
                )
                if recent:
                    reason += "|cooldown"
                else:
                    decision = "disable"
                    target_bid = None
                    delta = None
        elif target_bid is None:
            reason += "|missing_target"
        elif score_row["views"] < int(rules["keyword_min_views_to_change"]):
            reason += f"|low_volume_{score_row['views']}_views"
        elif abs(delta or 0) < float(rules["keyword_min_delta_to_change"]):
            reason += "|already_near_target"
        elif effect_lock_active:
            if effect_early_allowed:
                decision = "change"
                reason += f"|{effect_lock_reason}|early_adjustment"
            else:
                reason += f"|{effect_lock_reason}"
        elif daily_bid_action_count(
            db,
            SEARCH_RULE_NAME,
            day,
            ctx.campaign_id,
            ctx.nm_id,
            "search",
            keyword,
        ) >= int(rules["keyword_daily_change_limit"]):
            reason += "|daily_change_limit"
        else:
            recent = recent_bid_action(
                db,
                SEARCH_RULE_NAME,
                ctx.campaign_id,
                ctx.nm_id,
                "search",
                keyword,
                now,
                int(rules["keyword_cooldown_seconds"]),
            )
            if recent:
                if early_adjustment_allowed(current_bid, delta, score_row["grade"], rules):
                    decision = "change"
                    reason += "|early_adjustment"
                else:
                    reason += "|cooldown"
            else:
                decision = "change"

        stats = {
            "history": {
                "from": start.strftime("%Y-%m-%d"),
                "to": end.strftime("%Y-%m-%d"),
            },
            "recent": {
                "from": recent_start.strftime("%Y-%m-%d"),
                "to": end.strftime("%Y-%m-%d"),
            },
            "metrics": current_metrics,
            "baselines": baselines,
            "target_band": meta.get("band"),
            "pre_daypart_band": meta.get("pre_daypart_band"),
            "daypart": meta.get("daypart"),
            "bid_source": bid_source,
            "bid_effect": bid_effect,
            "semantic_mismatch_phrase": mismatch_phrase,
        }
        plans.append(
            KeywordPlan(
                campaign_id=ctx.campaign_id,
                campaign_name=ctx.api_name or ctx.configured_name,
                nm_id=ctx.nm_id,
                keyword=keyword,
                state="active" if keyword in active else "excluded" if keyword in excluded else "unknown",
                current_bid=current_bid,
                bid_source=bid_source,
                target_bid=target_bid,
                delta=delta,
                score=score_row["score"],
                grade=score_row["grade"],
                decision=decision,
                reason=reason,
                r50=meta.get("r50"),
                r61=meta.get("r61"),
                r76=meta.get("r76"),
                search_competitive=meta.get("search_competitive"),
                search_leader=meta.get("search_leader"),
                search_top2=meta.get("search_top2"),
                stats=stats,
            )
        )
    return plans


def log_keyword_plans(
    db: sqlite3.Connection,
    plans: list[KeywordPlan],
    now: datetime,
    day: str,
    apply_changes: bool,
) -> None:
    for plan in plans:
        log_bid_check(
            db,
            {
                "checked_at": now.isoformat(timespec="seconds"),
                "date": day,
                "rule_name": SEARCH_RULE_NAME,
                "campaign_id": plan.campaign_id,
                "campaign_name": plan.campaign_name,
                "nm_id": plan.nm_id,
                "placement": "search",
                "norm_query": plan.keyword,
                "state": plan.state,
                "current_bid": plan.current_bid,
                "target_bid": plan.target_bid,
                "delta": plan.delta,
                "score": plan.score,
                "grade": plan.grade,
                "decision": plan.decision,
                "reason": plan.reason,
                "r50": plan.r50,
                "r61": plan.r61,
                "r76": plan.r76,
                "search_competitive": plan.search_competitive,
                "search_leader": plan.search_leader,
                "search_top2": plan.search_top2,
                "stats_json": json.dumps(plan.stats, ensure_ascii=False),
                "dry_run": str(not apply_changes).lower(),
            },
        )


__all__ = [
    "score_keywords",
    "rec_value",
    "base_recommendations",
    "target_from_recommendation",
    "apply_daypart_band_limit",
    "grade_target",
    "should_disable_keyword",
    "semantic_mismatch_phrase",
    "score_bid_effect",
    "observation_thresholds",
    "observation_phase",
    "early_adjustment_allowed",
    "effect_has_strong_signal",
    "assess_bid_effect",
    "keyword_plans_for_context",
    "log_keyword_plans",
]
