import unittest

from wb.bids import bid_monitor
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


if __name__ == "__main__":
    unittest.main()
