import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_models import CampaignContext, bid_rules
from wb.bids.recommendation_bid_rules import recommendation_plan_for_context
from wb.bids.search_keyword_bid_rules import (
    assess_bid_effect,
    early_adjustment_allowed,
    grade_target,
    is_effect_hard_locked,
    keyword_disable_signal,
    keyword_plans_for_context,
    semantic_mismatch_phrase,
    validate_effect_sample,
    zero_order_bid_cap_signal,
)
from wb.storage.bid_sqlite_store import daily_bid_action_count, init_bid_db, log_bid_action, recent_bid_action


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

    def test_non_ab_keyword_does_not_chase_abnormal_recommendation(self) -> None:
        score_row = {
            "grade": "E",
            "recent_orders": 0,
            "orders": 0,
            "atb_rate": 0,
            "campaign_atb_median": 0,
            "score": 20,
        }
        target, meta = grade_target(
            score_row,
            {"reachMin": {"bidKopecks": 400000}},
            {},
            current_bid=665,
            rules=bid_rules({}),
        )

        self.assertEqual(target, 665)
        self.assertIn("non_ab_high_bid_cap_1495", meta["reason"])
        self.assertTrue(meta["non_ab_high_bid_cap"])

    def test_non_ab_keyword_safety_downshifts_existing_abnormal_bid(self) -> None:
        score_row = {
            "grade": "D",
            "recent_orders": 0,
            "orders": 0,
            "atb_rate": 0,
            "campaign_atb_median": 0,
            "score": 35,
        }
        target, meta = grade_target(
            score_row,
            {"reachMin": {"bidKopecks": 400000}},
            {},
            current_bid=4010,
            rules=bid_rules({}),
        )

        self.assertEqual(target, 1495)
        self.assertIn("non_ab_high_bid_cap_1495", meta["reason"])
        self.assertTrue(meta["non_ab_high_bid_cap"])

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

    def test_low_traffic_does_not_rewrite_a_from_r76_to_r61(self) -> None:
        score_row = {
            "grade": "A",
            "recent_orders": 2,
            "orders": 4,
            "atb_rate": 38,
            "campaign_atb_median": 20,
            "score": 82,
        }
        rec = {
            "reachMedium": {"bidKopecks": 87000},
            "reachMax": {"bidKopecks": 150000},
        }
        now = datetime(2026, 7, 3, 2, tzinfo=timezone.utc)

        target, meta = grade_target(score_row, rec, {}, current_bid=1000, rules=bid_rules({}), now=now)

        self.assertEqual(target, 1510)
        self.assertEqual(meta["band"], "R76")
        self.assertEqual(meta["pre_daypart_band"], "R76")
        self.assertNotIn("daypart_low_traffic_cap", meta["reason"])

    def test_transition_caps_strong_b_from_r76_to_r61(self) -> None:
        score_row = {
            "grade": "B",
            "recent_orders": 1,
            "orders": 3,
            "atb_rate": 30,
            "campaign_atb_median": 20,
            "score": 72,
        }
        rec = {
            "reachMedium": {"bidKopecks": 87000},
            "reachMax": {"bidKopecks": 150000},
        }
        now = datetime(2026, 7, 3, 7, tzinfo=timezone.utc)

        target, meta = grade_target(score_row, rec, {}, current_bid=900, rules=bid_rules({}), now=now)

        self.assertEqual(target, 880)
        self.assertEqual(meta["band"], "R61")
        self.assertEqual(meta["pre_daypart_band"], "R76")
        self.assertIn("daypart_transition_B_cap_R76_to_R61", meta["reason"])

    def test_transition_keeps_a_on_normal_r76_rule(self) -> None:
        score_row = {
            "grade": "A",
            "recent_orders": 2,
            "orders": 4,
            "atb_rate": 38,
            "campaign_atb_median": 20,
            "score": 82,
        }
        rec = {
            "reachMedium": {"bidKopecks": 87000},
            "reachMax": {"bidKopecks": 150000},
        }
        now = datetime(2026, 7, 3, 7, tzinfo=timezone.utc)

        target, meta = grade_target(score_row, rec, {}, current_bid=900, rules=bid_rules({}), now=now)

        self.assertEqual(target, 1510)
        self.assertEqual(meta["band"], "R76")
        self.assertNotIn("daypart_transition", meta["reason"])

    def test_search_low_traffic_holds_increase_without_consuming_write_count(self) -> None:
        now = datetime(2026, 7, 3, 2, tzinfo=timezone.utc)
        keyword = "keyword"
        ctx = CampaignContext(37073953, "search", "search", {}, 123, 9, 1000, 500)
        stats = {keyword: {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "shks": 5, "spend": 1000}}
        recommendations = {
            "base": {},
            "norm_queries": {keyword: {
                "reachMin": {"bidKopecks": 50000},
                "reachMedium": {"bidKopecks": 87000},
                "reachMax": {"bidKopecks": 150000},
            }},
        }
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch("wb.bids.search_keyword_bid_rules.get_normquery_list", return_value=({keyword}, set())),
                patch("wb.bids.search_keyword_bid_rules.get_keyword_bids", return_value={keyword: {"bid": 1000}}),
                patch("wb.bids.search_keyword_bid_rules.get_bid_recommendations", return_value=recommendations),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_stats", return_value=stats),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_daily_metrics", return_value=[]),
            ):
                plan = keyword_plans_for_context("token", ctx, bid_rules({}), db, now, "2026-07-03")[0]
            writes = daily_bid_action_count(db, "search_keyword_bid_1.0", "2026-07-03", 37073953, 123, "search", keyword)
            db.close()

        self.assertEqual(plan.decision, "hold")
        self.assertIn("daypart_low_traffic_no_increase", plan.reason)
        self.assertEqual(writes, 0)

    def test_effect_downshift_is_still_allowed_during_low_traffic(self) -> None:
        now = datetime(2026, 7, 3, 2, tzinfo=timezone.utc)
        keyword = "keyword"
        ctx = CampaignContext(37073953, "search", "search", {}, 123, 9, 1000, 500)
        stats = {keyword: {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "shks": 5, "spend": 1000}}
        recommendations = {
            "base": {},
            "norm_queries": {keyword: {
                "reachMin": {"bidKopecks": 50000},
                "reachMedium": {"bidKopecks": 87000},
                "reachMax": {"bidKopecks": 150000},
            }},
        }
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch("wb.bids.search_keyword_bid_rules.get_normquery_list", return_value=({keyword}, set())),
                patch("wb.bids.search_keyword_bid_rules.get_keyword_bids", return_value={keyword: {"bid": 1000}}),
                patch("wb.bids.search_keyword_bid_rules.get_bid_recommendations", return_value=recommendations),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_stats", return_value=stats),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_daily_metrics", return_value=[]),
                patch("wb.bids.search_keyword_bid_rules.assess_bid_effect", return_value={
                    "status": "downshift",
                    "target_band_override": "R61",
                    "reason": "effect_downshift_A_R76_to_R61",
                    "lock_active": False,
                }),
            ):
                plan = keyword_plans_for_context("token", ctx, bid_rules({}), db, now, "2026-07-03")[0]
            db.close()

        self.assertEqual(plan.decision, "change")
        self.assertEqual(plan.target_bid, 880)
        self.assertIn("effect_downshift_A_R76_to_R61", plan.reason)

    def test_daypart_action_cannot_restore_price_when_period_ends(self) -> None:
        now = datetime(2026, 7, 3, 6, 5, tzinfo=timezone.utc)
        effect = assess_bid_effect(
            {
                "id": 17,
                "checked_at": (now - timedelta(hours=4)).isoformat(),
                "previous_bid": 1700,
                "new_bid": 780,
                "message": '{"reason":"daypart_low_traffic_cap_R76_to_R61"}',
            },
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000},
            "R61",
            {"views": 1010, "clicks": 101, "atbs": 20, "orders": 5, "spend": 1010},
            "A", "R76", 780, 1715, bid_rules({}), now,
        )

        self.assertEqual(effect["status"], "lockout")
        self.assertEqual(effect["reason"], "daypart_action_observation_lock")

    def test_inconclusive_effect_is_a_hard_lock_before_early_adjustment(self) -> None:
        now = datetime(2026, 8, 5, 18, 30, tzinfo=timezone.utc)
        keyword = "keyword"
        ctx = CampaignContext(37073953, "search", "search", {}, 123, 9, 580, 500)
        score_row = {
            "keyword": keyword,
            "views": 1000,
            "clicks": 40,
            "atbs": 4,
            "orders": 1,
            "shks": 1,
            "spend": 200,
            "recent_clicks": 15,
            "recent_atbs": 2,
            "recent_orders": 1,
            "recent_spend": 80,
            "grade": "B",
            "score": 65,
        }
        hard_effect = {
            "status": "inconclusive_hold",
            "lock_active": True,
            "observation_phase": "48h_plus",
            "hours_since_action": 48.3,
            "reason": "effect_invalid_sample_48h_inconclusive_hold",
            "data_quality": {"status": "window_mismatch"},
        }
        meta = {
            "reason": "B_keep",
            "band": "R61",
            "r50": 500,
            "r61": 790,
            "r76": 1000,
            "pre_daypart_band": "R61",
            "daypart": {"period": "normal"},
        }
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch("wb.bids.search_keyword_bid_rules.get_normquery_list", return_value=({keyword}, set())),
                patch("wb.bids.search_keyword_bid_rules.get_keyword_bids", return_value={keyword: {"bid": 580}}),
                patch("wb.bids.search_keyword_bid_rules.get_bid_recommendations", return_value={"base": {}, "norm_queries": {}}),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_stats", return_value={keyword: {}}),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_daily_metrics", return_value=[]),
                patch("wb.bids.search_keyword_bid_rules.score_keywords", return_value=({keyword: score_row}, {})),
                patch("wb.bids.search_keyword_bid_rules.grade_target", return_value=(795, meta)),
                patch("wb.bids.search_keyword_bid_rules.assess_bid_effect", return_value=hard_effect),
                patch("wb.bids.search_keyword_bid_rules.keyword_disable_signal", return_value=None),
                patch("wb.bids.search_keyword_bid_rules.zero_order_bid_cap_signal", return_value=None),
                patch("wb.bids.search_keyword_bid_rules.semantic_mismatch_phrase", return_value=None),
            ):
                plan = keyword_plans_for_context("token", ctx, bid_rules({}), db, now, "2026-08-05")[0]
            db.close()

        self.assertEqual(plan.current_bid, 580)
        self.assertEqual(plan.target_bid, 795)
        self.assertEqual(plan.delta, 215)
        self.assertEqual(plan.decision, "hold")
        self.assertIn("effect_invalid_sample_48h_inconclusive_hold", plan.reason)
        self.assertIn("effect_hard_lock:inconclusive_hold", plan.reason)
        self.assertNotIn("early_adjustment", plan.reason)

    def test_effect_hard_lock_is_phase_independent_and_keeps_pending_behavior(self) -> None:
        for phase in ("0_6h", "6_12h", "12_24h", "24_48h", "48h_plus"):
            self.assertTrue(
                is_effect_hard_locked(
                    {
                        "status": "inconclusive_hold",
                        "lock_active": True,
                        "observation_phase": phase,
                        "data_quality": {"status": "funnel_inconsistent"},
                    }
                )
            )
        for status in (
            "invalid_sample",
            "missing_action_snapshot",
            "window_mismatch",
            "counter_regression",
            "funnel_inconsistent",
        ):
            self.assertTrue(is_effect_hard_locked({"status": status}))
        self.assertFalse(is_effect_hard_locked({"status": "pending_window", "lock_active": True}))
        self.assertFalse(is_effect_hard_locked({"status": "effective", "lock_active": False}))

    def test_recommendation_low_traffic_blocks_automatic_increase(self) -> None:
        now = datetime(2026, 7, 3, 2, tzinfo=timezone.utc)
        ctx = CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={"timestamps": {"created": "2026-06-30T00:00:00+00:00"}},
            nm_id=123,
            status=9,
            search_bid=800,
            recommendation_bid=500,
        )
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with patch("wb.bids.recommendation_bid_rules.campaign_stats_summary", return_value={}):
                rules = bid_rules({"bid_automation": {"recommendation_daily_change_limit": 5}})
                plan = recommendation_plan_for_context("token", ctx, rules, db, now, "2026-07-03")
            db.close()

        self.assertEqual(plan.decision, "hold")
        self.assertIsNone(plan.target_bid)
        self.assertEqual(plan.reason, "daypart_low_traffic_no_increase")

    def test_recommendation_low_traffic_allows_controlled_decrease(self) -> None:
        now = datetime(2026, 7, 3, 2, tzinfo=timezone.utc)
        ctx = CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={"timestamps": {"created": "2026-06-30T00:00:00+00:00"}},
            nm_id=123,
            status=9,
            search_bid=800,
            recommendation_bid=500,
        )
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            log_bid_action(
                db,
                {
                    "action_date": "2026-07-02",
                    "checked_at": (now - timedelta(hours=8)).isoformat(),
                    "rule_name": "recommendation_bid_1.0",
                    "campaign_id": 37073953,
                    "campaign_name": "search",
                    "nm_id": 123,
                    "placement": "recommendations",
                    "norm_query": "",
                    "action": "set_recommendation_bid",
                    "previous_bid": 470,
                    "new_bid": 500,
                    "delta": 30,
                    "dry_run": "false",
                    "success": "true",
                    "message": "{}",
                },
            )
            with patch("wb.bids.recommendation_bid_rules.campaign_stats_summary", return_value={}):
                rules = bid_rules({"bid_automation": {"recommendation_daily_change_limit": 5}})
                plan = recommendation_plan_for_context("token", ctx, rules, db, now, "2026-07-03")
            db.close()

        self.assertEqual(plan.decision, "change")
        self.assertEqual(plan.target_bid, 470)
        self.assertIn("daypart_low_traffic_decrease_allowed", plan.reason)

    def test_recommendation_daily_limit_zero_disables_changes(self) -> None:
        now = datetime(2026, 7, 3, 12, tzinfo=timezone.utc)
        ctx = CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={"timestamps": {"created": "2026-06-30T00:00:00+00:00"}},
            nm_id=123,
            status=9,
            search_bid=800,
            recommendation_bid=500,
        )
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            for index, hours_ago in enumerate([8, 6, 4], start=1):
                log_bid_action(
                    db,
                    {
                        "action_date": "2026-07-03",
                        "checked_at": (now - timedelta(hours=hours_ago)).isoformat(),
                        "rule_name": "recommendation_bid_1.0",
                        "campaign_id": 37073953,
                        "campaign_name": "search",
                        "nm_id": 123,
                        "placement": "recommendations",
                        "norm_query": "",
                        "action": "set_recommendation_bid",
                        "previous_bid": 470 + index * 10,
                        "new_bid": 500 + index * 10,
                        "delta": 30,
                        "dry_run": "false",
                        "success": "true",
                        "message": "{}",
                    },
                )
            rules = bid_rules({"bid_automation": {"recommendation_daily_change_limit": 0, "recommendation_cooldown_seconds": 7200}})
            with patch("wb.bids.recommendation_bid_rules.campaign_stats_summary", return_value={}):
                plan = recommendation_plan_for_context("token", ctx, rules, db, now, "2026-07-03")
            db.close()

        self.assertEqual(plan.decision, "hold")
        self.assertEqual(plan.reason, "recommendation_daily_change_limit_disabled")

    def test_recommendation_two_hour_cooldown_still_blocks_recent_change(self) -> None:
        now = datetime(2026, 7, 3, 12, tzinfo=timezone.utc)
        ctx = CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={"timestamps": {"created": "2026-06-30T00:00:00+00:00"}},
            nm_id=123,
            status=9,
            search_bid=800,
            recommendation_bid=500,
        )
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            log_bid_action(
                db,
                {
                    "action_date": "2026-07-03",
                    "checked_at": (now - timedelta(minutes=90)).isoformat(),
                    "rule_name": "recommendation_bid_1.0",
                    "campaign_id": 37073953,
                    "campaign_name": "search",
                    "nm_id": 123,
                    "placement": "recommendations",
                    "norm_query": "",
                    "action": "set_recommendation_bid",
                    "previous_bid": 470,
                    "new_bid": 500,
                    "delta": 30,
                    "dry_run": "false",
                    "success": "true",
                    "message": "{}",
                },
            )
            rules = bid_rules({"bid_automation": {"recommendation_daily_change_limit": 5, "recommendation_cooldown_seconds": 7200}})
            with patch("wb.bids.recommendation_bid_rules.campaign_stats_summary", return_value={}):
                plan = recommendation_plan_for_context("token", ctx, rules, db, now, "2026-07-03")
            db.close()

        self.assertEqual(plan.decision, "hold")
        self.assertEqual(plan.reason, "cooldown")

    def test_bid_guardrails_count_failed_live_write_attempts(self) -> None:
        now = datetime(2026, 7, 3, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            log_bid_action(
                db,
                {
                    "action_date": "2026-07-03",
                    "checked_at": (now - timedelta(minutes=30)).isoformat(),
                    "rule_name": "search_keyword_bid_1.0",
                    "campaign_id": 37073953,
                    "campaign_name": "search",
                    "nm_id": 123,
                    "placement": "search",
                    "norm_query": "keyword",
                    "action": "set_keyword_bid",
                    "previous_bid": 400,
                    "new_bid": 500,
                    "delta": 100,
                    "dry_run": "false",
                    "success": "false",
                    "message": '{"api_response": {"error": "verify down"}}',
                },
            )

            self.assertEqual(
                daily_bid_action_count(db, "search_keyword_bid_1.0", "2026-07-03", 37073953, 123, "search", "keyword"),
                1,
            )
            self.assertIsNotNone(
                recent_bid_action(db, "search_keyword_bid_1.0", 37073953, 123, "search", "keyword", now, 7200)
            )
            db.close()

    def test_semantic_mismatch_phrase_matches_configured_phrase(self) -> None:
        rules = bid_rules({"bid_automation": {"keyword_semantic_mismatch_phrases": ["кусок металла"]}})

        self.assertEqual(semantic_mismatch_phrase("Купить кусок металла", rules), "кусок металла")
        self.assertIsNone(semantic_mismatch_phrase("металлический держатель", rules))

    def test_semantic_mismatch_keyword_is_disabled_without_score_sample_gate(self) -> None:
        now = datetime(2026, 7, 3, 12, tzinfo=timezone.utc)
        ctx = CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={"timestamps": {"created": "2026-06-30T00:00:00+00:00"}},
            nm_id=123,
            status=9,
            search_bid=800,
            recommendation_bid=500,
        )
        stats = {
            "кусок металла": {
                "views": 80,
                "clicks": 30,
                "atbs": 8,
                "orders": 3,
                "shks": 3,
                "spend": 400,
            }
        }

        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch("wb.bids.search_keyword_bid_rules.get_normquery_list", return_value=({"кусок металла"}, set())),
                patch("wb.bids.search_keyword_bid_rules.get_keyword_bids", return_value={"кусок металла": {"bid": 900}}),
                patch(
                    "wb.bids.search_keyword_bid_rules.get_bid_recommendations",
                    return_value={
                        "base": {},
                        "norm_queries": {
                            "кусок металла": {
                                "reachMin": {"bidKopecks": 35000},
                                "reachMedium": {"bidKopecks": 70000},
                                "reachMax": {"bidKopecks": 120000},
                            }
                        },
                    },
                ),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_stats", return_value=stats),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_daily_metrics", return_value=[]),
            ):
                plans = keyword_plans_for_context(
                    "token",
                    ctx,
                    bid_rules({"bid_automation": {"keyword_semantic_mismatch_phrases": ["кусок металла"]}}),
                    db,
                    now,
                    "2026-07-03",
                )
            db.close()

        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].decision, "disable")
        self.assertIsNone(plans[0].target_bid)
        self.assertIn("semantic_mismatch_force_disable:кусок металла", plans[0].reason)
        self.assertEqual(plans[0].stats["semantic_mismatch_phrase"], "кусок металла")

    def test_high_spend_e_keyword_disable_signal_uses_30d_waste(self) -> None:
        rules = bid_rules({})
        score_row = {
            "grade": "E",
            "score": 3.3,
            "views": 2659,
            "clicks": 60,
            "atbs": 2,
            "orders": 0,
            "spend": 1524.07,
            "recent_atbs": 0,
            "recent_orders": 0,
            "baselines": {"spend_no_order": {"p75": 124.75, "p90": 219.81}},
        }

        signal = keyword_disable_signal(
            score_row,
            rules,
            {"r50": 450, "band": "R50"},
            {"status": "pending_window", "lock_active": True},
            {"avg_r50": 506.28, "success_action_count": 75},
        )

        self.assertIsNotNone(signal)
        self.assertEqual(signal["reason"], "auto_disable_E_high_spend_no_order")
        self.assertTrue(signal["bypass_effect_lock"])

    def test_d_keyword_wasted_spend_disable_waits_for_observation_lock(self) -> None:
        rules = bid_rules({})
        score_row = {
            "grade": "D",
            "score": 30.7,
            "views": 1306,
            "clicks": 70,
            "atbs": 5,
            "orders": 0,
            "spend": 620.86,
            "recent_atbs": 0,
            "recent_orders": 0,
            "baselines": {"spend_no_order": {"p75": 124.75, "p90": 219.81}},
        }

        signal = keyword_disable_signal(
            score_row,
            rules,
            {"r50": 405, "band": "R50"},
            {"status": "pending_window", "lock_active": True},
            {"avg_r50": 391.75, "success_action_count": 48},
        )

        self.assertIsNotNone(signal)
        self.assertEqual(signal["reason"], "auto_disable_D_wasted_spend_after_observation")
        self.assertFalse(signal["bypass_effect_lock"])

    def test_zero_order_cart_add_keyword_is_capped_to_r50_instead_of_disabled(self) -> None:
        rules = bid_rules({})
        score_row = {
            "grade": "C",
            "score": 56.8,
            "views": 1686,
            "clicks": 149,
            "atbs": 18,
            "orders": 0,
            "spend": 1044.67,
            "recent_atbs": 5,
            "recent_orders": 0,
            "baselines": {"spend_no_order": {"p75": 124.75, "p90": 219.81}},
        }

        cap = zero_order_bid_cap_signal(
            score_row,
            rules,
            {"band": "R61", "r50": 605, "r61": 820, "r76": 945},
            {"avg_r50": 507.55, "success_action_count": 64},
        )
        disable = keyword_disable_signal(
            score_row,
            rules,
            {"band": "R61", "r50": 605, "r61": 820, "r76": 945},
            {},
            {"avg_r50": 507.55, "success_action_count": 64},
        )

        self.assertIsNotNone(cap)
        self.assertEqual(cap["reason"], "zero_order_R50_cap")
        self.assertIsNone(disable)

    def test_initial_observation_phase_requires_extreme_early_adjustment(self) -> None:
        rules = bid_rules({})

        self.assertFalse(
            early_adjustment_allowed(
                current_bid=1000,
                delta=300,
                grade="A",
                rules=rules,
                phase="0_6h",
            )
        )
        self.assertTrue(
            early_adjustment_allowed(
                current_bid=1000,
                delta=600,
                grade="A",
                rules=rules,
                phase="0_6h",
            )
        )

    def test_later_observation_phase_uses_standard_early_adjustment(self) -> None:
        rules = bid_rules({})

        self.assertTrue(
            early_adjustment_allowed(
                current_bid=1000,
                delta=250,
                grade="A",
                rules=rules,
                phase="6_12h",
            )
        )
        self.assertFalse(
            early_adjustment_allowed(
                current_bid=1000,
                delta=-250,
                grade="A",
                rules=rules,
                phase="6_12h",
            )
        )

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

    def test_a_r76_two_cart_adds_protects_full_twenty_four_hour_window(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action_metrics = {
            "views": 1000,
            "clicks": 100,
            "atbs": 20,
            "orders": 5,
            "spend": 1000,
            "atb_rate": 20,
            "order_cr": 5,
            "cpc": 10,
        }
        current_metrics = {
            "views": 1192,
            "clicks": 121,
            "atbs": 22,
            "orders": 5,
            "spend": 1244.33,
            "atb_rate": 18.2,
            "order_cr": 4.1,
            "cpc": 10.28,
        }
        rules = bid_rules({})

        protected = assess_bid_effect(
            {"id": 15, "checked_at": (now - timedelta(hours=9.73)).isoformat(), "previous_bid": 690, "new_bid": 1275, "message": "{}"},
            action_metrics,
            "R76",
            current_metrics,
            "A",
            "R76",
            1275,
            1275,
            rules,
            now,
        )
        expired = assess_bid_effect(
            {"id": 16, "checked_at": (now - timedelta(hours=24)).isoformat(), "previous_bid": 690, "new_bid": 1275, "message": "{}"},
            action_metrics,
            "R76",
            current_metrics,
            "A",
            "R76",
            1275,
            1275,
            rules,
            now,
        )

        self.assertEqual(protected["status"], "pending_window")
        self.assertTrue(protected["lock_active"])
        self.assertEqual(protected["reason"], "effect_A_R76_cart_conversion_grace_to_24h")
        self.assertEqual(expired["status"], "downshift")
        self.assertEqual(expired["target_band_override"], "R61")

    def test_post_action_first_six_hours_keeps_observation_lock(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action = {"id": 11, "checked_at": (now - timedelta(hours=5)).isoformat(), "previous_bid": 585, "new_bid": 1510, "message": "{}"}
        effect = assess_bid_effect(
            action,
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000, "atb_rate": 20, "order_cr": 5, "cpc": 10},
            "R76",
            {"views": 1200, "clicks": 125, "atbs": 26, "orders": 6, "spend": 1300, "atb_rate": 20.8, "order_cr": 4.8, "cpc": 10.4},
            "A",
            "R76",
            1510,
            1510,
            bid_rules({}),
            now,
        )

        self.assertEqual(effect["status"], "pending_window")
        self.assertEqual(effect["observation_phase"], "0_6h")
        self.assertTrue(effect["lock_active"])

    def test_post_action_six_to_twelve_hours_requires_strong_signal(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action = {"id": 12, "checked_at": (now - timedelta(hours=8)).isoformat(), "previous_bid": 585, "new_bid": 1510, "message": "{}"}
        rules = bid_rules({})
        pending = assess_bid_effect(
            action,
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000, "atb_rate": 20, "order_cr": 5, "cpc": 10},
            "R76",
            {"views": 1100, "clicks": 109, "atbs": 21, "orders": 5, "spend": 1150, "atb_rate": 19.3, "order_cr": 4.6, "cpc": 16.7},
            "A",
            "R76",
            1510,
            1510,
            rules,
            now,
        )
        strong = assess_bid_effect(
            action,
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000, "atb_rate": 20, "order_cr": 5, "cpc": 10},
            "R76",
            {"views": 1300, "clicks": 125, "atbs": 26, "orders": 6, "spend": 1350, "atb_rate": 20.8, "order_cr": 4.8, "cpc": 14},
            "A",
            "R76",
            1510,
            1510,
            rules,
            now,
        )

        self.assertEqual(pending["status"], "pending_window")
        self.assertEqual(pending["observation_phase"], "6_12h")
        self.assertTrue(pending["lock_active"])
        self.assertEqual(strong["status"], "provisional_positive")
        self.assertFalse(strong["lock_active"])

    def test_post_action_after_twelve_hours_evaluates_with_min_clicks(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action = {"id": 13, "checked_at": (now - timedelta(hours=14)).isoformat(), "previous_bid": 585, "new_bid": 1510, "message": "{}"}
        effect = assess_bid_effect(
            action,
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000, "atb_rate": 20, "order_cr": 5, "cpc": 10},
            "R76",
            {"views": 1200, "clicks": 112, "atbs": 20, "orders": 5, "spend": 1280, "atb_rate": 17.9, "order_cr": 4.5, "cpc": 23.3},
            "A",
            "R76",
            1510,
            1510,
            bid_rules({}),
            now,
        )

        self.assertEqual(effect["observation_phase"], "12_24h")
        self.assertEqual(effect["status"], "neutral")
        self.assertFalse(effect["lock_active"])

    def test_post_action_after_twenty_four_hours_low_sample_waits_to_48h(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        action = {"id": 14, "checked_at": (now - timedelta(hours=30)).isoformat(), "previous_bid": 585, "new_bid": 1510, "message": "{}"}
        effect = assess_bid_effect(
            action,
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000, "atb_rate": 20, "order_cr": 5, "cpc": 10},
            "R76",
            {"views": 1050, "clicks": 103, "atbs": 20, "orders": 5, "spend": 1060, "atb_rate": 19.4, "order_cr": 4.9, "cpc": 20},
            "A",
            "R76",
            1510,
            1510,
            bid_rules({}),
            now,
        )

        self.assertEqual(effect["status"], "pending_window")
        self.assertEqual(effect["observation_phase"], "24_48h")
        self.assertTrue(effect["lock_active"])
        self.assertEqual(effect["reason"], "effect_low_sample_wait_to_48h")

    def test_post_action_low_sample_at_48h_becomes_inconclusive_hold(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        effect = assess_bid_effect(
            {"id": 14, "checked_at": (now - timedelta(hours=49)).isoformat(), "previous_bid": 585, "new_bid": 1510, "message": "{}"},
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000},
            "R76",
            {"views": 1050, "clicks": 103, "atbs": 20, "orders": 5, "spend": 1060},
            "A",
            "R76",
            1510,
            1510,
            bid_rules({}),
            now,
        )

        self.assertEqual(effect["status"], "inconclusive_hold")
        self.assertTrue(effect["lock_active"])
        self.assertEqual(effect["reason"], "effect_low_sample_48h_inconclusive_hold")

    def test_effect_sample_rejects_historical_funnel_contradictions(self) -> None:
        quality = validate_effect_sample(
            {"views": 1016, "clicks": 117, "atbs": 30, "orders": 7, "spend": 1100},
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000},
        )

        self.assertFalse(quality["valid"])
        self.assertEqual(quality["status"], "funnel_inconsistent")
        self.assertIn("clicks_gt_views", quality["errors"][0]["fields"])

    def test_invalid_effect_sample_never_receives_an_effect_score(self) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        effect = assess_bid_effect(
            {"id": 18, "checked_at": (now - timedelta(hours=30)).isoformat(), "previous_bid": 500, "new_bid": 900, "message": "{}"},
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000},
            "R76",
            {"views": 1010, "clicks": 120, "atbs": 21, "orders": 5, "spend": 1100},
            "A", "R76", 900, 1500, bid_rules({}), now,
        )

        self.assertEqual(effect["status"], "invalid_sample")
        self.assertEqual(effect["data_quality"]["status"], "funnel_inconsistent")
        self.assertTrue(effect["lock_active"])
        self.assertNotIn("score", effect)

    def test_effect_sample_rejects_counter_regression_and_window_mismatch(self) -> None:
        quality = validate_effect_sample(
            {"views": 990, "clicks": 101, "atbs": 20, "orders": 5, "spend": 999.90},
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 1000},
            {"history": {"from": "2026-06-01", "to": "2026-07-01"}},
            {"from": "2026-06-02", "to": "2026-07-02"},
        )

        self.assertFalse(quality["valid"])
        self.assertEqual(quality["status"], "window_mismatch")
        error_codes = [error["code"] for error in quality["errors"]]
        self.assertIn("window_mismatch", error_codes)
        self.assertIn("counter_regression", error_codes)

    def test_effect_sample_allows_five_kopeck_spend_rounding(self) -> None:
        quality = validate_effect_sample(
            {"views": 1010, "clicks": 101, "atbs": 20, "orders": 5, "spend": 99.96},
            {"views": 1000, "clicks": 100, "atbs": 20, "orders": 5, "spend": 100.00},
        )

        self.assertTrue(quality["valid"])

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
