import unittest

from wb.bids import bid_monitor
from wb.budget import budget_monitor
from wb.jobs import bid_job, budget_job


class JobEntrypointTests(unittest.TestCase):
    def test_budget_monitor_reexports_budget_job(self) -> None:
        self.assertIs(budget_monitor.main, budget_job.main)
        self.assertIs(budget_monitor.check_once, budget_job.check_once)

    def test_bid_monitor_reexports_bid_job(self) -> None:
        self.assertIs(bid_monitor.main, bid_job.main)
        self.assertIs(bid_monitor.check_once, bid_job.check_once)
        self.assertIs(bid_monitor.parse_campaign_ids, bid_job.parse_campaign_ids)


if __name__ == "__main__":
    unittest.main()
