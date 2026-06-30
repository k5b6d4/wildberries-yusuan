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
        self.assertEqual(second, [])
        self.assertIn("003_action_audit.sql", applied_versions(db))
        db.close()

    def test_migration_files_sorted(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "010_later.sql").write_text("SELECT 1;", encoding="utf-8")
            (root / "001_first.sql").write_text("SELECT 1;", encoding="utf-8")

            self.assertEqual([path.name for path in migration_files(root)], ["001_first.sql", "010_later.sql"])


if __name__ == "__main__":
    unittest.main()
