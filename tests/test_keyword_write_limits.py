import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from wb.bids.bid_models import SEARCH_RULE_NAME, bid_rules
from wb.bids.keyword_write_limits import (
    ACTION_CLASS_NORMAL,
    ACTION_CLASS_SAFETY,
    keyword_action_class,
    keyword_write_limit_state,
)
from wb.storage.bid_sqlite_store import init_bid_db, log_bid_action


DAY = "2026-07-31"
CAMPAIGN_ID = 36275031
NM_ID = 890915597
KEYWORD = "держатель для туалетной бумаги"


def split_rules():
    return bid_rules(
        {
            "bid_automation": {
                "keyword_daily_normal_change_limit": 2,
                "keyword_daily_safety_change_limit": 1,
                "keyword_daily_hard_write_limit": 3,
            }
        }
    )


def write_action(
    db,
    *,
    action_class: str = ACTION_CLASS_NORMAL,
    keyword: str = KEYWORD,
    campaign_id: int = CAMPAIGN_ID,
    nm_id: int = NM_ID,
    action: str = "set_keyword_bid",
    success: bool = True,
    dry_run: bool = False,
):
    return log_bid_action(
        db,
        {
            "action_date": DAY,
            "checked_at": datetime(2026, 7, 31, 12, tzinfo=timezone.utc).isoformat(),
            "rule_name": SEARCH_RULE_NAME,
            "campaign_id": campaign_id,
            "campaign_name": "test",
            "nm_id": nm_id,
            "placement": "search",
            "norm_query": keyword,
            "action": action,
            "previous_bid": 500,
            "new_bid": 550 if action == "set_keyword_bid" else None,
            "delta": 50 if action == "set_keyword_bid" else None,
            "dry_run": str(dry_run).lower(),
            "success": str(success).lower(),
            "message": json.dumps({"action_class": action_class}),
        },
    )


class KeywordWriteLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.db = init_bid_db(Path(self.tmp.name))
        self.rules = split_rules()

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def state(self, action_class=ACTION_CLASS_NORMAL, **scope):
        return keyword_write_limit_state(
            self.db,
            self.rules,
            DAY,
            scope.get("campaign_id", CAMPAIGN_ID),
            scope.get("nm_id", NM_ID),
            scope.get("keyword", KEYWORD),
            action_class,
        )

    def test_two_normal_writes_allowed_third_normal_is_held(self) -> None:
        self.assertTrue(self.state()["allowed"])
        write_action(self.db)
        self.assertTrue(self.state()["allowed"])
        write_action(self.db)

        state = self.state()

        self.assertFalse(state["allowed"])
        self.assertEqual(state["blocked_reason"], "keyword_daily_normal_change_limit")
        self.assertEqual(state["normal_changes_today"], 2)

    def test_two_normal_writes_still_allow_one_safety_then_hard_blocks_fourth(self) -> None:
        write_action(self.db)
        write_action(self.db)
        self.assertTrue(self.state(ACTION_CLASS_SAFETY)["allowed"])
        write_action(self.db, action_class=ACTION_CLASS_SAFETY)

        normal = self.state(ACTION_CLASS_NORMAL)
        safety = self.state(ACTION_CLASS_SAFETY)

        self.assertEqual(normal["blocked_reason"], "keyword_daily_hard_write_limit")
        self.assertEqual(safety["blocked_reason"], "keyword_daily_hard_write_limit")
        self.assertEqual(normal["total_writes_today"], 3)

    def test_failed_real_attempt_consumes_limit_but_dry_run_does_not(self) -> None:
        write_action(self.db, success=False)
        write_action(self.db, success=False)
        write_action(self.db, dry_run=True)

        state = self.state()

        self.assertFalse(state["allowed"])
        self.assertEqual(state["normal_changes_today"], 2)
        self.assertEqual(state["total_writes_today"], 2)

    def test_exact_scope_counts_keywords_campaigns_and_nm_ids_separately(self) -> None:
        write_action(self.db)
        write_action(self.db)

        self.assertFalse(self.state()["allowed"])
        self.assertTrue(self.state(keyword="другой запрос")["allowed"])
        self.assertTrue(self.state(campaign_id=CAMPAIGN_ID + 1)["allowed"])
        self.assertTrue(self.state(nm_id=NM_ID + 1)["allowed"])

    def test_ordinary_disable_uses_safety_class(self) -> None:
        self.assertEqual(
            keyword_action_class("disable_keyword", "auto_disable_D_wasted_spend_after_observation"),
            ACTION_CLASS_SAFETY,
        )
        write_action(
            self.db,
            action_class=ACTION_CLASS_SAFETY,
            action="disable_keyword",
        )

        state = self.state(ACTION_CLASS_SAFETY)

        self.assertFalse(state["allowed"])
        self.assertEqual(state["blocked_reason"], "keyword_daily_safety_change_limit")

    def test_old_config_keeps_legacy_limit_behavior(self) -> None:
        legacy_rules = bid_rules({"bid_automation": {"keyword_daily_change_limit": 2}})
        write_action(self.db, action_class=ACTION_CLASS_SAFETY)
        state = keyword_write_limit_state(
            self.db, legacy_rules, DAY, CAMPAIGN_ID, NM_ID, KEYWORD, ACTION_CLASS_NORMAL
        )

        self.assertTrue(state["allowed"])
        self.assertEqual(state["limits"]["mode"], "legacy")


if __name__ == "__main__":
    unittest.main()
