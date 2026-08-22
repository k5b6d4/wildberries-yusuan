import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from wb.budget.budget_models import STATUS_ACTIVE, STATUS_PAUSED
from wb.budget.budget_rules import decide, effective_campaign_rules
from wb.storage.sqlite_store import campaign_topup_attempt_count, daily_topup_usage, init_db, log_action


class BudgetRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = {
            "topup_amount": 1000,
            "budget_trigger_lt": 150,
            "stock_min": 30,
            "stock_skip_prefixes": ["RDYJ"],
            "spend_share_lt_pct": 25,
            "no_order_spend_plus_topup_lt": 2200,
            "campaign_20m_topup_count_limit": 1,
            "campaign_1h_topup_count_limit": 2,
            "account_daily_topup_limit": 100000,
            "campaign_daily_topup_limit": 30000,
            "campaign_daily_topup_count_limit": 30,
        }
        self.usage = {
            "account_amount": 0,
            "account_count": 0,
            "campaign_amount": 0,
            "campaign_count": 0,
            "campaign_20m_topup_count": 0,
            "campaign_1h_topup_count": 0,
        }

    def test_active_low_budget_tops_up_without_start(self) -> None:
        decision = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            10,
            100,
            self.rules,
            False,
            self.usage,
            False,
        )

        self.assertTrue(decision.should_topup)
        self.assertFalse(decision.should_start)
        self.assertEqual(decision.reason, "active_budget_low")

    def test_spend_share_threshold_is_inclusive(self) -> None:
        self.rules["spend_share_lt_pct"] = 24
        decision = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            24,
            100,
            self.rules,
            False,
            self.usage,
            False,
        )

        self.assertTrue(decision.should_topup)
        self.assertEqual(decision.reason, "active_budget_low")

    def test_spend_share_above_threshold_blocks_topup(self) -> None:
        self.rules["spend_share_lt_pct"] = 24
        decision = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            24.01,
            100,
            self.rules,
            False,
            self.usage,
            False,
        )

        self.assertFalse(decision.should_topup)
        self.assertIn("spend_share_too_high", decision.blockers)

    def test_campaign_spend_share_override_is_inclusive(self) -> None:
        self.rules["spend_share_lt_pct"] = 24
        campaign_rules = effective_campaign_rules(self.rules, {"spend_share_lt_pct": 20})

        at_threshold = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            20,
            100,
            campaign_rules,
            False,
            self.usage,
            False,
        )
        above_threshold = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            20.01,
            100,
            campaign_rules,
            False,
            self.usage,
            False,
        )

        self.assertTrue(at_threshold.should_topup)
        self.assertFalse(above_threshold.should_topup)
        self.assertIn("spend_share_too_high", above_threshold.blockers)
        self.assertEqual(self.rules["spend_share_lt_pct"], 24)

    def test_campaign_no_order_spend_limit_blocks_at_daily_limit(self) -> None:
        campaign_rules = effective_campaign_rules(self.rules, {"no_order_spend_limit": 1000})

        below_limit = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            999,
            0,
            campaign_rules,
            False,
            self.usage,
            False,
        )
        at_limit = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            1000,
            0,
            campaign_rules,
            False,
            self.usage,
            False,
        )

        self.assertTrue(below_limit.should_topup)
        self.assertFalse(at_limit.should_topup)
        self.assertIn("no_order_spend_limit", at_limit.blockers)
        self.assertNotIn("no_order_spend_limit", self.rules)

    def test_campaign_stock_threshold_override_allows_empty_sku_from_stock_api(self) -> None:
        campaign_rules = effective_campaign_rules(self.rules, {"stock_min": 4})

        allowed = decide(
            STATUS_PAUSED,
            0,
            4,
            [],
            10,
            100,
            campaign_rules,
            False,
            self.usage,
            True,
        )
        blocked = decide(
            STATUS_PAUSED,
            0,
            3,
            [],
            10,
            100,
            campaign_rules,
            False,
            self.usage,
            True,
        )

        self.assertTrue(allowed.should_topup)
        self.assertTrue(allowed.should_start)
        self.assertNotIn("stock_below_threshold", allowed.blockers)
        self.assertFalse(blocked.should_topup)
        self.assertIn("stock_below_threshold", blocked.blockers)
        self.assertEqual(self.rules["stock_min"], 30)

    def test_paused_zero_budget_requires_auto_start_flag(self) -> None:
        decision = decide(
            STATUS_PAUSED,
            0,
            30,
            ["SKU-1"],
            10,
            100,
            self.rules,
            False,
            self.usage,
            False,
        )

        self.assertFalse(decision.should_topup)
        self.assertFalse(decision.should_start)
        self.assertEqual(decision.reason, "paused_auto_start_not_allowed")

    def test_recent_topup_blocks_recharge(self) -> None:
        decision = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            10,
            100,
            self.rules,
            True,
            self.usage,
            False,
        )

        self.assertFalse(decision.should_topup)
        self.assertIn("recent_topup_cooldown", decision.blockers)

    def test_negative_budget_blocks_topup_and_start(self) -> None:
        for status in (STATUS_ACTIVE, STATUS_PAUSED):
            decision = decide(
                status,
                -1,
                30,
                ["SKU-1"],
                10,
                100,
                self.rules,
                False,
                self.usage,
                True,
            )

            self.assertFalse(decision.should_topup)
            self.assertFalse(decision.should_start)
            self.assertIn("budget_negative", decision.blockers)

    def test_20_minute_topup_limit_blocks_recharge(self) -> None:
        usage = dict(self.usage)
        usage["campaign_20m_topup_count"] = 1

        decision = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            10,
            100,
            self.rules,
            False,
            usage,
            False,
        )

        self.assertFalse(decision.should_topup)
        self.assertIn("campaign_20m_topup_count_limit", decision.blockers)

    def test_1_hour_topup_limit_blocks_recharge(self) -> None:
        usage = dict(self.usage)
        usage["campaign_1h_topup_count"] = 2

        decision = decide(
            STATUS_ACTIVE,
            100,
            30,
            ["SKU-1"],
            10,
            100,
            self.rules,
            False,
            usage,
            False,
        )

        self.assertFalse(decision.should_topup)
        self.assertIn("campaign_1h_topup_count_limit", decision.blockers)

    def test_topup_attempt_count_includes_real_attempts_only(self) -> None:
        timezone = ZoneInfo("Europe/Moscow")
        now = datetime(2026, 6, 30, 12, 0, tzinfo=timezone)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = init_db(root)
            actions_log = root / "logs" / "actions.csv"
            base = {
                "action_date": "2026-06-30",
                "campaign_id": 100,
                "campaign_name": "test",
                "action": "topup",
                "amount": 1000,
                "dry_run": "false",
            }
            rows = [
                (now - timedelta(minutes=5), "true", '{"deposit_result": {"total": 1000}}'),
                (now - timedelta(minutes=10), "false", '{"deposit_result": {"total": 140}, "after_budget_total": -1}'),
                (now - timedelta(minutes=15), "false", "fresh_budget_no_longer_low"),
                (now - timedelta(minutes=25), "true", '{"deposit_result": {"total": 1000}}'),
            ]
            for checked_at, success, message in rows:
                log_action(
                    db,
                    actions_log,
                    {
                        **base,
                        "checked_at": checked_at.isoformat(timespec="seconds"),
                        "success": success,
                        "message": message,
                    },
                )

            self.assertEqual(campaign_topup_attempt_count(db, 100, 1200, now), 2)
            db.close()

    def test_daily_topup_usage_counts_unverified_deposit_attempts_for_caps(self) -> None:
        timezone = ZoneInfo("Europe/Moscow")
        now = datetime(2026, 6, 30, 12, 0, tzinfo=timezone)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = init_db(root)
            actions_log = root / "logs" / "actions.csv"
            base = {
                "action_date": "2026-06-30",
                "checked_at": now.isoformat(timespec="seconds"),
                "campaign_id": 100,
                "campaign_name": "test",
                "action": "topup",
                "amount": 1000,
                "dry_run": "false",
            }
            log_action(db, actions_log, {**base, "success": "true", "message": '{"deposit_result": {"total": 1000}}'})
            log_action(db, actions_log, {**base, "success": "false", "message": '{"deposit_result": {"total": 140}}'})
            log_action(db, actions_log, {**base, "success": "false", "message": "fresh_budget_no_longer_low"})

            usage = daily_topup_usage(db, "2026-06-30", 100)
            db.close()

        self.assertEqual(usage["account_amount"], 2000)
        self.assertEqual(usage["account_count"], 2)
        self.assertEqual(usage["campaign_amount"], 2000)
        self.assertEqual(usage["campaign_count"], 2)


if __name__ == "__main__":
    unittest.main()
