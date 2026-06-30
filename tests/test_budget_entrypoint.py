import unittest

import wb_ad_budget_monitor
from wb.budget import budget_monitor
from wb.core import wb_api_client


class BudgetEntrypointTests(unittest.TestCase):
    def test_root_entrypoint_reexports_budget_monitor(self) -> None:
        self.assertIs(wb_ad_budget_monitor.check_once, budget_monitor.check_once)
        self.assertIs(wb_ad_budget_monitor.main, budget_monitor.main)

    def test_root_entrypoint_reexports_core_api_transport(self) -> None:
        self.assertIs(wb_ad_budget_monitor.request_json, wb_api_client.request_json)
        self.assertIs(wb_ad_budget_monitor.ApiError, wb_api_client.ApiError)


if __name__ == "__main__":
    unittest.main()
