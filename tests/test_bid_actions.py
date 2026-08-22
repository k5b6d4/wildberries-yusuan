import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_actions import apply_keyword_plans, set_keyword_minus
from wb.bids.bid_models import CampaignContext, KeywordPlan, bid_rules
from wb.storage.bid_sqlite_store import init_bid_db


def keyword_plan(keyword: str, target_bid: int, reason: str = "test_change") -> KeywordPlan:
    return KeywordPlan(
        campaign_id=37073953,
        campaign_name="search",
        nm_id=123,
        keyword=keyword,
        state="active",
        current_bid=400,
        bid_source="api",
        target_bid=target_bid,
        delta=target_bid - 400,
        score=80,
        grade="A",
        decision="change",
        reason=reason,
        r50=350,
        r61=500,
        r76=700,
        search_competitive=None,
        search_leader=None,
        search_top2=None,
        stats={"target_band": "R61", "bid_effect": {}},
    )


class BidActionTests(unittest.TestCase):
    def context(self) -> CampaignContext:
        return CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={},
            nm_id=123,
            status=9,
            search_bid=400,
            recommendation_bid=None,
        )

    def test_keyword_apply_logs_all_changes_when_verification_fails(self) -> None:
        ctx = CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={},
            nm_id=123,
            status=9,
            search_bid=400,
            recommendation_bid=None,
        )
        plans = [keyword_plan("one", 500), keyword_plan("two", 550)]
        rules = {"keyword_write_delay_seconds": 0, "verify_delays_seconds": [0]}
        now = datetime(2026, 7, 8, 12, 0, tzinfo=timezone.utc)

        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch(
                    "wb.bids.bid_actions.set_keyword_bids",
                    return_value={
                        "success": [{"norm_query": "one"}],
                        "failed": [{"norm_query": "two", "error": "api rejected"}],
                    },
                ),
                patch("wb.bids.bid_actions.verify_keyword_bids", side_effect=RuntimeError("verify down")),
            ):
                apply_keyword_plans(db, "token", ctx, plans, rules, now, "2026-07-08")

            rows = db.execute(
                "SELECT norm_query, success, message FROM bid_actions ORDER BY id"
            ).fetchall()
            db.close()

        self.assertEqual([row[0] for row in rows], ["one", "two"])
        self.assertEqual([row[1] for row in rows], ["false", "false"])
        messages = [json.loads(row[2]) for row in rows]
        self.assertEqual(messages[0]["api_response"], "success")
        self.assertEqual(messages[1]["api_response"]["error"], "api rejected")
        self.assertEqual(messages[0]["verification_error"], "verify down")
        self.assertEqual(messages[1]["verification_error"], "verify down")
        self.assertEqual(messages[0]["action_class"], "normal")
        self.assertEqual(messages[0]["normal_changes_today"], 0)
        self.assertEqual(messages[0]["total_writes_today"], 0)
        self.assertIn("hard", messages[0]["applied_limit"])

    def test_execution_layer_reserves_two_normal_and_one_safety_write(self) -> None:
        plans = [
            keyword_plan("same", 500),
            keyword_plan("same", 550),
            keyword_plan("same", 600),
            keyword_plan("same", 350, "effect_downshift_A_R76_to_R61"),
        ]
        rules = bid_rules({"bid_automation": {
            "keyword_daily_normal_change_limit": 2,
            "keyword_daily_safety_change_limit": 1,
            "keyword_daily_hard_write_limit": 3,
            "keyword_write_delay_seconds": 0,
            "verify_delays_seconds": [0],
        }})
        now = datetime(2026, 7, 8, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch("wb.bids.bid_actions.set_keyword_bids", return_value={"success": [], "failed": []}) as set_bids,
                patch("wb.bids.bid_actions.verify_keyword_bids", return_value={}),
            ):
                apply_keyword_plans(db, "token", self.context(), plans, rules, now, "2026-07-08")
            attempted = set_bids.call_args.args[3]
            held = db.execute("SELECT reason FROM bid_checks WHERE decision='hold'").fetchall()
            actions = db.execute("SELECT COUNT(*) FROM bid_actions").fetchone()[0]
            db.close()

        self.assertEqual(len(attempted), 3)
        self.assertEqual(actions, 3)
        self.assertTrue(any("keyword_daily_normal_change_limit" in row[0] for row in held))

    def test_set_keyword_minus_skips_duplicate_disable_write(self) -> None:
        with (
            patch("wb.bids.bid_actions.get_keyword_minus", return_value={"already"}),
            patch("wb.bids.bid_actions.request_json") as request,
        ):
            result = set_keyword_minus("token", 1, 2, ["already"])

        request.assert_not_called()
        self.assertEqual(result["added"], [])

    def test_execution_layer_blocks_hard_effect_lock_without_wb_write(self) -> None:
        change = keyword_plan("change", 795)
        change.current_bid = 580
        change.delta = 215
        change.grade = "B"
        change.reason = "B_keep|effect_invalid_sample_48h_inconclusive_hold"
        change.stats["bid_effect"] = {
            "status": "inconclusive_hold",
            "lock_active": True,
            "reason": "effect_invalid_sample_48h_inconclusive_hold",
        }
        disable = keyword_plan("disable", 350)
        disable.decision = "disable"
        disable.target_bid = None
        disable.delta = None
        disable.reason = "auto_disable_D_wasted_spend_after_observation"
        disable.stats["bid_effect"] = {"status": "invalid_sample", "lock_active": True}
        now = datetime(2026, 8, 5, 18, 30, tzinfo=timezone.utc)

        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch("wb.bids.bid_actions.set_keyword_bids") as set_bids,
                patch("wb.bids.bid_actions.set_keyword_minus") as set_minus,
            ):
                apply_keyword_plans(
                    db,
                    "not-a-real-token",
                    self.context(),
                    [change, disable],
                    {"keyword_write_delay_seconds": 0, "verify_delays_seconds": [0]},
                    now,
                    "2026-08-05",
                )
            held = db.execute("SELECT norm_query, decision, reason FROM bid_checks ORDER BY id").fetchall()
            db.close()

        set_bids.assert_not_called()
        set_minus.assert_not_called()
        self.assertEqual([row[0] for row in held], ["change", "disable"])
        self.assertTrue(all(row[1] == "hold" for row in held))
        self.assertTrue(all("effect_hard_lock" in row[2] for row in held))

    def test_verified_keyword_write_creates_daily_fixed_observation(self) -> None:
        plan = keyword_plan("daily baseline", 500)
        plan.stats["daily_snapshot"] = {
            "stat_date": "2026-08-08",
            "source_collected_at": "2026-08-08T12:00:00+00:00",
            "metrics": {"views": 100, "clicks": 10, "atbs": 1, "orders": 0, "shks": 0, "spend": 50},
        }
        now = datetime(2026, 8, 8, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            with (
                patch("wb.bids.bid_actions.set_keyword_bids", return_value={"success": [{"norm_query": "daily baseline"}], "failed": []}),
                patch("wb.bids.bid_actions.verify_keyword_bids", return_value={"daily baseline": 500}),
            ):
                apply_keyword_plans(
                    db,
                    "not-a-real-token",
                    self.context(),
                    [plan],
                    {"keyword_write_delay_seconds": 0, "verify_delays_seconds": [0]},
                    now,
                    "2026-08-08",
                )
            row = db.execute(
                "SELECT status, mode, baseline_date, baseline_metrics_json FROM keyword_bid_observations"
            ).fetchone()
            db.close()

        self.assertEqual(row[0:3], ("active", "action", "2026-08-08"))
        self.assertEqual(json.loads(row[3])["clicks"], 10)


if __name__ == "__main__":
    unittest.main()
