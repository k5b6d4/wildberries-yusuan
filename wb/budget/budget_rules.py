"""Budget automation rules."""

import csv
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from wb.budget.budget_models import Decision, STATUS_ACTIVE, STATUS_PAUSED


def enabled_campaigns(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in config["campaigns"] if item.get("enabled", True)]


def campaign_ids(config: dict[str, Any]) -> list[int]:
    return [int(item["id"]) for item in enabled_campaigns(config)]


def effective_campaign_rules(rules: dict[str, Any], campaign: dict[str, Any]) -> dict[str, Any]:
    effective_rules = dict(rules)
    if "spend_share_lt_pct" in campaign:
        effective_rules["spend_share_lt_pct"] = campaign["spend_share_lt_pct"]
    if "no_order_spend_limit" in campaign:
        effective_rules["no_order_spend_limit"] = campaign["no_order_spend_limit"]
    if "stock_min" in campaign:
        effective_rules["stock_min"] = campaign["stock_min"]
    if campaign.get("skip_stock_check", False):
        effective_rules["skip_stock_check"] = True
    return effective_rules


def stat_spend(stat: dict[str, Any]) -> float:
    return float(stat.get("sum") or 0)


def campaign_stock_context(
    advert: dict[str, Any],
    stock_by_nm: dict[int, dict[str, Any]],
) -> tuple[list[int], int, int, list[str]]:
    nm_ids = [x.get("nm_id") for x in advert.get("nm_settings", []) if x.get("nm_id")]
    quantity = 0
    quantity_full = 0
    sku_set: set[str] = set()
    for nm_id in nm_ids:
        stock = stock_by_nm.get(int(nm_id), {"quantity": 0, "quantityFull": 0, "skus": set()})
        quantity += stock["quantity"]
        quantity_full += stock["quantityFull"]
        sku_set.update(stock["skus"])
    return nm_ids, quantity, quantity_full, sorted(sku_set)


def model_key_for_campaign(nm_ids: list[int], skus: list[str], campaign_id: int) -> str:
    if skus:
        return "sku:" + "|".join(skus)
    if nm_ids:
        return "nm:" + "|".join(map(str, nm_ids))
    return f"campaign:{campaign_id}"


def duplicate_model_policy(
    config: dict[str, Any],
    adverts: dict[int, dict[str, Any]],
    stats_by_id: dict[int, dict[str, Any]],
    stock_by_nm: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    if not config["rules"].get("dedupe_same_sku_by_spend", True):
        return {}

    groups: dict[str, list[dict[str, Any]]] = {}
    for index, item in enumerate(enabled_campaigns(config)):
        campaign_id = int(item["id"])
        advert = adverts.get(campaign_id)
        if not advert:
            continue
        nm_ids, _, _, skus = campaign_stock_context(advert, stock_by_nm)
        key = model_key_for_campaign(nm_ids, skus, campaign_id)
        groups.setdefault(key, []).append({
            "campaign_id": campaign_id,
            "spend": stat_spend(stats_by_id.get(campaign_id, {})),
            "index": index,
        })

    result: dict[int, dict[str, Any]] = {}
    for key, campaigns in groups.items():
        if len(campaigns) == 1:
            result[campaigns[0]["campaign_id"]] = {
                "allowed": True,
                "model_key": key,
                "winner_campaign_id": campaigns[0]["campaign_id"],
                "winner_spend": campaigns[0]["spend"],
            }
            continue

        winner = max(campaigns, key=lambda row: (row["spend"], -row["index"]))
        for row in campaigns:
            result[row["campaign_id"]] = {
                "allowed": row["campaign_id"] == winner["campaign_id"],
                "model_key": key,
                "winner_campaign_id": winner["campaign_id"],
                "winner_spend": winner["spend"],
                "own_spend": row["spend"],
            }
    return result


def recent_action_exists(actions_log: Path, campaign_id: int, cooldown_seconds: int, now: datetime) -> bool:
    if not actions_log.exists():
        return False
    cutoff = now - timedelta(seconds=cooldown_seconds)
    with actions_log.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if str(row.get("campaign_id")) != str(campaign_id):
                continue
            if row.get("action") != "topup":
                continue
            if row.get("success") != "true":
                continue
            try:
                action_time = datetime.fromisoformat(row["checked_at"])
            except Exception:
                continue
            if action_time >= cutoff:
                return True
    return False


def cap_allows(cap: Any, current: float, amount: float) -> bool:
    if cap is None:
        return True
    cap_value = float(cap)
    if cap_value <= 0:
        return True
    return current + amount <= cap_value


def decide(
    status: int | None,
    budget_total: float | None,
    quantity: int,
    skus: list[str],
    spend: float,
    order_sum: float,
    rules: dict[str, Any],
    recent_action: bool,
    usage: dict[str, float],
    auto_start_zero_budget: bool,
) -> Decision:
    blockers: list[str] = []
    topup_amount = int(rules["topup_amount"])

    skip_stock = bool(rules.get("skip_stock_check", False)) or any(
        sku.startswith(tuple(rules["stock_skip_prefixes"])) for sku in skus
    )
    stock_ok = skip_stock or quantity >= int(rules["stock_min"])
    if not stock_ok:
        blockers.append("stock_below_threshold")

    if order_sum > 0:
        spend_share = spend / order_sum * 100
        performance_ok = spend_share <= float(rules["spend_share_lt_pct"])
        if not performance_ok:
            blockers.append("spend_share_too_high")
    else:
        no_order_spend_limit = rules.get("no_order_spend_limit")
        if no_order_spend_limit is not None:
            performance_ok = spend < float(no_order_spend_limit)
        else:
            performance_ok = spend + topup_amount < float(rules["no_order_spend_plus_topup_lt"])
        if not performance_ok:
            blockers.append("no_order_spend_limit")

    if budget_total is None:
        blockers.append("budget_unreadable")
    elif budget_total < 0:
        blockers.append("budget_negative")

    if recent_action:
        blockers.append("recent_topup_cooldown")

    if not cap_allows(rules.get("account_daily_topup_limit"), usage["account_amount"], topup_amount):
        blockers.append("account_daily_topup_limit")

    if not cap_allows(rules.get("campaign_daily_topup_limit"), usage["campaign_amount"], topup_amount):
        blockers.append("campaign_daily_topup_limit")

    count_limit = rules.get("campaign_daily_topup_count_limit")
    if count_limit is not None and float(count_limit) > 0 and usage["campaign_count"] + 1 > float(count_limit):
        blockers.append("campaign_daily_topup_count_limit")

    twenty_minute_count_limit = rules.get("campaign_20m_topup_count_limit")
    if (
        twenty_minute_count_limit is not None
        and float(twenty_minute_count_limit) > 0
        and usage.get("campaign_20m_topup_count", 0) + 1 > float(twenty_minute_count_limit)
    ):
        blockers.append("campaign_20m_topup_count_limit")

    hourly_count_limit = rules.get("campaign_1h_topup_count_limit")
    if (
        hourly_count_limit is not None
        and float(hourly_count_limit) > 0
        and usage.get("campaign_1h_topup_count", 0) + 1 > float(hourly_count_limit)
    ):
        blockers.append("campaign_1h_topup_count_limit")

    base_ok = stock_ok and performance_ok and budget_total is not None and not recent_action and not blockers
    if not base_ok:
        return Decision(False, False, "blocked", blockers)

    if status == STATUS_ACTIVE:
        if budget_total < float(rules["budget_trigger_lt"]):
            return Decision(True, False, "active_budget_low", blockers)
        return Decision(False, False, "active_budget_enough", ["budget_not_low"])

    if status == STATUS_PAUSED:
        if not auto_start_zero_budget:
            return Decision(False, False, "paused_auto_start_not_allowed", ["auto_start_zero_budget_not_allowed"])
        if budget_total == 0:
            return Decision(True, True, "paused_zero_budget", blockers)
        return Decision(False, False, "paused_budget_positive", ["paused_budget_positive"])

    return Decision(False, False, "unsupported_status", [f"status_{status}"])


legacy_cap_allows = cap_allows
legacy_campaign_stock_context = campaign_stock_context
legacy_decide = decide
legacy_duplicate_model_policy = duplicate_model_policy
legacy_model_key_for_campaign = model_key_for_campaign

__all__ = [
    "enabled_campaigns",
    "campaign_ids",
    "effective_campaign_rules",
    "stat_spend",
    "campaign_stock_context",
    "model_key_for_campaign",
    "duplicate_model_policy",
    "recent_action_exists",
    "cap_allows",
    "decide",
    "legacy_cap_allows",
    "legacy_campaign_stock_context",
    "legacy_decide",
    "legacy_duplicate_model_policy",
    "legacy_model_key_for_campaign",
]
