from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from wb.core.wb_api_dispatcher import DispatchRequest, DispatcherStore, RequestPriority, utc_now


class DispatcherStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / "dispatcher-state.db"
        self.store = DispatcherStore(self.path)
        self.now = utc_now()

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_claims_higher_priority_request_first_across_store_instances(self) -> None:
        self.store.enqueue(
            DispatchRequest("bid", "/adv/v3/fullstats", "GET", RequestPriority.P2_BID),
            self.now,
        )
        self.store.enqueue(
            DispatchRequest("budget", "/adv/v1/budget", "GET", RequestPriority.P1_BUDGET),
            self.now + timedelta(microseconds=1),
        )
        other_process = DispatcherStore(self.path)
        try:
            lease = other_process.claim_next("default", "worker-b", 30, self.now + timedelta(seconds=1))
        finally:
            other_process.close()

        self.assertIsNotNone(lease)
        assert lease is not None
        self.assertEqual(lease.request.source, "budget")
        self.assertEqual(lease.request.priority, RequestPriority.P1_BUDGET)
        self.assertEqual([event.event_type for event in self.store.audit_events(lease.request.request_id)], ["queued", "leased"])

    def test_write_idempotency_returns_original_request_without_resubmission(self) -> None:
        first = self.store.enqueue(
            DispatchRequest(
                "budget",
                "/adv/v1/budget/deposit",
                "POST",
                RequestPriority.P0_ACTION,
                campaign_id=1,
                idempotency_key="topup:1:window",
                payload_fingerprint="safe-fingerprint",
            ),
            self.now,
        )
        duplicate = self.store.enqueue(
            DispatchRequest(
                "budget",
                "/adv/v1/budget/deposit",
                "POST",
                RequestPriority.P0_ACTION,
                campaign_id=1,
                idempotency_key="topup:1:window",
                payload_fingerprint="different-fingerprint",
            ),
            self.now + timedelta(seconds=1),
        )

        self.assertEqual(duplicate.request_id, first.request_id)
        self.assertEqual([event.event_type for event in self.store.audit_events(first.request_id)], ["queued"])

    def test_ambiguous_write_requires_verification_and_is_not_released_for_retry(self) -> None:
        request = self.store.enqueue(
            DispatchRequest(
                "bid",
                "/adv/v0/normquery/bids",
                "POST",
                RequestPriority.P0_ACTION,
                idempotency_key="keyword:1:2:term:500",
            ),
            self.now,
        )
        lease = self.store.claim_next("default", "worker-a", 30, self.now + timedelta(seconds=1))
        assert lease is not None
        self.store.mark_ambiguous_write(lease, "network timeout", now=self.now + timedelta(seconds=2))

        self.assertEqual(self.store.request_status(request.request_id), "needs_verification")
        self.assertIsNone(self.store.claim_next("default", "worker-b", 30, self.now + timedelta(seconds=3)))
        self.assertEqual(
            [event.event_type for event in self.store.audit_events(request.request_id)],
            ["queued", "leased", "needs_verification"],
        )

    def test_circuit_blocks_all_priorities_until_expiry(self) -> None:
        self.store.enqueue(
            DispatchRequest("budget", "/adv/v3/fullstats", "GET", RequestPriority.P1_BUDGET),
            self.now,
        )
        self.store.open_circuit("default", self.now + timedelta(seconds=20), "HTTP 429", self.now)

        self.assertIsNone(self.store.claim_next("default", "worker", 30, self.now + timedelta(seconds=1)))
        lease = self.store.claim_next("default", "worker", 30, self.now + timedelta(seconds=21))
        self.assertIsNotNone(lease)

    def test_endpoint_gate_skips_only_the_cooled_down_endpoint(self) -> None:
        fullstats = self.store.enqueue(
            DispatchRequest("budget", "/adv/v3/fullstats", "GET", RequestPriority.P1_BUDGET),
            self.now,
        )
        budget = self.store.enqueue(
            DispatchRequest("budget", "/adv/v1/budget", "GET", RequestPriority.P2_BID),
            self.now + timedelta(microseconds=1),
        )
        self.store.set_endpoint_cooldown(
            fullstats,
            self.now + timedelta(seconds=30),
            "normal_endpoint_pacing",
            self.now,
        )

        lease = self.store.claim_next("default", "worker", 30, self.now + timedelta(seconds=1))

        self.assertIsNotNone(lease)
        assert lease is not None
        self.assertEqual(lease.request.request_id, budget.request_id)
        self.assertEqual(
            self.store.audit_events(fullstats.request_id)[-1].event_type,
            "endpoint_cooldown",
        )

    def test_orphaned_reads_are_failed_without_touching_writes(self) -> None:
        read = self.store.enqueue(
            DispatchRequest(
                "bid",
                "/adv/v3/fullstats",
                "GET",
                RequestPriority.P2_BID,
                operation_kind="read",
            ),
            self.now,
        )
        write = self.store.enqueue(
            DispatchRequest(
                "budget",
                "/adv/v1/budget/deposit",
                "POST",
                RequestPriority.P0_ACTION,
                operation_kind="write",
                idempotency_key="topup:1:test",
            ),
            self.now,
        )

        self.assertEqual(self.store.abandon_orphaned_reads(self.now + timedelta(seconds=1)), 1)
        self.assertEqual(self.store.request_status(read.request_id), "failed")
        self.assertEqual(self.store.request_status(write.request_id), "queued")
        self.assertEqual(
            self.store.audit_events(read.request_id)[-1].event_type,
            "abandoned_after_restart",
        )

    def test_cache_is_shared_and_expires(self) -> None:
        self.store.put_cache(
            "default",
            "adverts:1,2",
            {"adverts": [1, 2]},
            self.now + timedelta(seconds=10),
            self.now,
        )
        other_process = DispatcherStore(self.path)
        try:
            entry = other_process.get_cache("default", "adverts:1,2", self.now + timedelta(seconds=1))
        finally:
            other_process.close()

        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry.payload, {"adverts": [1, 2]})
        self.assertIsNone(self.store.get_cache("default", "adverts:1,2", self.now + timedelta(seconds=11)))

    def test_write_requires_idempotency_key(self) -> None:
        with self.assertRaisesRegex(ValueError, "idempotency_key"):
            self.store.enqueue(
                DispatchRequest("bid", "/api/advert/v1/bids", "PATCH", RequestPriority.P0_ACTION),
                self.now,
            )


if __name__ == "__main__":
    unittest.main()
