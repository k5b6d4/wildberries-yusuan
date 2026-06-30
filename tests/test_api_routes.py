import sqlite3
import unittest

from wb.api.auth import ApiAuthError, require_local_api_key, validate_local_api_key
from wb.api.routes import create_action_request, get_config, list_campaigns
from wb.api.schemas import ActionRequestPayload


class ApiRouteTests(unittest.TestCase):
    def test_auth_allows_unconfigured_key_and_rejects_bad_key(self) -> None:
        self.assertTrue(validate_local_api_key(None, None))
        with self.assertRaises(ApiAuthError):
            require_local_api_key("expected", "wrong")

    def test_get_config_and_campaigns_are_read_only(self) -> None:
        config_response = get_config("config.example.json")
        campaigns_response = list_campaigns("config.example.json")

        self.assertTrue(config_response["ok"])
        self.assertTrue(campaigns_response["ok"])
        self.assertEqual(campaigns_response["data"]["campaign_ids"], [])

    def test_create_action_request_queues_without_executing(self) -> None:
        db = sqlite3.connect(":memory:")
        response = create_action_request(
            db,
            ActionRequestPayload(
                action_type="set_keyword_bid",
                source="api-test",
                requested_by="unit-test",
                campaign_id=123,
                nm_id=456,
                placement="search",
                norm_query="keyword",
                requested_value_json={"bid": 350},
                dry_run=True,
            ),
        )

        self.assertTrue(response["ok"])
        row = db.execute("SELECT status FROM action_requests WHERE id = ?", (response["data"]["action_request_id"],)).fetchone()
        self.assertEqual(row, ("queued",))
        db.close()


if __name__ == "__main__":
    unittest.main()
