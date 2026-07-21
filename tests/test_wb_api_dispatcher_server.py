from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from wb.core.api_request_context import api_request_context
from wb.core.api_write_intent import WriteVerificationRequired, make_write_intent
from wb.core.wb_api_client import ApiError, request_json
from wb.core.wb_api_dispatcher import DispatcherStore
from wb.core.wb_api_dispatcher_server import (
    LocalDispatcherClient,
    ReadDispatcher,
    batched_url,
    coalesce_key_for_read,
    create_local_read_dispatcher,
    fullstats_window_cache_key,
)


class LocalReadDispatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_path = self.root / "state.db"
        self.calls: list[tuple[str, str, str, dict | None]] = []

        def transport(method: str, url: str, token: str, body: dict | None) -> dict:
            self.calls.append((method, url, token, body))
            return {"method": method, "body": body or {}}

        self.server = create_local_read_dispatcher(
            ("127.0.0.1", 0),
            self.state_path,
            self.root,
            transport,
            token_provider=lambda _: "local-test-token",
            min_interval_seconds=0,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.client = LocalDispatcherClient(host, port, timeout_seconds=5)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.server.dispatcher.store.close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def test_loopback_read_is_serialized_audited_and_uses_dispatcher_token(self) -> None:
        payload = self.client.read(
            source="budget",
            method="GET",
            url="https://advert-api.wildberries.ru/adv/v1/budget?id=1",
            body=None,
        )

        self.assertEqual(payload, {"method": "GET", "body": {}})
        self.assertEqual(self.calls[0][2], "local-test-token")
        row = self.server.dispatcher.store.connection.execute(
            "SELECT request_id FROM wb_api_dispatch_requests"
        ).fetchone()
        self.assertIsNotNone(row)
        assert row is not None
        events = self.server.dispatcher.store.audit_events(row["request_id"])
        self.assertEqual([event.event_type for event in events], ["queued", "leased", "succeeded"])
        self.assertEqual(events[0].source, "budget")
        self.assertNotIn(b"local-test-token", self.state_path.read_bytes())

    def test_exact_adverts_read_is_reused_from_short_cache(self) -> None:
        url = "https://advert-api.wildberries.ru/api/advert/v2/adverts?ids=1,2"
        first = self.client.read(source="bid", method="GET", url=url, body=None)
        second = self.client.read(source="bid", method="GET", url=url, body=None)

        self.assertEqual(first, second)
        self.assertEqual(len(self.calls), 1)

    def test_concurrent_advert_requests_are_batched_and_split_back_to_callers(self) -> None:
        self.server.dispatcher.coalesce_window_seconds = 0.3

        def batching_transport(method: str, url: str, token: str, body: dict | None) -> dict:
            self.calls.append((method, url, token, body))
            ids = [int(value) for value in parse_qs(urlsplit(url).query)["ids"][0].split(",")]
            return {"adverts": [{"id": item} for item in ids]}

        self.server.dispatcher.transport = batching_transport
        results: dict[str, dict] = {}
        urls = {
            "budget": "https://advert-api.wildberries.ru/api/advert/v2/adverts?ids=2",
            "bid": "https://advert-api.wildberries.ru/api/advert/v2/adverts?ids=1",
        }

        def read(source: str) -> None:
            results[source] = self.client.read(source=source, method="GET", url=urls[source], body=None)

        threads = [threading.Thread(target=read, args=(source,)) for source in urls]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

        self.assertEqual(len(self.calls), 1)
        union_ids = set(parse_qs(urlsplit(self.calls[0][1]).query)["ids"][0].split(","))
        self.assertEqual(union_ids, {"1", "2"})
        self.assertEqual(results["budget"]["adverts"], [{"id": 2}])
        self.assertEqual(results["bid"]["adverts"], [{"id": 1}])
        rows = self.server.dispatcher.store.connection.execute(
            "SELECT request_id FROM wb_api_dispatch_requests ORDER BY created_at"
        ).fetchall()
        event_types = [
            self.server.dispatcher.store.audit_events(row["request_id"])[-1].event_type for row in rows
        ]
        self.assertEqual(sorted(event_types), ["coalesced", "succeeded"])

    def test_429_audit_keeps_request_id_but_not_raw_error_body(self) -> None:
        store = DispatcherStore(self.root / "errors.db")
        try:
            dispatcher = ReadDispatcher(
                store,
                self.root,
                lambda *_: (_ for _ in ()).throw(
                    ApiError(
                        "HTTP 429: {raw-secret-response}",
                        status_code=429,
                        wb_request_id="wb-request-1",
                    )
                ),
                token_provider=lambda _: "unused",
                min_interval_seconds=0,
                max_attempts=1,
            )
            with self.assertRaises(ApiError):
                dispatcher.execute(
                    {
                        "source": "bid",
                        "method": "GET",
                        "url": "https://advert-api.wildberries.ru/adv/v3/fullstats?ids=1",
                    },
                    timeout_seconds=2,
                )
            row = store.connection.execute("SELECT request_id FROM wb_api_dispatch_requests").fetchone()
            assert row is not None
            event = store.audit_events(row["request_id"])[-1]
            self.assertEqual(event.event_type, "failed")
            self.assertEqual(event.error_summary, "HTTP 429")
            self.assertEqual(event.wb_request_id, "wb-request-1")
            self.assertNotIn(b"raw-secret-response", (self.root / "errors.db").read_bytes())
        finally:
            store.close()

    def test_read_transport_errors_are_deferred_and_retried_in_the_dispatcher(self) -> None:
        attempts: list[int] = []

        def flaky_transport(*_: object) -> dict[str, bool]:
            attempts.append(1)
            if len(attempts) < 3:
                raise ApiError(
                    "transport error: ssl",
                    transport_error=True,
                    transport_error_kind="ssl",
                )
            return {"ok": True}

        store = DispatcherStore(self.root / "transport-retry.db")
        try:
            dispatcher = ReadDispatcher(
                store,
                self.root,
                flaky_transport,
                token_provider=lambda _: "unused",
                min_interval_seconds=0,
                max_transport_attempts=3,
                transport_retry_delays_seconds=(0.01, 0.01),
            )
            payload = dispatcher.execute(
                {
                    "source": "budget",
                    "method": "GET",
                    "url": "https://advert-api.wildberries.ru/adv/v1/budget?id=1",
                },
                timeout_seconds=2,
            )

            self.assertEqual(payload, {"ok": True})
            self.assertEqual(len(attempts), 3)
            row = store.connection.execute("SELECT request_id FROM wb_api_dispatch_requests").fetchone()
            assert row is not None
            events = store.audit_events(row["request_id"])
            self.assertEqual(
                [event.event_type for event in events],
                ["queued", "leased", "retry_scheduled", "leased", "retry_scheduled", "leased", "succeeded"],
            )
            self.assertEqual(events[2].error_summary, "transport_error:ssl")
            self.assertEqual(events[4].error_summary, "transport_error:ssl")
        finally:
            store.close()

    def test_p0_write_executes_once_with_idempotency_intent(self) -> None:
        intent = make_write_intent(
            "budget_topup",
            execution_key="test-attempt-1",
            campaign_id=1,
            target_value="1000",
        )
        payload = self.client.write(
            source="budget",
            method="POST",
            url="https://advert-api.wildberries.ru/adv/v1/budget/deposit?id=1",
            body={"sum": 1000},
            intent=intent,
        )

        self.assertEqual(payload, {"method": "POST", "body": {"sum": 1000}})
        self.assertEqual(len(self.calls), 1)
        row = self.server.dispatcher.store.connection.execute(
            "SELECT request_id, priority FROM wb_api_dispatch_requests"
        ).fetchone()
        assert row is not None
        self.assertEqual(row["priority"], 0)
        self.assertEqual(
            [event.event_type for event in self.server.dispatcher.store.audit_events(row["request_id"])],
            ["queued", "leased", "succeeded"],
        )

    def test_ambiguous_write_is_not_retried_and_accepts_read_back_resolution(self) -> None:
        attempts: list[int] = []

        def failed_write(*_: object) -> None:
            attempts.append(1)
            raise ApiError("transport error: timeout", transport_error=True, transport_error_kind="timeout")

        self.server.dispatcher.transport = failed_write
        intent = make_write_intent("campaign_start", execution_key="test-attempt-2", campaign_id=1)

        with self.assertRaises(WriteVerificationRequired) as raised:
            self.client.write(
                source="budget",
                method="GET",
                url="https://advert-api.wildberries.ru/adv/v0/start?id=1",
                body=None,
                intent=intent,
            )

        self.assertEqual(len(self.calls), 0)
        self.assertEqual(len(attempts), 1)
        request_id = raised.exception.request_id
        self.client.resolve_write_verification(request_id, True, {"status": 9})
        self.assertEqual(self.server.dispatcher.store.request_status(request_id), "succeeded")
        self.assertEqual(
            [event.event_type for event in self.server.dispatcher.store.audit_events(request_id)],
            ["queued", "leased", "needs_verification", "verification_succeeded"],
        )

    def test_fullstats_batches_only_matching_time_windows(self) -> None:
        first = "https://advert-api.wildberries.ru/adv/v3/fullstats?ids=1&beginDate=2026-07-10&endDate=2026-07-10"
        matching = "https://advert-api.wildberries.ru/adv/v3/fullstats?ids=2&beginDate=2026-07-10&endDate=2026-07-10"
        different = "https://advert-api.wildberries.ru/adv/v3/fullstats?ids=3&beginDate=2026-07-09&endDate=2026-07-10"

        self.assertEqual(coalesce_key_for_read("GET", first, None), coalesce_key_for_read("GET", matching, None))
        self.assertNotEqual(coalesce_key_for_read("GET", first, None), coalesce_key_for_read("GET", different, None))
        self.assertIn("ids=1%2C2", batched_url(first, [first, matching]))

    def test_fullstats_window_cache_serves_later_campaign_subset(self) -> None:
        def fullstats_transport(method: str, url: str, token: str, body: dict | None) -> list[dict]:
            self.calls.append((method, url, token, body))
            ids = [int(value) for value in parse_qs(urlsplit(url).query)["ids"][0].split(",")]
            return [{"advertId": campaign_id, "views": campaign_id * 10} for campaign_id in ids]

        self.server.dispatcher.transport = fullstats_transport
        first = "https://advert-api.wildberries.ru/adv/v3/fullstats?ids=1,2&beginDate=2026-07-10&endDate=2026-07-10"
        subset = "https://advert-api.wildberries.ru/adv/v3/fullstats?ids=2&beginDate=2026-07-10&endDate=2026-07-10"

        self.assertEqual(len(self.client.read(source="budget", method="GET", url=first, body=None)), 2)
        self.assertEqual(self.client.read(source="bid", method="GET", url=subset, body=None), [{"advertId": 2, "views": 20}])
        self.assertEqual(len(self.calls), 1)
        cache_key = fullstats_window_cache_key(coalesce_key_for_read("GET", first, None))
        self.assertIsNotNone(self.server.dispatcher.store.get_cache("default", cache_key))

    def test_fullstats_429_backoff_is_more_conservative_than_global_interval(self) -> None:
        dispatcher = ReadDispatcher(
            DispatcherStore(self.root / "cooldown.db"),
            self.root,
            lambda *_: {},
            token_provider=lambda _: "unused",
            min_interval_seconds=0,
            fullstats_min_interval_seconds=60,
            fullstats_429_cooldown_seconds=60,
        )
        try:
            self.assertEqual(
                dispatcher._endpoint_cooldown_seconds("/adv/v3/fullstats", attempt=1, status_code=429),
                60,
            )
            self.assertEqual(
                dispatcher._endpoint_cooldown_seconds("/adv/v3/fullstats", attempt=2, status_code=429),
                120,
            )
            self.assertEqual(
                dispatcher._endpoint_cooldown_seconds("/adv/v1/budget", attempt=1, status_code=429),
                0,
            )
        finally:
            dispatcher.store.close()


class ApiClientReadRoutingTests(unittest.TestCase):
    def test_read_only_request_keeps_legacy_transport_when_gate_is_off(self) -> None:
        with patch.dict("os.environ", {}, clear=True), patch(
            "wb.core.wb_api_client._direct_request_json",
            return_value={"legacy": True},
        ) as direct:
            payload = request_json("GET", "https://example.test/read", "token", read_only=True)

        self.assertEqual(payload, {"legacy": True})
        direct.assert_called_once_with("GET", "https://example.test/read", "token", None, 4)

    def test_read_only_request_uses_dispatcher_only_when_explicitly_enabled(self) -> None:
        with patch.dict(
            "os.environ",
            {"WB_API_DISPATCHER_READS": "1", "WB_API_DISPATCHER_ADDRESS": "127.0.0.1:8879"},
            clear=True,
        ), patch("wb.core.wb_api_client._direct_request_json") as direct, patch(
            "wb.core.wb_api_dispatcher_server.LocalDispatcherClient.read",
            return_value={"dispatcher": True},
        ) as read:
            with api_request_context("web"):
                payload = request_json("POST", "https://example.test/read", "token", {"x": 1}, read_only=True)

        self.assertEqual(payload, {"dispatcher": True})
        direct.assert_not_called()
        self.assertEqual(read.call_args.kwargs["source"], "web")
        self.assertEqual(read.call_args.kwargs["body"], {"x": 1})

    def test_write_uses_dispatcher_only_with_an_explicit_intent(self) -> None:
        intent = make_write_intent("campaign_start", execution_key="client-test", campaign_id=1)
        with patch.dict(
            "os.environ",
            {"WB_API_DISPATCHER_WRITES": "1", "WB_API_DISPATCHER_ADDRESS": "127.0.0.1:8879"},
            clear=True,
        ), patch("wb.core.wb_api_client._direct_request_json") as direct, patch(
            "wb.core.wb_api_dispatcher_server.LocalDispatcherClient.write",
            return_value={"dispatcher": True},
        ) as write:
            payload = request_json("GET", "https://example.test/start", "token", write_intent=intent)

        self.assertEqual(payload, {"dispatcher": True})
        direct.assert_not_called()
        self.assertEqual(write.call_args.kwargs["intent"], intent)

    def test_enabled_write_dispatcher_rejects_missing_intent(self) -> None:
        with patch.dict(
            "os.environ",
            {"WB_API_DISPATCHER_WRITES": "1", "WB_API_DISPATCHER_ADDRESS": "127.0.0.1:8879"},
            clear=True,
        ), self.assertRaisesRegex(ApiError, "no idempotency intent"):
            request_json("POST", "https://example.test/write", "token", {"x": 1})


if __name__ == "__main__":
    unittest.main()
