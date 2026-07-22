import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_actions import apply_recommendation_plan
from wb.bids.bid_models import CampaignContext, RecommendationPlan, bid_rules
from wb.bids.recommendation_observation import recommendation_observation_plan
from wb.storage.bid_sqlite_store import (
    active_recommendation_observation,
    init_bid_db,
    start_recommendation_observation,
)


RECENT = {
    "from": "2026-07-01",
    "to": "2026-07-07",
    "metrics": {
        "views": 7000,
        "clicks": 700,
        "atbs": 70,
        "orders": 14,
        "shks": 14,
        "spend": 7000,
    },
}


def context(current_bid: float = 530) -> CampaignContext:
    return CampaignContext(
        campaign_id=37073953,
        configured_name="search",
        api_name="search",
        advert={},
        nm_id=123,
        status=9,
        search_bid=800,
        recommendation_bid=current_bid,
    )


def create_observation(db, started_at: datetime, mode: str = "test"):
    start_recommendation_observation(
        db,
        action_id=1,
        campaign_id=37073953,
        nm_id=123,
        mode=mode,
        started_at=started_at,
        checkpoint_12_at=started_at + timedelta(hours=12),
        checkpoint_24_at=started_at + timedelta(hours=24),
        previous_bid=500,
        observed_bid=530,
        baseline_stats={
            "source_from": started_at.strftime("%Y-%m-%d"),
            "source_collected_at": started_at.isoformat(),
            "window_metrics": {key: 0 for key in ("views", "clicks", "atbs", "orders", "shks", "spend")},
            "recent": RECENT,
            "stats_split": "not_validated",
        },
        data_quality="medium",
        reason="controlled_experiment_increase_no_placement_split",
    )
    return active_recommendation_observation(db, 37073953, 123)


class RecommendationObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.db = init_bid_db(Path(self.tmp.name))
        self.rules = bid_rules({"bid_automation": {"recommendation_daily_change_limit": 2}})
        self.started_at = datetime(2026, 7, 8, 0, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def plan(self, hours: int, metrics: dict, mode: str = "test"):
        observation = create_observation(self.db, self.started_at, mode)
        now = self.started_at + timedelta(hours=hours)
        return recommendation_observation_plan(
            context(),
            self.rules,
            self.db,
            observation,
            now,
            now.strftime("%Y-%m-%d"),
            metrics,
            {"stats_split": "not_validated"},
        )

    def test_before_12_hours_is_locked(self) -> None:
        plan = self.plan(11, {"views": 100, "clicks": 5, "spend": 40})

        self.assertEqual(plan.decision, "hold")
        self.assertEqual(plan.reason, "recommendation_observation_locked_before_12h")

    def test_12_hour_severe_deterioration_rolls_back(self) -> None:
        plan = self.plan(
            12,
            {"views": 400, "clicks": 20, "atbs": 0, "orders": 0, "shks": 0, "spend": 800},
        )

        self.assertEqual(plan.decision, "change")
        self.assertEqual(plan.target_bid, 500)
        self.assertEqual(plan.reason, "recommendation_observation_12h_severe_rollback")

    def test_24_hour_insufficient_sample_extends_window(self) -> None:
        plan = self.plan(
            24,
            {"views": 100, "clicks": 5, "atbs": 0, "orders": 0, "shks": 0, "spend": 80},
        )
        row = active_recommendation_observation(self.db, 37073953, 123)

        self.assertEqual(plan.decision, "hold")
        self.assertEqual(plan.reason, "recommendation_observation_24h_insufficient_sample_extended")
        self.assertEqual(row["extension_count"], 1)

    def test_24_hour_effective_increase_is_kept(self) -> None:
        plan = self.plan(
            24,
            {"views": 1200, "clicks": 120, "atbs": 12, "orders": 2, "shks": 2, "spend": 900},
        )
        active = active_recommendation_observation(self.db, 37073953, 123)
        completed = self.db.execute(
            "SELECT status, decision FROM recommendation_bid_observations WHERE action_id=1"
        ).fetchone()

        self.assertEqual(plan.decision, "hold")
        self.assertEqual(plan.reason, "recommendation_observation_24h_keep_effective")
        self.assertIsNone(active)
        self.assertEqual(tuple(completed), ("completed", "keep_effective"))

    def test_successful_write_starts_observation(self) -> None:
        now = datetime(2026, 7, 8, 12, tzinfo=timezone.utc)
        plan = RecommendationPlan(
            campaign_id=37073953,
            campaign_name="search",
            nm_id=123,
            current_bid=500,
            target_bid=530,
            delta=30,
            decision="change",
            reason="controlled_experiment_increase_no_placement_split",
            stats={
                "stats_split": "not_validated",
                "recent": RECENT,
                "observation_source": {
                    "from": "2026-07-08",
                    "to": "2026-07-08",
                    "metrics": {"views": 50, "clicks": 5, "spend": 40},
                },
            },
        )
        with (
            patch("wb.bids.bid_actions.set_recommendation_bid", return_value={"ok": True}),
            patch("wb.bids.bid_actions.verify_recommendation_bid", return_value=530),
        ):
            apply_recommendation_plan(self.db, "token", plan, self.rules, now, "2026-07-08")

        observation = active_recommendation_observation(self.db, 37073953, 123)
        self.assertIsNotNone(observation)
        self.assertEqual(observation["mode"], "test")
        self.assertEqual(observation["observed_bid"], 530)


if __name__ == "__main__":
    unittest.main()
