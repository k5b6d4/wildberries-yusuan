"""Action request queue helpers.

Phase 6 records requests only. It does not route live WB writes through the
queue yet.
"""

import sqlite3

from wb.actions.audit_log import ActionRequest, AuditEvent, record_action_request, record_audit_event


def enqueue_action_request(db: sqlite3.Connection, request: ActionRequest) -> int:
    request_id = record_action_request(db, request, status="queued")
    record_audit_event(
        db,
        AuditEvent(
            action_request_id=request_id,
            event_type="queued",
            status="queued",
            message="Action request queued for future executor integration.",
        ),
    )
    return request_id


__all__ = ["enqueue_action_request"]
