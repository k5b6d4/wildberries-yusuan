import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_actions import apply_keyword_plans
from wb.bids.bid_models import CampaignContext, KeywordPlan, SEARCH_RULE_NAME
from wb.services.keyword_experiment_service import (
    activate_experiment,
    close_experiment,
    reserve_experiment_cooldown_lock,
    update_experiment_draft_plan,
)
from wb.storage.bid_sqlite_store import (
    create_keyword_experiment_draft,
    init_bid_db,
    keyword_experiment_locks,
    log_bid_action,
)


NOW = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
CAMPAIGN_ID = 36275031
NM_ID = 890915597
KEYWORD = "exact keyword"
TEST_ID = "cooldown-reservation-test"


def plan(decision: str = "change") -> KeywordPlan:
    return KeywordPlan(
        campaign_id=CAMPAIGN_ID,
        campaign_name="search",
        nm_id=NM_ID,
        keyword=KEYWORD,
        state="active",
        current_bid=1995,
        bid_source="keyword",
        target_bid=1225 if decision == "change" else None,
        delta=-770 if decision == "change" else None,
        score=80,
        grade="A",
        decision=decision,
        reason="candidate",
        r50=420,
        r61=1215,
        r76=1985,
        search_competitive=None,
        search_leader=None,
        search_top2=None,
        stats={},
    )


class KeywordExperimentCooldownLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.db = init_bid_db(Path(self.tmp.name))
        create_keyword_experiment_draft(
            self.db,
            TEST_ID,
            CAMPAIGN_ID,
            NM_ID,
            KEYWORD,
            "observe before test",
            "unit-test",
            NOW,
        )
        log_bid_action(
            self.db,
            {
                "action_date": NOW.date().isoformat(),
                "checked_at": NOW.isoformat(timespec="seconds"),
                "rule_name": SEARCH_RULE_NAME,
                "campaign_id": CAMPAIGN_ID,
                "nm_id": NM_ID,
                "placement": "search",
                "norm_query": KEYWORD,
                "action": "set_keyword_bid",
                "previous_bid": 1985,
                "new_bid": 1995,
                "dry_run": "false",
                "success": "true",
                "message": "{}",
            },
        )

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_reservation_holds_normal_writes_without_activating_or_auto_starting(self) -> None:
        reservation = reserve_experiment_cooldown_lock(self.db, TEST_ID, "unit-test", NOW)
        locks = keyword_experiment_locks(self.db, CAMPAIGN_ID, NM_ID, NOW + timedelta(hours=25))
        experiment_status = self.db.execute(
            "SELECT status FROM keyword_experiments WHERE test_id = ?", (TEST_ID,)
        ).fetchone()[0]
        ctx = CampaignContext(
            campaign_id=CAMPAIGN_ID,
            configured_name="search",
            api_name="search",
            advert={},
            nm_id=NM_ID,
            status=9,
            search_bid=1995,
            recommendation_bid=None,
        )
        with patch("wb.bids.bid_actions.set_keyword_bids") as set_bids:
            apply_keyword_plans(
                self.db,
                "token",
                ctx,
                [plan()],
                {"keyword_write_delay_seconds": 0, "verify_delays_seconds": [0]},
                NOW,
                NOW.date().isoformat(),
            )
        held = self.db.execute("SELECT decision, reason FROM bid_checks ORDER BY id DESC LIMIT 1").fetchone()

        self.assertEqual(reservation["experiment"]["status"], "draft")
        self.assertEqual(reservation["cooldown_lock"]["status"], "cooling")
        self.assertEqual(locks[KEYWORD]["status"], "cooling")
        self.assertEqual(experiment_status, "draft")
        set_bids.assert_not_called()
        self.assertEqual(held[0], "hold")
        self.assertIn(f"keyword_experiment_lock:{TEST_ID}:cooling", held[1])

    def test_activation_requires_eligibility_and_consumes_reservation(self) -> None:
        reserve_experiment_cooldown_lock(self.db, TEST_ID, "unit-test", NOW)
        with self.assertRaisesRegex(ValueError, "not eligible"):
            activate_experiment(self.db, TEST_ID, 24, "unit-test", NOW + timedelta(hours=23, minutes=59))
        active = activate_experiment(self.db, TEST_ID, 24, "unit-test", NOW + timedelta(hours=24))
        locks = keyword_experiment_locks(self.db, CAMPAIGN_ID, NM_ID, NOW + timedelta(hours=24))

        self.assertEqual(active["status"], "active")
        self.assertEqual(locks[KEYWORD]["status"], "active")
        remaining = self.db.execute(
            "SELECT COUNT(*) FROM keyword_experiment_cooldown_locks WHERE test_id = ?", (TEST_ID,)
        ).fetchone()[0]
        self.assertEqual(remaining, 0)

    def test_updating_draft_plan_keeps_cooling_lock_and_audits(self) -> None:
        reserve_experiment_cooldown_lock(self.db, TEST_ID, "unit-test", NOW)
        updated = update_experiment_draft_plan(
            self.db,
            TEST_ID,
            "Step down from R76 in controlled stages.",
            "step_1_bid=1800; review_after_hours=6",
            "unit-test",
        )
        locks = keyword_experiment_locks(self.db, CAMPAIGN_ID, NM_ID, NOW + timedelta(hours=1))
        audit_rows = self.db.execute(
            "SELECT action_type, status FROM action_requests ORDER BY id"
        ).fetchall()

        self.assertEqual(updated["status"], "draft")
        self.assertIn("controlled stages", updated["hypothesis"])
        self.assertEqual(locks[KEYWORD]["status"], "cooling")
        self.assertIn(("update_keyword_experiment_draft_plan", "applied"), audit_rows)

    def test_closing_a_draft_releases_its_cooling_lock(self) -> None:
        reserve_experiment_cooldown_lock(self.db, TEST_ID, "unit-test", NOW)
        close_experiment(self.db, TEST_ID, "unit-test", NOW + timedelta(hours=1), "cancelled")
        locks = keyword_experiment_locks(self.db, CAMPAIGN_ID, NM_ID, NOW + timedelta(hours=1))

        self.assertNotIn(KEYWORD, locks)


if __name__ == "__main__":
    unittest.main()
