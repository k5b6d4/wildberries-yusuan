"""SQLite migration runner.

The runner is available for tests and future explicit maintenance commands. It
is not automatically invoked by monitor startup in phase 9.
"""

from pathlib import Path
import sqlite3


def init_migration_table(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.commit()


def applied_versions(db: sqlite3.Connection) -> set[str]:
    init_migration_table(db)
    rows = db.execute("SELECT version FROM schema_migrations").fetchall()
    return {str(row[0]) for row in rows}


def migration_files(migrations_dir: str | Path) -> list[Path]:
    directory = Path(migrations_dir)
    if not directory.exists():
        return []
    return sorted(path for path in directory.glob("*.sql") if path.is_file())


def apply_migration_file(db: sqlite3.Connection, path: Path) -> None:
    version = path.name
    if version in applied_versions(db):
        return
    script = path.read_text(encoding="utf-8")
    with db:
        db.executescript(script)
        db.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))


def apply_migrations(db: sqlite3.Connection, migrations_dir: str | Path) -> list[str]:
    init_migration_table(db)
    before = applied_versions(db)
    applied: list[str] = []
    for path in migration_files(migrations_dir):
        if path.name in before:
            continue
        apply_migration_file(db, path)
        applied.append(path.name)
    return applied


__all__ = [
    "init_migration_table",
    "applied_versions",
    "migration_files",
    "apply_migration_file",
    "apply_migrations",
]
