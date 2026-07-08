"""Budget service orchestration.

This layer is the stable business entrypoint for web/api/jobs. It preserves the
current budget monitor behavior while keeping CLI concerns in `wb.budget`.
"""

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import time
from typing import Any
from zoneinfo import ZoneInfo

from wb.budget.budget_actions import (
    start_campaign,
    topup_campaign,
    verify_campaign_active,
    wait_for_budget_increase,
)
from wb.budget.budget_models import Decision, STATUS_ACTIVE, STATUS_PAUSED
from wb.budget.budget_rules import (
    campaign_ids,
    campaign_stock_context,
    decide,
    duplicate_model_policy,
    enabled_campaigns,
)
from wb.core.runtime import write_heartbeat
from wb.core.wb_api_client import get_adverts, get_budget, get_stats, get_stock_by_nm
from wb.storage.sqlite_store import (
    campaign_topup_attempt_count,
    daily_topup_usage,
    log_action,
    log_check,
    log_system_event,
    pending_zero_topup_start_exists,
    recent_topup_exists,
)

PERFORMANCE_RECHECK_BLOCKERS = {"spend_share_too_high", "no_order_spend_limit"}


def stats_metrics(stat: dict[str, Any]) -> tuple[float, float, int, int, float, float | None]:
    spend = float(stat.get("sum") or 0)
    order_sum = float(stat.get("sum_price") or stat.get("sumPrice") or 0)
    orders = int(stat.get("orders") or 0)
    views = int(stat.get("views") or 0)
    ctr = float(stat.get("ctr") or 0)
    spend_share = None if order_sum <= 0 else spend / order_sum * 100
    return spend, order_sum, orders, views, ctr, spend_share


def budget_would_need_action(
    status: int | None,
    budget_total: float | None,
    rules: dict[str, Any],
    auto_start_zero_budget: bool,
) -> bool:
    if not isinstance(budget_total, (int, float)):
        return False
    if budget_total < 0:
        return False
    if status == STATUS_ACTIVE:
        return budget_total < float(rules["budget_trigger_lt"])
    if status == STATUS_PAUSED:
        return auto_start_zero_budget and budget_total == 0
    return False


def should_recheck_stats(
    decision: Decision,
    status: int | None,
    budget_total: float | None,
    rules: dict[str, Any],
    auto_start_zero_budget: bool,
) -> bool:
    blockers = set(decision.blockers)
    if not blockers or not blockers & PERFORMANCE_RECHECK_BLOCKERS:
        return False
    if blockers - PERFORMANCE_RECHECK_BLOCKERS:
        return False
    return budget_would_need_action(status, budget_total, rules, auto_start_zero_budget)


def stock_and_performance_ok(
    quantity: int,
    skus: list[str],
    spend: float,
    order_sum: float,
    rules: dict[str, Any],
) -> bool:
    skip_stock = any(sku.startswith(tuple(rules["stock_skip_prefixes"])) for sku in skus)
    stock_ok = skip_stock or quantity >= int(rules["stock_min"])
    if not stock_ok:
        return False
    if order_sum > 0:
        return spend / order_sum * 100 < float(rules["spend_share_lt_pct"])
    return spend + int(rules["topup_amount"]) < float(rules["no_order_spend_plus_topup_lt"])


def should_start_pending_zero_topup(
    db: sqlite3.Connection,
    campaign_id: int,
    status: int | None,
    budget_total: float | None,
    quantity: int,
    skus: list[str],
    spend: float,
    order_sum: float,
    rules: dict[str, Any],
    auto_start_zero_budget: bool,
    now: datetime,
) -> bool:
    if not auto_start_zero_budget or status != STATUS_PAUSED:
        return False
    if not isinstance(budget_total, (int, float)) or budget_total <= 0:
        return False
    if not stock_and_performance_ok(quantity, skus, spend, order_sum, rules):
        return False
    window_seconds = int(
        rules.get(
            "pending_zero_topup_start_window_seconds",
            rules.get("campaign_1h_topup_window_seconds", 3600),
        )
    )
    return pending_zero_topup_start_exists(db, campaign_id, window_seconds, now)


def request_start_and_verify(
    token: str,
    campaign_id: int,
    configured_name: str,
    today: str,
    rules: dict[str, Any],
    dry_run: bool,
    root: Path,
    db: sqlite3.Connection,
    actions_log: Path,
    timezone: ZoneInfo,
    reason: str = "started",
) -> None:
    if dry_run:
        log_action(db, actions_log, {
            "action_date": today,
            "checked_at": datetime.now(timezone).isoformat(timespec="seconds"),
            "campaign_id": campaign_id,
            "campaign_name": configured_name,
            "action": "start_request",
            "amount": 0,
            "dry_run": str(dry_run).lower(),
            "success": "true",
            "message": f"dry_run:{reason}",
        })
        print(f"{campaign_id}: dry-run start ({reason})")
        write_heartbeat(root, datetime.now(timezone))
        return

    try:
        start_campaign(token, campaign_id)
        log_action(db, actions_log, {
            "action_date": today,
            "checked_at": datetime.now(timezone).isoformat(timespec="seconds"),
            "campaign_id": campaign_id,
            "campaign_name": configured_name,
            "action": "start_request",
            "amount": 0,
            "dry_run": str(dry_run).lower(),
            "success": "true",
            "message": "started",
        })
        print(f"{campaign_id}: start requested")
        start_requested_at = time.monotonic()
        for delay in rules.get("start_verify_delays_seconds", []):
            elapsed = time.monotonic() - start_requested_at
            sleep_seconds = max(0, int(delay) - elapsed)
            time.sleep(sleep_seconds)
            verify_success, verify_status, verify_total, verify_checks = verify_campaign_active(
                token,
                campaign_id,
                int(rules.get("start_verify_confirm_attempts", 3)),
                int(rules.get("start_verify_confirm_interval_seconds", 10)),
                root,
                timezone,
            )
            log_action(db, actions_log, {
                "action_date": today,
                "checked_at": datetime.now(timezone).isoformat(timespec="seconds"),
                "campaign_id": campaign_id,
                "campaign_name": configured_name,
                "action": "start_verify",
                "amount": 0,
                "dry_run": str(dry_run).lower(),
                "success": str(verify_success).lower(),
                "message": json.dumps(
                    {
                        "delay_seconds": delay,
                        "status": verify_status,
                        "budget_total": verify_total,
                        "confirm_attempts": verify_checks,
                    },
                    ensure_ascii=False,
                ),
            })
            write_heartbeat(root, datetime.now(timezone))
    except Exception as exc:
        log_action(db, actions_log, {
            "action_date": today,
            "checked_at": datetime.now(timezone).isoformat(timespec="seconds"),
            "campaign_id": campaign_id,
            "campaign_name": configured_name,
            "action": "start_request",
            "amount": 0,
            "dry_run": str(dry_run).lower(),
            "success": "false",
            "message": str(exc),
        })
        print(f"{campaign_id}: start failed: {exc}")


def run_budget_check_once(config: dict[str, Any], token: str, root: Path, db: sqlite3.Connection) -> None:
    timezone = ZoneInfo(config["timezone"])
    now = datetime.now(timezone)
    write_heartbeat(root, now)
    today = now.strftime("%Y-%m-%d")
    rules = config["rules"]
    ids = campaign_ids(config)
    dry_run = bool(config["dry_run"])

    checks_log = root / "logs" / "checks.csv"
    actions_log = root / "logs" / "actions.csv"
    daily_history_log = root / "logs" / "daily_campaign_history.csv"

    adverts = get_adverts(token, ids)
    stats_by_id = get_stats(token, ids, today)
    stock_by_nm = get_stock_by_nm(token)
    duplicate_policy = duplicate_model_policy(config, adverts, stats_by_id, stock_by_nm)

    for item in enabled_campaigns(config):
        campaign_id = int(item["id"])
        configured_name = item["name"]
        checked_at = now.isoformat(timespec="seconds")
        try:
            advert = adverts[campaign_id]
            status = advert.get("status")
            nm_ids, quantity, quantity_full, skus = campaign_stock_context(advert, stock_by_nm)

            budget = get_budget(token, campaign_id)
            budget_total = budget.get("total") if isinstance(budget, dict) else None
            if not isinstance(budget_total, (int, float)):
                budget_total = None

            stat = stats_by_id.get(campaign_id, {})
            spend, order_sum, orders, views, ctr, spend_share = stats_metrics(stat)

            duplicate_info = duplicate_policy.get(campaign_id)
            if duplicate_info and not duplicate_info["allowed"]:
                decision = Decision(
                    False,
                    False,
                    "duplicate_sku_lower_spend",
                    [
                        f"model_key={duplicate_info['model_key']}",
                        f"winner_campaign_id={duplicate_info['winner_campaign_id']}",
                        f"winner_spend={round(float(duplicate_info['winner_spend']), 2)}",
                        f"own_spend={round(float(duplicate_info['own_spend']), 2)}",
                    ],
                )
            else:
                recent_action = recent_topup_exists(
                    db,
                    campaign_id,
                    int(rules["recent_action_cooldown_seconds"]),
                    now,
                )
                usage = daily_topup_usage(db, today, campaign_id)
                usage["campaign_20m_topup_count"] = campaign_topup_attempt_count(
                    db,
                    campaign_id,
                    int(rules.get("campaign_20m_topup_window_seconds", 1200)),
                    now,
                )
                usage["campaign_1h_topup_count"] = campaign_topup_attempt_count(
                    db,
                    campaign_id,
                    int(rules.get("campaign_1h_topup_window_seconds", 3600)),
                    now,
                )
                auto_start_zero_budget = bool(item.get("auto_start_zero_budget", False))
                decision = decide(
                    status,
                    budget_total,
                    quantity,
                    skus,
                    spend,
                    order_sum,
                    rules,
                    recent_action,
                    usage,
                    auto_start_zero_budget,
                )
                if should_recheck_stats(decision, status, budget_total, rules, auto_start_zero_budget):
                    try:
                        fresh_stat = get_stats(token, [campaign_id], today).get(campaign_id, {})
                        fresh_spend, fresh_order_sum, fresh_orders, fresh_views, fresh_ctr, fresh_spend_share = stats_metrics(fresh_stat)
                        fresh_decision = decide(
                            status,
                            budget_total,
                            quantity,
                            skus,
                            fresh_spend,
                            fresh_order_sum,
                            rules,
                            recent_action,
                            usage,
                            auto_start_zero_budget,
                        )
                        spend = fresh_spend
                        order_sum = fresh_order_sum
                        orders = fresh_orders
                        views = fresh_views
                        ctr = fresh_ctr
                        spend_share = fresh_spend_share
                        decision = fresh_decision
                    except Exception as exc:
                        log_system_event(
                            db,
                            datetime.now(timezone).isoformat(timespec="seconds"),
                            "warning",
                            f"stats_recheck_failed: campaign_id={campaign_id} error={exc}",
                        )

                if should_start_pending_zero_topup(
                    db,
                    campaign_id,
                    status,
                    budget_total,
                    quantity,
                    skus,
                    spend,
                    order_sum,
                    rules,
                    auto_start_zero_budget,
                    now,
                ):
                    decision = Decision(
                        False,
                        True,
                        "paused_positive_after_zero_topup",
                        ["pending_zero_topup_start"],
                    )

            check_row = {
                "checked_at": checked_at,
                "date": today,
                "campaign_id": campaign_id,
                "configured_name": configured_name,
                "api_name": advert.get("settings", {}).get("name", ""),
                "status": status,
                "skus": "|".join(skus),
                "nm_ids": "|".join(map(str, nm_ids)),
                "quantity": quantity,
                "quantity_full": quantity_full,
                "budget_total": budget_total,
                "spend": round(spend, 2),
                "order_sum": round(order_sum, 2),
                "orders": orders,
                "views": views,
                "ctr": ctr,
                "spend_share_pct": "" if spend_share is None else round(spend_share, 2),
                "decision": decision.reason,
                "blockers": "|".join(decision.blockers),
                "dry_run": str(dry_run).lower(),
            }
            log_check(db, checks_log, daily_history_log, check_row)
            if isinstance(budget_total, (int, float)) and budget_total < 0:
                log_system_event(
                    db,
                    checked_at,
                    "warning",
                    f"budget_negative: campaign_id={campaign_id} budget_total={budget_total}",
                )

            if decision.should_start and not decision.should_topup:
                print(f"{campaign_id}: start pending zero topup")
                request_start_and_verify(
                    token,
                    campaign_id,
                    configured_name,
                    today,
                    rules,
                    dry_run,
                    root,
                    db,
                    actions_log,
                    timezone,
                    "pending_zero_topup_start",
                )
                write_heartbeat(root, datetime.now(timezone))
                continue

            if not decision.should_topup:
                print(f"{campaign_id}: skip ({decision.reason})")
                write_heartbeat(root, datetime.now(timezone))
                continue

            action_base = {
                "action_date": today,
                "checked_at": checked_at,
                "campaign_id": campaign_id,
                "campaign_name": configured_name,
                "action": "topup",
                "amount": int(rules["topup_amount"]),
                "dry_run": str(dry_run).lower(),
            }
            if dry_run:
                log_action(db, actions_log, {**action_base, "success": "true", "message": "dry_run"})
                print(f"{campaign_id}: dry-run topup {rules['topup_amount']}")
                write_heartbeat(root, datetime.now(timezone))
                continue

            # Re-read budget immediately before charging to avoid duplicate top-ups.
            fresh_budget = get_budget(token, campaign_id)
            fresh_total = fresh_budget.get("total") if isinstance(fresh_budget, dict) else None
            if not isinstance(fresh_total, (int, float)):
                log_action(db, actions_log, {**action_base, "success": "false", "message": "fresh_budget_unreadable"})
                print(f"{campaign_id}: skip, fresh budget unreadable")
                write_heartbeat(root, datetime.now(timezone))
                continue
            if fresh_total < 0:
                log_action(db, actions_log, {**action_base, "success": "false", "message": "fresh_budget_negative"})
                log_system_event(
                    db,
                    datetime.now(timezone).isoformat(timespec="seconds"),
                    "warning",
                    f"fresh_budget_negative: campaign_id={campaign_id} budget_total={fresh_total}",
                )
                print(f"{campaign_id}: skip, fresh budget is negative")
                write_heartbeat(root, datetime.now(timezone))
                continue
            if status == STATUS_ACTIVE and isinstance(fresh_total, (int, float)) and fresh_total >= float(rules["budget_trigger_lt"]):
                log_action(db, actions_log, {**action_base, "success": "false", "message": "fresh_budget_no_longer_low"})
                print(f"{campaign_id}: skip, budget recovered before topup")
                write_heartbeat(root, datetime.now(timezone))
                continue
            if status == STATUS_PAUSED and fresh_total != 0:
                log_action(db, actions_log, {**action_base, "success": "false", "message": "fresh_budget_no_longer_zero"})
                print(f"{campaign_id}: skip, paused budget is no longer zero")
                write_heartbeat(root, datetime.now(timezone))
                continue

            topup_result = topup_campaign(token, campaign_id, int(rules["topup_amount"]))
            topup_ok, after_topup_total = wait_for_budget_increase(
                token,
                campaign_id,
                float(fresh_total),
                int(rules.get("topup_verify_timeout_seconds", 120)),
                int(rules.get("topup_verify_interval_seconds", 5)),
                root,
                timezone,
            )
            topup_message = json.dumps(
                {
                    "deposit_result": topup_result,
                    "before_budget_total": fresh_total,
                    "after_budget_total": after_topup_total,
                },
                ensure_ascii=False,
            )
            if not topup_ok:
                log_action(db, actions_log, {**action_base, "success": "false", "message": topup_message})
                print(f"{campaign_id}: topup validation failed")
                write_heartbeat(root, datetime.now(timezone))
                continue

            log_action(db, actions_log, {**action_base, "success": "true", "message": topup_message})
            print(f"{campaign_id}: topped up {rules['topup_amount']}")
            write_heartbeat(root, datetime.now(timezone))

            if decision.should_start:
                time.sleep(3)
                request_start_and_verify(
                    token,
                    campaign_id,
                    configured_name,
                    today,
                    rules,
                    dry_run,
                    root,
                    db,
                    actions_log,
                    timezone,
                )

        except Exception as exc:
            log_check(db, checks_log, daily_history_log, {
                "checked_at": checked_at,
                "date": today,
                "campaign_id": campaign_id,
                "configured_name": configured_name,
                "api_name": "",
                "status": "",
                "skus": "",
                "nm_ids": "",
                "quantity": "",
                "quantity_full": "",
                "budget_total": "",
                "spend": "",
                "order_sum": "",
                "orders": "",
                "views": "",
                "ctr": "",
                "spend_share_pct": "",
                "decision": "error",
                "blockers": str(exc),
                "dry_run": str(dry_run).lower(),
            })
            print(f"{campaign_id}: error: {exc}")

        write_heartbeat(root, datetime.now(timezone))
        time.sleep(0.2)


check_once = run_budget_check_once

__all__ = [
    "run_budget_check_once",
    "check_once",
    "should_recheck_stats",
    "should_start_pending_zero_topup",
]
