"""Future audited action executor.

Live WB writes are intentionally not routed through this executor in phase 6.
Calling `execute_action_request` raises until a later migration phase wires the
executor to the existing budget and bid action functions with tests.
"""

import sqlite3

from wb.actions.audit_log import ActionRequest, AuditEvent, record_audit_event
from wb.actions.action_queue import enqueue_action_request


class ActionExecutionNotWired(RuntimeError):
    pass


def execute_action_request(db: sqlite3.Connection, request: ActionRequest) -> int:
    request_id = enqueue_action_request(db, request)
    record_audit_event(
        db,
        AuditEvent(
            action_request_id=request_id,
            event_type="executor_blocked",
            status="blocked",
            message="Phase 6 executor is audit-only and is not wired to live writes.",
        ),
    )
    raise ActionExecutionNotWired("Phase 6 action executor is not wired to live WB writes.")


__all__ = ["ActionExecutionNotWired", "execute_action_request"]
