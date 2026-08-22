"""Fixed-natural-day post-write observations for search keyword bids.

This module deliberately reads only persisted daily keyword snapshots after an
action.  It never uses rolling-history totals to derive a post-bid increment.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import sqlite3
from typing import Any

from wb.storage.bid_sqlite_store import (
    keyword_bid_observation_for_action,
    keyword_daily_metric_rows,
    latest_keyword_rebaseline_observation,
    normalize_keyword,
    start_keyword_bid_observation,
    update_keyword_bid_observation,
)


METRIC_KEYS = ("views", "clicks", "atbs", "orders", "shks", "spend")


def _as_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return row
    if isinstance(row, sqlite3.Row):
        return dict(row)
    return {}


def _json(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(str(value or "{}"))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def metrics(value: dict[str, Any] | None) -> dict[str, float]:
    source = value or {}
    return {key: float(source.get(key) or 0) for key in METRIC_KEYS}


def snapshot_from_rank_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row or not row.get("stat_date"):
        return None
    return {
        "stat_date": str(row["stat_date"]),
        "source_collected_at": row.get("source_collected_at"),
        "avg_position": row.get("avg_position"),
        "metrics": metrics(row),
    }


def start_observation_after_keyword_write(
    db: sqlite3.Connection,
    *,
    action_id: int,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    action_date: str,
    captured_at: datetime,
    daily_snapshot: dict[str, Any] | None,
) -> int | None:
    """Persist an action-time daily baseline after successful verification.

    A missing same-day snapshot is explicit.  It is never replaced with a
    rolling-window value or a fabricated zero baseline.
    """

    snapshot = daily_snapshot if isinstance(daily_snapshot, dict) else None
    usable = bool(snapshot and snapshot.get("stat_date") == action_date and isinstance(snapshot.get("metrics"), dict))
    quality = {
        "valid": usable,
        "status": "valid" if usable else "baseline_unavailable",
        "window_mode": "daily_fixed",
        "source_stat_date": snapshot.get("stat_date") if snapshot else None,
        "source_collected_at": snapshot.get("source_collected_at") if snapshot else None,
    }
    return start_keyword_bid_observation(
        db,
        {
            "action_id": int(action_id),
            "legacy_action_id": None,
            "campaign_id": int(campaign_id),
            "nm_id": int(nm_id),
            "norm_query": keyword,
            "normalized_keyword": normalize_keyword(keyword),
            "status": "active" if usable else "baseline_unavailable",
            "mode": "action",
            "started_at": captured_at.isoformat(timespec="seconds"),
            "baseline_date": action_date if usable else None,
            "baseline_captured_at": captured_at.isoformat(timespec="seconds") if usable else None,
            "baseline_metrics_json": snapshot.get("metrics") if usable else None,
            "latest_metrics_json": None,
            "data_quality_json": quality,
            "last_evaluated_at": None,
            "decision": "pending_window" if usable else "hold",
            "reason": "keyword_bid_daily_fixed_baseline" if usable else "keyword_bid_baseline_unavailable",
            "completed_at": None,
        },
    )


def start_legacy_rebaseline(
    db: sqlite3.Connection,
    *,
    legacy_action_id: int,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    captured_at: datetime,
    daily_snapshot: dict[str, Any] | None,
) -> int | None:
    """Create one idempotent, local-only baseline for a legacy rolling mismatch."""

    snapshot = daily_snapshot if isinstance(daily_snapshot, dict) else None
    usable = bool(snapshot and snapshot.get("stat_date") and isinstance(snapshot.get("metrics"), dict))
    quality = {
        "valid": usable,
        "status": "valid" if usable else "baseline_unavailable",
        "window_mode": "daily_fixed",
        "legacy_reason": "legacy_rolling_window_mismatch",
        "source_stat_date": snapshot.get("stat_date") if snapshot else None,
        "source_collected_at": snapshot.get("source_collected_at") if snapshot else None,
    }
    return start_keyword_bid_observation(
        db,
        {
            "action_id": None,
            "legacy_action_id": int(legacy_action_id),
            "campaign_id": int(campaign_id),
            "nm_id": int(nm_id),
            "norm_query": keyword,
            "normalized_keyword": normalize_keyword(keyword),
            "status": "rebaseline_observing" if usable else "baseline_unavailable",
            "mode": "rebaseline",
            "started_at": captured_at.isoformat(timespec="seconds"),
            "baseline_date": snapshot.get("stat_date") if usable else None,
            "baseline_captured_at": captured_at.isoformat(timespec="seconds") if usable else None,
            "baseline_metrics_json": snapshot.get("metrics") if usable else None,
            "latest_metrics_json": None,
            "data_quality_json": quality,
            "last_evaluated_at": None,
            "decision": "hold",
            "reason": "legacy_rolling_window_mismatch_rebaseline",
            "completed_at": None,
        },
    )


def observation_for_last_action(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    action_id: int | None,
) -> sqlite3.Row | None:
    if action_id is not None:
        observation = keyword_bid_observation_for_action(db, int(action_id))
        if observation is not None:
            return observation
    return latest_keyword_rebaseline_observation(db, campaign_id, nm_id, keyword, action_id)


def hydrate_missing_baseline(
    db: sqlite3.Connection,
    observation: Any,
    daily_snapshot: dict[str, Any] | None,
    now: datetime,
) -> bool:
    """Recover a missing legacy baseline as a new local daily observation start."""

    row = _as_dict(observation)
    if str(row.get("status") or "") != "baseline_unavailable":
        return False
    snapshot = daily_snapshot if isinstance(daily_snapshot, dict) else None
    if not snapshot or not snapshot.get("stat_date") or not isinstance(snapshot.get("metrics"), dict):
        return False
    mode = str(row.get("mode") or "action")
    recovered_from_latest = str(snapshot["stat_date"]) != now.date().isoformat()
    update_keyword_bid_observation(
        db,
        int(row["id"]),
        status="rebaseline_observing" if mode == "rebaseline" else "active",
        baseline_date=str(snapshot["stat_date"]),
        baseline_captured_at=now.isoformat(timespec="seconds"),
        baseline_metrics_json=snapshot["metrics"],
        data_quality_json={
            "valid": True,
            "status": "valid",
            "window_mode": "daily_fixed",
            "baseline_recovered": True,
            "rebaseline_from_latest_available_daily_snapshot": recovered_from_latest,
            "source_stat_date": snapshot["stat_date"],
            "source_collected_at": snapshot.get("source_collected_at"),
        },
        last_evaluated_at=now.isoformat(timespec="seconds"),
        decision="pending_window",
        reason=(
            "keyword_bid_daily_fixed_baseline_recovered"
            if not recovered_from_latest
            else "keyword_bid_daily_fixed_baseline_recovered_from_latest_snapshot"
        ),
    )
    return True


def _days(start_date: str, end_date: str) -> list[str]:
    start = datetime.fromisoformat(start_date).date()
    end = datetime.fromisoformat(end_date).date()
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


def fixed_daily_sample(
    db: sqlite3.Connection,
    observation: Any,
    now: datetime,
) -> dict[str, Any]:
    """Build post-write metrics from one latest snapshot per natural day."""

    row = _as_dict(observation)
    baseline = _json(row.get("baseline_metrics_json"))
    baseline_date = str(row.get("baseline_date") or "")
    if not baseline_date:
        return {
            "valid": False,
            "status": "baseline_unavailable",
            "errors": [{"code": "baseline_unavailable"}],
            "post_metrics": {},
        }

    snapshots = keyword_daily_metric_rows(
        db,
        int(row["campaign_id"]),
        int(row["nm_id"]),
        str(row["norm_query"]),
        baseline_date,
        now.date().isoformat(),
    )
    by_date = {str(item["stat_date"]): item for item in snapshots}
    expected_dates = _days(baseline_date, now.date().isoformat())
    completed_dates = expected_dates[:-1] if expected_dates and expected_dates[-1] == now.date().isoformat() else expected_dates
    missing = [date for date in completed_dates if date not in by_date and date != baseline_date]
    baseline_metrics = metrics(baseline)
    action_day = metrics(by_date.get(baseline_date) or baseline)
    action_day_delta = {key: round(action_day[key] - baseline_metrics[key], 4) for key in METRIC_KEYS}
    errors: list[dict[str, Any]] = []
    regressions = {
        key: value for key, value in action_day_delta.items()
        if (key != "spend" and value < 0) or (key == "spend" and value < -0.05)
    }
    if regressions:
        errors.append({"code": "counter_regression", "fields": regressions})
    if missing:
        errors.append({"code": "missing_daily_snapshot", "dates": missing})

    total = dict(action_day_delta)
    for date in expected_dates:
        if date == baseline_date or date not in by_date:
            continue
        day_metrics = metrics(by_date[date])
        for key in METRIC_KEYS:
            total[key] = round(total[key] + day_metrics[key], 4)
    funnel: list[str] = []
    if total["clicks"] > total["views"]:
        funnel.append("clicks_gt_views")
    if total["atbs"] > total["clicks"]:
        funnel.append("atbs_gt_clicks")
    if total["orders"] > total["clicks"]:
        funnel.append("orders_gt_clicks")
    if funnel:
        errors.append({"code": "funnel_inconsistent", "fields": funnel})
    status = str(errors[0]["code"]) if errors else "valid"
    return {
        "valid": not errors,
        "status": status,
        "quality": "valid" if not errors else ("partial" if status == "missing_daily_snapshot" else "invalid"),
        "errors": errors,
        "baseline_date": baseline_date,
        "observed_dates": sorted(by_date),
        "expected_dates": expected_dates,
        "completed_dates": completed_dates,
        "action_day_post": action_day_delta,
        "post_metrics": total,
        "latest_daily_snapshot": snapshot_from_rank_row(by_date.get(now.date().isoformat())),
    }


def persist_observation_evaluation(
    db: sqlite3.Connection,
    observation: Any,
    effect: dict[str, Any],
    sample: dict[str, Any],
    now: datetime,
) -> None:
    row = _as_dict(observation)
    terminal = effect.get("status") in {"effective", "neutral", "downshift", "waste_watch", "low_sample_hold", "rebaseline_complete"}
    mode = str(row.get("mode") or "action")
    status = str(effect.get("status") or "active")
    if mode == "rebaseline" and terminal:
        status = "completed"
    elif mode == "rebaseline" and status == "pending_window":
        status = "rebaseline_observing"
    update_keyword_bid_observation(
        db,
        int(row["id"]),
        status=status,
        latest_metrics_json={"post_metrics": sample.get("post_metrics"), "sample": sample, "effect": effect},
        data_quality_json=sample,
        last_evaluated_at=now.isoformat(timespec="seconds"),
        decision=effect.get("status"),
        reason=effect.get("reason"),
        completed_at=now.isoformat(timespec="seconds") if mode == "rebaseline" and terminal else row.get("completed_at"),
    )


__all__ = [
    "METRIC_KEYS",
    "snapshot_from_rank_row",
    "start_observation_after_keyword_write",
    "start_legacy_rebaseline",
    "observation_for_last_action",
    "hydrate_missing_baseline",
    "fixed_daily_sample",
    "persist_observation_evaluation",
]
