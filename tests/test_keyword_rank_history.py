import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_api import collect_keyword_daily_metrics, collect_keyword_rank_history
from wb.storage.bid_sqlite_store import init_bid_db, log_keyword_daily_metrics, log_keyword_rank_history


class KeywordRankHistoryTests(unittest.TestCase):
    def test_collect_keyword_daily_metrics_keeps_rows_without_avg_position(self) -> None:
        payload = {
            "items": [{"dailyStats": [{
                "date": "2026-07-14",
                "stat": {
                    "normQuery": "no rank yet",
                    "views": 100,
                    "clicks": 9,
                    "atbs": 2,
                    "orders": 1,
                    "shks": 1,
                    "spend": 45.6,
                },
            }]}]
        }
        with patch("wb.bids.bid_api.request_json", return_value=payload):
            rows = collect_keyword_daily_metrics(
                "token", 36275031, 123,
                datetime(2026, 7, 8, tzinfo=timezone.utc),
                datetime(2026, 7, 14, tzinfo=timezone.utc),
            )

        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["avg_position"])
        self.assertEqual(rows[0]["views"], 100)

    def test_daily_metric_upsert_does_not_require_avg_position(self) -> None:
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
            written = log_keyword_daily_metrics(
                db, 36275031, 123,
                [{"stat_date": "2026-07-14", "norm_query": "no rank", "views": 10, "clicks": 2}], now,
            )
            row = db.execute("SELECT views, clicks FROM keyword_daily_metrics").fetchone()
            db.close()

        self.assertEqual(written, 1)
        self.assertEqual(row, (10, 2))

    def test_collect_keyword_rank_history_parses_daily_avg_position(self) -> None:
        payload = {
            "items": [
                {
                    "dailyStats": [
                        {
                            "date": "2026-07-14",
                            "stat": {
                                "normQuery": "keyword",
                                "avgPos": 12.5,
                                "views": 100,
                                "clicks": 9,
                                "atbs": 2,
                                "orders": 1,
                                "shks": 1,
                                "spend": 45.6,
                            },
                        },
                        {"date": "2026-07-14", "stat": {"normQuery": "missing rank"}},
                    ]
                }
            ]
        }
        with patch("wb.bids.bid_api.request_json", return_value=payload):
            rows = collect_keyword_rank_history(
                "token",
                36275031,
                123,
                datetime(2026, 7, 8, tzinfo=timezone.utc),
                datetime(2026, 7, 14, tzinfo=timezone.utc),
            )

        self.assertEqual(
            rows,
            [
                {
                    "stat_date": "2026-07-14",
                    "norm_query": "keyword",
                    "avg_position": 12.5,
                    "views": 100,
                    "clicks": 9,
                    "atbs": 2,
                    "orders": 1,
                    "shks": 1,
                    "spend": 45.6,
                }
            ],
        )

    def test_rank_history_upsert_updates_same_keyword_day(self) -> None:
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
            self.assertEqual(
                log_keyword_rank_history(
                    db,
                    36275031,
                    123,
                    [{"stat_date": "2026-07-14", "norm_query": "keyword", "avg_position": 18.0, "views": 10}],
                    now,
                ),
                1,
            )
            self.assertEqual(
                log_keyword_rank_history(
                    db,
                    36275031,
                    123,
                    [{"stat_date": "2026-07-14", "norm_query": "keyword", "avg_position": 12.0, "views": 20}],
                    now,
                ),
                1,
            )
            row = db.execute(
                "SELECT avg_position, views, COUNT(*) OVER () AS row_count FROM keyword_rank_history"
            ).fetchone()
            db.close()

        self.assertEqual(row, (12.0, 20, 1))


if __name__ == "__main__":
    unittest.main()
