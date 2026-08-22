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
    effective_campaign_rules,
    enabled_campaigns,
)
from wb.core.runtime import write_heartbeat
from wb.core.wb_api_client import get_adverts, get_budget, get_stats, get_stock_by_nm, resolve_write_verification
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


def rule_delay_seconds(rules: dict[str, Any], key: str, default: float = 0) -> float:
    value = rules.get(key, default)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return float(default)
    return max(0.0, float(value))


def sleep_with_heartbeat(root: Path, timezone: ZoneInfo, seconds: float) -> None:
    if seconds <= 0:
        return
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 5))
        write_heartbeat(root, datetime.now(timezone))


def log_api_stage(
    db: sqlite3.Connection,
    timezone: ZoneInfo,
    stage: str,
    status: str,
    elapsed_seconds: float,
    wait_seconds: float = 0,
    details: dict[str, Any] | None = None,
) -> None:
    payload = {
        "stage": stage,
        "status": status,
        "elapsed_seconds": round(elapsed_seconds, 2),
        "wait_seconds": round(wait_seconds, 2),
    }
    if details:
        payload.update(details)
    level = "info" if status == "success" else "warning"
    log_system_event(
        db,
        datetime.now(timezone).isoformat(timespec="seconds"),
        level,
        f"budget_api_stage: {json.dumps(payload, ensure_ascii=False)}",
    )


def fetch_stage(
    db: sqlite3.Connection,
    timezone: ZoneInfo,
    root: Path,
    stage: str,
    wait_seconds: float,
    details: dict[str, Any],
    fetch: Any,
) -> Any:
    started = time.monotonic()
    try:
        result = fetch()
    except Exception as exc:
        log_api_stage(
            db,
            timezone,
            stage,
            "failed",
            time.monotonic() - started,
            0,
            {**details, "error": str(exc)},
        )
        raise
    log_api_stage(db, timezone, stage, "success", time.monotonic() - started, wait_seconds, details)
    sleep_with_heartbeat(root, timezone, wait_seconds)
    return result


def fetch_campaign_budgets(
    token: str,
    campaign_items: list[dict[str, Any]],
    rules: dict[str, Any],
    db: sqlite3.Connection,
    timezone: ZoneInfo,
    root: Path,
) -> dict[int, float | None]:
    budgets: dict[int, float | None] = {}
    interval_seconds = rule_delay_seconds(rules, "budget_request_interval_seconds", 0)
    started = time.monotonic()
    for index, item in enumerate(campaign_items):
        campaign_id = int(item["id"])
        try:
            budget = get_budget(token, campaign_id)
        except Exception as exc:
            log_api_stage(
                db,
                timezone,
                "budgets",
                "failed",
                time.monotonic() - started,
                0,
                {
                    "campaign_id": campaign_id,
                    "campaign_count": len(campaign_items),
                    "completed_count": index,
                    "error": str(exc),
                },
            )
            raise
        budget_total = budget.get("total") if isinstance(budget, dict) else None
        budgets[campaign_id] = float(budget_total) if isinstance(budget_total, (int, float)) else None
        if index < len(campaign_items) - 1:
            sleep_with_heartbeat(root, timezone, interval_seconds)
    log_api_stage(
        db,
        timezone,
        "budgets",
        "success",
        time.monotonic() - started,
        interval_seconds,
        {"campaign_count": len(campaign_items)},
    )
    return budgets


def campaign_nm_ids_from_adverts(adverts: dict[int, dict[str, Any]]) -> list[int]:
    nm_ids: set[int] = set()
    for advert in adverts.values():
        for nm in advert.get("nm_settings") or []:
            nm_id = nm.get("nm_id") or nm.get("nmId")
            if nm_id is not None:
                nm_ids.add(int(nm_id))
    return sorted(nm_ids)


def filter_stock_by_nm_ids(
    stock_by_nm: dict[int, dict[str, Any]],
    nm_ids: list[int],
) -> dict[int, dict[str, Any]]:
    requested = {int(nm_id) for nm_id in nm_ids}
    return {nm_id: row for nm_id, row in stock_by_nm.items() if nm_id in requested}


def missing_stock_nm_ids(stock_by_nm: dict[int, dict[str, Any]], nm_ids: list[int]) -> list[int]:
    existing = set(stock_by_nm)
    return [int(nm_id) for nm_id in nm_ids if int(nm_id) not in existing]


def merge_stock_skus_from_cache(
    stock_by_nm: dict[int, dict[str, Any]],
    cached_stock_by_nm: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    for nm_id, row in stock_by_nm.items():
        cached_skus = (cached_stock_by_nm.get(nm_id) or {}).get("skus") or set()
        if cached_skus and not row.get("skus"):
            row["skus"] = set(str(sku) for sku in cached_skus)
    return stock_by_nm


def normalize_stock_cache(stock_by_nm: dict[int, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    normalized: dict[str, dict[str, Any]] = {}
    for nm_id, row in stock_by_nm.items():
        skus = row.get("skus") or []
        normalized[str(nm_id)] = {
            "quantity": int(row.get("quantity") or 0),
            "quantityFull": int(row.get("quantityFull") or 0),
            "skus": sorted(str(sku) for sku in skus),
        }
    return normalized


def restore_stock_cache(rows: dict[str, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    restored: dict[int, dict[str, Any]] = {}
    for nm_id, row in rows.items():
        restored[int(nm_id)] = {
            "quantity": int(row.get("quantity") or 0),
            "quantityFull": int(row.get("quantityFull") or 0),
            "skus": set(str(sku) for sku in row.get("skus") or []),
        }
    return restored


def stock_cache_from_latest_checks(
    db: sqlite3.Connection,
    before_at: datetime | None = None,
) -> tuple[datetime, dict[int, dict[str, Any]]] | None:
    cutoff = before_at.isoformat(timespec="seconds") if before_at else None
    latest = db.execute(
        """
        SELECT max(checked_at)
        FROM checks
        WHERE quantity IS NOT NULL
          AND quantity != ''
          AND nm_ids IS NOT NULL
          AND nm_ids != ''
          AND (? IS NULL OR checked_at <= ?)
        """,
        (cutoff, cutoff),
    ).fetchone()[0]
    if not latest:
        return None

    rows = db.execute(
        """
        SELECT nm_ids, skus, quantity, quantity_full
        FROM checks
        WHERE checked_at = ?
          AND quantity IS NOT NULL
          AND quantity != ''
          AND nm_ids IS NOT NULL
          AND nm_ids != ''
        """,
        (latest,),
    ).fetchall()
    stock_by_nm: dict[int, dict[str, Any]] = {}
    for nm_ids_raw, skus_raw, quantity_raw, quantity_full_raw in rows:
        nm_ids = [int(part) for part in str(nm_ids_raw).split("|") if part.strip()]
        if not nm_ids:
            continue
        skus = {part for part in str(skus_raw or "").split("|") if part}
        quantity = int(quantity_raw or 0)
        quantity_full = int(quantity_full_raw or 0)
        stock_by_nm[nm_ids[0]] = {
            "quantity": quantity,
            "quantityFull": quantity_full,
            "skus": skus,
        }
        for nm_id in nm_ids[1:]:
            stock_by_nm.setdefault(nm_id, {"quantity": 0, "quantityFull": 0, "skus": set(skus)})

    if not stock_by_nm:
        return None
    return datetime.fromisoformat(str(latest)), stock_by_nm


def load_stock_cache(root: Path) -> tuple[datetime, dict[int, dict[str, Any]]] | None:
    path = root / "logs" / "stock_cache.json"
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not payload.get("fetched_at"):
        return None
    fetched_at = datetime.fromisoformat(str(payload["fetched_at"]))
    rows = payload.get("stock_by_nm") or {}
    if not isinstance(rows, dict):
        return None
    return fetched_at, restore_stock_cache(rows)


def load_stock_last_attempt(root: Path) -> datetime | None:
    path = root / "logs" / "stock_cache.json"
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw = payload.get("last_attempt_at") or payload.get("fetched_at")
    if not raw:
        return None
    return datetime.fromisoformat(str(raw))


def write_stock_cache_payload(root: Path, payload: dict[str, Any]) -> None:
    path = root / "logs" / "stock_cache.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(path)


def save_stock_attempt(root: Path, timezone: ZoneInfo, error: str) -> None:
    path = root / "logs" / "stock_cache.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:
        payload = {}
    payload["last_attempt_at"] = datetime.now(timezone).isoformat(timespec="seconds")
    payload["last_attempt_error"] = error
    write_stock_cache_payload(root, payload)


def save_stock_cache(root: Path, timezone: ZoneInfo, stock_by_nm: dict[int, dict[str, Any]]) -> None:
    fetched_at = datetime.now(timezone).isoformat(timespec="seconds")
    payload = {
        "fetched_at": fetched_at,
        "last_attempt_at": fetched_at,
        "last_attempt_error": "",
        "stock_by_nm": normalize_stock_cache(stock_by_nm),
    }
    write_stock_cache_payload(root, payload)


def use_stale_stock_cache(
    db: sqlite3.Connection,
    timezone: ZoneInfo,
    started: float,
    source: str,
    fetched_at: datetime,
    stock_by_nm: dict[int, dict[str, Any]],
    ttl_seconds: float,
    extra: dict[str, Any] | None = None,
) -> dict[int, dict[str, Any]]:
    age_seconds = max(0.0, (datetime.now(timezone) - fetched_at.astimezone(timezone)).total_seconds())
    details = {
        "source": source,
        "age_seconds": round(age_seconds, 2),
        "ttl_seconds": round(ttl_seconds, 2),
        "nm_count": len(stock_by_nm),
    }
    if extra:
        details.update(extra)
    log_api_stage(db, timezone, "stock_cache_stale", "success", time.monotonic() - started, 0, details)
    return stock_by_nm


def fetch_stock_with_cache(
    token: str,
    nm_ids: list[int],
    rules: dict[str, Any],
    db: sqlite3.Connection,
    timezone: ZoneInfo,
    root: Path,
) -> dict[int, dict[str, Any]]:
    requested_nm_ids = sorted({int(nm_id) for nm_id in nm_ids})
    ttl_seconds = rule_delay_seconds(rules, "stock_cache_ttl_seconds", 0)
    started = time.monotonic()
    try:
        cache = load_stock_cache(root)
        if cache is not None:
            fetched_at, stock_by_nm = cache
            cache = (fetched_at, filter_stock_by_nm_ids(stock_by_nm, requested_nm_ids))
    except Exception as exc:
        cache = None
        log_api_stage(
            db,
            timezone,
            "stock_cache",
            "failed",
            time.monotonic() - started,
            0,
            {"error": str(exc)},
        )
    try:
        last_attempt_at = load_stock_last_attempt(root)
    except Exception as exc:
        last_attempt_at = None
        log_api_stage(
            db,
            timezone,
            "stock_cache_attempt",
            "failed",
            time.monotonic() - started,
            0,
            {"error": str(exc)},
        )
    cache_source = "file"
    if cache is None:
        cache = stock_cache_from_latest_checks(db, last_attempt_at)
        cache_source = "checks"
        if cache is not None:
            fetched_at, stock_by_nm = cache
            cache = (fetched_at, filter_stock_by_nm_ids(stock_by_nm, requested_nm_ids))
        if cache is not None:
            fetched_at, stock_by_nm = cache
            log_api_stage(
                db,
                timezone,
                "stock_cache_recovered",
                "success",
                time.monotonic() - started,
                0,
                {
                    "source": cache_source,
                    "fetched_at": fetched_at.isoformat(timespec="seconds"),
                    "cutoff": last_attempt_at.isoformat(timespec="seconds") if last_attempt_at else "",
                    "nm_count": len(stock_by_nm),
                    "requested_nm_count": len(requested_nm_ids),
                },
            )
    if cache and ttl_seconds > 0:
        fetched_at, stock_by_nm = cache
        missing_nm_ids = missing_stock_nm_ids(stock_by_nm, requested_nm_ids)
        age_seconds = max(0.0, (datetime.now(timezone) - fetched_at.astimezone(timezone)).total_seconds())
        if age_seconds < ttl_seconds and not missing_nm_ids:
            log_api_stage(
                db,
                timezone,
                "stock_cache",
                "success",
                time.monotonic() - started,
                0,
                {
                    "age_seconds": round(age_seconds, 2),
                    "ttl_seconds": round(ttl_seconds, 2),
                    "nm_count": len(stock_by_nm),
                    "requested_nm_count": len(requested_nm_ids),
                },
            )
            return stock_by_nm
        if age_seconds < ttl_seconds:
            log_api_stage(
                db,
                timezone,
                "stock_cache",
                "partial",
                time.monotonic() - started,
                0,
                {
                    "age_seconds": round(age_seconds, 2),
                    "ttl_seconds": round(ttl_seconds, 2),
                    "nm_count": len(stock_by_nm),
                    "requested_nm_count": len(requested_nm_ids),
                    "missing_nm_count": len(missing_nm_ids),
                },
            )
        else:
            log_api_stage(
                db,
                timezone,
                "stock_cache",
                "expired",
                time.monotonic() - started,
                0,
                {
                    "age_seconds": round(age_seconds, 2),
                    "ttl_seconds": round(ttl_seconds, 2),
                    "nm_count": len(stock_by_nm),
                    "requested_nm_count": len(requested_nm_ids),
                },
            )
    elif cache and ttl_seconds <= 0:
        fetched_at, stock_by_nm = cache
        missing_nm_ids = missing_stock_nm_ids(stock_by_nm, requested_nm_ids)
        if missing_nm_ids:
            log_api_stage(
                db,
                timezone,
                "stock_cache",
                "partial",
                time.monotonic() - started,
                0,
                {
                    "ttl_seconds": round(ttl_seconds, 2),
                    "nm_count": len(stock_by_nm),
                    "requested_nm_count": len(requested_nm_ids),
                    "missing_nm_count": len(missing_nm_ids),
                },
            )
        else:
            log_api_stage(
                db,
                timezone,
                "stock_cache",
                "disabled",
                time.monotonic() - started,
                0,
                {
                    "ttl_seconds": round(ttl_seconds, 2),
                    "nm_count": len(stock_by_nm),
                    "requested_nm_count": len(requested_nm_ids),
                },
            )

    if ttl_seconds > 0 and last_attempt_at:
        attempt_age_seconds = max(0.0, (datetime.now(timezone) - last_attempt_at.astimezone(timezone)).total_seconds())
        if attempt_age_seconds < ttl_seconds:
            if cache is not None:
                fetched_at, stock_by_nm = cache
                return use_stale_stock_cache(
                    db,
                    timezone,
                    started,
                    cache_source,
                    fetched_at,
                    stock_by_nm,
                    ttl_seconds,
                    {
                        "reason": "stock_request_cooldown",
                        "last_attempt_age_seconds": round(attempt_age_seconds, 2),
                        "requested_nm_count": len(requested_nm_ids),
                    },
                )
            log_api_stage(
                db,
                timezone,
                "stock_cooldown",
                "blocked",
                time.monotonic() - started,
                0,
                {
                    "last_attempt_age_seconds": round(attempt_age_seconds, 2),
                    "ttl_seconds": round(ttl_seconds, 2),
                    "has_success_cache": bool(cache),
                    "requested_nm_count": len(requested_nm_ids),
                },
            )
            raise RuntimeError(
                "stock_request_cooldown: "
                f"last_attempt_age_seconds={round(attempt_age_seconds, 2)} ttl_seconds={round(ttl_seconds, 2)}"
            )

    try:
        stock_by_nm = fetch_stage(
            db,
            timezone,
            root,
            "stock",
            rule_delay_seconds(rules, "stock_stage_wait_seconds", 0),
            {
                "source": "stocks-report/wb-warehouses",
                "requested_nm_count": len(requested_nm_ids),
                "cache_ttl_seconds": round(ttl_seconds, 2),
            },
            lambda: get_stock_by_nm(token, requested_nm_ids),
        )
    except Exception as exc:
        save_stock_attempt(root, timezone, str(exc))
        if cache is not None:
            fetched_at, cached_stock_by_nm = cache
            return use_stale_stock_cache(
                db,
                timezone,
                started,
                cache_source,
                fetched_at,
                cached_stock_by_nm,
                ttl_seconds,
                {
                    "reason": "stock_fetch_failed",
                    "error": str(exc),
                    "requested_nm_count": len(requested_nm_ids),
                },
            )
        raise
    if cache is not None:
        _, cached_stock_by_nm = cache
        stock_by_nm = merge_stock_skus_from_cache(stock_by_nm, cached_stock_by_nm)
    save_stock_cache(root, timezone, stock_by_nm)
    return stock_by_nm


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
    skip_stock = bool(rules.get("skip_stock_check", False)) or any(
        sku.startswith(tuple(rules["stock_skip_prefixes"])) for sku in skus
    )
    stock_ok = skip_stock or quantity >= int(rules["stock_min"])
    if not stock_ok:
        return False
    if order_sum > 0:
        return spend / order_sum * 100 <= float(rules["spend_share_lt_pct"])
    no_order_spend_limit = rules.get("no_order_spend_limit")
    if no_order_spend_limit is not None:
        return spend < float(no_order_spend_limit)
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
        start_result = start_campaign(
            token,
            campaign_id,
            execution_key=f"{today}:{campaign_id}:{reason}:{datetime.now(timezone).isoformat(timespec='seconds')}",
        )
        ambiguous_request_id = str((start_result or {}).get("_dispatcher_ambiguous_request_id") or "")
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
        verification_succeeded = False
        verification_summary: dict[str, Any] = {}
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
            verification_succeeded = verification_succeeded or verify_success
            verification_summary = {"status": verify_status, "budget_total": verify_total}
            write_heartbeat(root, datetime.now(timezone))
        if ambiguous_request_id:
            resolve_write_verification(ambiguous_request_id, verification_succeeded, verification_summary)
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

    campaign_items = enabled_campaigns(config)
    round_started = time.monotonic()
    log_system_event(
        db,
        now.isoformat(timespec="seconds"),
        "info",
        "budget_api_round_start: "
        + json.dumps(
            {
                "campaign_count": len(campaign_items),
                "adverts_wait_seconds": rule_delay_seconds(rules, "adverts_stage_wait_seconds", 0),
                "stats_wait_seconds": rule_delay_seconds(rules, "stats_stage_wait_seconds", 0),
                "stock_wait_seconds": rule_delay_seconds(rules, "stock_stage_wait_seconds", 0),
                "stock_cache_ttl_seconds": rule_delay_seconds(rules, "stock_cache_ttl_seconds", 0),
                "budget_request_interval_seconds": rule_delay_seconds(rules, "budget_request_interval_seconds", 0),
            },
            ensure_ascii=False,
        ),
    )
    if not campaign_items:
        log_system_event(
            db,
            datetime.now(timezone).isoformat(timespec="seconds"),
            "info",
            "budget_api_round_ready: " + json.dumps({"campaign_count": 0, "elapsed_seconds": 0}, ensure_ascii=False),
        )
        return

    adverts = fetch_stage(
        db,
        timezone,
        root,
        "adverts",
        rule_delay_seconds(rules, "adverts_stage_wait_seconds", 0),
        {"campaign_count": len(ids)},
        lambda: get_adverts(token, ids),
    )
    stats_by_id = fetch_stage(
        db,
        timezone,
        root,
        "stats_today",
        rule_delay_seconds(rules, "stats_stage_wait_seconds", 0),
        {"campaign_count": len(ids), "date": today},
        lambda: get_stats(token, ids, today),
    )
    stock_nm_ids = campaign_nm_ids_from_adverts(adverts)
    stock_by_nm = fetch_stock_with_cache(token, stock_nm_ids, rules, db, timezone, root)
    budgets_by_campaign = fetch_campaign_budgets(token, campaign_items, rules, db, timezone, root)
    duplicate_policy = duplicate_model_policy(config, adverts, stats_by_id, stock_by_nm)
    log_system_event(
        db,
        datetime.now(timezone).isoformat(timespec="seconds"),
        "info",
        "budget_api_round_ready: "
        + json.dumps(
            {
                "campaign_count": len(campaign_items),
                "elapsed_seconds": round(time.monotonic() - round_started, 2),
            },
            ensure_ascii=False,
        ),
    )

    for item in campaign_items:
        campaign_id = int(item["id"])
        configured_name = item["name"]
        campaign_rules = effective_campaign_rules(rules, item)
        checked_at = now.isoformat(timespec="seconds")
        try:
            advert = adverts[campaign_id]
            status = advert.get("status")
            nm_ids, quantity, quantity_full, skus = campaign_stock_context(advert, stock_by_nm)

            budget_total = budgets_by_campaign.get(campaign_id)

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
                    campaign_rules,
                    recent_action,
                    usage,
                    auto_start_zero_budget,
                )
                if should_recheck_stats(decision, status, budget_total, campaign_rules, auto_start_zero_budget):
                    try:
                        sleep_with_heartbeat(
                            root,
                            timezone,
                            rule_delay_seconds(rules, "stats_recheck_wait_seconds", 0),
                        )
                        fresh_stat = fetch_stage(
                            db,
                            timezone,
                            root,
                            "stats_recheck",
                            0,
                            {"campaign_id": campaign_id, "date": today},
                            lambda: get_stats(token, [campaign_id], today),
                        ).get(campaign_id, {})
                        fresh_spend, fresh_order_sum, fresh_orders, fresh_views, fresh_ctr, fresh_spend_share = stats_metrics(fresh_stat)
                        fresh_decision = decide(
                            status,
                            budget_total,
                            quantity,
                            skus,
                            fresh_spend,
                            fresh_order_sum,
                            campaign_rules,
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
                    campaign_rules,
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
                sleep_with_heartbeat(
                    root,
                    timezone,
                    rule_delay_seconds(rules, "action_request_interval_seconds", 0),
                )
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
            sleep_with_heartbeat(
                root,
                timezone,
                rule_delay_seconds(rules, "action_request_interval_seconds", 0),
            )
            fresh_budget = fetch_stage(
                db,
                timezone,
                root,
                "action_fresh_budget",
                0,
                {"campaign_id": campaign_id},
                lambda: get_budget(token, campaign_id),
            )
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

            sleep_with_heartbeat(
                root,
                timezone,
                rule_delay_seconds(rules, "action_request_interval_seconds", 0),
            )
            topup_result = fetch_stage(
                db,
                timezone,
                root,
                "action_topup",
                0,
                {"campaign_id": campaign_id, "amount": int(rules["topup_amount"])},
                lambda: topup_campaign(
                    token,
                    campaign_id,
                    int(rules["topup_amount"]),
                    execution_key=f"{today}:{campaign_id}:{fresh_total}:{checked_at}",
                ),
            )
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
            ambiguous_request_id = str((topup_result or {}).get("_dispatcher_ambiguous_request_id") or "")
            if ambiguous_request_id:
                resolve_write_verification(
                    ambiguous_request_id,
                    topup_ok,
                    {"before_budget_total": fresh_total, "after_budget_total": after_topup_total},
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
                sleep_with_heartbeat(
                    root,
                    timezone,
                    rule_delay_seconds(rules, "action_request_interval_seconds", 3),
                )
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
