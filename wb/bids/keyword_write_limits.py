"""Per-keyword daily write classes, counters, and limit decisions."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

ACTION_CLASS_NORMAL = "normal"
ACTION_CLASS_SAFETY = "safety"
ACTION_CLASS_FORCE_DISABLE = "force_disable"
ACTION_CLASS_EXPERIMENT = "experiment"
ACTION_CLASSES = {
    ACTION_CLASS_NORMAL,
    ACTION_CLASS_SAFETY,
    ACTION_CLASS_FORCE_DISABLE,
    ACTION_CLASS_EXPERIMENT,
}


def keyword_action_class(action: str, reason: str) -> str:
    normalized_action = str(action or "")
    normalized_reason = str(reason or "")
    if normalized_action == "set_experiment_keyword_bid" or "keyword_experiment:" in normalized_reason:
        return ACTION_CLASS_EXPERIMENT
    if "semantic_mismatch_force_disable" in normalized_reason:
        return ACTION_CLASS_FORCE_DISABLE
    if normalized_action == "disable_keyword":
        return ACTION_CLASS_SAFETY
    if any(marker in normalized_reason for marker in (
        "effect_downshift", "waste", "rollback", "zero_order_R50_cap", "non_ab_high_bid_cap",
    )):
        return ACTION_CLASS_SAFETY
    return ACTION_CLASS_NORMAL


def plan_action_class(decision: str, reason: str) -> str:
    action = "disable_keyword" if decision == "disable" else "set_keyword_bid"
    return keyword_action_class(action, reason)


def keyword_write_limits(rules: dict[str, Any]) -> dict[str, Any]:
    split = bool(rules.get("_keyword_split_limits_configured", False))
    # Small test/service rule dictionaries historically omitted this key and
    # inherited the application's six-write default.
    legacy = max(0, int(rules.get("keyword_daily_change_limit", 6)))
    if not split:
        return {
            "mode": "legacy",
            "normal": legacy,
            "safety": legacy,
            "hard": legacy,
        }
    return {
        "mode": "split",
        "normal": max(0, int(rules["keyword_daily_normal_change_limit"])),
        "safety": max(0, int(rules["keyword_daily_safety_change_limit"])),
        "hard": max(0, int(rules["keyword_daily_hard_write_limit"])),
    }


def _stored_action_class(action: str, raw_message: Any) -> str:
    try:
        message = json.loads(str(raw_message or "{}"))
    except (TypeError, json.JSONDecodeError):
        message = {}
    stored = str(message.get("action_class") or "") if isinstance(message, dict) else ""
    if stored in ACTION_CLASSES:
        return stored
    reason = str(message.get("reason") or "") if isinstance(message, dict) else ""
    return keyword_action_class(action, reason)


def keyword_daily_write_counts(
    db: sqlite3.Connection,
    day: str,
    campaign_id: int,
    nm_id: int,
    placement: str,
    norm_query: str,
) -> dict[str, int]:
    rows = db.execute(
        """
        SELECT action, message
        FROM bid_actions
        WHERE action_date = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = ?
          AND COALESCE(norm_query, '') = COALESCE(?, '')
          AND dry_run = 'false'
          AND action IN ('set_keyword_bid', 'disable_keyword', 'set_experiment_keyword_bid')
        """,
        (day, int(campaign_id), int(nm_id), placement, norm_query or ""),
    ).fetchall()
    counts = {
        "normal_changes_today": 0,
        "safety_changes_today": 0,
        "force_disables_today": 0,
        "experiment_writes_today": 0,
        "total_writes_today": len(rows),
    }
    key_by_class = {
        ACTION_CLASS_NORMAL: "normal_changes_today",
        ACTION_CLASS_SAFETY: "safety_changes_today",
        ACTION_CLASS_FORCE_DISABLE: "force_disables_today",
        ACTION_CLASS_EXPERIMENT: "experiment_writes_today",
    }
    for action, message in rows:
        counts[key_by_class[_stored_action_class(str(action), message)]] += 1
    return counts


def keyword_write_limit_state(
    db: sqlite3.Connection,
    rules: dict[str, Any],
    day: str,
    campaign_id: int,
    nm_id: int,
    norm_query: str,
    action_class: str,
    pending_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    counts = keyword_daily_write_counts(db, day, campaign_id, nm_id, "search", norm_query)
    pending = pending_counts or {}
    for key in counts:
        counts[key] += int(pending.get(key, 0))
    limits = keyword_write_limits(rules)
    blocked_reason: str | None = None
    applied_limit = f"hard:{limits['hard']}"
    if counts["total_writes_today"] >= limits["hard"]:
        blocked_reason = "keyword_daily_hard_write_limit"
    elif limits["mode"] == "legacy":
        applied_limit = f"legacy_hard:{limits['hard']}"
    elif action_class == ACTION_CLASS_NORMAL:
        applied_limit = f"normal:{limits['normal']}"
        if counts["normal_changes_today"] >= limits["normal"]:
            blocked_reason = "keyword_daily_normal_change_limit"
    elif action_class == ACTION_CLASS_SAFETY:
        applied_limit = f"safety:{limits['safety']}"
        if counts["safety_changes_today"] >= limits["safety"]:
            blocked_reason = "keyword_daily_safety_change_limit"
    elif action_class == ACTION_CLASS_FORCE_DISABLE:
        applied_limit = f"force_disable_hard:{limits['hard']}"
    elif action_class == ACTION_CLASS_EXPERIMENT:
        applied_limit = f"experiment_hard:{limits['hard']}"
    else:
        raise ValueError(f"unknown keyword action class: {action_class}")
    return {
        "allowed": blocked_reason is None,
        "blocked_reason": blocked_reason,
        "action_class": action_class,
        **counts,
        "applied_limit": applied_limit,
        "limits": limits,
        "bypasses_normal_limit": action_class in {ACTION_CLASS_FORCE_DISABLE, ACTION_CLASS_EXPERIMENT},
        "bypasses_safety_limit": action_class in {ACTION_CLASS_FORCE_DISABLE, ACTION_CLASS_EXPERIMENT},
        "bypasses_hard_limit": False,
    }


def keyword_limit_audit_fields(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "action_class": state.get("action_class"),
        "normal_changes_today": int(state.get("normal_changes_today") or 0),
        "safety_changes_today": int(state.get("safety_changes_today") or 0),
        "total_writes_today": int(state.get("total_writes_today") or 0),
        "applied_limit": state.get("applied_limit"),
        "bypasses_normal_limit": bool(state.get("bypasses_normal_limit", False)),
        "bypasses_safety_limit": bool(state.get("bypasses_safety_limit", False)),
        "bypasses_hard_limit": bool(state.get("bypasses_hard_limit", False)),
    }


__all__ = [
    "ACTION_CLASS_NORMAL",
    "ACTION_CLASS_SAFETY",
    "ACTION_CLASS_FORCE_DISABLE",
    "ACTION_CLASS_EXPERIMENT",
    "keyword_action_class",
    "plan_action_class",
    "keyword_write_limits",
    "keyword_daily_write_counts",
    "keyword_write_limit_state",
    "keyword_limit_audit_fields",
]
