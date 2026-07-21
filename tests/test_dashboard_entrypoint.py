import io
import os
from types import SimpleNamespace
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

    def test_parse_limit_rejects_bad_values(self) -> None:
        self.assertEqual(dashboard.parse_limit("limit=2000", 100, 500), 500)
        with self.assertRaises(ValueError):
            dashboard.parse_limit("limit=bad", 100, 500)
        with self.assertRaises(ValueError):
            dashboard.parse_limit("limit=0", 100, 500)

    def test_read_json_body_limits_size_and_requires_object(self) -> None:
        handler = SimpleNamespace(headers={"Content-Length": "2"}, rfile=io.BytesIO(b"[]"))
        with self.assertRaises(ValueError):
            dashboard.read_json_body(handler)

        too_large = str(dashboard.MAX_JSON_BODY_BYTES + 1)
        handler = SimpleNamespace(headers={"Content-Length": too_large}, rfile=io.BytesIO(b"{}"))
        with self.assertRaises(ValueError):
            dashboard.read_json_body(handler)

    def test_dashboard_write_access_rejects_cross_origin_and_bad_key(self) -> None:
        handler = SimpleNamespace(
            headers={"Host": "127.0.0.1:8787", "Origin": "http://evil.example"},
            client_address=("127.0.0.1", 50000),
        )
        with self.assertRaises(PermissionError):
            dashboard.require_dashboard_write_access(handler, "")

        handler.headers = {
            "Host": "127.0.0.1:8787",
            "Origin": "http://127.0.0.1:8787",
            "X-WB-Dashboard-Key": "wrong",
        }
        with patch.dict(os.environ, {"WB_DASHBOARD_API_KEY": "expected"}):
            with self.assertRaises(PermissionError):
                dashboard.require_dashboard_write_access(handler, "")

        handler.headers["X-WB-Dashboard-Key"] = "expected"
        with patch.dict(os.environ, {"WB_DASHBOARD_API_KEY": "expected"}):
            dashboard.require_dashboard_write_access(handler, "")


if __name__ == "__main__":
    unittest.main()
