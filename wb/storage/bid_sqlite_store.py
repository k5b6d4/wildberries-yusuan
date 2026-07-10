"""SQLite storage helpers for bid monitoring."""

from datetime import datetime, timedelta
from typing import Any
import sqlite3
from pathlib import Path

from wb.bids.bid_models import RECOMMENDATION_RULE_NAME, SEARCH_RULE_NAME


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
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_bid_actions_daily_scope
        ON bid_actions(action_date, rule_name, campaign_id, nm_id, placement, norm_query, dry_run)
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_bid_actions_recent_scope
        ON bid_actions(rule_name, campaign_id, nm_id, placement, norm_query, dry_run, checked_at)
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_bid_checks_context_checked
        ON bid_checks(rule_name, campaign_id, nm_id, placement, norm_query, checked_at, dry_run)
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
          AND dry_run = 'false'
        """,
        (day, rule_name, campaign_id, nm_id, placement, norm_query or ""),
    ).fetchone()
    return int(row[0] or 0)


def last_keyword_bid_action(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    norm_query: str,
) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        """
        SELECT *
        FROM bid_actions
        WHERE rule_name = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = 'search'
          AND norm_query = ?
          AND action = 'set_keyword_bid'
          AND success = 'true'
          AND dry_run = 'false'
        ORDER BY checked_at DESC, id DESC
        LIMIT 1
        """,
        (SEARCH_RULE_NAME, campaign_id, nm_id, norm_query),
    ).fetchone()


def keyword_bid_check_at(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    norm_query: str,
    checked_at: str,
) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        """
        SELECT *
        FROM bid_checks
        WHERE rule_name = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = 'search'
          AND norm_query = ?
          AND checked_at = ?
          AND dry_run = 'false'
        ORDER BY id DESC
        LIMIT 1
        """,
        (SEARCH_RULE_NAME, campaign_id, nm_id, norm_query, checked_at),
    ).fetchone()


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


__all__ = [
    "init_bid_db",
    "log_bid_check",
    "log_bid_action",
    "recent_bid_action",
    "daily_bid_action_count",
    "last_keyword_bid_action",
    "keyword_bid_check_at",
    "last_recommendation_action",
]
