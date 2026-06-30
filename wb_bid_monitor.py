import argparse
import json
import math
import os
import sqlite3
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from wb_ad_budget_monitor import (
    ADVERT_API,
    ApiError,
    SingleInstanceLock,
    load_config,
    load_dotenv,
    request_json,
)


STATUS_ACTIVE = 9
STATUS_PAUSED = 11

SEARCH_RULE_NAME = "search_keyword_bid_1.0"
RECOMMENDATION_RULE_NAME = "recommendation_bid_1.0"

DEFAULT_RULES = {
    "monitor_interval_seconds": 1800,
    "keyword_min_bid": 350,
    "keyword_min_views_to_change": 100,
    "keyword_cooldown_seconds": 21600,
    "keyword_daily_change_limit": 2,
    "keyword_max_increase_per_run": 100,
    "keyword_min_delta_to_change": 5,
    "keyword_batch_size": 8,
    "recommendation_step": 30,
    "recommendation_max_step": 60,
    "recommendation_min_bid": 50,
    "recommendation_cooldown_seconds": 21600,
    "recommendation_daily_change_limit": 2,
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
    return deep_merge(DEFAULT_RULES, config.get("bid_automation", {}))


def enabled_campaigns(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in config.get("campaigns", []) if item.get("enabled", True)]


def selected_campaigns(config: dict[str, Any], selected_ids: set[int]) -> list[dict[str, Any]]:
    campaigns = enabled_campaigns(config)
    if selected_ids:
        campaigns = [item for item in campaigns if int(item["id"]) in selected_ids]
    return campaigns


def today_string(timezone: ZoneInfo) -> str:
    return datetime.now(timezone).strftime("%Y-%m-%d")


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


def init_bid_db(root: Path) -> sqlite3.Connection:
    db_path = root / "logs" / "monitor.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS bid_checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checked_at TEXT NOT NULL,
            date TEXT NOT NULL,
            rule_name TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            campaign_name TEXT,
            nm_id INTEGER,
            placement TEXT NOT NULL,
            norm_query TEXT,
            state TEXT,
            current_bid REAL,
            target_bid REAL,
            delta REAL,
            score REAL,
            grade TEXT,
            decision TEXT,
            reason TEXT,
            r50 REAL,
            r61 REAL,
            r76 REAL,
            search_competitive REAL,
            search_leader REAL,
            search_top2 REAL,
            stats_json TEXT,
            dry_run TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS bid_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_date TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            rule_name TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            campaign_name TEXT,
            nm_id INTEGER,
            placement TEXT NOT NULL,
            norm_query TEXT,
            action TEXT NOT NULL,
            previous_bid REAL,
            new_bid REAL,
            delta REAL,
            dry_run TEXT,
            success TEXT,
            message TEXT
        )
        """
    )
    db.commit()
    return db


def log_bid_check(db: sqlite3.Connection, row: dict[str, Any]) -> None:
    fields = [
        "checked_at",
        "date",
        "rule_name",
        "campaign_id",
        "campaign_name",
        "nm_id",
        "placement",
        "norm_query",
        "state",
        "current_bid",
        "target_bid",
        "delta",
        "score",
        "grade",
        "decision",
        "reason",
        "r50",
        "r61",
        "r76",
        "search_competitive",
        "search_leader",
        "search_top2",
        "stats_json",
        "dry_run",
    ]
    placeholders = ", ".join("?" for _ in fields)
    with db:
        db.execute(
            f"INSERT INTO bid_checks ({', '.join(fields)}) VALUES ({placeholders})",
            [row.get(field) for field in fields],
        )


def log_bid_action(db: sqlite3.Connection, row: dict[str, Any]) -> None:
    fields = [
        "action_date",
        "checked_at",
        "rule_name",
        "campaign_id",
        "campaign_name",
        "nm_id",
        "placement",
        "norm_query",
        "action",
        "previous_bid",
        "new_bid",
        "delta",
        "dry_run",
        "success",
        "message",
    ]
    placeholders = ", ".join("?" for _ in fields)
    with db:
        db.execute(
            f"INSERT INTO bid_actions ({', '.join(fields)}) VALUES ({placeholders})",
            [row.get(field) for field in fields],
        )


def recent_bid_action(
    db: sqlite3.Connection,
    rule_name: str,
    campaign_id: int,
    nm_id: int,
    placement: str,
    norm_query: str | None,
    now: datetime,
    cooldown_seconds: int,
) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    cutoff = (now - timedelta(seconds=cooldown_seconds)).isoformat(timespec="seconds")
    return db.execute(
        """
        SELECT *
        FROM bid_actions
        WHERE rule_name = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = ?
          AND COALESCE(norm_query, '') = COALESCE(?, '')
          AND success = 'true'
          AND dry_run = 'false'
          AND checked_at >= ?
        ORDER BY checked_at DESC
        LIMIT 1
        """,
        (rule_name, campaign_id, nm_id, placement, norm_query or "", cutoff),
    ).fetchone()


def daily_bid_action_count(
    db: sqlite3.Connection,
    rule_name: str,
    day: str,
    campaign_id: int,
    nm_id: int,
    placement: str,
    norm_query: str | None,
) -> int:
    row = db.execute(
        """
        SELECT COUNT(*)
        FROM bid_actions
        WHERE action_date = ?
          AND rule_name = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = ?
          AND COALESCE(norm_query, '') = COALESCE(?, '')
          AND success = 'true'
          AND dry_run = 'false'
        """,
        (day, rule_name, campaign_id, nm_id, placement, norm_query or ""),
    ).fetchone()
    return int(row[0] or 0)


def last_recommendation_action(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        """
        SELECT *
        FROM bid_actions
        WHERE rule_name = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = 'recommendations'
          AND success = 'true'
          AND dry_run = 'false'
        ORDER BY checked_at DESC
        LIMIT 1
        """,
        (RECOMMENDATION_RULE_NAME, campaign_id, nm_id),
    ).fetchone()


def get_adverts(token: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({"ids": ",".join(map(str, ids))})
    payload = request_json("GET", f"{ADVERT_API}/api/advert/v2/adverts?{qs}", token)
    adverts = payload.get("adverts", []) if isinstance(payload, dict) else payload
    return {int(item["id"]): item for item in adverts or []}


def campaign_contexts(config: dict[str, Any], token: str, selected_ids: set[int]) -> list[CampaignContext]:
    campaign_configs = selected_campaigns(config, selected_ids)
    ids = [int(item["id"]) for item in campaign_configs]
    if not ids:
        return []
    adverts = get_adverts(token, ids)
    contexts: list[CampaignContext] = []
    for item in campaign_configs:
        campaign_id = int(item["id"])
        advert = adverts.get(campaign_id)
        if not advert:
            continue
        settings = advert.get("settings") or {}
        if advert.get("bid_type") != "manual" or settings.get("payment_type") != "cpm":
            continue
        for nm in advert.get("nm_settings") or []:
            nm_id = nm.get("nm_id")
            if not nm_id:
                continue
            bids = nm.get("bids_kopecks") or {}
            contexts.append(
                CampaignContext(
                    campaign_id=campaign_id,
                    configured_name=item.get("name", str(campaign_id)),
                    api_name=settings.get("name", ""),
                    advert=advert,
                    nm_id=int(nm_id),
                    status=advert.get("status"),
                    search_bid=rub_from_kopecks(bids.get("search")),
                    recommendation_bid=rub_from_kopecks(bids.get("recommendations")),
                )
            )
    return contexts


def get_normquery_list(token: str, campaign_id: int, nm_id: int) -> tuple[set[str], set[str]]:
    payload = request_json(
        "POST",
        f"{ADVERT_API}/adv/v0/normquery/list",
        token,
        {"items": [{"advertId": campaign_id, "nmId": nm_id}]},
    )
    item = (payload.get("items") or [{}])[0] if isinstance(payload, dict) else {}
    norm_queries = item.get("normQueries") or {}
    return set(norm_queries.get("active") or []), set(norm_queries.get("excluded") or [])


def get_keyword_bids(token: str, campaign_id: int, nm_id: int) -> dict[str, dict[str, Any]]:
    payload = request_json(
        "POST",
        f"{ADVERT_API}/adv/v0/normquery/get-bids",
        token,
        {"items": [{"advert_id": campaign_id, "nm_id": nm_id}]},
    )
    return {item.get("norm_query"): item for item in (payload.get("bids") or []) if item.get("norm_query")}


def get_bid_recommendations(token: str, campaign_id: int, nm_id: int) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"advertId": campaign_id, "nmId": nm_id})
    payload = request_json("GET", f"{ADVERT_API}/api/advert/v0/bids/recommendations?{qs}", token)
    base = payload.get("base") or {}
    norm_queries = {
        item.get("normQuery"): item
        for item in payload.get("normQueries") or []
        if item.get("normQuery")
    }
    return {"base": base, "norm_queries": norm_queries}


def collect_keyword_stats(
    token: str,
    campaign_id: int,
    nm_id: int,
    active_keywords: set[str],
    start: datetime,
    end: datetime,
) -> dict[str, dict[str, float]]:
    payload = request_json(
        "POST",
        f"{ADVERT_API}/adv/v1/normquery/stats",
        token,
        {
            "from": start.strftime("%Y-%m-%d"),
            "to": end.strftime("%Y-%m-%d"),
            "items": [{"advertId": campaign_id, "nmId": nm_id}],
        },
    )
    result = {
        keyword: {"views": 0, "clicks": 0, "atbs": 0, "orders": 0, "shks": 0, "spend": 0.0}
        for keyword in active_keywords
    }
    daily_stats = ((payload.get("items") or [{}])[0].get("dailyStats") or []) if isinstance(payload, dict) else []
    for row in daily_stats:
        stat = row.get("stat") or {}
        keyword = stat.get("normQuery")
        if keyword not in active_keywords:
            continue
        agg = result[keyword]
        agg["views"] += int(stat.get("views") or 0)
        agg["clicks"] += int(stat.get("clicks") or 0)
        agg["atbs"] += int(stat.get("atbs") or 0)
        agg["orders"] += int(stat.get("orders") or 0)
        agg["shks"] += int(stat.get("shks") or 0)
        agg["spend"] += float(stat.get("spend") or 0)
    return result


def campaign_stats_summary(token: str, campaign_id: int, start: datetime, end: datetime) -> dict[str, Any]:
    qs = urllib.parse.urlencode({
        "ids": str(campaign_id),
        "beginDate": start.strftime("%Y-%m-%d"),
        "endDate": end.strftime("%Y-%m-%d"),
    })
    payload = request_json("GET", f"{ADVERT_API}/adv/v3/fullstats?{qs}", token)
    if isinstance(payload, list):
        item = payload[0] if payload else {}
    elif isinstance(payload, dict):
        adverts = payload.get("adverts") or payload.get("data") or []
        item = adverts[0] if adverts else payload
    else:
        item = {}
    return {
        "views": int(item.get("views") or 0),
        "clicks": int(item.get("clicks") or 0),
        "atbs": int(item.get("atbs") or 0),
        "orders": int(item.get("orders") or 0),
        "shks": int(item.get("shks") or 0),
        "spend": float(item.get("sum") or item.get("spend") or 0),
        "source": "campaign_fullstats_not_placement_split",
    }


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
        final_score = clamp(base_score * reliability + 50 * (1 - reliability) + bonus)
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
        if target_bid is None:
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
                early_allowed = (
                    current_bid is not None
                    and delta is not None
                    and abs(delta) >= 100
                    and abs(delta) / max(current_bid, 1) >= 0.15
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


def recommendation_plan_for_context(
    token: str,
    ctx: CampaignContext,
    rules: dict[str, Any],
    db: sqlite3.Connection,
    now: datetime,
    day: str,
) -> RecommendationPlan:
    current_bid = ctx.recommendation_bid
    created_raw = (ctx.advert.get("timestamps") or {}).get("created")
    try:
        created_at = datetime.fromisoformat(created_raw).astimezone(now.tzinfo) if created_raw else now
    except ValueError:
        created_at = now
    start = max(created_at, now - timedelta(days=int(rules["max_history_days"]) - 1))
    recent_start = now - timedelta(days=int(rules["recent_days"]) - 1)
    long_stats = campaign_stats_summary(token, ctx.campaign_id, start, now)
    recent_stats = campaign_stats_summary(token, ctx.campaign_id, recent_start, now)
    stats = {
        "history": {"from": start.strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d"), "metrics": long_stats},
        "recent": {"from": recent_start.strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d"), "metrics": recent_stats},
        "stats_split": "not_validated",
    }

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

    if daily_bid_action_count(
        db,
        RECOMMENDATION_RULE_NAME,
        day,
        ctx.campaign_id,
        ctx.nm_id,
        "recommendations",
        None,
    ) >= int(rules["recommendation_daily_change_limit"]):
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


def set_keyword_bids(token: str, campaign_id: int, nm_id: int, plans: list[KeywordPlan], batch_size: int) -> dict[str, Any]:
    result = {"success": [], "failed": []}
    changes = [plan for plan in plans if plan.decision == "change" and plan.target_bid is not None]
    for start in range(0, len(changes), batch_size):
        chunk = changes[start:start + batch_size]
        body = {
            "bids": [
                {
                    "advert_id": campaign_id,
                    "nm_id": nm_id,
                    "norm_query": plan.keyword,
                    "bid": int(plan.target_bid),
                }
                for plan in chunk
            ]
        }
        payload = request_json("POST", f"{ADVERT_API}/adv/v0/normquery/bids", token, body)
        result["success"].extend(payload.get("success") or [])
        result["failed"].extend(payload.get("failed") or [])
        time.sleep(1)
    return result


def set_recommendation_bid(token: str, plan: RecommendationPlan) -> dict[str, Any]:
    body = {
        "bids": [
            {
                "advert_id": plan.campaign_id,
                "nm_bids": [
                    {
                        "nm_id": plan.nm_id,
                        "bid_kopecks": int(plan.target_bid or 0) * 100,
                        "placement": "recommendations",
                    }
                ],
            }
        ]
    }
    return request_json("PATCH", f"{ADVERT_API}/api/advert/v1/bids", token, body)


def verify_keyword_bids(
    token: str,
    campaign_id: int,
    nm_id: int,
    plans: list[KeywordPlan],
    delays: list[int],
) -> dict[str, int | None]:
    expected = {plan.keyword: int(plan.target_bid) for plan in plans if plan.decision == "change" and plan.target_bid is not None}
    if not expected:
        return {}
    actual: dict[str, int | None] = {}
    for index, delay in enumerate(delays or [10]):
        if index > 0 or delay > 0:
            time.sleep(delay)
        bids = get_keyword_bids(token, campaign_id, nm_id)
        actual = {
            keyword: int(bids[keyword]["bid"]) if keyword in bids and bids[keyword].get("bid") is not None else None
            for keyword in expected
        }
        if all(actual.get(keyword) == target for keyword, target in expected.items()):
            break
    return actual


def verify_recommendation_bid(token: str, plan: RecommendationPlan, delays: list[int]) -> float | None:
    if plan.target_bid is None:
        return None
    actual: float | None = None
    for index, delay in enumerate(delays or [10]):
        if index > 0 or delay > 0:
            time.sleep(delay)
        adverts = get_adverts(token, [plan.campaign_id])
        advert = adverts.get(plan.campaign_id) or {}
        for nm in advert.get("nm_settings") or []:
            if int(nm.get("nm_id") or 0) == plan.nm_id:
                actual = rub_from_kopecks((nm.get("bids_kopecks") or {}).get("recommendations"))
                break
        if actual == plan.target_bid:
            break
    return actual


def apply_keyword_plans(
    db: sqlite3.Connection,
    token: str,
    ctx: CampaignContext,
    plans: list[KeywordPlan],
    rules: dict[str, Any],
    now: datetime,
    day: str,
) -> None:
    changes = [plan for plan in plans if plan.decision == "change" and plan.target_bid is not None]
    if not changes:
        return
    response = set_keyword_bids(token, ctx.campaign_id, ctx.nm_id, changes, int(rules["keyword_batch_size"]))
    success_keywords = {item.get("norm_query") for item in response.get("success") or []}
    failed_by_keyword = {item.get("norm_query"): item for item in response.get("failed") or []}
    verified = verify_keyword_bids(token, ctx.campaign_id, ctx.nm_id, changes, [int(x) for x in rules["verify_delays_seconds"]])
    for plan in changes:
        api_success = plan.keyword in success_keywords
        actual_bid = verified.get(plan.keyword)
        success = api_success and actual_bid == plan.target_bid
        message = {
            "api_response": "success" if api_success else failed_by_keyword.get(plan.keyword),
            "verified_bid": actual_bid,
            "reason": plan.reason,
            "score": plan.score,
            "grade": plan.grade,
            "r50": plan.r50,
            "r61": plan.r61,
            "r76": plan.r76,
        }
        log_bid_action(
            db,
            {
                "action_date": day,
                "checked_at": now.isoformat(timespec="seconds"),
                "rule_name": SEARCH_RULE_NAME,
                "campaign_id": plan.campaign_id,
                "campaign_name": plan.campaign_name,
                "nm_id": plan.nm_id,
                "placement": "search",
                "norm_query": plan.keyword,
                "action": "set_keyword_bid",
                "previous_bid": plan.current_bid,
                "new_bid": plan.target_bid,
                "delta": plan.delta,
                "dry_run": "false",
                "success": str(success).lower(),
                "message": json.dumps(message, ensure_ascii=False),
            },
        )


def apply_recommendation_plan(
    db: sqlite3.Connection,
    token: str,
    plan: RecommendationPlan,
    rules: dict[str, Any],
    now: datetime,
    day: str,
) -> None:
    if plan.decision != "change" or plan.target_bid is None:
        return
    try:
        response = set_recommendation_bid(token, plan)
        actual_bid = verify_recommendation_bid(token, plan, [int(x) for x in rules["verify_delays_seconds"]])
        success = actual_bid == plan.target_bid
        message = {
            "api_response": response,
            "verified_bid": actual_bid,
            "reason": plan.reason,
            "stats": plan.stats,
        }
    except Exception as exc:
        success = False
        message = {"error": str(exc), "reason": plan.reason}
    log_bid_action(
        db,
        {
            "action_date": day,
            "checked_at": now.isoformat(timespec="seconds"),
            "rule_name": RECOMMENDATION_RULE_NAME,
            "campaign_id": plan.campaign_id,
            "campaign_name": plan.campaign_name,
            "nm_id": plan.nm_id,
            "placement": "recommendations",
            "norm_query": "",
            "action": "set_recommendation_bid",
            "previous_bid": plan.current_bid,
            "new_bid": plan.target_bid,
            "delta": plan.delta,
            "dry_run": "false",
            "success": str(success).lower(),
            "message": json.dumps(message, ensure_ascii=False),
        },
    )


def check_once(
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

        if run_recommendations and (ctx.advert.get("settings") or {}).get("placements", {}).get("recommendations"):
            plan = recommendation_plan_for_context(token, ctx, rules, db, now, day)
            log_recommendation_plan(db, plan, now, day, apply_changes)
            if apply_changes:
                apply_recommendation_plan(db, token, plan, rules, now, day)
            print(f"{ctx.campaign_id}/{ctx.nm_id}: recommendations {plan.decision}, apply={apply_changes}")


def parse_campaign_ids(values: list[str] | None) -> set[int]:
    result: set[int] = set()
    for value in values or []:
        for part in value.split(","):
            part = part.strip()
            if part:
                result.add(int(part))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Monitor and adjust WB manual CPM bids.")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--once", action="store_true", help="Run one check and exit")
    parser.add_argument("--apply", action="store_true", help="Apply bid changes. Default is monitor-only.")
    parser.add_argument("--campaign-id", action="append", help="Campaign ID to process. May be repeated or comma-separated.")
    parser.add_argument("--search-only", action="store_true", help="Run only search keyword bid rules")
    parser.add_argument("--recommendation-only", action="store_true", help="Run only recommendation placement bid rules")
    parser.add_argument("--interval-seconds", type=int, help="Override continuous-loop interval")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    config_path = (root / args.config).resolve() if not Path(args.config).is_absolute() else Path(args.config)
    load_dotenv(root / ".env")
    token = os.environ.get("WB_API_TOKEN")
    if not token:
        raise SystemExit("WB_API_TOKEN is not set.")

    selected_ids = parse_campaign_ids(args.campaign_id)
    run_search = not args.recommendation_only
    run_recommendations = not args.search_only
    if args.apply and not (args.search_only or args.recommendation_only):
        raise SystemExit("--apply requires --search-only or --recommendation-only so the write scope is explicit.")
    db = init_bid_db(root)

    lock = SingleInstanceLock(root / "logs" / "bid_monitor.lock")
    lock.acquire()

    while True:
        config = load_config(config_path)
        try:
            check_once(
                config,
                token,
                root,
                db,
                selected_ids,
                bool(args.apply),
                run_search,
                run_recommendations,
            )
        except ApiError as exc:
            print(f"API error: {exc}")
        if args.once:
            break
        interval = args.interval_seconds or int(bid_rules(config)["monitor_interval_seconds"])
        time.sleep(interval)


if __name__ == "__main__":
    main()
