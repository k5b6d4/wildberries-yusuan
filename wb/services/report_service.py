"""Report service helpers for local SQLite-backed views."""

import sqlite3
from typing import Any


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def latest_budget_checks_by_campaign(db: sqlite3.Connection) -> dict[int, dict[str, Any]]:
    db.row_factory = sqlite3.Row
    rows = db.execute(
        """
        SELECT d.*
        FROM daily_campaign_history d
        JOIN (
            SELECT campaign_id, MAX(checked_at) AS checked_at
            FROM daily_campaign_history
            GROUP BY campaign_id
        ) latest
          ON latest.campaign_id = d.campaign_id
         AND latest.checked_at = d.checked_at
        """
    ).fetchall()
    return {int(row["campaign_id"]): dict(row) for row in rows}


__all__ = ["rows_to_dicts", "latest_budget_checks_by_campaign"]
