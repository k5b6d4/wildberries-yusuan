import unittest
from unittest.mock import Mock, patch

import wb_bid_monitor
from wb.bids import bid_monitor
from wb.bids.bid_models import SEARCH_RULE_NAME


class BidEntrypointTests(unittest.TestCase):
    def test_root_entrypoint_reexports_bid_monitor(self) -> None:
        self.assertIs(wb_bid_monitor.check_once, bid_monitor.check_once)
        self.assertIs(wb_bid_monitor.main, bid_monitor.main)
        self.assertEqual(wb_bid_monitor.SEARCH_RULE_NAME, SEARCH_RULE_NAME)

    def test_parse_campaign_ids_accepts_repeated_and_comma_separated_values(self) -> None:
        self.assertEqual(
            bid_monitor.parse_campaign_ids(["1,2", "3"]),
            {1, 2, 3},
        )

    def test_apply_without_selected_campaign_is_blocked_unless_config_allows_it(self) -> None:
        config = {"timezone": "Europe/Moscow", "bid_automation": {"allow_apply_all_campaigns": False}}
        db = Mock()

        with patch("wb.services.bid_service.campaign_contexts", return_value=[]):
            with self.assertRaises(SystemExit):
                bid_monitor.check_once(config, "token", ".", db, set(), True, True, False)


if __name__ == "__main__":
    unittest.main()
