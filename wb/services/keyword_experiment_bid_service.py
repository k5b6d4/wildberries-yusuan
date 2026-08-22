"""Formal, test-id-bound execution for one search-keyword bid experiment.

The normal bid monitor must never call this module.  It is deliberately a
separate entry point because a human has to provide the test id and concrete
test price for the one permitted experiment write.
"""

from __future__ import annotations

from datetime import datetime
import json
import sqlite3
from typing import Any

from wb.actions.audit_log import (
    ActionRequest,
    ActionVerification,
    AuditEvent,
    record_action_request,
    record_audit_event,
    record_verification,
    set_action_request_status,
)
from wb.bids.bid_actions import apply_experiment_keyword_bid, verify_keyword_bids
from wb.bids.bid_models import KeywordPlan, SEARCH_RULE_NAME
from wb.bids.keyword_write_limits import (
    ACTION_CLASS_EXPERIMENT,
    keyword_limit_audit_fields,
    keyword_write_limit_state,
    keyword_write_limits,
)
from wb.core.wb_api_client import resolve_write_verification
from wb.services.keyword_experiment_baseline_service import (
    build_experiment_baseline,
    capture_active_experiment_snapshot,
    resolve_experiment_scope,
)
from wb.services.keyword_experiment_service import activate_experiment
from wb.storage.bid_sqlite_store import (
    get_keyword_experiment,
    log_bid_action,
    normalize_keyword,
)


EXPERIMENT_RULE_NAME = "search_keyword_experiment_lock_1.0"
EXPERIMENT_BID_ACTION_TYPE = "set_experiment_keyword_bid"
MAX_EXPERIMENT_HOURS = 48
MIN_BASELINE_DAYS = 7
BLOCKED_BID_EFFECT_STATUSES = {
    "pending_window",
    "lockout",
    "low_sample",
    "invalid_sample",
    "inconclusive_hold",
    "window_mismatch",
    "counter_regression",
    "funnel_inconsistent",
    "provisional_positive",
}


class ExperimentBidPreflightError(ValueError):
    """The requested test write is not safe or not authorized yet."""


class ExperimentBidAlreadyWrittenError(ExperimentBidPreflightError):
    """A test id has already consumed its single explicit bid write."""


def _record_from_cursor(cursor: sqlite3.Cursor, row: tuple[Any, ...] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(zip([column[0] for column in cursor.description or []], row, strict=True))


def _latest_check(db: sqlite3.Connection, experiment: dict[str, Any]) -> dict[str, Any]:
    cursor = db.execute(
        """
        SELECT id, checked_at, date, state, current_bid, target_bid, score, grade,
               decision, reason, r50, r61, r76, stats_json
        FROM bid_checks
        WHERE rule_name = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = 'search'
          AND norm_query = ?
          AND dry_run = 'false'
        ORDER BY checked_at DESC, id DESC
        LIMIT 1
        """,
        (
            SEARCH_RULE_NAME,
            int(experiment["campaign_id"]),
            int(experiment["nm_id"]),
            str(experiment["norm_query"]),
        ),
    )
    result = _record_from_cursor(cursor, cursor.fetchone())
    if result is None:
        raise ExperimentBidPreflightError("a current non-dry-run keyword bid check is required")
    try:
        result["stats"] = json.loads(str(result.pop("stats_json") or "{}"))
    except (TypeError, json.JSONDecodeError):
        raise ExperimentBidPreflightError("latest bid check has invalid statistics payload") from None
    return result


def _last_real_bid_action(db: sqlite3.Connection, experiment: dict[str, Any]) -> dict[str, Any] | None:
    cursor = db.execute(
        """
        SELECT id, checked_at, action, previous_bid, new_bid, success, message, rule_name
        FROM bid_actions
        WHERE campaign_id = ?
          AND nm_id = ?
          AND placement = 'search'
          AND norm_query = ?
          AND action IN ('set_keyword_bid', 'set_experiment_keyword_bid')
          AND success = 'true'
          AND dry_run = 'false'
        ORDER BY checked_at DESC, id DESC
        LIMIT 1
        """,
        (
            int(experiment["campaign_id"]),
            int(experiment["nm_id"]),
            str(experiment["norm_query"]),
        ),
    )
    return _record_from_cursor(cursor, cursor.fetchone())


def _has_prior_test_write(db: sqlite3.Connection, test_id: str) -> bool:
    try:
        row = db.execute(
            """
            SELECT 1
            FROM action_requests
            WHERE action_type = ? AND idempotency_key = ?
            LIMIT 1
            """,
            (EXPERIMENT_BID_ACTION_TYPE, f"keyword_experiment:{test_id}:set_bid"),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        raise ExperimentBidPreflightError("experiment action audit storage is unavailable") from exc
    return row is not None


def _active_scope_lock(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    normalized_keyword: str,
) -> dict[str, Any] | None:
    """Read the lock state without advancing expiry or mutating a readonly DB."""

    cursor = db.execute(
        """
        SELECT test_id, status, expires_at
        FROM keyword_experiments
        WHERE campaign_id = ?
          AND nm_id = ?
          AND normalized_keyword = ?
          AND status IN ('active', 'awaiting_review')
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (int(campaign_id), int(nm_id), normalized_keyword),
    )
    return _record_from_cursor(cursor, cursor.fetchone())


def _band_for_bid(bid: float, r50: float, r61: float, r76: float) -> tuple[str, float]:
    if bid >= r76:
        return "R76", bid - r76
    if bid >= r61:
        return "R61", bid - r61
    if bid >= r50:
        return "R50", bid - r50
    return "below_R50", bid - r50


def _parse_checked_at(value: str, now: datetime) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None and now.tzinfo is not None:
        return parsed.replace(tzinfo=now.tzinfo)
    return parsed


def _preflight_scope(experiment: dict[str, Any], now: datetime, rules: dict[str, Any]) -> dict[str, Any]:
    if experiment["status"] != "draft":
        raise ExperimentBidPreflightError("only a draft experiment can be activated and written once")
    if not 1 <= int(rules.get("duration_hours", MAX_EXPERIMENT_HOURS)) <= MAX_EXPERIMENT_HOURS:
        raise ExperimentBidPreflightError("experiment duration must be between 1 and 48 hours")
    if int(keyword_write_limits(rules)["hard"]) <= 0:
        raise ExperimentBidPreflightError("keyword daily change limit prevents an experiment write")
    return {
        "test_id": experiment["test_id"],
        "campaign_id": int(experiment["campaign_id"]),
        "nm_id": int(experiment["nm_id"]),
        "keyword": str(experiment["norm_query"]),
        "now": now,
    }


def preflight_experiment_bid(
    db: sqlite3.Connection,
    test_id: str,
    test_bid: int,
    now: datetime,
    rules: dict[str, Any],
    duration_hours: int = MAX_EXPERIMENT_HOURS,
) -> dict[str, Any]:
    """Prove that one exact draft is eligible before changing local state."""

    if isinstance(test_bid, bool) or int(test_bid) != test_bid or int(test_bid) <= 0:
        raise ExperimentBidPreflightError("test bid must be a positive integer")
    test_bid = int(test_bid)
    rules = dict(rules)
    rules["duration_hours"] = duration_hours
    experiment = get_keyword_experiment(db, test_id)
    scope_values = _preflight_scope(experiment, now, rules)
    if _has_prior_test_write(db, test_id):
        raise ExperimentBidAlreadyWrittenError("this test_id already has an experiment bid action")

    scope = resolve_experiment_scope(
        db,
        scope_values["campaign_id"],
        "search",
        scope_values["keyword"],
    )
    if scope.nm_id != scope_values["nm_id"]:
        raise ExperimentBidPreflightError("experiment nm_id no longer matches unique local history")
    existing_lock = _active_scope_lock(
        db,
        scope.campaign_id,
        scope.nm_id,
        normalize_keyword(scope.keyword),
    )
    if existing_lock is not None:
        raise ExperimentBidPreflightError("another active or awaiting-review experiment owns this exact scope")

    baseline = build_experiment_baseline(db, scope, now)
    rank_completeness = baseline["missingness"]["recent_7d_rank_stat_dates"]
    check_completeness = baseline["missingness"]["daily_latest_checks"]
    if (
        int(rank_completeness["expected_days"]) < MIN_BASELINE_DAYS
        or int(rank_completeness["present_days"]) < MIN_BASELINE_DAYS
        or rank_completeness["missing_days"]
        or int(check_completeness["present_days"]) < MIN_BASELINE_DAYS
        or float(check_completeness["current_bid_missing_rate"]) > 0
    ):
        raise ExperimentBidPreflightError("a complete seven-day rank and bid-check baseline is required")

    latest_check = _latest_check(db, experiment)
    try:
        baseline_bid = float(latest_check["current_bid"])
        r50 = float(latest_check["r50"])
        r61 = float(latest_check["r61"])
        r76 = float(latest_check["r76"])
    except (TypeError, ValueError):
        raise ExperimentBidPreflightError("latest check must contain current bid and R50/R61/R76") from None
    if test_bid == int(baseline_bid):
        raise ExperimentBidPreflightError("test bid must differ from the current bid")

    stats = latest_check["stats"]
    bid_effect = stats.get("bid_effect") if isinstance(stats.get("bid_effect"), dict) else {}
    effect_status = str(bid_effect.get("status") or "")
    if effect_status in BLOCKED_BID_EFFECT_STATUSES:
        raise ExperimentBidPreflightError(f"bid_effect={effect_status} blocks an experiment write")
    state = str(latest_check.get("state") or "").casefold()
    if (
        str(latest_check.get("decision") or "").casefold() == "disable"
        or state in {"disabled", "excluded"}
        or stats.get("semantic_mismatch_phrase")
    ):
        raise ExperimentBidPreflightError("keyword is semantically or automatically disabled")

    last_action = _last_real_bid_action(db, experiment)
    if last_action is None:
        raise ExperimentBidPreflightError("a prior real keyword bid action is required for the 24-hour guard")
    action_at = _parse_checked_at(str(last_action["checked_at"]), now)
    hours_since_action = (now - action_at).total_seconds() / 3600
    if hours_since_action <= 24:
        raise ExperimentBidPreflightError("latest real keyword action must be more than 24 hours old")
    cooldown_hours = float(rules.get("keyword_cooldown_seconds", 0)) / 3600
    if hours_since_action <= cooldown_hours:
        raise ExperimentBidPreflightError("keyword cooldown is still active")
    write_limit = keyword_write_limit_state(
        db,
        rules,
        now.date().isoformat(),
        int(experiment["campaign_id"]),
        int(experiment["nm_id"]),
        str(experiment["norm_query"]),
        ACTION_CLASS_EXPERIMENT,
    )
    if not write_limit["allowed"]:
        raise ExperimentBidPreflightError(str(write_limit["blocked_reason"]))

    baseline_band, baseline_buffer = _band_for_bid(baseline_bid, r50, r61, r76)
    test_band, test_buffer = _band_for_bid(float(test_bid), r50, r61, r76)
    return {
        "experiment": experiment,
        "scope": scope.as_dict(),
        "baseline": baseline,
        "latest_check": latest_check,
        "last_real_action": last_action,
        "hours_since_action": round(hours_since_action, 2),
        "daily_change_count": write_limit["total_writes_today"],
        "write_limit": write_limit,
        "test_bid": test_bid,
        "baseline_bid": baseline_bid,
        "bands": {
            "baseline_band": baseline_band,
            "baseline_buffer": round(baseline_buffer, 2),
            "test_band": test_band,
            "test_buffer": round(test_buffer, 2),
            "r50": r50,
            "r61": r61,
            "r76": r76,
        },
        "bid_effect_status": effect_status or "missing",
    }


def _experiment_plan(preflight: dict[str, Any]) -> KeywordPlan:
    experiment = preflight["experiment"]
    latest = preflight["latest_check"]
    bands = preflight["bands"]
    return KeywordPlan(
        campaign_id=int(experiment["campaign_id"]),
        campaign_name="keyword_experiment",
        nm_id=int(experiment["nm_id"]),
        keyword=str(experiment["norm_query"]),
        state=str(latest.get("state") or "active"),
        current_bid=float(preflight["baseline_bid"]),
        bid_source="keyword_experiment",
        target_bid=int(preflight["test_bid"]),
        delta=float(preflight["test_bid"]) - float(preflight["baseline_bid"]),
        score=float(latest["score"]) if latest.get("score") is not None else None,
        grade=str(latest["grade"] or ""),
        decision="change",
        reason=f"keyword_experiment:{experiment['test_id']}",
        r50=float(bands["r50"]),
        r61=float(bands["r61"]),
        r76=float(bands["r76"]),
        search_competitive=None,
        search_leader=None,
        search_top2=None,
        stats={"experiment_test_id": experiment["test_id"], "baseline": preflight["baseline"]},
    )


def _write_request(preflight: dict[str, Any], requested_by: str) -> ActionRequest:
    experiment = preflight["experiment"]
    latest = preflight["latest_check"]
    bands = preflight["bands"]
    window = preflight["baseline"]["windows"]["recent_7d"]
    return ActionRequest(
        action_type=EXPERIMENT_BID_ACTION_TYPE,
        source="keyword_experiment_bid_service",
        requested_by=requested_by,
        scope_type="keyword_experiment",
        scope_id=(
            f"{experiment['campaign_id']}:{experiment['nm_id']}:"
            f"{experiment['normalized_keyword']}"
        ),
        campaign_id=int(experiment["campaign_id"]),
        nm_id=int(experiment["nm_id"]),
        placement="search",
        norm_query=str(experiment["norm_query"]),
        previous_value_json={"bid": preflight["baseline_bid"], "band": bands["baseline_band"]},
        requested_value_json={
            "test_id": experiment["test_id"],
            "baseline_bid": preflight["baseline_bid"],
            "test_bid": preflight["test_bid"],
            "baseline_band": bands["baseline_band"],
            "test_band": bands["test_band"],
            "r50": bands["r50"],
            "r61": bands["r61"],
            "r76": bands["r76"],
            "avg_position": window["metrics"]["avg_position"],
            "stat_window": {
                "from": window["stat_date_from"],
                "to": window["stat_date_to"],
                "source_stat_dates": window["source_stat_dates"],
            },
            "bid_effect_status": preflight["bid_effect_status"],
            "latest_check_at": latest["checked_at"],
        },
        reason=str(experiment["hypothesis"]),
        rule_name=EXPERIMENT_RULE_NAME,
        dry_run=False,
        requires_approval=False,
        approval_status="explicit_test_id_and_bid",
        idempotency_key=f"keyword_experiment:{experiment['test_id']}:set_bid",
    )


def activate_and_apply_experiment_bid(
    db: sqlite3.Connection,
    token: str,
    test_id: str,
    test_bid: int,
    requested_by: str,
    now: datetime,
    rules: dict[str, Any],
    duration_hours: int = MAX_EXPERIMENT_HOURS,
) -> dict[str, Any]:
    """Activate one draft and submit its single verified experiment bid write."""

    preflight = preflight_experiment_bid(db, test_id, test_bid, now, rules, duration_hours)
    experiment = activate_experiment(
        db,
        test_id,
        duration_hours,
        requested_by,
        now,
        notes=f"test_bid={int(test_bid)}; formal test-id-bound bid write",
    )
    # The snapshot is deliberately taken while the lock is already active and
    # before the one permitted remote write.
    prewrite_snapshot = capture_active_experiment_snapshot(db, test_id, now)
    request_id = record_action_request(db, _write_request(preflight, requested_by), status="requested")
    record_audit_event(
        db,
        AuditEvent(
            action_request_id=request_id,
            event_type="write_dispatched",
            status="requested",
            message="Single experiment keyword bid write dispatched after lock validation.",
            payload_json={"test_id": test_id, "test_bid": int(test_bid)},
            actor=requested_by,
        ),
    )

    plan = _experiment_plan(preflight)
    write_limit = keyword_write_limit_state(
        db,
        rules,
        now.date().isoformat(),
        plan.campaign_id,
        plan.nm_id,
        plan.keyword,
        ACTION_CLASS_EXPERIMENT,
    )
    if not write_limit["allowed"]:
        raise ExperimentBidPreflightError(str(write_limit["blocked_reason"]))
    write_error = ""
    try:
        response = apply_experiment_keyword_bid(db, token, test_id, plan, now)
    except Exception as exc:  # lock expiry or transport errors still require a durable review record
        response = {"success": [], "failed": [{"norm_query": plan.keyword, "error": str(exc)}]}
        write_error = str(exc)
    success_items = response.get("success") or []
    failed_items = response.get("failed") or []
    api_success = any(
        isinstance(item, dict) and item.get("norm_query") == plan.keyword for item in success_items
    )
    failed = next(
        (
            item
            for item in failed_items
            if isinstance(item, dict) and item.get("norm_query") == plan.keyword
        ),
        {},
    )
    verification_error = ""
    try:
        verified = verify_keyword_bids(
            token,
            plan.campaign_id,
            plan.nm_id,
            [plan],
            [int(value) for value in rules.get("verify_delays_seconds", [10])],
        )
        actual_bid = verified.get(plan.keyword)
    except Exception as exc:
        actual_bid = None
        verification_error = str(exc)
    success = actual_bid == plan.target_bid
    dispatcher_request_id = str(failed.get("dispatcher_request_id") or "")
    dispatcher_verification_error = ""
    if dispatcher_request_id:
        try:
            resolve_write_verification(
                dispatcher_request_id,
                success,
                {"test_id": test_id, "keyword": plan.keyword, "verified_bid": actual_bid, "target_bid": plan.target_bid},
            )
        except Exception as exc:
            dispatcher_verification_error = str(exc)

    message = {
        "test_id": test_id,
        "api_response": "success" if api_success else failed or {"error": write_error},
        "verified_bid": actual_bid,
        "verification_error": verification_error,
        "dispatcher_verification_error": dispatcher_verification_error,
        "baseline_bid": preflight["baseline_bid"],
        "test_bid": plan.target_bid,
        "baseline_band": preflight["bands"]["baseline_band"],
        "test_band": preflight["bands"]["test_band"],
        "r50": plan.r50,
        "r61": plan.r61,
        "r76": plan.r76,
        "avg_position": preflight["baseline"]["windows"]["recent_7d"]["metrics"]["avg_position"],
        **keyword_limit_audit_fields(write_limit),
    }
    log_bid_action(
        db,
        {
            "action_date": now.date().isoformat(),
            "checked_at": now.isoformat(timespec="seconds"),
            "rule_name": EXPERIMENT_RULE_NAME,
            "campaign_id": plan.campaign_id,
            "campaign_name": plan.campaign_name,
            "nm_id": plan.nm_id,
            "placement": "search",
            "norm_query": plan.keyword,
            "action": EXPERIMENT_BID_ACTION_TYPE,
            "previous_bid": plan.current_bid,
            "new_bid": plan.target_bid,
            "delta": plan.delta,
            "dry_run": "false",
            "success": str(success).lower(),
            "message": json.dumps(message, ensure_ascii=False),
        },
    )
    record_verification(
        db,
        ActionVerification(
            action_request_id=request_id,
            verification_status="verified" if success else "failed",
            final_value_json={"bid": actual_bid},
            verification_json={
                "test_id": test_id,
                "api_success": api_success,
                "target_bid": plan.target_bid,
                "verified_bid": actual_bid,
            },
            error_message=verification_error or write_error or dispatcher_verification_error,
        ),
    )
    set_action_request_status(db, request_id, "applied" if success else "failed")
    record_audit_event(
        db,
        AuditEvent(
            action_request_id=request_id,
            event_type="write_verified",
            status="applied" if success else "failed",
            message="Experiment keyword bid read-back verification completed.",
            payload_json={"test_id": test_id, "target_bid": plan.target_bid, "verified_bid": actual_bid},
            actor=requested_by,
        ),
    )
    return {
        "experiment": get_keyword_experiment(db, test_id),
        "preflight": preflight,
        "prewrite_snapshot": prewrite_snapshot,
        "action_request_id": request_id,
        "response": response,
        "verified_bid": actual_bid,
        "success": success,
    }


__all__ = [
    "EXPERIMENT_BID_ACTION_TYPE",
    "EXPERIMENT_RULE_NAME",
    "MAX_EXPERIMENT_HOURS",
    "ExperimentBidAlreadyWrittenError",
    "ExperimentBidPreflightError",
    "activate_and_apply_experiment_bid",
    "preflight_experiment_bid",
]
