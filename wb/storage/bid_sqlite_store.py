"""SQLite storage helpers for bid monitoring."""

from datetime import datetime, timedelta
from typing import Any
import json
import sqlite3
from pathlib import Path

from wb.bids.bid_models import RECOMMENDATION_RULE_NAME, SEARCH_RULE_NAME


KEYWORD_EXPERIMENT_ACTIVE_STATUSES = ("active", "awaiting_review")
KEYWORD_EXPERIMENT_COOLDOWN_STATUS = "cooling"


def normalize_keyword(keyword: str) -> str:
    """Normalize a keyword for exact experiment-lock matching."""

    return " ".join(str(keyword or "").casefold().split())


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
        CREATE TABLE IF NOT EXISTS recommendation_bid_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_id INTEGER NOT NULL UNIQUE,
            campaign_id INTEGER NOT NULL,
            nm_id INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('active', 'completed')),
            mode TEXT NOT NULL CHECK (mode IN ('test', 'stabilization')),
            started_at TEXT NOT NULL,
            checkpoint_12_at TEXT NOT NULL,
            checkpoint_24_at TEXT NOT NULL,
            checkpoint_12_checked_at TEXT,
            next_evaluation_at TEXT NOT NULL,
            previous_bid REAL NOT NULL,
            observed_bid REAL NOT NULL,
            direction INTEGER NOT NULL,
            baseline_stats_json TEXT NOT NULL,
            latest_stats_json TEXT,
            data_quality TEXT NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            extension_count INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_rank_history (
            campaign_id INTEGER NOT NULL,
            nm_id INTEGER NOT NULL,
            stat_date TEXT NOT NULL,
            norm_query TEXT NOT NULL,
            avg_position REAL NOT NULL,
            views INTEGER NOT NULL,
            clicks INTEGER NOT NULL,
            atbs INTEGER NOT NULL,
            orders INTEGER NOT NULL,
            shks INTEGER NOT NULL,
            spend REAL NOT NULL,
            collected_at TEXT NOT NULL,
            PRIMARY KEY (campaign_id, nm_id, stat_date, norm_query)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_experiments (
            test_id TEXT PRIMARY KEY,
            campaign_id INTEGER NOT NULL,
            nm_id INTEGER NOT NULL,
            norm_query TEXT NOT NULL,
            normalized_keyword TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('draft', 'active', 'awaiting_review', 'closed')),
            hypothesis TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            started_at TEXT,
            expires_at TEXT,
            closed_at TEXT,
            created_by TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_experiment_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            test_id TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            stat_date TEXT NOT NULL,
            source_collected_at TEXT,
            campaign_id INTEGER NOT NULL,
            nm_id INTEGER NOT NULL,
            placement TEXT NOT NULL,
            norm_query TEXT NOT NULL,
            normalized_keyword TEXT NOT NULL,
            current_bid REAL,
            avg_position REAL,
            views INTEGER,
            clicks INTEGER,
            atbs INTEGER,
            orders INTEGER,
            spend REAL,
            data_quality TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_experiment_cooldown_locks (
            test_id TEXT PRIMARY KEY,
            campaign_id INTEGER NOT NULL,
            nm_id INTEGER NOT NULL,
            norm_query TEXT NOT NULL,
            normalized_keyword TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('cooling')),
            reserved_at TEXT NOT NULL,
            eligible_at TEXT NOT NULL,
            last_action_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT ''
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
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_daily_metrics (
            campaign_id INTEGER NOT NULL,
            nm_id INTEGER NOT NULL,
            stat_date TEXT NOT NULL,
            norm_query TEXT NOT NULL,
            views INTEGER NOT NULL,
            clicks INTEGER NOT NULL,
            atbs INTEGER NOT NULL,
            orders INTEGER NOT NULL,
            shks INTEGER NOT NULL,
            spend REAL NOT NULL,
            source_collected_at TEXT NOT NULL,
            PRIMARY KEY (campaign_id, nm_id, stat_date, norm_query)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS keyword_bid_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_id INTEGER UNIQUE,
            legacy_action_id INTEGER,
            campaign_id INTEGER NOT NULL,
            nm_id INTEGER NOT NULL,
            norm_query TEXT NOT NULL,
            normalized_keyword TEXT NOT NULL,
            status TEXT NOT NULL,
            mode TEXT NOT NULL CHECK (mode IN ('action', 'rebaseline')),
            started_at TEXT NOT NULL,
            baseline_date TEXT,
            baseline_captured_at TEXT,
            baseline_metrics_json TEXT,
            latest_metrics_json TEXT,
            data_quality_json TEXT NOT NULL DEFAULT '{}',
            last_evaluated_at TEXT,
            decision TEXT,
            reason TEXT,
            completed_at TEXT
        )
        """
    )
    db.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_recommendation_bid_observations_active_scope
        ON recommendation_bid_observations(campaign_id, nm_id)
        WHERE status = 'active'
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_recommendation_bid_observations_scope_started
        ON recommendation_bid_observations(campaign_id, nm_id, started_at)
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_keyword_rank_history_keyword_date
        ON keyword_rank_history(campaign_id, nm_id, norm_query, stat_date)
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_keyword_daily_metrics_keyword_date
        ON keyword_daily_metrics(campaign_id, nm_id, norm_query, stat_date)
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_keyword_bid_observations_scope_status
        ON keyword_bid_observations(campaign_id, nm_id, normalized_keyword, status, started_at)
        """
    )
    db.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_keyword_bid_rebaseline_legacy_action
        ON keyword_bid_observations(campaign_id, nm_id, normalized_keyword, legacy_action_id)
        WHERE mode = 'rebaseline' AND legacy_action_id IS NOT NULL
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_keyword_experiments_scope_status
        ON keyword_experiments(campaign_id, nm_id, normalized_keyword, status)
        """
    )
    db.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_keyword_experiments_active_scope
        ON keyword_experiments(campaign_id, nm_id, normalized_keyword)
        WHERE status IN ('active', 'awaiting_review')
        """
    )
    db.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_keyword_experiment_snapshot_stat_date
        ON keyword_experiment_snapshots(
            test_id, campaign_id, nm_id, placement, normalized_keyword, stat_date
        )
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_keyword_experiment_snapshots_scope_captured
        ON keyword_experiment_snapshots(
            campaign_id, nm_id, placement, normalized_keyword, captured_at
        )
        """
    )
    db.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_keyword_experiment_cooldown_scope
        ON keyword_experiment_cooldown_locks(campaign_id, nm_id, normalized_keyword)
        WHERE status = 'cooling'
        """
    )
    db.commit()
    return db


def open_bid_db_readonly(root: Path) -> sqlite3.Connection:
    """Open the local bid database without creating tables or changing state."""

    db_path = (root / "logs" / "monitor.db").resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f"bid database does not exist: {db_path}")
    return sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)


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


def log_bid_action(db: sqlite3.Connection, row: dict[str, Any]) -> int:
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
        cursor = db.execute(
            f"INSERT INTO bid_actions ({', '.join(fields)}) VALUES ({placeholders})",
            [row.get(field) for field in fields],
        )
    return int(cursor.lastrowid)


def active_recommendation_observation(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        """
        SELECT *
        FROM recommendation_bid_observations
        WHERE campaign_id = ?
          AND nm_id = ?
          AND status = 'active'
        ORDER BY started_at DESC, id DESC
        LIMIT 1
        """,
        (int(campaign_id), int(nm_id)),
    ).fetchone()


def active_recommendation_observations(db: sqlite3.Connection) -> list[sqlite3.Row]:
    """Return every active recommendation observation for maintenance sweeps."""

    db.row_factory = sqlite3.Row
    return db.execute(
        """
        SELECT *
        FROM recommendation_bid_observations
        WHERE status = 'active'
        ORDER BY started_at ASC, id ASC
        """
    ).fetchall()


def latest_recommendation_observation(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        """
        SELECT *
        FROM recommendation_bid_observations
        WHERE campaign_id = ? AND nm_id = ?
        ORDER BY started_at DESC, id DESC
        LIMIT 1
        """,
        (int(campaign_id), int(nm_id)),
    ).fetchone()


def complete_expired_recommendation_observation(
    db: sqlite3.Connection,
    observation_id: int,
    *,
    completed_at: datetime,
    decision: str,
    reason: str,
) -> bool:
    """Close one active observation without replacing its historical JSON."""

    with db:
        cursor = db.execute(
            """
            UPDATE recommendation_bid_observations
            SET status = 'completed',
                completed_at = ?,
                decision = ?,
                reason = ?
            WHERE id = ? AND status = 'active'
            """,
            (
                completed_at.isoformat(timespec="seconds"),
                decision,
                reason,
                int(observation_id),
            ),
        )
    return cursor.rowcount == 1


def start_recommendation_observation(
    db: sqlite3.Connection,
    *,
    action_id: int,
    campaign_id: int,
    nm_id: int,
    mode: str,
    started_at: datetime,
    checkpoint_12_at: datetime,
    checkpoint_24_at: datetime,
    previous_bid: float,
    observed_bid: float,
    baseline_stats: dict[str, Any],
    data_quality: str,
    reason: str,
) -> int:
    direction = 1 if observed_bid > previous_bid else -1
    with db:
        cursor = db.execute(
            """
            INSERT INTO recommendation_bid_observations (
                action_id, campaign_id, nm_id, status, mode, started_at,
                checkpoint_12_at, checkpoint_24_at, next_evaluation_at,
                previous_bid, observed_bid, direction, baseline_stats_json,
                data_quality, decision, reason
            ) VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'observing', ?)
            """,
            (
                int(action_id),
                int(campaign_id),
                int(nm_id),
                mode,
                started_at.isoformat(timespec="seconds"),
                checkpoint_12_at.isoformat(timespec="seconds"),
                checkpoint_24_at.isoformat(timespec="seconds"),
                checkpoint_12_at.isoformat(timespec="seconds"),
                float(previous_bid),
                float(observed_bid),
                direction,
                json.dumps(baseline_stats, ensure_ascii=False),
                data_quality,
                reason,
            ),
        )
    return int(cursor.lastrowid)


def update_recommendation_observation(
    db: sqlite3.Connection,
    observation_id: int,
    *,
    latest_stats: dict[str, Any],
    data_quality: str,
    decision: str,
    reason: str,
    checkpoint_12_checked_at: datetime | None = None,
) -> None:
    fields = [
        "latest_stats_json = ?",
        "data_quality = ?",
        "decision = ?",
        "reason = ?",
    ]
    values: list[Any] = [
        json.dumps(latest_stats, ensure_ascii=False),
        data_quality,
        decision,
        reason,
    ]
    if checkpoint_12_checked_at is not None:
        fields.append("checkpoint_12_checked_at = ?")
        values.append(checkpoint_12_checked_at.isoformat(timespec="seconds"))
    values.append(int(observation_id))
    with db:
        db.execute(
            f"UPDATE recommendation_bid_observations SET {', '.join(fields)} WHERE id = ?",
            values,
        )


def extend_recommendation_observation(
    db: sqlite3.Connection,
    observation_id: int,
    *,
    checkpoint_24_at: datetime,
    latest_stats: dict[str, Any],
    data_quality: str,
    reason: str,
) -> None:
    with db:
        db.execute(
            """
            UPDATE recommendation_bid_observations
            SET checkpoint_24_at = ?,
                next_evaluation_at = ?,
                latest_stats_json = ?,
                data_quality = ?,
                decision = 'extended',
                reason = ?,
                extension_count = extension_count + 1
            WHERE id = ?
            """,
            (
                checkpoint_24_at.isoformat(timespec="seconds"),
                checkpoint_24_at.isoformat(timespec="seconds"),
                json.dumps(latest_stats, ensure_ascii=False),
                data_quality,
                reason,
                int(observation_id),
            ),
        )


def complete_recommendation_observation(
    db: sqlite3.Connection,
    observation_id: int,
    *,
    completed_at: datetime,
    latest_stats: dict[str, Any],
    data_quality: str,
    decision: str,
    reason: str,
) -> None:
    with db:
        db.execute(
            """
            UPDATE recommendation_bid_observations
            SET status = 'completed',
                completed_at = ?,
                next_evaluation_at = ?,
                latest_stats_json = ?,
                data_quality = ?,
                decision = ?,
                reason = ?
            WHERE id = ?
            """,
            (
                completed_at.isoformat(timespec="seconds"),
                completed_at.isoformat(timespec="seconds"),
                json.dumps(latest_stats, ensure_ascii=False),
                data_quality,
                decision,
                reason,
                int(observation_id),
            ),
        )


def search_bid_action_count_since(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    started_at: datetime,
) -> int:
    row = db.execute(
        """
        SELECT COUNT(*)
        FROM bid_actions
        WHERE rule_name = ?
          AND campaign_id = ?
          AND nm_id = ?
          AND placement = 'search'
          AND dry_run = 'false'
          AND checked_at >= ?
        """,
        (
            SEARCH_RULE_NAME,
            int(campaign_id),
            int(nm_id),
            started_at.isoformat(timespec="seconds"),
        ),
    ).fetchone()
    return int(row[0] or 0)


def log_keyword_rank_history(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    rows: list[dict[str, Any]],
    collected_at: datetime,
) -> int:
    values: list[tuple[Any, ...]] = []
    collected = collected_at.isoformat(timespec="seconds")
    for row in rows:
        stat_date = str(row.get("stat_date") or "").strip()
        norm_query = str(row.get("norm_query") or "").strip()
        try:
            avg_position = float(row.get("avg_position"))
        except (TypeError, ValueError):
            continue
        if not stat_date or not norm_query:
            continue
        values.append(
            (
                int(campaign_id),
                int(nm_id),
                stat_date,
                norm_query,
                avg_position,
                int(row.get("views") or 0),
                int(row.get("clicks") or 0),
                int(row.get("atbs") or 0),
                int(row.get("orders") or 0),
                int(row.get("shks") or 0),
                float(row.get("spend") or 0),
                collected,
            )
        )
    if not values:
        return 0
    with db:
        db.executemany(
            """
            INSERT INTO keyword_rank_history (
                campaign_id, nm_id, stat_date, norm_query, avg_position,
                views, clicks, atbs, orders, shks, spend, collected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id, nm_id, stat_date, norm_query) DO UPDATE SET
                avg_position = excluded.avg_position,
                views = excluded.views,
                clicks = excluded.clicks,
                atbs = excluded.atbs,
                orders = excluded.orders,
                shks = excluded.shks,
                spend = excluded.spend,
                collected_at = excluded.collected_at
            """,
            values,
        )
    return len(values)


def log_keyword_daily_metrics(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    rows: list[dict[str, Any]],
    collected_at: datetime,
) -> int:
    """Persist daily keyword counters even when WB omits average position."""

    values: list[tuple[Any, ...]] = []
    collected = collected_at.isoformat(timespec="seconds")
    for row in rows:
        stat_date = str(row.get("stat_date") or "").strip()
        keyword = str(row.get("norm_query") or "").strip()
        if not stat_date or not keyword:
            continue
        values.append((
            int(campaign_id), int(nm_id), stat_date, keyword,
            int(row.get("views") or 0), int(row.get("clicks") or 0),
            int(row.get("atbs") or 0), int(row.get("orders") or 0),
            int(row.get("shks") or 0), float(row.get("spend") or 0), collected,
        ))
    if not values:
        return 0
    with db:
        db.executemany(
            """
            INSERT INTO keyword_daily_metrics (
                campaign_id, nm_id, stat_date, norm_query, views, clicks, atbs, orders, shks, spend, source_collected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id, nm_id, stat_date, norm_query) DO UPDATE SET
                views = excluded.views, clicks = excluded.clicks, atbs = excluded.atbs,
                orders = excluded.orders, shks = excluded.shks, spend = excluded.spend,
                source_collected_at = excluded.source_collected_at
            """,
            values,
        )
    return len(values)


def keyword_daily_metric_rows(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    start_date: str,
    end_date: str,
) -> list[dict[str, Any]]:
    rows = db.execute(
        """
        SELECT stat_date, source_collected_at, views, clicks, atbs, orders, shks, spend
        FROM keyword_daily_metrics
        WHERE campaign_id = ? AND nm_id = ? AND norm_query = ?
          AND stat_date >= ? AND stat_date <= ?
        ORDER BY stat_date
        """,
        (int(campaign_id), int(nm_id), keyword, start_date, end_date),
    ).fetchall()
    fields = ["stat_date", "source_collected_at", "views", "clicks", "atbs", "orders", "shks", "spend"]
    return [dict(zip(fields, row, strict=True)) for row in rows]


def latest_keyword_rank_history_row(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    keyword: str,
) -> dict[str, Any] | None:
    row = db.execute(
        """
        SELECT stat_date, collected_at, avg_position, views, clicks, atbs, orders, spend
        FROM keyword_rank_history
        WHERE campaign_id = ? AND nm_id = ? AND norm_query = ?
        ORDER BY stat_date DESC, collected_at DESC
        LIMIT 1
        """,
        (int(campaign_id), int(nm_id), keyword),
    ).fetchone()
    if row is None:
        return None
    fields = ["stat_date", "source_collected_at", "avg_position", "views", "clicks", "atbs", "orders", "spend"]
    return dict(zip(fields, row, strict=True))


def keyword_rank_history_for_date(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    stat_date: str,
) -> dict[str, Any] | None:
    """Return the one persisted latest daily keyword snapshot for a date."""

    row = db.execute(
        """
        SELECT stat_date, collected_at, avg_position, views, clicks, atbs, orders, shks, spend
        FROM keyword_rank_history
        WHERE campaign_id = ? AND nm_id = ? AND norm_query = ? AND stat_date = ?
        """,
        (int(campaign_id), int(nm_id), keyword, stat_date),
    ).fetchone()
    if row is None:
        return None
    fields = [
        "stat_date", "source_collected_at", "avg_position", "views", "clicks",
        "atbs", "orders", "shks", "spend",
    ]
    return dict(zip(fields, row, strict=True))


def keyword_rank_history_daily_rows(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    start_date: str,
    end_date: str,
) -> list[dict[str, Any]]:
    """Return one latest snapshot per persisted natural day, never summed."""

    rows = db.execute(
        """
        SELECT stat_date, collected_at, avg_position, views, clicks, atbs, orders, shks, spend
        FROM keyword_rank_history
        WHERE campaign_id = ? AND nm_id = ? AND norm_query = ?
          AND stat_date >= ? AND stat_date <= ?
        ORDER BY stat_date
        """,
        (int(campaign_id), int(nm_id), keyword, start_date, end_date),
    ).fetchall()
    fields = [
        "stat_date", "source_collected_at", "avg_position", "views", "clicks",
        "atbs", "orders", "shks", "spend",
    ]
    return [dict(zip(fields, row, strict=True)) for row in rows]


def start_keyword_bid_observation(db: sqlite3.Connection, row: dict[str, Any]) -> int | None:
    """Create one immutable-baseline keyword observation without touching actions."""

    fields = [
        "action_id", "legacy_action_id", "campaign_id", "nm_id", "norm_query",
        "normalized_keyword", "status", "mode", "started_at", "baseline_date",
        "baseline_captured_at", "baseline_metrics_json", "latest_metrics_json",
        "data_quality_json", "last_evaluated_at", "decision", "reason", "completed_at",
    ]
    values = [row.get(field) for field in fields]
    for index, field in enumerate(fields):
        if field.endswith("_json") and values[index] is not None and not isinstance(values[index], str):
            values[index] = json.dumps(values[index], ensure_ascii=False, sort_keys=True)
    placeholders = ", ".join("?" for _ in fields)
    with db:
        cursor = db.execute(
            f"INSERT OR IGNORE INTO keyword_bid_observations ({', '.join(fields)}) VALUES ({placeholders})",
            values,
        )
    return int(cursor.lastrowid) if cursor.rowcount else None


def keyword_bid_observation_for_action(db: sqlite3.Connection, action_id: int) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        "SELECT * FROM keyword_bid_observations WHERE action_id = ? LIMIT 1",
        (int(action_id),),
    ).fetchone()


def latest_keyword_rebaseline_observation(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    legacy_action_id: int | None,
) -> sqlite3.Row | None:
    db.row_factory = sqlite3.Row
    return db.execute(
        """
        SELECT * FROM keyword_bid_observations
        WHERE campaign_id = ? AND nm_id = ? AND normalized_keyword = ?
          AND mode = 'rebaseline'
          AND (? IS NULL OR legacy_action_id = ?)
        ORDER BY started_at DESC, id DESC
        LIMIT 1
        """,
        (int(campaign_id), int(nm_id), normalize_keyword(keyword), legacy_action_id, legacy_action_id),
    ).fetchone()


def update_keyword_bid_observation(
    db: sqlite3.Connection,
    observation_id: int,
    **values: Any,
) -> bool:
    """Persist observation state independently of immutable action audit rows."""

    allowed = {
        "status", "baseline_date", "baseline_captured_at", "baseline_metrics_json",
        "latest_metrics_json", "data_quality_json", "last_evaluated_at",
        "decision", "reason", "completed_at",
    }
    updates = {key: value for key, value in values.items() if key in allowed}
    if not updates:
        return False
    for key in ("baseline_metrics_json", "latest_metrics_json", "data_quality_json"):
        if key in updates and updates[key] is not None and not isinstance(updates[key], str):
            updates[key] = json.dumps(updates[key], ensure_ascii=False, sort_keys=True)
    assignments = ", ".join(f"{key} = ?" for key in updates)
    with db:
        cursor = db.execute(
            f"UPDATE keyword_bid_observations SET {assignments} WHERE id = ?",
            [*updates.values(), int(observation_id)],
        )
    return cursor.rowcount == 1


def upsert_keyword_experiment_snapshot(db: sqlite3.Connection, row: dict[str, Any]) -> None:
    """Store one replaceable daily observation for an exact experiment scope."""

    fields = [
        "test_id",
        "captured_at",
        "stat_date",
        "source_collected_at",
        "campaign_id",
        "nm_id",
        "placement",
        "norm_query",
        "normalized_keyword",
        "current_bid",
        "avg_position",
        "views",
        "clicks",
        "atbs",
        "orders",
        "spend",
        "data_quality",
    ]
    values = [row.get(field) for field in fields]
    values[-1] = json.dumps(values[-1] or {}, ensure_ascii=False, sort_keys=True)
    placeholders = ", ".join("?" for _ in fields)
    with db:
        db.execute(
            f"""
            INSERT INTO keyword_experiment_snapshots ({', '.join(fields)})
            VALUES ({placeholders})
            ON CONFLICT(test_id, campaign_id, nm_id, placement, normalized_keyword, stat_date)
            DO UPDATE SET
                captured_at = excluded.captured_at,
                source_collected_at = excluded.source_collected_at,
                norm_query = excluded.norm_query,
                current_bid = excluded.current_bid,
                avg_position = excluded.avg_position,
                views = excluded.views,
                clicks = excluded.clicks,
                atbs = excluded.atbs,
                orders = excluded.orders,
                spend = excluded.spend,
                data_quality = excluded.data_quality
            """,
            values,
        )


def keyword_experiment_snapshots(
    db: sqlite3.Connection,
    test_id: str,
) -> list[dict[str, Any]]:
    fields = [
        "test_id",
        "captured_at",
        "stat_date",
        "source_collected_at",
        "campaign_id",
        "nm_id",
        "placement",
        "norm_query",
        "normalized_keyword",
        "current_bid",
        "avg_position",
        "views",
        "clicks",
        "atbs",
        "orders",
        "spend",
        "data_quality",
    ]
    rows = db.execute(
        f"""
        SELECT {', '.join(fields)}
        FROM keyword_experiment_snapshots
        WHERE test_id = ?
        ORDER BY stat_date, captured_at
        """,
        (test_id.strip(),),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        record = dict(zip(fields, row, strict=True))
        try:
            record["data_quality"] = json.loads(record["data_quality"] or "{}")
        except (TypeError, json.JSONDecodeError):
            record["data_quality"] = {"parse_error": True}
        result.append(record)
    return result


def _cooldown_lock_record(row: sqlite3.Row | tuple[Any, ...] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    fields = [
        "test_id",
        "campaign_id",
        "nm_id",
        "norm_query",
        "normalized_keyword",
        "status",
        "reserved_at",
        "eligible_at",
        "last_action_at",
        "created_by",
        "notes",
    ]
    if isinstance(row, sqlite3.Row):
        return {field: row[field] for field in fields}
    return dict(zip(fields, row, strict=True))


def create_keyword_experiment_cooldown_lock(
    db: sqlite3.Connection,
    test_id: str,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    reserved_at: datetime,
    eligible_at: datetime,
    last_action_at: datetime,
    created_by: str,
    notes: str = "",
) -> dict[str, Any]:
    normalized_keyword = normalize_keyword(keyword)
    try:
        with db:
            db.execute(
                """
                INSERT INTO keyword_experiment_cooldown_locks (
                    test_id, campaign_id, nm_id, norm_query, normalized_keyword, status,
                    reserved_at, eligible_at, last_action_at, created_by, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    test_id.strip(),
                    int(campaign_id),
                    int(nm_id),
                    keyword.strip(),
                    normalized_keyword,
                    KEYWORD_EXPERIMENT_COOLDOWN_STATUS,
                    reserved_at.isoformat(timespec="seconds"),
                    eligible_at.isoformat(timespec="seconds"),
                    last_action_at.isoformat(timespec="seconds"),
                    created_by.strip() or "local-user",
                    notes.strip(),
                ),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("another cooldown reservation already owns this exact keyword scope") from exc
    record = get_keyword_experiment_cooldown_lock(db, test_id)
    if record is None:
        raise RuntimeError("cooldown reservation was not persisted")
    return record


def get_keyword_experiment_cooldown_lock(db: sqlite3.Connection, test_id: str) -> dict[str, Any] | None:
    row = db.execute(
        """
        SELECT test_id, campaign_id, nm_id, norm_query, normalized_keyword, status,
               reserved_at, eligible_at, last_action_at, created_by, notes
        FROM keyword_experiment_cooldown_locks
        WHERE test_id = ?
        """,
        (test_id.strip(),),
    ).fetchone()
    return _cooldown_lock_record(row)


def delete_keyword_experiment_cooldown_lock(db: sqlite3.Connection, test_id: str) -> bool:
    with db:
        cursor = db.execute(
            "DELETE FROM keyword_experiment_cooldown_locks WHERE test_id = ?",
            (test_id.strip(),),
        )
    return cursor.rowcount == 1


def _experiment_record(row: sqlite3.Row | tuple[Any, ...] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    fields = [
        "test_id",
        "campaign_id",
        "nm_id",
        "norm_query",
        "normalized_keyword",
        "status",
        "hypothesis",
        "created_at",
        "started_at",
        "expires_at",
        "closed_at",
        "created_by",
        "notes",
    ]
    if isinstance(row, sqlite3.Row):
        return {field: row[field] for field in fields}
    return dict(zip(fields, row, strict=True))


def create_keyword_experiment_draft(
    db: sqlite3.Connection,
    test_id: str,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    hypothesis: str,
    created_by: str,
    now: datetime,
) -> dict[str, Any]:
    normalized_keyword = normalize_keyword(keyword)
    if not test_id.strip() or not normalized_keyword:
        raise ValueError("test_id and keyword are required")
    created_at = now.isoformat(timespec="seconds")
    with db:
        db.execute(
            """
            INSERT INTO keyword_experiments (
                test_id, campaign_id, nm_id, norm_query, normalized_keyword, status,
                hypothesis, created_at, created_by
            ) VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?)
            """,
            (
                test_id.strip(),
                int(campaign_id),
                int(nm_id),
                keyword.strip(),
                normalized_keyword,
                hypothesis.strip(),
                created_at,
                created_by.strip() or "local-user",
            ),
        )
    return get_keyword_experiment(db, test_id)


def update_keyword_experiment_draft_plan(
    db: sqlite3.Connection,
    test_id: str,
    hypothesis: str,
    notes: str = "",
) -> dict[str, Any]:
    if not test_id.strip() or not hypothesis.strip():
        raise ValueError("test_id and hypothesis are required")
    with db:
        cursor = db.execute(
            """
            UPDATE keyword_experiments
            SET hypothesis = ?, notes = ?
            WHERE test_id = ? AND status = 'draft'
            """,
            (hypothesis.strip(), notes.strip(), test_id.strip()),
        )
    if cursor.rowcount != 1:
        raise ValueError("only a draft keyword experiment plan can be updated")
    return get_keyword_experiment(db, test_id)


def activate_keyword_experiment(
    db: sqlite3.Connection,
    test_id: str,
    expires_at: datetime,
    now: datetime,
    notes: str = "",
) -> dict[str, Any]:
    started_at = now.isoformat(timespec="seconds")
    expiry = expires_at.isoformat(timespec="seconds")
    try:
        with db:
            cursor = db.execute(
                """
                UPDATE keyword_experiments
                SET status = 'active', started_at = ?, expires_at = ?, notes = ?
                WHERE test_id = ? AND status = 'draft'
                """,
                (started_at, expiry, notes.strip(), test_id.strip()),
            )
    except sqlite3.IntegrityError as exc:
        raise ValueError("another active keyword experiment already owns this exact scope") from exc
    if cursor.rowcount != 1:
        raise ValueError("only a draft keyword experiment can be activated")
    return get_keyword_experiment(db, test_id)


def close_keyword_experiment(
    db: sqlite3.Connection,
    test_id: str,
    now: datetime,
    notes: str = "",
) -> dict[str, Any]:
    closed_at = now.isoformat(timespec="seconds")
    with db:
        cursor = db.execute(
            """
            UPDATE keyword_experiments
            SET status = 'closed', closed_at = ?, notes = ?
            WHERE test_id = ? AND status IN ('draft', 'active', 'awaiting_review')
            """,
            (closed_at, notes.strip(), test_id.strip()),
        )
    if cursor.rowcount != 1:
        raise ValueError("keyword experiment is already closed or does not exist")
    return get_keyword_experiment(db, test_id)


def advance_expired_keyword_experiments(db: sqlite3.Connection, now: datetime) -> int:
    """Keep expired experiments locked until their result is explicitly reviewed."""

    timestamp = now.isoformat(timespec="seconds")
    with db:
        cursor = db.execute(
            """
            UPDATE keyword_experiments
            SET status = 'awaiting_review'
            WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= ?
            """,
            (timestamp,),
        )
    return int(cursor.rowcount)


def get_keyword_experiment(db: sqlite3.Connection, test_id: str) -> dict[str, Any]:
    row = db.execute(
        """
        SELECT test_id, campaign_id, nm_id, norm_query, normalized_keyword, status,
               hypothesis, created_at, started_at, expires_at, closed_at, created_by, notes
        FROM keyword_experiments
        WHERE test_id = ?
        """,
        (test_id.strip(),),
    ).fetchone()
    record = _experiment_record(row)
    if record is None:
        raise ValueError("keyword experiment does not exist")
    return record


def list_keyword_experiments(db: sqlite3.Connection, now: datetime) -> list[dict[str, Any]]:
    advance_expired_keyword_experiments(db, now)
    rows = db.execute(
        """
        SELECT test_id, campaign_id, nm_id, norm_query, normalized_keyword, status,
               hypothesis, created_at, started_at, expires_at, closed_at, created_by, notes
        FROM keyword_experiments
        ORDER BY created_at DESC, test_id DESC
        """
    ).fetchall()
    return [record for row in rows if (record := _experiment_record(row)) is not None]


def keyword_experiment_locks(
    db: sqlite3.Connection,
    campaign_id: int,
    nm_id: int,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    advance_expired_keyword_experiments(db, now)
    placeholders = ", ".join("?" for _ in KEYWORD_EXPERIMENT_ACTIVE_STATUSES)
    rows = db.execute(
        f"""
        SELECT test_id, campaign_id, nm_id, norm_query, normalized_keyword, status,
               hypothesis, created_at, started_at, expires_at, closed_at, created_by, notes
        FROM keyword_experiments
        WHERE campaign_id = ? AND nm_id = ? AND status IN ({placeholders})
        """,
        (int(campaign_id), int(nm_id), *KEYWORD_EXPERIMENT_ACTIVE_STATUSES),
    ).fetchall()
    locks = {
        str(record["normalized_keyword"]): record
        for row in rows
        if (record := _experiment_record(row)) is not None
    }
    cooldown_rows = db.execute(
        """
        SELECT test_id, campaign_id, nm_id, norm_query, normalized_keyword, status,
               reserved_at, eligible_at, last_action_at, created_by, notes
        FROM keyword_experiment_cooldown_locks
        WHERE campaign_id = ? AND nm_id = ? AND status = ?
        """,
        (int(campaign_id), int(nm_id), KEYWORD_EXPERIMENT_COOLDOWN_STATUS),
    ).fetchall()
    for row in cooldown_rows:
        reservation = _cooldown_lock_record(row)
        if reservation is None:
            continue
        locks[str(reservation["normalized_keyword"])] = {
            "test_id": reservation["test_id"],
            "campaign_id": reservation["campaign_id"],
            "nm_id": reservation["nm_id"],
            "norm_query": reservation["norm_query"],
            "normalized_keyword": reservation["normalized_keyword"],
            "status": KEYWORD_EXPERIMENT_COOLDOWN_STATUS,
            "hypothesis": "",
            "created_at": reservation["reserved_at"],
            "started_at": reservation["reserved_at"],
            "expires_at": reservation["eligible_at"],
            "closed_at": None,
            "created_by": reservation["created_by"],
            "notes": reservation["notes"],
            "last_action_at": reservation["last_action_at"],
        }
    return locks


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
    "open_bid_db_readonly",
    "log_bid_check",
    "log_bid_action",
    "active_recommendation_observation",
    "active_recommendation_observations",
    "latest_recommendation_observation",
    "complete_expired_recommendation_observation",
    "start_recommendation_observation",
    "update_recommendation_observation",
    "extend_recommendation_observation",
    "complete_recommendation_observation",
    "search_bid_action_count_since",
    "log_keyword_rank_history",
    "log_keyword_daily_metrics",
    "keyword_daily_metric_rows",
    "latest_keyword_rank_history_row",
    "keyword_rank_history_for_date",
    "keyword_rank_history_daily_rows",
    "start_keyword_bid_observation",
    "keyword_bid_observation_for_action",
    "latest_keyword_rebaseline_observation",
    "update_keyword_bid_observation",
    "upsert_keyword_experiment_snapshot",
    "keyword_experiment_snapshots",
    "normalize_keyword",
    "create_keyword_experiment_cooldown_lock",
    "get_keyword_experiment_cooldown_lock",
    "delete_keyword_experiment_cooldown_lock",
    "create_keyword_experiment_draft",
    "update_keyword_experiment_draft_plan",
    "activate_keyword_experiment",
    "close_keyword_experiment",
    "get_keyword_experiment",
    "list_keyword_experiments",
    "keyword_experiment_locks",
    "advance_expired_keyword_experiments",
    "recent_bid_action",
    "daily_bid_action_count",
    "last_keyword_bid_action",
    "keyword_bid_check_at",
    "last_recommendation_action",
]
