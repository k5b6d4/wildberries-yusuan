import unittest
from datetime import datetime, timedelta, timezone

from wb.bids.bid_models import bid_rules
from wb.bids.search_keyword_bid_rules import assess_bid_effect, grade_target


class BidRuleTests(unittest.TestCase):
    def test_bid_rules_merge_config_override(self) -> None:
        rules = bid_rules({"bid_automation": {"keyword_b_r76_min_score": 72}})
        self.assertEqual(rules["keyword_b_r76_min_score"], 72)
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
        rules = {"keyword_min_bid": 350}

        target, meta = grade_target(score_row, rec, base, current_bid=None, rules=rules)

        self.assertEqual(target, 350)
        self.assertIn("min_bid_floor", meta["reason"])

    def test_grade_target_uses_direct_r76_without_single_change_cap(self) -> None:
        score_row = {
            "grade": "A",
            "recent_orders": 4,
            "orders": 4,
            "atb_rate": 38,
            "campaign_atb_median": 20,
            "score": 81.5,
        }
        rec = {"reachMax": {"bidKopecks": 149500}}
        rules = {"keyword_min_bid": 350}

        target, meta = grade_target(score_row, rec, {}, current_bid=485, rules=rules)

        self.assertEqual(target, 1505)
        self.assertEqual(meta["band"], "R76")
        self.assertIn("direct_recommendation", meta["reason"])
        self.assertNotIn("max_increase", meta["reason"])

    def test_grade_target_keeps_ordinary_b_on_r61_under_strict_score_control(self) -> None:
        score_row = {
            "grade": "B",
            "recent_orders": 1,
            "orders": 1,
            "atb_rate": 30,
            "campaign_atb_median": 20,
            "score": 66,
        }
        rec = {
            "reachMedium": {"bidKopecks": 70000},
            "reachMax": {"bidKopecks": 149500},
        }
        rules = {"keyword_min_bid": 350, "keyword_b_r76_min_score": 70}

        target, meta = grade_target(score_row, rec, {}, current_bid=485, rules=rules)

        self.assertEqual(target, 710)
        self.assertEqual(meta["band"], "R61")

    def test_a_r76_poor_post_action_effect_downshifts_to_r61(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action = {"id": 1, "checked_at": (now - timedelta(hours=30)).isoformat(), "previous_bid": 585, "new_bid": 1510, "message": "{}"}
        effect = assess_bid_effect(
            action,
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000, "atb_rate": 20, "order_cr": 5, "cpc": 10},
            "R76",
            {"views": 1300, "clicks": 125, "atbs": 21, "orders": 5, "spend": 1400, "atb_rate": 16.8, "order_cr": 4, "cpc": 11.2},
            "A",
            "R76",
            1510,
            1510,
            bid_rules({}),
            now,
        )

        self.assertEqual(effect["status"], "downshift")
        self.assertEqual(effect["target_band_override"], "R61")

    def test_c_r61_without_cart_adds_downshifts_to_r50(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action = {"id": 2, "checked_at": (now - timedelta(hours=30)).isoformat(), "previous_bid": 385, "new_bid": 710, "message": "{}"}
        effect = assess_bid_effect(
            action,
            {"views": 100, "clicks": 20, "atbs": 3, "orders": 0, "spend": 200, "atb_rate": 15, "order_cr": 0, "cpc": 10},
            "R61",
            {"views": 260, "clicks": 36, "atbs": 3, "orders": 0, "spend": 420, "atb_rate": 8.3, "order_cr": 0, "cpc": 11.7},
            "C",
            "R61",
            710,
            710,
            bid_rules({}),
            now,
        )

        self.assertEqual(effect["status"], "downshift")
        self.assertEqual(effect["target_band_override"], "R50")

    def test_effect_downshift_lockout_blocks_immediate_re_raise(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action = {
            "id": 3,
            "checked_at": (now - timedelta(hours=12)).isoformat(),
            "previous_bid": 1510,
            "new_bid": 710,
            "message": '{"reason": "A_core|effect_downshift_A_R76_to_R61"}',
        }
        effect = assess_bid_effect(
            action,
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000, "atb_rate": 20, "order_cr": 5, "cpc": 10},
            "R61",
            {"views": 1100, "clicks": 105, "atbs": 20, "orders": 5, "spend": 1060, "atb_rate": 19, "order_cr": 4.8, "cpc": 10.1},
            "A",
            "R76",
            710,
            1510,
            bid_rules({}),
            now,
        )

        self.assertEqual(effect["status"], "lockout")
        self.assertEqual(effect["target_band_override"], "current")


if __name__ == "__main__":
    unittest.main()
