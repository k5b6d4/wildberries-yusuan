import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_actions import apply_experiment_keyword_bid, validate_experiment_keyword_write_lock
from wb.bids.bid_models import KeywordPlan, SEARCH_RULE_NAME
from wb.services.keyword_experiment_baseline_service import (
    ExperimentScopeResolutionError,
    ExperimentSnapshotError,
    build_experiment_baseline,
    capture_active_experiment_snapshot,
    prepare_experiment,
    resolve_experiment_scope,
)
from wb.services.keyword_experiment_service import activate_experiment, create_experiment_draft
from wb.storage.bid_sqlite_store import (
    init_bid_db,
    keyword_experiment_snapshots,
    log_bid_action,
    log_bid_check,
    log_keyword_rank_history,
    open_bid_db_readonly,
)


CAMPAIGN_ID = 36275031
NM_ID = 890915597
KEYWORD = "exact keyword"


def write_check(
    db: sqlite3.Connection,
    checked_at: datetime,
    current_bid: float,
    cumulative_views: int,
    nm_id: int = NM_ID,
) -> None:
    log_bid_check(
        db,
        {
            "checked_at": checked_at.isoformat(timespec="seconds"),
            "date": checked_at.date().isoformat(),
            "rule_name": SEARCH_RULE_NAME,
            "campaign_id": CAMPAIGN_ID,
            "nm_id": nm_id,
            "placement": "search",
            "norm_query": KEYWORD,
            "current_bid": current_bid,
            "score": 80,
            "grade": "A",
            "decision": "hold",
            "stats_json": json.dumps(
                {
                    "metrics": {
                        "views": cumulative_views,
                        "clicks": cumulative_views // 10,
                        "atbs": cumulative_views // 20,
                        "orders": cumulative_views // 50,
                        "spend": cumulative_views * 2,
                    }
                }
            ),
            "dry_run": "false",
        },
    )


def write_rank_day(db: sqlite3.Connection, stat_date: str, views: int, collected_at: datetime) -> None:
    log_keyword_rank_history(
        db,
        CAMPAIGN_ID,
        NM_ID,
        [
            {
                "stat_date": stat_date,
                "norm_query": KEYWORD,
                "avg_position": 4.5,
                "views": views,
                "clicks": views // 10,
                "atbs": views // 20,
                "orders": views // 50,
                "shks": views // 50,
                "spend": views * 2,
            }
        ],
        collected_at,
    )


def experiment_plan() -> KeywordPlan:
    return KeywordPlan(
        campaign_id=CAMPAIGN_ID,
        campaign_name="test",
        nm_id=NM_ID,
        keyword=KEYWORD,
        state="active",
        current_bid=1000,
        bid_source="keyword",
        target_bid=1100,
        delta=100,
        score=80,
        grade="A",
        decision="change",
        reason="experiment",
        r50=500,
        r61=750,
        r76=1000,
        search_competitive=None,
        search_leader=None,
        search_top2=None,
        stats={},
    )


class KeywordExperimentBaselineTests(unittest.TestCase):
    def test_resolve_scope_uses_exact_local_history_and_rejects_ambiguity(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            write_check(db, now, 1000, 100)
            scope = resolve_experiment_scope(db, CAMPAIGN_ID, "search", KEYWORD)

            self.assertEqual(scope.nm_id, NM_ID)
            self.assertEqual(scope.source_counts, {"bid_checks": 1})
            with self.assertRaisesRegex(ExperimentScopeResolutionError, "no local history"):
                resolve_experiment_scope(db, CAMPAIGN_ID, "search", "missing keyword")

            write_check(db, now, 1000, 100, nm_id=123456)
            with self.assertRaisesRegex(ExperimentScopeResolutionError, "multiple nm_ids"):
                resolve_experiment_scope(db, CAMPAIGN_ID, "search", KEYWORD)
            db.close()

    def test_baseline_keeps_daily_latest_cumulative_check_and_sums_only_rank_days(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            for offset in [0, 1, 2, 4, 5, 6]:
                stat_day = (now.date() - timedelta(days=offset)).isoformat()
                write_rank_day(db, stat_day, 10 + offset, now - timedelta(hours=offset))
            write_check(db, now - timedelta(days=2, hours=4), 900, 50)
            write_check(db, now - timedelta(days=1, hours=4), 1000, 100)
            write_check(db, now - timedelta(days=1, hours=1), 1100, 200)
            write_check(db, now - timedelta(hours=1), 1200, 300)
            log_bid_action(
                db,
                {
                    "action_date": "2026-07-14",
                    "checked_at": (now - timedelta(days=1)).isoformat(timespec="seconds"),
                    "rule_name": SEARCH_RULE_NAME,
                    "campaign_id": CAMPAIGN_ID,
                    "nm_id": NM_ID,
                    "placement": "search",
                    "norm_query": KEYWORD,
                    "action": "set_keyword_bid",
                    "previous_bid": 900,
                    "new_bid": 1000,
                    "dry_run": "false",
                    "success": "true",
                    "message": "{}",
                },
            )
            baseline = build_experiment_baseline(
                db,
                resolve_experiment_scope(db, CAMPAIGN_ID, "search", KEYWORD),
                now,
            )
            db.close()

        expected_rank_views = sum(10 + offset for offset in [0, 1, 2, 4, 5, 6])
        self.assertEqual(baseline["windows"]["recent_7d"]["metrics"]["views"], expected_rank_views)
        self.assertEqual(baseline["windows"]["recent_7d"]["missing_stat_dates"], ["2026-07-12"])
        july_14 = next(row for row in baseline["day_trend"] if row["stat_date"] == "2026-07-14")
        self.assertEqual(july_14["check_snapshot"]["current_bid"], 1100.0)
        self.assertEqual(july_14["check_snapshot"]["metrics"]["views"], 200)
        self.assertEqual(baseline["windows"]["control_24h"]["current_bid"], 1100.0)
        self.assertEqual(baseline["windows"]["control_48h"]["current_bid"], 900.0)
        self.assertEqual(baseline["bid_action_summary"]["by_action"], {"set_keyword_bid": 1})
        self.assertIn("stat-date aligned", baseline["windows"]["control_24h"]["rank_alignment_definition"])
        self.assertIn("never sums checks", baseline["definitions"]["bid_checks"])

    def test_prepare_can_create_draft_only_when_explicit(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            write_check(db, now, 1000, 100)
            write_rank_day(db, "2026-07-15", 10, now)
            preview = prepare_experiment(db, CAMPAIGN_ID, "search", KEYWORD, now)
            prepared = prepare_experiment(
                db,
                CAMPAIGN_ID,
                "search",
                KEYWORD,
                now,
                test_id="draft-only",
                hypothesis="observe traffic",
                create_draft=True,
            )
            statuses = db.execute("SELECT test_id, status FROM keyword_experiments ORDER BY test_id").fetchall()
            db.close()

        self.assertNotIn("draft", preview)
        self.assertEqual(prepared["draft"]["status"], "draft")
        self.assertEqual(statuses, [("draft-only", "draft")])

    def test_snapshot_requires_active_lock_and_upserts_same_stat_date(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            write_check(db, now, 1000, 100)
            write_rank_day(db, "2026-07-15", 10, now)
            create_experiment_draft(db, "snapshot-test", CAMPAIGN_ID, NM_ID, KEYWORD, "test", "unit-test", now)
            with self.assertRaises(ExperimentSnapshotError):
                capture_active_experiment_snapshot(db, "snapshot-test", now)

            activate_experiment(db, "snapshot-test", 24, "unit-test", now)
            first = capture_active_experiment_snapshot(db, "snapshot-test", now)
            write_check(db, now + timedelta(minutes=5), 1100, 200)
            write_rank_day(db, "2026-07-15", 20, now + timedelta(minutes=5))
            second = capture_active_experiment_snapshot(db, "snapshot-test", now + timedelta(minutes=5))
            saved = keyword_experiment_snapshots(db, "snapshot-test")
            db.close()

        self.assertEqual(first["views"], 10)
        self.assertEqual(second["views"], 20)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["current_bid"], 1100.0)
        self.assertTrue(saved[0]["data_quality"]["avoids_cumulative_check_attribution"])

    def test_expired_experiment_cannot_capture_a_snapshot(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            write_check(db, now, 1000, 100)
            write_rank_day(db, "2026-07-15", 10, now)
            create_experiment_draft(db, "expired-snapshot", CAMPAIGN_ID, NM_ID, KEYWORD, "test", "unit-test", now)
            activate_experiment(db, "expired-snapshot", 1, "unit-test", now)
            with self.assertRaisesRegex(ExperimentSnapshotError, "only an active"):
                capture_active_experiment_snapshot(db, "expired-snapshot", now + timedelta(hours=2))
            status = db.execute("SELECT status FROM keyword_experiments WHERE test_id = 'expired-snapshot'").fetchone()[0]
            db.close()

        self.assertEqual(status, "awaiting_review")

    def test_experiment_write_path_requires_matching_active_test_id_and_is_mockable(self) -> None:
        now = datetime(2026, 7, 15, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            db = init_bid_db(Path(tmp))
            create_experiment_draft(db, "write-test", CAMPAIGN_ID, NM_ID, KEYWORD, "test", "unit-test", now)
            activate_experiment(db, "write-test", 24, "unit-test", now)
            valid = validate_experiment_keyword_write_lock(db, "write-test", CAMPAIGN_ID, NM_ID, KEYWORD, now)
            with patch("wb.bids.bid_actions.set_experiment_keyword_bid", return_value={"success": []}) as write:
                response = apply_experiment_keyword_bid(db, "not-a-real-token", "write-test", experiment_plan(), now)
            with self.assertRaisesRegex(PermissionError, "test_id does not match"):
                validate_experiment_keyword_write_lock(db, "write-test", CAMPAIGN_ID, NM_ID, "another keyword", now)
            db.close()

        self.assertEqual(valid["test_id"], "write-test")
        self.assertEqual(response, {"success": []})
        write.assert_called_once()

    def test_readonly_database_helper_cannot_write(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = init_bid_db(root)
            db.close()
            readonly = open_bid_db_readonly(root)
            with self.assertRaises(sqlite3.OperationalError):
                readonly.execute("INSERT INTO keyword_experiments(test_id) VALUES ('blocked')")
            readonly.close()


if __name__ == "__main__":
    unittest.main()
