import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from wb.bids import bid_monitor
from wb.bids.bid_models import CampaignContext, bid_rules
from wb.budget import budget_monitor
from wb.jobs import bid_job, budget_job
from wb.services import bid_service, budget_service


class ServiceBoundaryTests(unittest.TestCase):
    def test_budget_cli_uses_budget_service_entrypoint(self) -> None:
        self.assertIs(budget_job.check_once, budget_service.run_budget_check_once)
        self.assertIs(budget_monitor.check_once, budget_service.run_budget_check_once)

    def test_bid_cli_uses_bid_service_entrypoint(self) -> None:
        self.assertIs(bid_job.check_once, bid_service.run_bid_check_once)
        self.assertIs(bid_monitor.check_once, bid_service.run_bid_check_once)

    def test_recommendation_stats_prefetch_groups_campaigns_by_identical_window(self) -> None:
        now = datetime(2026, 7, 11, 12, tzinfo=timezone.utc)
        contexts = [
            CampaignContext(
                campaign_id=campaign_id,
                configured_name=str(campaign_id),
                api_name=str(campaign_id),
                advert={"timestamps": {"created": "2026-01-01T00:00:00+00:00"}},
                nm_id=campaign_id,
                status=9,
                search_bid=None,
                recommendation_bid=500,
            )
            for campaign_id in (1, 2)
        ]
        calls: list[tuple[set[int], str, str]] = []

        def summaries(token: str, campaign_ids: set[int], start: datetime, end: datetime) -> dict[int, dict]:
            calls.append((set(campaign_ids), start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")))
            return {campaign_id: {"views": campaign_id} for campaign_id in campaign_ids}

        with patch("wb.services.bid_service.campaign_stats_summaries", side_effect=summaries):
            prefetched = bid_service._prefetch_recommendation_stats("token", contexts, bid_rules({}), now)

        self.assertEqual(len(calls), 3)
        self.assertEqual({frozenset(campaign_ids) for campaign_ids, _, _ in calls}, {frozenset({1, 2})})
        self.assertEqual(len(prefetched[1]), 3)
        self.assertEqual(set(prefetched[1]), set(prefetched[2]))
        self.assertEqual({row["views"] for row in prefetched[1].values()}, {1})
        self.assertEqual({row["views"] for row in prefetched[2].values()}, {2})


if __name__ == "__main__":
    unittest.main()
