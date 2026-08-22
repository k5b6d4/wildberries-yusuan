import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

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

    def test_bid_service_runs_observation_sweep_before_scope_processing(self) -> None:
        config = {
            "timezone": "Europe/Moscow",
            "bid_automation": {},
            "campaigns": [{"id": 36275031, "enabled": True}],
        }
        db = Mock()
        with (
            patch("wb.services.bid_service.campaign_contexts", return_value=[]),
            patch("wb.services.bid_service.sweep_expired_recommendation_observations", return_value=[]) as sweep,
        ):
            bid_service.run_bid_check_once(
                config,
                "not-a-real-token",
                ".",
                db,
                {36275031},
                False,
                False,
                False,
            )

        sweep.assert_called_once()
        self.assertEqual(sweep.call_args.kwargs["valid_scopes"], set())
        self.assertEqual(sweep.call_args.kwargs["inspected_campaign_ids"], {36275031})

    def test_campaign_recommendation_pause_keeps_search_and_skips_recommendations(self) -> None:
        context = CampaignContext(
            campaign_id=37073953,
            configured_name="search",
            api_name="search",
            advert={"settings": {"placements": {"search": True, "recommendations": True}}},
            nm_id=123,
            status=9,
            search_bid=500,
            recommendation_bid=500,
        )
        config = {
            "timezone": "Europe/Moscow",
            "bid_automation": {},
            "campaigns": [{"id": 37073953, "enabled": True, "bid_recommendations_enabled": False}],
        }
        with (
            patch("wb.services.bid_service.campaign_contexts", return_value=[context]),
            patch("wb.services.bid_service.sweep_expired_recommendation_observations", return_value=[]),
            patch("wb.services.bid_service.keyword_plans_for_context", return_value=[]) as search,
            patch("wb.services.bid_service.log_keyword_plans"),
            patch("wb.services.bid_service.recommendation_plan_for_context") as recommendation,
        ):
            bid_service.run_bid_check_once(config, "not-a-real-token", ".", Mock(), {37073953}, False, True, True)

        search.assert_called_once()
        recommendation.assert_not_called()


if __name__ == "__main__":
    unittest.main()
