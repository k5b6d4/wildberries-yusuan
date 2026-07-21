"""Action audit models and SQLite helpers.

This module is not wired into live budget or bid execution yet. It defines the
future audit contract without changing current runtime behavior.
"""

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import sqlite3
from typing import Any


@dataclass
class ActionRequest:
    action_type: str
    source: str
    requested_by: str
    scope_type: str = ""
    scope_id: str = ""
    campaign_id: int | None = None
    nm_id: int | None = None
    placement: str = ""
    norm_query: str = ""
    previous_value_json: dict[str, Any] | None = None
    requested_value_json: dict[str, Any] | None = None
    reason: str = ""
    rule_name: str = ""
    dry_run: bool = True
    requires_approval: bool = True
    approval_status: str = "not_required"
    idempotency_key: str = ""


@dataclass
class AuditEvent:
    action_request_id: int
    event_type: str
    status: str
    message: str = ""
    payload_json: dict[str, Any] | None = None
    actor: str = "system"


@dataclass
class ActionVerification:
    action_request_id: int
    verification_status: str
    final_value_json: dict[str, Any] | None = None
    verification_json: dict[str, Any] | None = None
    error_message: str = ""


def _json(value: dict[str, Any] | None) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True)


def init_action_audit_tables(db: sqlite3.Connection) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS action_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            action_type TEXT NOT NULL,
            source TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            scope_type TEXT,
            scope_id TEXT,
            campaign_id INTEGER,
            nm_id INTEGER,
            placement TEXT,
            norm_query TEXT,
            previous_value_json TEXT,
            requested_value_json TEXT,
            reason TEXT,
            rule_name TEXT,
            dry_run TEXT NOT NULL,
            requires_approval TEXT NOT NULL,
            approval_status TEXT NOT NULL,
            idempotency_key TEXT,
            status TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS action_audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_request_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            event_type TEXT NOT NULL,
            status TEXT NOT NULL,
            actor TEXT,
            message TEXT,
            payload_json TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS action_verifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_request_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            verification_status TEXT NOT NULL,
            final_value_json TEXT,
            verification_json TEXT,
            error_message TEXT
        )
        """
    )
    db.commit()


def record_action_request(db: sqlite3.Connection, request: ActionRequest, status: str = "requested") -> int:
    init_action_audit_tables(db)
    created_at = datetime.now().isoformat(timespec="seconds")
    cursor = db.execute(
        """
        INSERT INTO action_requests (
            created_at, action_type, source, requested_by, scope_type, scope_id,
            campaign_id, nm_id, placement, norm_query, previous_value_json,
            requested_value_json, reason, rule_name, dry_run, requires_approval,
            approval_status, idempotency_key, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            created_at,
            request.action_type,
            request.source,
            request.requested_by,
            request.scope_type,
            request.scope_id,
            request.campaign_id,
            request.nm_id,
            request.placement,
            request.norm_query,
            _json(request.previous_value_json),
            _json(request.requested_value_json),
            request.reason,
            request.rule_name,
            str(request.dry_run).lower(),
            str(request.requires_approval).lower(),
            request.approval_status,
            request.idempotency_key,
            status,
        ),
    )
    db.commit()
    return int(cursor.lastrowid)


def record_audit_event(db: sqlite3.Connection, event: AuditEvent) -> int:
    init_action_audit_tables(db)
    created_at = datetime.now().isoformat(timespec="seconds")
    cursor = db.execute(
        """
        INSERT INTO action_audit_events (
            action_request_id, created_at, event_type, status, actor, message, payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event.action_request_id,
            created_at,
            event.event_type,
            event.status,
            event.actor,
            event.message,
            _json(event.payload_json),
        ),
    )
    db.commit()
    return int(cursor.lastrowid)


def record_verification(db: sqlite3.Connection, verification: ActionVerification) -> int:
    init_action_audit_tables(db)
    created_at = datetime.now().isoformat(timespec="seconds")
    cursor = db.execute(
        """
        INSERT INTO action_verifications (
            action_request_id, created_at, verification_status, final_value_json,
            verification_json, error_message
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            verification.action_request_id,
            created_at,
            verification.verification_status,
            _json(verification.final_value_json),
            _json(verification.verification_json),
            verification.error_message,
        ),
    )
    db.commit()
    return int(cursor.lastrowid)


def set_action_request_status(db: sqlite3.Connection, action_request_id: int, status: str) -> None:
    """Finalize the durable state of an already-recorded action request."""

    with db:
        cursor = db.execute(
            "UPDATE action_requests SET status = ? WHERE id = ?",
            (status, int(action_request_id)),
        )
    if cursor.rowcount != 1:
        raise ValueError("action request does not exist")


def as_payload(request: ActionRequest) -> dict[str, Any]:
    return asdict(request)


__all__ = [
    "ActionRequest",
    "AuditEvent",
    "ActionVerification",
    "init_action_audit_tables",
    "record_action_request",
    "record_audit_event",
    "record_verification",
    "set_action_request_status",
    "as_payload",
]
