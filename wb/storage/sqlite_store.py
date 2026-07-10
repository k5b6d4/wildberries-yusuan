"""SQLite storage helpers for budget monitoring."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3

from wb.storage.csv_exporter import append_csv, upsert_csv

CHECK_FIELDS = [
    "checked_at", "date", "campaign_id", "configured_name", "api_name", "status", "skus", "nm_ids",
    "quantity", "quantity_full", "budget_total", "spend", "order_sum", "orders", "views", "ctr",
    "spend_share_pct", "decision", "blockers", "dry_run",
]

ACTION_FIELDS = [
    "action_date", "checked_at", "campaign_id", "campaign_name", "action", "amount", "dry_run",
    "success", "message",
]


def init_db(root: Path) -> sqlite3.Connection:
    db_path = root / "logs" / "monitor.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checked_at TEXT NOT NULL,
            date TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            configured_name TEXT,
            api_name TEXT,
            status INTEGER,
            skus TEXT,
            nm_ids TEXT,
            quantity INTEGER,
            quantity_full INTEGER,
            budget_total REAL,
            spend REAL,
            order_sum REAL,
            orders INTEGER,
            views INTEGER,
            ctr REAL,
            spend_share_pct REAL,
            decision TEXT,
            blockers TEXT,
            dry_run TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_campaign_history (
            checked_at TEXT NOT NULL,
            date TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            configured_name TEXT,
            api_name TEXT,
            status INTEGER,
            skus TEXT,
            nm_ids TEXT,
            quantity INTEGER,
            quantity_full INTEGER,
            budget_total REAL,
            spend REAL,
            order_sum REAL,
            orders INTEGER,
            views INTEGER,
            ctr REAL,
            spend_share_pct REAL,
            decision TEXT,
            blockers TEXT,
            dry_run TEXT,
            PRIMARY KEY (date, campaign_id)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_date TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            campaign_name TEXT,
            action TEXT NOT NULL,
            amount REAL,
            dry_run TEXT,
            success TEXT,
            message TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS system_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checked_at TEXT NOT NULL,
            level TEXT NOT NULL,
            message TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_actions_topup_daily
        ON actions(action_date, action, dry_run, campaign_id)
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_actions_topup_recent
        ON actions(campaign_id, action, dry_run, checked_at)
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_daily_campaign_history_campaign_checked
        ON daily_campaign_history(campaign_id, checked_at)
        """
    )
    db.commit()
    return db


def row_values(row: dict[str, object], fields: list[str]) -> list[object]:
    return [row.get(field) for field in fields]


def log_check(db: sqlite3.Connection, checks_log: Path, daily_history_log: Path, row: dict[str, object]) -> None:
    placeholders = ", ".join("?" for _ in CHECK_FIELDS)
    fields = ", ".join(CHECK_FIELDS)
    update_clause = ", ".join(f"{field}=excluded.{field}" for field in CHECK_FIELDS if field not in {"date", "campaign_id"})
    with db:
        db.execute(f"INSERT INTO checks ({fields}) VALUES ({placeholders})", row_values(row, CHECK_FIELDS))
        db.execute(
            f"""
            INSERT INTO daily_campaign_history ({fields}) VALUES ({placeholders})
            ON CONFLICT(date, campaign_id) DO UPDATE SET {update_clause}
            """,
            row_values(row, CHECK_FIELDS),
        )
    try:
        append_csv(checks_log, row)
        upsert_csv(daily_history_log, row, ["date", "campaign_id"])
    except OSError as exc:
        log_system_event(db, str(row["checked_at"]), "warning", f"csv_check_log_failed: {exc}")


def log_action(db: sqlite3.Connection, actions_log: Path, row: dict[str, object]) -> None:
    placeholders = ", ".join("?" for _ in ACTION_FIELDS)
    fields = ", ".join(ACTION_FIELDS)
    with db:
        db.execute(f"INSERT INTO actions ({fields}) VALUES ({placeholders})", row_values(row, ACTION_FIELDS))
    try:
        append_csv(actions_log, row)
    except OSError as exc:
        log_system_event(db, str(row["checked_at"]), "warning", f"csv_action_log_failed: {exc}")


def log_system_event(db: sqlite3.Connection, checked_at: str, level: str, message: str) -> None:
    with db:
        db.execute(
            "INSERT INTO system_events (checked_at, level, message) VALUES (?, ?, ?)",
            (checked_at, level, message),
        )


def recent_topup_exists(db: sqlite3.Connection, campaign_id: int, cooldown_seconds: int, now: datetime) -> bool:
    cutoff = (now - timedelta(seconds=cooldown_seconds)).isoformat(timespec="seconds")
    row = db.execute(
        """
        SELECT 1
        FROM actions
        WHERE campaign_id = ?
          AND action = 'topup'
          AND success = 'true'
          AND dry_run = 'false'
          AND checked_at >= ?
        LIMIT 1
        """,
        (campaign_id, cutoff),
    ).fetchone()
    return row is not None


def campaign_topup_attempt_count(db: sqlite3.Connection, campaign_id: int, window_seconds: int, now: datetime) -> float:
    cutoff = (now - timedelta(seconds=window_seconds)).isoformat(timespec="seconds")
    row = db.execute(
        """
        SELECT COUNT(*)
        FROM actions
        WHERE campaign_id = ?
          AND action = 'topup'
          AND dry_run = 'false'
          AND checked_at >= ?
          AND (success = 'true' OR message LIKE '{"deposit_result"%')
        """,
        (campaign_id, cutoff),
    ).fetchone()
    return float(row[0] or 0)


def pending_zero_topup_start_exists(
    db: sqlite3.Connection,
    campaign_id: int,
    window_seconds: int,
    now: datetime,
) -> bool:
    cutoff = (now - timedelta(seconds=window_seconds)).isoformat(timespec="seconds")
    row = db.execute(
        """
        SELECT id, message
        FROM actions
        WHERE campaign_id = ?
          AND action = 'topup'
          AND dry_run = 'false'
          AND (success = 'true' OR message LIKE '{"deposit_result"%')
          AND checked_at >= ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (campaign_id, cutoff),
    ).fetchone()
    if row is None:
        return False

    try:
        payload = json.loads(row[1] or "{}")
    except (TypeError, json.JSONDecodeError):
        return False
    before_total = payload.get("before_budget_total")
    after_total = payload.get("after_budget_total")
    if not isinstance(before_total, (int, float)) or float(before_total) != 0:
        return False
    if not isinstance(after_total, (int, float)) or float(after_total) <= 0:
        return False

    later_start = db.execute(
        """
        SELECT 1
        FROM actions
        WHERE campaign_id = ?
          AND id > ?
          AND action IN ('start_request', 'start_verify')
          AND success = 'true'
        LIMIT 1
        """,
        (campaign_id, int(row[0])),
    ).fetchone()
    return later_start is None


def daily_topup_usage(db: sqlite3.Connection, day: str, campaign_id: int) -> dict[str, float]:
    account = db.execute(
        """
        SELECT COALESCE(SUM(amount), 0), COUNT(*)
        FROM actions
        WHERE action_date = ?
          AND action = 'topup'
          AND dry_run = 'false'
          AND (success = 'true' OR message LIKE '{"deposit_result"%')
        """,
        (day,),
    ).fetchone()
    campaign = db.execute(
        """
        SELECT COALESCE(SUM(amount), 0), COUNT(*)
        FROM actions
        WHERE action_date = ?
          AND campaign_id = ?
          AND action = 'topup'
          AND dry_run = 'false'
          AND (success = 'true' OR message LIKE '{"deposit_result"%')
        """,
        (day, campaign_id),
    ).fetchone()
    return {
        "account_amount": float(account[0] or 0),
        "account_count": float(account[1] or 0),
        "campaign_amount": float(campaign[0] or 0),
        "campaign_count": float(campaign[1] or 0),
    }


legacy_init_budget_db = init_db
legacy_log_check = log_check
legacy_log_action = log_action

__all__ = [
    "CHECK_FIELDS",
    "ACTION_FIELDS",
    "init_db",
    "row_values",
    "log_check",
    "log_action",
    "log_system_event",
    "recent_topup_exists",
    "campaign_topup_attempt_count",
    "pending_zero_topup_start_exists",
    "daily_topup_usage",
    "legacy_init_budget_db",
    "legacy_log_check",
    "legacy_log_action",
]
