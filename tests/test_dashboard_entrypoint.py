import unittest
from pathlib import Path
from unittest.mock import patch

import web_dashboard
from wb.web import dashboard


class DashboardEntrypointTests(unittest.TestCase):
    def test_root_entrypoint_reexports_dashboard(self) -> None:
        self.assertIs(web_dashboard.main, dashboard.main)
        self.assertIs(web_dashboard.DashboardHandler, dashboard.DashboardHandler)
        self.assertEqual(web_dashboard.CONFIG_PATH, dashboard.CONFIG_PATH)

    def test_dashboard_root_points_to_repository_root(self) -> None:
        self.assertEqual(dashboard.CONFIG_PATH, dashboard.ROOT / "config.json")
        self.assertTrue((dashboard.ROOT / "wb" / "web" / "dashboard.py").exists())

    def test_save_config_uses_config_service(self) -> None:
        config = {"campaigns": []}
        with patch("wb.web.dashboard.write_config_atomic") as write_config:
            dashboard.save_config(config)

        write_config.assert_called_once_with(
            config,
            dashboard.CONFIG_PATH,
            dashboard.ROOT / "logs" / "config_backups",
        )


if __name__ == "__main__":
    unittest.main()
