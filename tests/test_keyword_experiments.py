import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_actions import apply_keyword_plans
from wb.bids.bid_models import CampaignContext, KeywordPlan, bid_rules
from wb.bids.search_keyword_bid_rules import keyword_plans_for_context
from wb.services.keyword_experiment_service import (
    activate_experiment,
    close_experiment,
    create_experiment_draft,
)
from wb.storage.bid_sqlite_store import init_bid_db, keyword_experiment_locks


def keyword_plan(keyword: str, decision: str = "change") -> KeywordPlan:
    return KeywordPlan(
        campaign_id=37073953,
        campaign_name="search",
        nm_id=123,
        keyword=keyword,
        state="active",
        current_bid=400,
        bid_source="api",
        target_bid=500 if decision == "change" else None,
        delta=100 if decision == "change" else None,
        score=80,
        grade="A",
        decision=decision,
        reason="test_change",
        r50=350,
        r61=500,
        r76=700,
        search_competitive=None,
        search_leader=None,
        search_top2=None,
        stats={"target_band": "R61", "bid_effect": {}},
    )


class KeywordExperimentTests(unittest.TestCase):
    def test_active_experiment_locks_exact_keyword_and_is_audited(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            draft = create_experiment_draft(
                db,
                "traffic-test-1",
                37073953,
                123,
                "  Test   Keyword ",
                "Measure traffic response to a manual bid.",
                "unit-test",
                now,
            )
            self.assertEqual(draft["status"], "draft")
            self.assertEqual(keyword_experiment_locks(db, 37073953, 123, now), {})

            active = activate_experiment(db, "traffic-test-1", 24, "unit-test", now)
            locks = keyword_experiment_locks(db, 37073953, 123, now)
            audit_rows = db.execute(
                "SELECT action_type, status FROM action_requests ORDER BY id"
            ).fetchall()
            db.close()

        self.assertEqual(active["status"], "active")
        self.assertEqual(locks["test keyword"]["test_id"], "traffic-test-1")
        self.assertEqual(
            audit_rows,
            [
                ("create_keyword_experiment_draft", "applied"),
                ("activate_keyword_experiment", "applied"),
            ],
        )

    def test_expired_experiment_stays_locked_pending_explicit_review(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            create_experiment_draft(db, "traffic-test-2", 37073953, 123, "keyword", "test", "unit-test", now)
            activate_experiment(db, "traffic-test-2", 1, "unit-test", now)

            locks = keyword_experiment_locks(db, 37073953, 123, now + timedelta(hours=2))
            closed = close_experiment(db, "traffic-test-2", "unit-test", now + timedelta(hours=2), "reviewed")
            after_close = keyword_experiment_locks(db, 37073953, 123, now + timedelta(hours=2))
            db.close()

        self.assertEqual(locks["keyword"]["status"], "awaiting_review")
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(after_close, {})

    def test_cannot_activate_two_experiments_for_the_same_keyword_scope(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            create_experiment_draft(db, "traffic-test-duplicate-1", 37073953, 123, "Keyword", "test", "unit-test", now)
            create_experiment_draft(db, "traffic-test-duplicate-2", 37073953, 123, "  keyword ", "test", "unit-test", now)
            activate_experiment(db, "traffic-test-duplicate-1", 24, "unit-test", now)
            with self.assertRaisesRegex(ValueError, "already owns this exact scope"):
                activate_experiment(db, "traffic-test-duplicate-2", 24, "unit-test", now)
            db.close()

    def test_plan_hold_overrides_semantic_auto_disable_but_keeps_telemetry(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        keyword = "irrelevant phrase"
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
            keyword: {"views": 400, "clicks": 40, "atbs": 0, "orders": 0, "shks": 0, "spend": 400}
        }
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            create_experiment_draft(db, "traffic-test-3", 37073953, 123, keyword, "test", "unit-test", now)
            activate_experiment(db, "traffic-test-3", 24, "unit-test", now)
            with (
                patch("wb.bids.search_keyword_bid_rules.get_normquery_list", return_value=({keyword}, set())),
                patch("wb.bids.search_keyword_bid_rules.get_keyword_bids", return_value={keyword: {"bid": 900}}),
                patch(
                    "wb.bids.search_keyword_bid_rules.get_bid_recommendations",
                    return_value={"base": {}, "norm_queries": {keyword: {"reachMin": {"bidKopecks": 35000}}}},
                ),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_stats", return_value=stats),
                patch("wb.bids.search_keyword_bid_rules.collect_keyword_daily_metrics", return_value=[]),
            ):
                plans = keyword_plans_for_context(
                    "token",
                    ctx,
                    bid_rules({"bid_automation": {"keyword_semantic_mismatch_phrases": [keyword]}}),
                    db,
                    now,
                    "2026-07-15",
                )
            db.close()

        self.assertEqual(plans[0].decision, "hold")
        self.assertIn("keyword_experiment_lock:traffic-test-3:active", plans[0].reason)
        self.assertEqual(plans[0].stats["semantic_mismatch_phrase"], keyword)
        self.assertEqual(plans[0].stats["experiment_lock"]["test_id"], "traffic-test-3")

    def test_write_layer_blocks_stale_change_plan_after_lock_activation(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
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
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            create_experiment_draft(db, "traffic-test-4", 37073953, 123, "keyword", "test", "unit-test", now)
            activate_experiment(db, "traffic-test-4", 24, "unit-test", now)
            with (
                patch("wb.bids.bid_actions.set_keyword_bids") as set_bids,
                patch("wb.bids.bid_actions.set_keyword_minus") as set_minus,
            ):
                apply_keyword_plans(
                    db,
                    "token",
                    ctx,
                    [keyword_plan("keyword"), keyword_plan("keyword", "disable")],
                    {"keyword_write_delay_seconds": 0, "verify_delays_seconds": [0]},
                    now,
                    "2026-07-15",
                )
            held = db.execute("SELECT decision, reason FROM bid_checks ORDER BY id").fetchall()
            db.close()

        set_bids.assert_not_called()
        set_minus.assert_not_called()
        self.assertEqual([row[0] for row in held], ["hold", "hold"])
        self.assertTrue(all("keyword_experiment_lock:traffic-test-4:active" in row[1] for row in held))

    def test_awaiting_review_lock_still_blocks_normal_keyword_write(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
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
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            create_experiment_draft(db, "traffic-test-5", 37073953, 123, "keyword", "test", "unit-test", now)
            activate_experiment(db, "traffic-test-5", 1, "unit-test", now)
            with patch("wb.bids.bid_actions.set_keyword_bids") as set_bids:
                apply_keyword_plans(
                    db,
                    "token",
                    ctx,
                    [keyword_plan("keyword")],
                    {"keyword_write_delay_seconds": 0, "verify_delays_seconds": [0]},
                    now + timedelta(hours=2),
                    "2026-07-15",
                )
            status = db.execute("SELECT status FROM keyword_experiments WHERE test_id = 'traffic-test-5'").fetchone()[0]
            db.close()

        set_bids.assert_not_called()
        self.assertEqual(status, "awaiting_review")


if __name__ == "__main__":
    unittest.main()
