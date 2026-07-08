import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.budget.budget_models import Decision, STATUS_ACTIVE, STATUS_PAUSED
from wb.services.budget_service import run_budget_check_once, should_recheck_stats
from wb.storage.sqlite_store import init_db, log_action


def config_for_test() -> dict:
    return {
        "dry_run": True,
        "timezone": "Europe/Moscow",
        "rules": {
            "topup_amount": 1000,
            "budget_trigger_lt": 200,
            "stock_min": 30,
            "stock_skip_prefixes": ["RDYJ"],
            "spend_share_lt_pct": 25,
            "no_order_spend_plus_topup_lt": 2200,
            "recent_action_cooldown_seconds": 300,
            "campaign_20m_topup_window_seconds": 1200,
            "campaign_20m_topup_count_limit": 1,
            "campaign_1h_topup_window_seconds": 3600,
            "campaign_1h_topup_count_limit": 2,
            "dedupe_same_sku_by_spend": True,
            "account_daily_topup_limit": 100000,
            "campaign_daily_topup_limit": 30000,
            "campaign_daily_topup_count_limit": 30,
            "topup_verify_timeout_seconds": 120,
            "topup_verify_interval_seconds": 5,
            "start_verify_delays_seconds": [15, 75],
            "start_verify_confirm_attempts": 3,
            "start_verify_confirm_interval_seconds": 10,
            "heartbeat_stale_seconds": 600,
        },
        "campaigns": [
            {"id": 1, "name": "campaign", "auto_start_zero_budget": True},
        ],
    }


def advert_for_test(status: int = STATUS_ACTIVE) -> dict:
    return {
        "status": status,
        "settings": {"name": "api campaign"},
        "nm_settings": [{"nm_id": 101}],
    }


class BudgetServiceStatsRecheckTests(unittest.TestCase):
    def test_rechecks_stale_performance_blocker_before_topup(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = init_db(root)
            stale_stats = {1: {"sum": 1000, "sum_price": 1000, "orders": 1, "views": 100, "ctr": 1}}
            fresh_stats = {1: {"sum": 1000, "sum_price": 10000, "orders": 10, "views": 100, "ctr": 1}}

            with (
                patch("wb.services.budget_service.get_adverts", return_value={1: advert_for_test()}),
                patch("wb.services.budget_service.get_stock_by_nm", return_value={101: {"quantity": 50, "quantityFull": 50, "skus": {"SKU-1"}}}),
                patch("wb.services.budget_service.get_budget", return_value={"total": 100}),
                patch("wb.services.budget_service.get_stats", side_effect=[stale_stats, fresh_stats]),
            ):
                run_budget_check_once(config_for_test(), "token", root, db)

            check = db.execute(
                "SELECT order_sum, spend_share_pct, decision, blockers FROM checks WHERE campaign_id = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            action = db.execute(
                "SELECT action, success, message FROM actions WHERE campaign_id = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            db.close()

        self.assertEqual(check[0], 10000)
        self.assertEqual(check[1], 10)
        self.assertEqual(check[2], "active_budget_low")
        self.assertEqual(check[3], "")
        self.assertEqual(action[0], "topup")
        self.assertEqual(action[1], "true")
        self.assertEqual(action[2], "dry_run")

    def test_recheck_failure_keeps_campaign_blocked(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = init_db(root)
            stale_stats = {1: {"sum": 1000, "sum_price": 1000, "orders": 1, "views": 100, "ctr": 1}}

            with (
                patch("wb.services.budget_service.get_adverts", return_value={1: advert_for_test()}),
                patch("wb.services.budget_service.get_stock_by_nm", return_value={101: {"quantity": 50, "quantityFull": 50, "skus": {"SKU-1"}}}),
                patch("wb.services.budget_service.get_budget", return_value={"total": 100}),
                patch("wb.services.budget_service.get_stats", side_effect=[stale_stats, RuntimeError("HTTP 429")]),
            ):
                run_budget_check_once(config_for_test(), "token", root, db)

            check = db.execute(
                "SELECT decision, blockers FROM checks WHERE campaign_id = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            action_count = db.execute("SELECT COUNT(*) FROM actions WHERE campaign_id = 1").fetchone()[0]
            event = db.execute("SELECT message FROM system_events ORDER BY id DESC LIMIT 1").fetchone()
            db.close()

        self.assertEqual(check[0], "blocked")
        self.assertEqual(check[1], "spend_share_too_high")
        self.assertEqual(action_count, 0)
        self.assertIn("stats_recheck_failed", event[0])

    def test_should_recheck_only_for_low_budget_performance_block(self) -> None:
        rules = config_for_test()["rules"]

        self.assertTrue(
            should_recheck_stats(
                Decision(False, False, "blocked", ["spend_share_too_high"]),
                STATUS_ACTIVE,
                100,
                rules,
                False,
            )
        )
        self.assertTrue(
            should_recheck_stats(
                Decision(False, False, "blocked", ["no_order_spend_limit"]),
                STATUS_PAUSED,
                0,
                rules,
                True,
            )
        )
        self.assertFalse(
            should_recheck_stats(
                Decision(False, False, "blocked", ["spend_share_too_high"]),
                STATUS_ACTIVE,
                300,
                rules,
                False,
            )
        )
        self.assertFalse(
            should_recheck_stats(
                Decision(False, False, "blocked", ["spend_share_too_high", "stock_below_threshold"]),
                STATUS_ACTIVE,
                100,
                rules,
                False,
            )
        )

    def test_paused_positive_after_zero_topup_starts_without_recharge(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = init_db(root)
            config = config_for_test()
            config["dry_run"] = True
            actions_log = root / "logs" / "actions.csv"
            log_action(
                db,
                actions_log,
                {
                    "action_date": "2026-07-08",
                    "checked_at": "2026-07-08T01:00:00+03:00",
                    "campaign_id": 1,
                    "campaign_name": "campaign",
                    "action": "topup",
                    "amount": 1000,
                    "dry_run": "false",
                    "success": "true",
                    "message": '{"before_budget_total": 0, "after_budget_total": 1000}',
                },
            )

            with (
                patch("wb.services.budget_service.datetime") as mock_datetime,
                patch("wb.services.budget_service.get_adverts", return_value={1: advert_for_test(STATUS_PAUSED)}),
                patch("wb.services.budget_service.get_stock_by_nm", return_value={101: {"quantity": 50, "quantityFull": 50, "skus": {"SKU-1"}}}),
                patch("wb.services.budget_service.get_budget", return_value={"total": 1000}),
                patch("wb.services.budget_service.get_stats", return_value={1: {"sum": 10, "sum_price": 1000, "orders": 1, "views": 100, "ctr": 1}}),
            ):
                mock_datetime.now.return_value = __import__("datetime").datetime.fromisoformat("2026-07-08T01:30:00+03:00")
                mock_datetime.fromisoformat = __import__("datetime").datetime.fromisoformat
                run_budget_check_once(config, "token", root, db)

            check = db.execute(
                "SELECT decision, blockers FROM checks WHERE campaign_id = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            actions = db.execute(
                "SELECT action, success, message FROM actions WHERE campaign_id = 1 ORDER BY id DESC LIMIT 3"
            ).fetchall()
            db.close()

        self.assertEqual(check[0], "paused_positive_after_zero_topup")
        self.assertEqual(check[1], "pending_zero_topup_start")
        self.assertEqual(actions[0][0], "start_request")
        self.assertEqual(actions[0][1], "true")
        self.assertEqual(actions[0][2], "dry_run:pending_zero_topup_start")
        self.assertEqual(actions[1][0], "topup")


if __name__ == "__main__":
    unittest.main()
