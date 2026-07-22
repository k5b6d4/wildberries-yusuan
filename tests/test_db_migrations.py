import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from wb.core.db_migrations import applied_versions, apply_migrations, migration_files


class DbMigrationTests(unittest.TestCase):
    def test_migrations_apply_once(self) -> None:
        db = sqlite3.connect(":memory:")

        first = apply_migrations(db, "migrations")
        second = apply_migrations(db, "migrations")

        self.assertIn("001_budget_tables.sql", first)
        self.assertIn("002_bid_tables.sql", first)
        self.assertIn("003_action_audit.sql", first)
        self.assertIn("004_runtime_indexes.sql", first)
        self.assertIn("005_keyword_experiment_snapshots.sql", first)
        self.assertIn("006_keyword_experiment_cooldown_locks.sql", first)
        self.assertIn("007_recommendation_bid_observations.sql", first)
        self.assertEqual(second, [])
        versions = applied_versions(db)
        self.assertIn("003_action_audit.sql", versions)
        self.assertIn("004_runtime_indexes.sql", versions)
        self.assertIn("005_keyword_experiment_snapshots.sql", versions)
        self.assertIn("006_keyword_experiment_cooldown_locks.sql", versions)
        self.assertIn("007_recommendation_bid_observations.sql", versions)
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        indexes = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
        }
        self.assertIn("keyword_experiment_snapshots", tables)
        self.assertIn("keyword_experiment_cooldown_locks", tables)
        self.assertIn("recommendation_bid_observations", tables)
        self.assertIn("uq_keyword_experiment_snapshot_stat_date", indexes)
        self.assertIn("uq_keyword_experiment_cooldown_scope", indexes)
        self.assertIn("uq_recommendation_bid_observations_active_scope", indexes)
        db.close()

    def test_migration_files_sorted(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "010_later.sql").write_text("SELECT 1;", encoding="utf-8")
            (root / "001_first.sql").write_text("SELECT 1;", encoding="utf-8")

            self.assertEqual([path.name for path in migration_files(root)], ["001_first.sql", "010_later.sql"])


if __name__ == "__main__":
    unittest.main()
