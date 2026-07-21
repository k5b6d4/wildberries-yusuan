"""Local-only scope resolution, baseline construction, and experiment snapshots.

This module never imports a WB API client. It reads existing bid history and
writes only local experiment snapshots after an experiment has been activated.
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
import json
import sqlite3
from typing import Any

from wb.services.keyword_experiment_service import create_experiment_draft
from wb.storage.bid_sqlite_store import (
    advance_expired_keyword_experiments,
    get_keyword_experiment,
    keyword_experiment_snapshots,
    latest_keyword_rank_history_row,
    normalize_keyword,
    upsert_keyword_experiment_snapshot,
)


METRIC_FIELDS = ("views", "clicks", "atbs", "orders", "spend")


class ExperimentScopeResolutionError(ValueError):
    """Raised when local history cannot map a keyword to exactly one product."""


class ExperimentSnapshotError(ValueError):
    """Raised when a local experiment snapshot cannot be captured safely."""


@dataclass(frozen=True)
class ExperimentScope:
    campaign_id: int
    nm_id: int
    placement: str
    keyword: str
    normalized_keyword: str
    source_counts: dict[str, int]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def resolve_experiment_scope(
    db: sqlite3.Connection,
    campaign_id: int,
    placement: str,
    keyword: str,
) -> ExperimentScope:
    """Resolve an exact keyword scope using only local SQLite history.

    The lookup is deliberately exact (`norm_query = ?`), does not use a WB API,
    and rejects both missing and ambiguous product mappings.
    """

    if placement != "search":
        raise ExperimentScopeResolutionError("keyword experiments currently support placement=search only")
    exact_keyword = keyword.strip()
    if not exact_keyword:
        raise ExperimentScopeResolutionError("an exact keyword is required")

    rows = db.execute(
        """
        SELECT source, nm_id, SUM(record_count) AS record_count
        FROM (
            SELECT 'bid_checks' AS source, nm_id, COUNT(*) AS record_count
            FROM bid_checks
            WHERE campaign_id = ? AND placement = ? AND norm_query = ? AND nm_id IS NOT NULL
            GROUP BY nm_id
            UNION ALL
            SELECT 'bid_actions' AS source, nm_id, COUNT(*) AS record_count
            FROM bid_actions
            WHERE campaign_id = ? AND placement = ? AND norm_query = ? AND nm_id IS NOT NULL
            GROUP BY nm_id
            UNION ALL
            SELECT 'keyword_rank_history' AS source, nm_id, COUNT(*) AS record_count
            FROM keyword_rank_history
            WHERE campaign_id = ? AND norm_query = ? AND nm_id IS NOT NULL
            GROUP BY nm_id
        )
        GROUP BY source, nm_id
        """,
        (
            int(campaign_id),
            placement,
            exact_keyword,
            int(campaign_id),
            placement,
            exact_keyword,
            int(campaign_id),
            exact_keyword,
        ),
    ).fetchall()
    nm_ids = {int(row[1]) for row in rows}
    source_counts = {str(row[0]): int(row[2]) for row in rows}
    if not nm_ids:
        raise ExperimentScopeResolutionError(
            "no local history exists for this exact campaign, placement, and keyword"
        )
    if len(nm_ids) != 1:
        raise ExperimentScopeResolutionError(
            f"local history maps this exact keyword to multiple nm_ids: {sorted(nm_ids)}"
        )
    return ExperimentScope(
        campaign_id=int(campaign_id),
        nm_id=nm_ids.pop(),
        placement=placement,
        keyword=exact_keyword,
        normalized_keyword=normalize_keyword(exact_keyword),
        source_counts=source_counts,
    )


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _number(value: Any, integer: bool = False) -> int | float | None:
    if value is None:
        return None
    try:
        return int(value) if integer else float(value)
    except (TypeError, ValueError):
        return None


def _cumulative_check_metrics(stats_json: Any) -> dict[str, int | float | None]:
    try:
        payload = json.loads(stats_json or "{}")
    except (TypeError, json.JSONDecodeError):
        payload = {}
    metrics = payload.get("metrics") if isinstance(payload, dict) else None
    if not isinstance(metrics, dict):
        return {field: None for field in METRIC_FIELDS}
    return {
        "views": _number(metrics.get("views"), integer=True),
        "clicks": _number(metrics.get("clicks"), integer=True),
        "atbs": _number(metrics.get("atbs"), integer=True),
        "orders": _number(metrics.get("orders"), integer=True),
        "spend": _number(metrics.get("spend")),
    }


def _check_rows(db: sqlite3.Connection, scope: ExperimentScope) -> list[dict[str, Any]]:
    rows = db.execute(
        """
        SELECT id, checked_at, date, current_bid, stats_json, score, grade, decision
        FROM bid_checks
        WHERE campaign_id = ? AND nm_id = ? AND placement = ? AND norm_query = ?
        ORDER BY checked_at DESC, id DESC
        """,
        (scope.campaign_id, scope.nm_id, scope.placement, scope.keyword),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        result.append(
            {
                "id": int(row[0]),
                "checked_at": str(row[1]),
                "stat_date": str(row[2] or str(row[1])[:10]),
                "current_bid": _number(row[3]),
                "metrics": _cumulative_check_metrics(row[4]),
                "score": _number(row[5]),
                "grade": row[6],
                "decision": row[7],
            }
        )
    return result


def _daily_latest_checks(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Rows are newest first, so retain one cumulative snapshot per date."""

    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        result.setdefault(str(row["stat_date"]), row)
    return result


def _rank_rows(db: sqlite3.Connection, scope: ExperimentScope) -> list[dict[str, Any]]:
    rows = db.execute(
        """
        SELECT stat_date, collected_at, avg_position, views, clicks, atbs, orders, spend
        FROM keyword_rank_history
        WHERE campaign_id = ? AND nm_id = ? AND norm_query = ?
        ORDER BY stat_date
        """,
        (scope.campaign_id, scope.nm_id, scope.keyword),
    ).fetchall()
    return [
        {
            "stat_date": str(row[0]),
            "source_collected_at": str(row[1]),
            "avg_position": _number(row[2]),
            "views": _number(row[3], integer=True),
            "clicks": _number(row[4], integer=True),
            "atbs": _number(row[5], integer=True),
            "orders": _number(row[6], integer=True),
            "spend": _number(row[7]),
        }
        for row in rows
    ]


def _date_range(start: date, end: date) -> list[str]:
    return [(start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)]


def _rank_window(rank_by_date: dict[str, dict[str, Any]], start: date, end: date) -> dict[str, Any]:
    expected_dates = _date_range(start, end)
    rows = [rank_by_date[value] for value in expected_dates if value in rank_by_date]
    totals: dict[str, int | float] = {}
    for field in METRIC_FIELDS:
        totals[field] = sum(float(row[field] or 0) for row in rows)
        if field != "spend":
            totals[field] = int(totals[field])
    weighted_views = sum(int(row["views"] or 0) for row in rows)
    if weighted_views:
        totals["avg_position"] = round(
            sum(float(row["avg_position"] or 0) * int(row["views"] or 0) for row in rows) / weighted_views,
            4,
        )
    else:
        positions = [float(row["avg_position"]) for row in rows if row["avg_position"] is not None]
        totals["avg_position"] = round(sum(positions) / len(positions), 4) if positions else None
    missing_dates = [value for value in expected_dates if value not in rank_by_date]
    return {
        "stat_date_from": start.isoformat(),
        "stat_date_to": end.isoformat(),
        "source_stat_dates": [row["stat_date"] for row in rows],
        "source_collected_at": {
            "first": min((row["source_collected_at"] for row in rows), default=None),
            "last": max((row["source_collected_at"] for row in rows), default=None),
        },
        "metrics": totals,
        "missing_stat_dates": missing_dates,
        "missing_rate": round(len(missing_dates) / len(expected_dates), 4) if expected_dates else 0.0,
        "definition": "Daily keyword_rank_history rows are summed only across distinct stat_date values.",
    }


def _control_check(rows: list[dict[str, Any]], cutoff: datetime) -> dict[str, Any] | None:
    candidates = [row for row in rows if (checked_at := _parse_time(row["checked_at"])) is not None and checked_at <= cutoff]
    if not candidates:
        return None
    row = max(candidates, key=lambda item: (_parse_time(item["checked_at"]), item["id"]))
    return {
        "checked_at": row["checked_at"],
        "stat_date": row["stat_date"],
        "current_bid": row["current_bid"],
        "cumulative_metrics": row["metrics"],
        "definition": "Latest bid_check at or before the control time; metrics are cumulative and are not window totals or deltas.",
    }


def _missing_rate(rows: list[dict[str, Any]], field: str) -> float:
    if not rows:
        return 1.0
    return round(sum(1 for row in rows if row.get(field) is None) / len(rows), 4)


def build_experiment_baseline(
    db: sqlite3.Connection,
    scope: ExperimentScope,
    now: datetime,
) -> dict[str, Any]:
    """Build a local baseline without summing cumulative check metrics."""

    checks = _check_rows(db, scope)
    daily_checks = _daily_latest_checks(checks)
    rank_rows = _rank_rows(db, scope)
    rank_by_date = {row["stat_date"]: row for row in rank_rows}
    actions = db.execute(
        """
        SELECT checked_at, action, previous_bid, new_bid, success
        FROM bid_actions
        WHERE campaign_id = ? AND nm_id = ? AND placement = ? AND norm_query = ?
        ORDER BY checked_at
        """,
        (scope.campaign_id, scope.nm_id, scope.placement, scope.keyword),
    ).fetchall()
    action_summary = {
        "total": len(actions),
        "by_action": {},
        "latest": None,
        "definition": "Bid actions are event history only and are never added to performance totals.",
    }
    for action in actions:
        action_name = str(action[1])
        action_summary["by_action"][action_name] = action_summary["by_action"].get(action_name, 0) + 1
    if actions:
        latest_action = actions[-1]
        action_summary["latest"] = {
            "checked_at": str(latest_action[0]),
            "action": latest_action[1],
            "previous_bid": _number(latest_action[2]),
            "new_bid": _number(latest_action[3]),
            "success": latest_action[4],
        }

    seven_day_start = now.date() - timedelta(days=6)
    trend_dates = _date_range(seven_day_start, now.date())
    day_trend: list[dict[str, Any]] = []
    for stat_date in trend_dates:
        check = daily_checks.get(stat_date)
        rank = rank_by_date.get(stat_date)
        day_trend.append(
            {
                "stat_date": stat_date,
                "check_snapshot": check,
                "rank_daily": rank,
                "data_quality": {
                    "has_daily_latest_check": check is not None,
                    "has_daily_rank_row": rank is not None,
                    "check_metrics_are_cumulative": check is not None,
                },
            }
        )

    latest_check = checks[0] if checks else None
    source_times = {
        "bid_checks": {
            "records": len(checks),
            "first_checked_at": min((row["checked_at"] for row in checks), default=None),
            "last_checked_at": max((row["checked_at"] for row in checks), default=None),
            "daily_latest_snapshot_count": len(daily_checks),
        },
        "bid_actions": {
            "records": len(actions),
            "first_checked_at": min((str(row[0]) for row in actions), default=None),
            "last_checked_at": max((str(row[0]) for row in actions), default=None),
        },
        "keyword_rank_history": {
            "records": len(rank_rows),
            "first_stat_date": min((row["stat_date"] for row in rank_rows), default=None),
            "last_stat_date": max((row["stat_date"] for row in rank_rows), default=None),
            "first_collected_at": min((row["source_collected_at"] for row in rank_rows), default=None),
            "last_collected_at": max((row["source_collected_at"] for row in rank_rows), default=None),
        },
    }
    control_24h = _control_check(checks, now - timedelta(hours=24))
    control_48h = _control_check(checks, now - timedelta(hours=48))
    for control, hours in ((control_24h, 24), (control_48h, 48)):
        if control is not None:
            control["rank_date_aligned"] = _rank_window(
                rank_by_date,
                (now - timedelta(hours=hours)).date(),
                now.date(),
            )
            control["rank_alignment_definition"] = (
                "Rank data is daily, so this companion view is stat-date aligned rather than an exact timestamp window."
            )
    return {
        "scope": scope.as_dict(),
        "generated_at": now.isoformat(timespec="seconds"),
        "latest_check": latest_check,
        "source_times": source_times,
        "bid_action_summary": action_summary,
        "definitions": {
            "bid_checks": "Each row contains a cumulative score/history snapshot. The baseline keeps only the latest row per stat_date and never sums checks across rows.",
            "keyword_rank_history": "Each row is a daily keyword statistic keyed by stat_date. Window totals sum only distinct daily rows.",
            "bid_actions": "Action records are event counts and bid-change context, not performance totals.",
            "day_trend_limit": "When no daily rank row exists, the day exposes only the latest cumulative check snapshot and is marked limited.",
        },
        "missingness": {
            "recent_7d_rank_stat_dates": {
                "expected_days": len(trend_dates),
                "present_days": sum(1 for value in trend_dates if value in rank_by_date),
                "missing_days": [value for value in trend_dates if value not in rank_by_date],
                "missing_rate": round(sum(1 for value in trend_dates if value not in rank_by_date) / len(trend_dates), 4),
            },
            "daily_latest_checks": {
                "expected_days": len(trend_dates),
                "present_days": sum(1 for value in trend_dates if value in daily_checks),
                "missing_rate": round(sum(1 for value in trend_dates if value not in daily_checks) / len(trend_dates), 4),
                "current_bid_missing_rate": _missing_rate(list(daily_checks.values()), "current_bid"),
            },
        },
        "windows": {
            "recent_7d": _rank_window(rank_by_date, seven_day_start, now.date()),
            "control_24h": control_24h,
            "control_48h": control_48h,
        },
        "day_trend": day_trend,
    }


def prepare_experiment(
    db: sqlite3.Connection,
    campaign_id: int,
    placement: str,
    keyword: str,
    now: datetime,
    test_id: str = "",
    hypothesis: str = "",
    requested_by: str = "local-user",
    create_draft: bool = False,
) -> dict[str, Any]:
    """Run local preflight and baseline generation, optionally creating a draft."""

    scope = resolve_experiment_scope(db, campaign_id, placement, keyword)
    result: dict[str, Any] = {"preflight": scope.as_dict(), "baseline": build_experiment_baseline(db, scope, now)}
    if create_draft:
        if not test_id.strip() or not hypothesis.strip():
            raise ValueError("--create-draft requires test_id and hypothesis")
        result["draft"] = create_experiment_draft(
            db,
            test_id,
            scope.campaign_id,
            scope.nm_id,
            scope.keyword,
            hypothesis,
            requested_by,
            now,
        )
    return result


def capture_active_experiment_snapshot(
    db: sqlite3.Connection,
    test_id: str,
    now: datetime,
) -> dict[str, Any]:
    """Capture one local daily observation for an active, exact experiment lock."""

    advance_expired_keyword_experiments(db, now)
    experiment = get_keyword_experiment(db, test_id)
    if experiment["status"] != "active":
        raise ExperimentSnapshotError("only an active experiment can capture a local snapshot")
    scope = resolve_experiment_scope(
        db,
        int(experiment["campaign_id"]),
        "search",
        str(experiment["norm_query"]),
    )
    if scope.nm_id != int(experiment["nm_id"]):
        raise ExperimentSnapshotError("experiment nm_id no longer matches unambiguous local history")
    rank_row = latest_keyword_rank_history_row(db, scope.campaign_id, scope.nm_id, scope.keyword)
    if rank_row is None:
        raise ExperimentSnapshotError("daily keyword_rank_history is required before a snapshot can be captured")
    latest_check = _check_rows(db, scope)
    current_bid = latest_check[0]["current_bid"] if latest_check else None
    data_quality = {
        "metric_source": "keyword_rank_history_daily",
        "source_stat_date": rank_row["stat_date"],
        "source_collected_at": rank_row["source_collected_at"],
        "current_bid_source": "latest_bid_check" if latest_check else "missing_bid_check",
        "avoids_cumulative_check_attribution": True,
        "remote_read": "not_used",
    }
    snapshot = {
        "test_id": experiment["test_id"],
        "captured_at": now.isoformat(timespec="seconds"),
        "stat_date": rank_row["stat_date"],
        "source_collected_at": rank_row["source_collected_at"],
        "campaign_id": scope.campaign_id,
        "nm_id": scope.nm_id,
        "placement": scope.placement,
        "norm_query": scope.keyword,
        "normalized_keyword": scope.normalized_keyword,
        "current_bid": current_bid,
        "avg_position": rank_row["avg_position"],
        "views": rank_row["views"],
        "clicks": rank_row["clicks"],
        "atbs": rank_row["atbs"],
        "orders": rank_row["orders"],
        "spend": rank_row["spend"],
        "data_quality": data_quality,
    }
    upsert_keyword_experiment_snapshot(db, snapshot)
    snapshots = keyword_experiment_snapshots(db, str(experiment["test_id"]))
    return next(
        row
        for row in reversed(snapshots)
        if row["stat_date"] == snapshot["stat_date"]
        and row["normalized_keyword"] == snapshot["normalized_keyword"]
    )


__all__ = [
    "ExperimentScope",
    "ExperimentScopeResolutionError",
    "ExperimentSnapshotError",
    "build_experiment_baseline",
    "capture_active_experiment_snapshot",
    "prepare_experiment",
    "resolve_experiment_scope",
]
