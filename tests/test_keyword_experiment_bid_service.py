import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_models import SEARCH_RULE_NAME
from wb.services.keyword_experiment_bid_service import (
    EXPERIMENT_BID_ACTION_TYPE,
    EXPERIMENT_RULE_NAME,
    ExperimentBidPreflightError,
    activate_and_apply_experiment_bid,
    preflight_experiment_bid,
)
from wb.services.keyword_experiment_service import create_experiment_draft
from wb.storage.bid_sqlite_store import (
    init_bid_db,
    log_bid_action,
    log_bid_check,
    log_keyword_rank_history,
    open_bid_db_readonly,
)


CAMPAIGN_ID = 36275031
NM_ID = 890915597
KEYWORD = "exact keyword"
TEST_ID = "formal-write-test"
NOW = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
RULES = {
    "keyword_daily_change_limit": 6,
    "keyword_cooldown_seconds": 5400,
    "verify_delays_seconds": [0],
}


def seed_complete_baseline(db: sqlite3.Connection, *, effect_status: str = "effective") -> None:
    for offset in range(7):
        day = NOW - timedelta(days=offset)
        log_keyword_rank_history(
            db,
            CAMPAIGN_ID,
            NM_ID,
            [
                {
                    "stat_date": day.date().isoformat(),
                    "norm_query": KEYWORD,
                    "avg_position": 3.0,
                    "views": 100 + offset,
                    "clicks": 10 + offset,
                    "atbs": 2,
                    "orders": 1,
                    "shks": 1,
                    "spend": 100.0,
                }
            ],
            NOW,
        )
        log_bid_check(
            db,
            {
                "checked_at": day.isoformat(timespec="seconds"),
                "date": day.date().isoformat(),
                "rule_name": SEARCH_RULE_NAME,
                "campaign_id": CAMPAIGN_ID,
                "nm_id": NM_ID,
                "placement": "search",
                "norm_query": KEYWORD,
                "state": "active",
                "current_bid": 1995,
                "target_bid": 1995,
                "score": 80,
                "grade": "A",
                "decision": "hold",
                "r50": 420,
                "r61": 1215,
                "r76": 1985,
                "stats_json": json.dumps(
                    {
                        "metrics": {"views": 100, "clicks": 10, "atbs": 2, "orders": 1, "spend": 100.0},
                        "bid_effect": {"status": effect_status},
                    }
                ),
                "dry_run": "false",
            },
        )
    log_bid_action(
        db,
        {
            "action_date": (NOW - timedelta(hours=25)).date().isoformat(),
            "checked_at": (NOW - timedelta(hours=25)).isoformat(timespec="seconds"),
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


def create_draft(db: sqlite3.Connection) -> None:
    create_experiment_draft(
        db,
        TEST_ID,
        CAMPAIGN_ID,
        NM_ID,
        KEYWORD,
        "test R61 against R76",
        "unit-test",
        NOW,
    )


class KeywordExperimentBidServiceTests(unittest.TestCase):
    def test_preflight_returns_auditable_band_and_window_context(self) -> None:
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            seed_complete_baseline(db)
            create_draft(db)
            preflight = preflight_experiment_bid(db, TEST_ID, 1225, NOW, RULES)
            db.close()

        self.assertEqual(preflight["baseline_bid"], 1995.0)
        self.assertEqual(preflight["bands"]["baseline_band"], "R76")
        self.assertEqual(preflight["bands"]["test_band"], "R61")
        self.assertEqual(preflight["bands"]["test_buffer"], 10.0)
        self.assertEqual(preflight["baseline"]["missingness"]["recent_7d_rank_stat_dates"]["missing_rate"], 0.0)

    def test_preflight_works_on_a_readonly_database(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = init_bid_db(root)
            seed_complete_baseline(db)
            create_draft(db)
            db.close()
            readonly = open_bid_db_readonly(root)
            preflight = preflight_experiment_bid(readonly, TEST_ID, 1225, NOW, RULES)
            readonly.close()

        self.assertEqual(preflight["test_bid"], 1225)

    def test_activation_write_records_audit_verification_and_one_bid_action(self) -> None:
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            seed_complete_baseline(db)
            create_draft(db)
            with (
                patch(
                    "wb.services.keyword_experiment_bid_service.apply_experiment_keyword_bid",
                    return_value={"success": [{"norm_query": KEYWORD}], "failed": []},
                ) as apply_write,
                patch(
                    "wb.services.keyword_experiment_bid_service.verify_keyword_bids",
                    return_value={KEYWORD: 1225},
                ) as verify,
            ):
                result = activate_and_apply_experiment_bid(
                    db,
                    "not-a-real-token",
                    TEST_ID,
                    1225,
                    "unit-test",
                    NOW,
                    RULES,
                )
            experiment = db.execute("SELECT status, started_at, expires_at FROM keyword_experiments WHERE test_id=?", (TEST_ID,)).fetchone()
            action = db.execute(
                "SELECT rule_name, action, previous_bid, new_bid, success, message FROM bid_actions WHERE action=?",
                (EXPERIMENT_BID_ACTION_TYPE,),
            ).fetchone()
            request = db.execute(
                "SELECT status, requested_value_json FROM action_requests WHERE id=?", (result["action_request_id"],)
            ).fetchone()
            verification = db.execute(
                "SELECT verification_status, final_value_json FROM action_verifications WHERE action_request_id=?",
                (result["action_request_id"],),
            ).fetchone()
            db.close()

        self.assertTrue(result["success"])
        self.assertEqual(experiment[0], "active")
        self.assertIsNotNone(experiment[1])
        self.assertIsNotNone(experiment[2])
        self.assertEqual(action[:5], (EXPERIMENT_RULE_NAME, EXPERIMENT_BID_ACTION_TYPE, 1995.0, 1225.0, "true"))
        self.assertEqual(json.loads(action[5])["test_id"], TEST_ID)
        self.assertEqual(request[0], "applied")
        request_values = json.loads(request[1])
        self.assertEqual(request_values["test_id"], TEST_ID)
        self.assertEqual(request_values["baseline_band"], "R76")
        self.assertEqual(request_values["test_band"], "R61")
        self.assertEqual(verification[0], "verified")
        self.assertEqual(json.loads(verification[1])["bid"], 1225)
        apply_write.assert_called_once()
        verify.assert_called_once()

    def test_preflight_blocks_before_activation_when_real_action_is_not_older_than_24h(self) -> None:
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            seed_complete_baseline(db)
            db.execute(
                "UPDATE bid_actions SET checked_at=? WHERE action='set_keyword_bid'",
                ((NOW - timedelta(hours=24)).isoformat(timespec="seconds"),),
            )
            db.commit()
            create_draft(db)
            with self.assertRaisesRegex(ExperimentBidPreflightError, "more than 24 hours"):
                activate_and_apply_experiment_bid(db, "token", TEST_ID, 1225, "unit-test", NOW, RULES)
            status = db.execute("SELECT status FROM keyword_experiments WHERE test_id=?", (TEST_ID,)).fetchone()[0]
            requests = db.execute("SELECT COUNT(*) FROM action_requests WHERE action_type=?", (EXPERIMENT_BID_ACTION_TYPE,)).fetchone()[0]
            db.close()

        self.assertEqual(status, "draft")
        self.assertEqual(requests, 0)

    def test_preflight_blocks_observation_lock_status(self) -> None:
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            seed_complete_baseline(db, effect_status="pending_window")
            create_draft(db)
            with self.assertRaisesRegex(ExperimentBidPreflightError, "bid_effect=pending_window"):
                preflight_experiment_bid(db, TEST_ID, 1225, NOW, RULES)
            db.close()


if __name__ == "__main__":
    unittest.main()
