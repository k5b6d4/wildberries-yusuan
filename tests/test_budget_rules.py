import unittest

from wb.budget.budget_models import STATUS_ACTIVE, STATUS_PAUSED
from wb.budget.budget_rules import decide


class BudgetRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = {
            "topup_amount": 1000,
            "budget_trigger_lt": 150,
            "stock_min": 30,
            "stock_skip_prefixes": ["RDYJ"],
            "spend_share_lt_pct": 25,
            "no_order_spend_plus_topup_lt": 2200,
            "account_daily_topup_limit": 100000,
            "campaign_daily_topup_limit": 30000,
            "campaign_daily_topup_count_limit": 30,
        }
        self.usage = {
            "account_amount": 0,
            "account_count": 0,
            "campaign_amount": 0,
            "campaign_count": 0,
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


if __name__ == "__main__":
    unittest.main()
