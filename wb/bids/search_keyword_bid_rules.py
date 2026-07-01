"""Search keyword bid rules."""

from datetime import datetime, timedelta
import json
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
    ceil_to_5,
    div,
    floor_to_5,
    normalized,
    pct,
    percentile,
    rub_from_kopecks,
)
from wb.storage.bid_sqlite_store import daily_bid_action_count, log_bid_check, recent_bid_action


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


def grade_target(
    score_row: dict[str, Any],
    rec: dict[str, Any],
    base: dict[str, Any],
    current_bid: float | None,
    rules: dict[str, Any],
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
        strong_b = (
            score_row["recent_orders"] > 0
            or (score_row["orders"] >= 3 and score_row["atb_rate"] >= (score_row.get("campaign_atb_median") or 0))
            or score_row["score"] >= 65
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
        if score_row["atbs"] >= 3 or score_row["recent_atbs"] >= 1:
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

    if base_value is None:
        return None, {
            "r50": r50,
            "r61": r61,
            "r76": r76,
            "search_competitive": search_competitive,
            "search_leader": search_leader,
            "search_top2": search_top2,
            "band": band,
            "reason": "|".join(reason + ["missing_target"]),
        }

    buffer = bid_buffer(base_value) or 0
    target = ceil_to_5(base_value + buffer)
    if target < int(rules["keyword_min_bid"]):
        target = int(rules["keyword_min_bid"])
        reason.append("min_bid_floor")
    max_increase = float(rules["keyword_max_increase_per_run"])
    if current_bid is not None and target > current_bid + max_increase:
        target = floor_to_5(current_bid + max_increase)
        reason.append(f"max_increase_{int(max_increase)}")

    return int(target), {
        "r50": r50,
        "r61": r61,
        "r76": r76,
        "search_competitive": search_competitive,
        "search_leader": search_leader,
        "search_top2": search_top2,
        "band": band,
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
        target_bid, meta = grade_target(score_row, rec_by_keyword.get(keyword) or {}, base, current_bid, rules)
        delta = None if target_bid is None or current_bid is None else target_bid - current_bid
        decision = "hold"
        reason = meta["reason"]
        if should_disable_keyword(score_row, rules):
            reason += "|auto_disable_candidate"
            if daily_bid_action_count(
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
                early_delta = float(rules["keyword_early_adjustment_min_delta"])
                early_pct = float(rules["keyword_early_adjustment_min_pct"]) / 100
                early_allowed = (
                    current_bid is not None
                    and delta is not None
                    and abs(delta) >= early_delta
                    and abs(delta) / max(current_bid, 1) >= early_pct
                    and ((score_row["grade"] in {"A", "B"} and delta > 0) or (score_row["grade"] in {"D", "E"} and delta < 0))
                )
                if early_allowed:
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
            "metrics": {k: score_row.get(k) for k in [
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
            ]},
            "baselines": baselines,
            "target_band": meta.get("band"),
            "bid_source": bid_source,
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
    "grade_target",
    "should_disable_keyword",
    "keyword_plans_for_context",
    "log_keyword_plans",
]
