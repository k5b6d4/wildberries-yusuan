import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_actions import apply_recommendation_plan
from wb.bids.bid_models import CampaignContext, RecommendationPlan, bid_rules
from wb.bids.recommendation_observation import (
    inconclusive_retest_block_reason,
    recommendation_observation_plan,
    sweep_expired_recommendation_observations,
)
from wb.storage.bid_sqlite_store import (
    active_recommendation_observation,
    init_bid_db,
    start_recommendation_observation,
    update_recommendation_observation,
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


def create_observation(
    db,
    started_at: datetime,
    mode: str = "test",
    *,
    action_id: int = 1,
    campaign_id: int = 37073953,
    nm_id: int = 123,
):
    start_recommendation_observation(
        db,
        action_id=action_id,
        campaign_id=campaign_id,
        nm_id=nm_id,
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
    return active_recommendation_observation(db, campaign_id, nm_id)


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
        self.assertEqual(plan.reason, "recommendation_observation_extended_to_48h")
        self.assertEqual(row["extension_count"], 1)

    def test_insufficient_sample_extends_to_72h_then_finishes_inconclusive(self) -> None:
        create_observation(self.db, self.started_at)
        low_metrics = {"views": 100, "clicks": 5, "atbs": 0, "orders": 0, "shks": 0, "spend": 80}

        at_24 = recommendation_observation_plan(
            context(), self.rules, self.db,
            active_recommendation_observation(self.db, 37073953, 123),
            self.started_at + timedelta(hours=24), "2026-07-09", low_metrics, {},
        )
        at_48 = recommendation_observation_plan(
            context(), self.rules, self.db,
            active_recommendation_observation(self.db, 37073953, 123),
            self.started_at + timedelta(hours=48), "2026-07-10", low_metrics, {},
        )
        at_60 = recommendation_observation_plan(
            context(), self.rules, self.db,
            active_recommendation_observation(self.db, 37073953, 123),
            self.started_at + timedelta(hours=60), "2026-07-10", low_metrics, {},
        )
        at_72 = recommendation_observation_plan(
            context(), self.rules, self.db,
            active_recommendation_observation(self.db, 37073953, 123),
            self.started_at + timedelta(hours=72), "2026-07-11", low_metrics, {},
        )

        self.assertEqual(at_24.reason, "recommendation_observation_extended_to_48h")
        self.assertEqual(at_48.reason, "recommendation_observation_extended_to_72h")
        self.assertEqual(at_60.reason, "recommendation_observation_extended_to_72h")
        self.assertEqual(at_72.reason, "recommendation_observation_max_duration_inconclusive")
        self.assertIsNone(active_recommendation_observation(self.db, 37073953, 123))
        completed = self.db.execute(
            "SELECT decision, reason, extension_count FROM recommendation_bid_observations ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(tuple(completed), (
            "inconclusive_hold",
            "recommendation_observation_max_duration_inconclusive",
            2,
        ))

    def test_legacy_overextended_observation_finishes_on_next_check(self) -> None:
        observation = create_observation(self.db, self.started_at)
        self.db.execute(
            "UPDATE recommendation_bid_observations SET extension_count=9, checkpoint_24_at=? WHERE id=?",
            ((self.started_at + timedelta(days=9, hours=24)).isoformat(), int(observation["id"])),
        )
        now = self.started_at + timedelta(days=9)

        plan = recommendation_observation_plan(
            context(), self.rules, self.db,
            active_recommendation_observation(self.db, 37073953, 123),
            now, now.strftime("%Y-%m-%d"),
            {"views": 100, "clicks": 5, "spend": 80}, {},
        )

        self.assertEqual(plan.reason, "recommendation_observation_max_duration_inconclusive")
        self.assertIsNone(active_recommendation_observation(self.db, 37073953, 123))

    def test_max_duration_never_executes_a_pending_rollback(self) -> None:
        observation = create_observation(self.db, self.started_at)
        self.db.execute(
            "UPDATE recommendation_bid_observations SET decision='rollback_pending' WHERE id=?",
            (int(observation["id"]),),
        )
        now = self.started_at + timedelta(hours=72)

        plan = recommendation_observation_plan(
            context(), self.rules, self.db,
            active_recommendation_observation(self.db, 37073953, 123),
            now, now.strftime("%Y-%m-%d"),
            {"views": 1000, "clicks": 100, "atbs": 10, "orders": 2, "spend": 1000}, {},
        )

        self.assertEqual(plan.decision, "hold")
        self.assertIsNone(plan.target_bid)
        self.assertEqual(plan.reason, "recommendation_observation_max_duration_inconclusive")

    def test_inconclusive_medium_quality_requires_retest_cooldown(self) -> None:
        create_observation(self.db, self.started_at)
        now = self.started_at + timedelta(hours=72)
        recommendation_observation_plan(
            context(), self.rules, self.db,
            active_recommendation_observation(self.db, 37073953, 123),
            now, now.strftime("%Y-%m-%d"),
            {"views": 100, "clicks": 5, "spend": 80}, {},
        )

        self.assertEqual(
            inconclusive_retest_block_reason(self.db, context(), self.rules, now + timedelta(minutes=30)),
            "recommendation_observation_inconclusive_retest_cooldown",
        )
        self.assertIsNone(
            inconclusive_retest_block_reason(self.db, context(), self.rules, now + timedelta(hours=24))
        )

    def test_sweep_closes_inactive_expired_test_and_preserves_history(self) -> None:
        observation = create_observation(
            self.db,
            self.started_at,
            action_id=36275031,
            campaign_id=36275031,
            nm_id=890915597,
        )
        update_recommendation_observation(
            self.db,
            int(observation["id"]),
            latest_stats={"post_change": {"views": 123}, "source": "existing"},
            data_quality="low",
            decision="extended",
            reason="existing_history",
        )
        before = self.db.execute(
            """
            SELECT action_id, baseline_stats_json, latest_stats_json, extension_count,
                   previous_bid, observed_bid
            FROM recommendation_bid_observations WHERE id=?
            """,
            (int(observation["id"]),),
        ).fetchone()
        now = self.started_at + timedelta(hours=73)

        closed = sweep_expired_recommendation_observations(
            self.db,
            self.rules,
            now,
            valid_scopes=set(),
            inspected_campaign_ids={36275031},
        )
        after = self.db.execute(
            """
            SELECT status, decision, reason, completed_at, action_id,
                   baseline_stats_json, latest_stats_json, extension_count,
                   previous_bid, observed_bid
            FROM recommendation_bid_observations WHERE id=?
            """,
            (int(observation["id"]),),
        ).fetchone()

        self.assertEqual(closed, [int(observation["id"])])
        self.assertEqual(tuple(after[:4]), (
            "completed",
            "inconclusive_hold",
            "inactive_campaign_observation_expired",
            now.isoformat(timespec="seconds"),
        ))
        self.assertEqual(tuple(after[4:]), tuple(before))

    def test_sweep_is_idempotent_and_reenable_does_not_revive_history(self) -> None:
        observation = create_observation(
            self.db,
            self.started_at,
            action_id=38732926,
            campaign_id=38732926,
            nm_id=387329260,
        )
        now = self.started_at + timedelta(hours=73)
        first = sweep_expired_recommendation_observations(
            self.db, self.rules, now, valid_scopes=set(), inspected_campaign_ids={38732926}
        )
        completed_at = self.db.execute(
            "SELECT completed_at FROM recommendation_bid_observations WHERE id=?", (int(observation["id"]),)
        ).fetchone()[0]
        second = sweep_expired_recommendation_observations(
            self.db,
            self.rules,
            now + timedelta(hours=1),
            valid_scopes={(38732926, 387329260)},
            inspected_campaign_ids={38732926},
        )

        self.assertEqual(first, [int(observation["id"])])
        self.assertEqual(second, [])
        self.assertIsNone(active_recommendation_observation(self.db, 38732926, 387329260))
        self.assertEqual(
            self.db.execute("SELECT completed_at FROM recommendation_bid_observations WHERE id=?", (int(observation["id"]),)).fetchone()[0],
            completed_at,
        )

    def test_sweep_closes_overdue_inactive_scope_before_max_duration(self) -> None:
        observation = create_observation(self.db, self.started_at, action_id=2, campaign_id=2, nm_id=22)
        now = self.started_at + timedelta(hours=13)
        self.db.execute(
            "UPDATE recommendation_bid_observations SET next_evaluation_at=? WHERE id=?",
            ((now - timedelta(minutes=1)).isoformat(), int(observation["id"])),
        )

        closed = sweep_expired_recommendation_observations(
            self.db, self.rules, now, valid_scopes=set(), inspected_campaign_ids={2}
        )

        self.assertEqual(closed, [int(observation["id"])])

    def test_sweep_leaves_unexpired_test_and_stabilization_observation_active(self) -> None:
        test_observation = create_observation(self.db, self.started_at, action_id=3, campaign_id=3, nm_id=33)
        stabilization_observation = create_observation(
            self.db,
            self.started_at,
            mode="stabilization",
            action_id=4,
            campaign_id=4,
            nm_id=44,
        )

        closed = sweep_expired_recommendation_observations(
            self.db,
            self.rules,
            self.started_at + timedelta(hours=10),
            valid_scopes={(3, 33)},
            inspected_campaign_ids={3, 4},
        )
        later_closed = sweep_expired_recommendation_observations(
            self.db,
            self.rules,
            self.started_at + timedelta(hours=80),
            valid_scopes=set(),
            inspected_campaign_ids={3, 4},
        )

        self.assertEqual(closed, [])
        self.assertEqual(later_closed, [int(test_observation["id"])])
        self.assertIsNotNone(active_recommendation_observation(self.db, 4, 44))
        self.assertIsNone(active_recommendation_observation(self.db, 3, 33))
        self.assertEqual(stabilization_observation["mode"], "stabilization")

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
