import unittest

from wb.bids.bid_models import bid_rules
from wb.bids.search_keyword_bid_rules import grade_target


class BidRuleTests(unittest.TestCase):
    def test_bid_rules_merge_config_override(self) -> None:
        rules = bid_rules({"bid_automation": {"keyword_batch_size": 3}})
        self.assertEqual(rules["keyword_batch_size"], 3)
        self.assertEqual(rules["keyword_min_bid"], 350)

    def test_grade_target_respects_min_bid_floor(self) -> None:
        score_row = {
            "grade": "A",
            "recent_orders": 1,
            "orders": 1,
            "atb_rate": 50,
            "campaign_atb_median": 40,
            "score": 80,
        }
        rec = {"reachMax": {"bidKopecks": 5000}}
        base = {}
        rules = {"keyword_min_bid": 350, "keyword_max_increase_per_run": 100}

        target, meta = grade_target(score_row, rec, base, current_bid=None, rules=rules)

        self.assertEqual(target, 350)
        self.assertIn("min_bid_floor", meta["reason"])


if __name__ == "__main__":
    unittest.main()
