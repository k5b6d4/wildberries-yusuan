import sqlite3
import unittest

from wb.actions.action_executor import ActionExecutionNotWired, execute_action_request
from wb.actions.action_queue import enqueue_action_request
from wb.actions.audit_log import ActionRequest, init_action_audit_tables, record_action_request


class ActionAuditTests(unittest.TestCase):
    def test_action_request_can_be_recorded(self) -> None:
        db = sqlite3.connect(":memory:")
        init_action_audit_tables(db)

        request_id = record_action_request(
            db,
            ActionRequest(
                action_type="budget_topup",
                source="test",
                requested_by="unit-test",
                campaign_id=123,
                requested_value_json={"amount": 1000},
                dry_run=True,
            ),
        )

        row = db.execute("SELECT action_type, campaign_id, dry_run FROM action_requests WHERE id = ?", (request_id,)).fetchone()
        self.assertEqual(row, ("budget_topup", 123, "true"))
        db.close()

    def test_queue_records_audit_event(self) -> None:
        db = sqlite3.connect(":memory:")
        request_id = enqueue_action_request(
            db,
            ActionRequest(
                action_type="set_keyword_bid",
                source="test",
                requested_by="unit-test",
                campaign_id=123,
                nm_id=456,
                placement="search",
                norm_query="keyword",
            ),
        )

        row = db.execute(
            "SELECT event_type, status FROM action_audit_events WHERE action_request_id = ?",
            (request_id,),
        ).fetchone()
        self.assertEqual(row, ("queued", "queued"))
        db.close()

    def test_phase_6_executor_is_not_wired_to_live_writes(self) -> None:
        db = sqlite3.connect(":memory:")
        with self.assertRaises(ActionExecutionNotWired):
            execute_action_request(
                db,
                ActionRequest(
                    action_type="set_recommendation_bid",
                    source="test",
                    requested_by="unit-test",
                    campaign_id=123,
                    nm_id=456,
                    placement="recommendations",
                    dry_run=False,
                ),
            )

        row = db.execute("SELECT status FROM action_requests LIMIT 1").fetchone()
        self.assertEqual(row, ("queued",))
        db.close()


if __name__ == "__main__":
    unittest.main()
