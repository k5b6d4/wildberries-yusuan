import unittest
from unittest.mock import patch
import urllib.error
import ssl

from wb.core import wb_api_client


class WbApiClientTests(unittest.TestCase):
    def test_single_transport_attempt_marks_tls_failure_for_dispatcher_retry(self) -> None:
        with patch(
            "wb.core.wb_api_client.urllib.request.urlopen",
            side_effect=urllib.error.URLError(ssl.SSLError("handshake timed out")),
        ):
            with self.assertRaises(wb_api_client.ApiError) as raised:
                wb_api_client._direct_request_json("GET", "https://example.test/read", "token", tries=1)

        self.assertTrue(raised.exception.transport_error)
        self.assertEqual(raised.exception.transport_error_kind, "ssl")

    def test_campaign_stock_by_nm_requests_only_selected_nm_ids(self) -> None:
        payload = {
            "data": {
                "items": [
                    {"nmId": 101, "quantity": 3, "inWayToClient": 4, "inWayFromClient": 1},
                    {"nmId": 101, "quantity": 2, "inWayToClient": 0, "inWayFromClient": 5},
                ]
            }
        }

        with patch("wb.core.wb_api_client.request_json", return_value=payload) as request_json:
            stock = wb_api_client.get_stock_by_nm("token", [202, 101, 101])

        request_json.assert_called_once()
        method, url, token, body = request_json.call_args.args
        self.assertEqual(method, "POST")
        self.assertIn("/api/analytics/v1/stocks-report/wb-warehouses", url)
        self.assertEqual(token, "token")
        self.assertEqual(body["nmIds"], [101, 202])
        self.assertEqual(stock[101]["quantity"], 5)
        self.assertEqual(stock[101]["quantityFull"], 15)
        self.assertEqual(stock[202]["quantity"], 0)
        self.assertEqual(stock[202]["quantityFull"], 0)


if __name__ == "__main__":
    unittest.main()
