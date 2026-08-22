import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from wb.bids.bid_models import bid_rules
from wb.bids.keyword_bid_observation import (
    fixed_daily_sample,
    observation_for_last_action,
    start_legacy_rebaseline,
    start_observation_after_keyword_write,
)
from wb.bids.search_keyword_bid_rules import (
    assess_fixed_daily_bid_observation,
    early_adjustment_allowed,
    effect_hard_lock_status,
)
from wb.storage.bid_sqlite_store import (
    init_bid_db,
    log_bid_action,
    log_keyword_daily_metrics,
    log_keyword_rank_history,
)


CAMPAIGN_ID = 36275031
NM_ID = 890915597
KEYWORD = "exact keyword"


def snapshot(stat_date: str, views: int, clicks: int, spend: float, *, atbs: int = 0, orders: int = 0) -> dict:
    return {
        "stat_date": stat_date,
        "source_collected_at": f"{stat_date}T12:00:00+03:00",
        "avg_position": 10.0,
        "metrics": {
            "views": views,
            "clicks": clicks,
            "atbs": atbs,
            "orders": orders,
            "shks": orders,
            "spend": spend,
        },
    }


def log_snapshot(db: sqlite3.Connection, item: dict, captured_at: datetime) -> None:
    row = {
        "stat_date": item["stat_date"],
        "norm_query": KEYWORD,
        "avg_position": item["avg_position"],
        **item["metrics"],
    }
    log_keyword_daily_metrics(db, CAMPAIGN_ID, NM_ID, [row], captured_at)
    log_keyword_rank_history(
        db,
        CAMPAIGN_ID,
        NM_ID,
        [row],
        captured_at,
    )


def log_action(db: sqlite3.Connection, checked_at: datetime) -> int:
    return log_bid_action(
        db,
        {
            "action_date": checked_at.date().isoformat(),
            "checked_at": checked_at.isoformat(timespec="seconds"),
            "rule_name": "search_keyword_bid_1.0",
            "campaign_id": CAMPAIGN_ID,
            "campaign_name": "test",
            "nm_id": NM_ID,
            "placement": "search",
            "norm_query": KEYWORD,
            "action": "set_keyword_bid",
            "previous_bid": 500,
            "new_bid": 700,
            "delta": 200,
            "dry_run": "false",
            "success": "true",
            "message": '{"target_band":"R76"}',
        },
    )


class KeywordBidObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.db = init_bid_db(Path(self.tmp.name))
        self.now = datetime(2026, 8, 8, 23, 30, tzinfo=timezone.utc)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def start_action_observation(self, action_at: datetime, baseline: dict) -> int:
        action_id = log_action(self.db, action_at)
        start_observation_after_keyword_write(
            self.db,
            action_id=action_id,
            campaign_id=CAMPAIGN_ID,
            nm_id=NM_ID,
            keyword=KEYWORD,
            action_date=action_at.date().isoformat(),
            captured_at=action_at,
            daily_snapshot=baseline,
        )
        return action_id

    def test_cross_midnight_uses_action_day_delta_plus_next_day_snapshot(self) -> None:
        baseline = snapshot("2026-08-08", 100, 10, 50, atbs=2)
        action_id = self.start_action_observation(self.now, baseline)
        log_snapshot(self.db, snapshot("2026-08-08", 160, 16, 80, atbs=3), self.now + timedelta(minutes=20))
        log_snapshot(self.db, snapshot("2026-08-09", 40, 4, 20, atbs=1), self.now + timedelta(hours=9))

        observation = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)
        sample = fixed_daily_sample(self.db, observation, self.now + timedelta(hours=9))

        self.assertTrue(sample["valid"])
        self.assertEqual(sample["action_day_post"]["views"], 60.0)
        self.assertEqual(sample["action_day_post"]["clicks"], 6.0)
        self.assertEqual(sample["post_metrics"]["views"], 100.0)
        self.assertEqual(sample["post_metrics"]["clicks"], 10.0)
        self.assertNotIn("window_mismatch", str(sample))

    def test_rolling_history_window_is_not_an_input_to_fixed_daily_sample(self) -> None:
        baseline = snapshot("2026-08-08", 100, 10, 50)
        action_id = self.start_action_observation(self.now, baseline)
        log_snapshot(self.db, snapshot("2026-08-08", 120, 12, 60), self.now + timedelta(hours=1))
        observation = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)

        sample = fixed_daily_sample(self.db, observation, self.now + timedelta(minutes=20))

        self.assertTrue(sample["valid"])
        self.assertEqual(sample["post_metrics"]["views"], 20.0)
        self.assertNotIn("history", sample)

    def test_incomplete_current_day_is_not_a_missing_daily_snapshot(self) -> None:
        action_at = self.now - timedelta(days=1)
        baseline = snapshot(action_at.date().isoformat(), 100, 10, 50)
        action_id = self.start_action_observation(action_at, baseline)
        log_snapshot(self.db, snapshot(action_at.date().isoformat(), 130, 13, 65), self.now)
        observation = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)

        sample = fixed_daily_sample(self.db, observation, self.now)

        self.assertTrue(sample["valid"])
        self.assertNotIn("missing_daily_snapshot", str(sample))

    def test_missing_baseline_can_recover_from_latest_available_keyword_day(self) -> None:
        from wb.bids.keyword_bid_observation import hydrate_missing_baseline

        action_id = log_action(self.db, self.now - timedelta(days=7))
        start_observation_after_keyword_write(
            self.db,
            action_id=action_id,
            campaign_id=CAMPAIGN_ID,
            nm_id=NM_ID,
            keyword=KEYWORD,
            action_date=(self.now - timedelta(days=7)).date().isoformat(),
            captured_at=self.now - timedelta(days=7),
            daily_snapshot=None,
        )
        latest = snapshot((self.now - timedelta(days=1)).date().isoformat(), 30, 3, 15)
        log_snapshot(self.db, latest, self.now)
        observation = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)

        recovered = hydrate_missing_baseline(self.db, observation, latest, self.now)
        updated = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)

        self.assertTrue(recovered)
        self.assertEqual(updated["baseline_date"], latest["stat_date"])
        self.assertIn("recovered_from_latest_snapshot", updated["reason"])

    def test_same_day_rank_history_upsert_is_used_once(self) -> None:
        baseline = snapshot("2026-08-08", 100, 10, 50)
        action_id = self.start_action_observation(self.now, baseline)
        log_snapshot(self.db, snapshot("2026-08-08", 130, 13, 65), self.now + timedelta(minutes=10))
        log_snapshot(self.db, snapshot("2026-08-08", 160, 16, 80), self.now + timedelta(minutes=20))
        observation = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)

        sample = fixed_daily_sample(self.db, observation, self.now + timedelta(minutes=30))

        self.assertEqual(sample["post_metrics"]["views"], 60.0)
        self.assertEqual(sample["post_metrics"]["clicks"], 6.0)
        self.assertEqual(sample["post_metrics"]["spend"], 30.0)

    def test_action_day_regression_is_a_hard_invalid_sample(self) -> None:
        baseline = snapshot("2026-08-08", 100, 10, 50)
        action_id = self.start_action_observation(self.now, baseline)
        log_snapshot(self.db, snapshot("2026-08-08", 99, 9, 49.9), self.now + timedelta(hours=1))
        observation = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)
        sample = fixed_daily_sample(self.db, observation, self.now + timedelta(hours=1))

        self.assertFalse(sample["valid"])
        self.assertEqual(sample["status"], "counter_regression")
        self.assertEqual(effect_hard_lock_status({"status": sample["status"]}), "counter_regression")

    def test_valid_low_sample_at_48h_holds_current_bid_without_inconclusive(self) -> None:
        action_at = datetime(2026, 8, 8, 12, tzinfo=timezone.utc)
        baseline = snapshot("2026-08-08", 100, 10, 50)
        action_id = self.start_action_observation(action_at, baseline)
        log_snapshot(self.db, snapshot("2026-08-08", 102, 11, 55), action_at + timedelta(minutes=20))
        log_snapshot(self.db, snapshot("2026-08-09", 8, 1, 10), action_at + timedelta(days=1))
        log_snapshot(self.db, snapshot("2026-08-10", 6, 1, 8), action_at + timedelta(hours=49))
        observation = observation_for_last_action(self.db, CAMPAIGN_ID, NM_ID, KEYWORD, action_id)
        action = {"id": action_id, "checked_at": action_at.isoformat(), "message": '{"target_band":"R76"}'}

        effect = assess_fixed_daily_bid_observation(
            self.db, observation, action, "R76", "A", "R76", 700, 900,
            bid_rules({}), action_at + timedelta(hours=49),
        )

        self.assertEqual(effect["status"], "low_sample_hold")
        self.assertTrue(effect["lock_active"])
        self.assertEqual(effect_hard_lock_status(effect), "low_sample_hold")

    def test_legacy_rebaseline_is_idempotent_and_does_not_create_bid_actions(self) -> None:
        baseline = snapshot("2026-08-08", 100, 10, 50)
        before = self.db.execute("SELECT COUNT(*) FROM bid_actions").fetchone()[0]
        first = start_legacy_rebaseline(
            self.db,
            legacy_action_id=999,
            campaign_id=CAMPAIGN_ID,
            nm_id=NM_ID,
            keyword=KEYWORD,
            captured_at=self.now,
            daily_snapshot=baseline,
        )
        second = start_legacy_rebaseline(
            self.db,
            legacy_action_id=999,
            campaign_id=CAMPAIGN_ID,
            nm_id=NM_ID,
            keyword=KEYWORD,
            captured_at=self.now + timedelta(minutes=30),
            daily_snapshot=baseline,
        )
        row = self.db.execute(
            "SELECT status, mode, reason, baseline_date FROM keyword_bid_observations WHERE id=?", (first,)
        ).fetchone()
        after = self.db.execute("SELECT COUNT(*) FROM bid_actions").fetchone()[0]

        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(row, ("rebaseline_observing", "rebaseline", "legacy_rolling_window_mismatch_rebaseline", "2026-08-08"))
        self.assertEqual(before, after)

    def test_rebaseline_and_baseline_unavailable_are_early_adjustment_hard_locks(self) -> None:
        for status in ("rebaseline_required", "baseline_unavailable", "inconclusive_hold"):
            self.assertEqual(effect_hard_lock_status({"status": status}), status)
            effect_early_allowed = (
                early_adjustment_allowed(580, 215, "B", bid_rules({}))
                and effect_hard_lock_status({"status": status}) is None
            )
            self.assertFalse(effect_early_allowed)


if __name__ == "__main__":
    unittest.main()
