"""Compatibility wrappers for SQLite initialization."""

from pathlib import Path
import sqlite3

from wb.storage.sqlite_store import init_db


def init_budget_db(root: str | Path) -> sqlite3.Connection:
    """Initialize the current budget monitor DB."""
    return init_db(Path(root))


legacy_init_budget_db = init_budget_db

__all__ = ["init_budget_db", "legacy_init_budget_db"]
