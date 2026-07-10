import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from wb.bids.bid_actions import apply_keyword_plans
from wb.bids.bid_models import CampaignContext, KeywordPlan
from wb.storage.bid_sqlite_store import init_bid_db


def keyword_plan(keyword: str, target_bid: int) -> KeywordPlan:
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
        reason="test_change",
        r50=350,
        r61=500,
        r76=700,
        search_competitive=None,
        search_leader=None,
        search_top2=None,
        stats={"target_band": "R61", "bid_effect": {}},
    )


class BidActionTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
