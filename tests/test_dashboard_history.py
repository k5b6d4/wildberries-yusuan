import unittest
from unittest.mock import patch

from wb.web import dashboard


class DashboardHistoryDateRangeTests(unittest.TestCase):
    def test_accepts_a_multi_day_range(self) -> None:
        self.assertEqual(
            dashboard.parse_history_date_range("start=2026-07-10&end=2026-07-17"),
            ("2026-07-10", "2026-07-17"),
        )
        self.assertEqual(
            dashboard.parse_history_date_range("start=2026-07-10"),
            ("2026-07-10", "2026-07-10"),
        )

    def test_keeps_legacy_single_date_query_compatible(self) -> None:
        self.assertEqual(
            dashboard.parse_history_date_range("date=2026-07-11"),
            ("2026-07-11", "2026-07-11"),
        )

    def test_defaults_to_today(self) -> None:
        with patch("wb.web.dashboard.today_string", return_value="2026-07-17"):
            self.assertEqual(
                dashboard.parse_history_date_range(""),
                ("2026-07-17", "2026-07-17"),
            )

    def test_rejects_invalid_or_inverted_ranges(self) -> None:
        with self.assertRaises(ValueError):
            dashboard.parse_history_date_range("start=2026-07-18&end=2026-07-17")
        with self.assertRaises(ValueError):
            dashboard.parse_history_date_range("start=2026-07-17&end=2026/07/18")
        with self.assertRaises(ValueError):
            dashboard.parse_history_date_range("date=2026-07-17&start=2026-07-16")


if __name__ == "__main__":
    unittest.main()
