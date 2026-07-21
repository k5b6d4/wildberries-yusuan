"""Keyword experiment lock lifecycle and audit orchestration.

These controls only change local automation state. They never write a bid to
Wildberries; active locks block normal keyword bid and disable actions.
"""

from datetime import datetime, timedelta
import sqlite3
from typing import Any

from wb.actions.audit_log import ActionRequest, AuditEvent, record_action_request, record_audit_event
from wb.storage.bid_sqlite_store import (
    activate_keyword_experiment,
    close_keyword_experiment,
    create_keyword_experiment_draft,
    create_keyword_experiment_cooldown_lock,
    delete_keyword_experiment_cooldown_lock,
    get_keyword_experiment,
    get_keyword_experiment_cooldown_lock,
    keyword_experiment_locks,
    list_keyword_experiments,
    normalize_keyword,
    update_keyword_experiment_draft_plan,
)


def _scope_id(campaign_id: int, nm_id: int, keyword: str) -> str:
    return f"{campaign_id}:{nm_id}:{keyword}"


def _audit_local_change(
    db: sqlite3.Connection,
    action_type: str,
    requested_by: str,
    record: dict[str, Any],
    reason: str,
) -> int:
    request_id = record_action_request(
        db,
        ActionRequest(
            action_type=action_type,
            source="keyword_experiment_service",
            requested_by=requested_by,
            scope_type="keyword_experiment",
            scope_id=_scope_id(int(record["campaign_id"]), int(record["nm_id"]), str(record["normalized_keyword"])),
            campaign_id=int(record["campaign_id"]),
            nm_id=int(record["nm_id"]),
            placement="search",
            norm_query=str(record["norm_query"]),
            requested_value_json={
                "test_id": record["test_id"],
                "status": record["status"],
                "expires_at": record["expires_at"],
            },
            reason=reason,
            rule_name="search_keyword_experiment_lock_1.0",
            dry_run=False,
            requires_approval=False,
            approval_status="not_required",
            idempotency_key=f"keyword_experiment:{record['test_id']}:{action_type}",
        ),
        status="applied",
    )
    record_audit_event(
        db,
        AuditEvent(
            action_request_id=request_id,
            event_type="local_state_changed",
            status="applied",
            message="Keyword experiment lock state changed; no WB bid write was sent.",
            payload_json={"test_id": record["test_id"], "status": record["status"]},
            actor=requested_by,
        ),
    )
    return request_id


def create_experiment_draft(
    db: sqlite3.Connection,
    test_id: str,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    hypothesis: str,
    requested_by: str,
    now: datetime,
) -> dict[str, Any]:
    record = create_keyword_experiment_draft(
        db, test_id, campaign_id, nm_id, keyword, hypothesis, requested_by, now
    )
    _audit_local_change(db, "create_keyword_experiment_draft", requested_by, record, hypothesis)
    return record


def update_experiment_draft_plan(
    db: sqlite3.Connection,
    test_id: str,
    hypothesis: str,
    notes: str,
    requested_by: str,
) -> dict[str, Any]:
    previous = get_keyword_experiment(db, test_id)
    if previous["status"] != "draft":
        raise ValueError("only a draft keyword experiment plan can be updated")
    record = update_keyword_experiment_draft_plan(db, test_id, hypothesis, notes)
    request_id = record_action_request(
        db,
        ActionRequest(
            action_type="update_keyword_experiment_draft_plan",
            source="keyword_experiment_service",
            requested_by=requested_by,
            scope_type="keyword_experiment",
            scope_id=_scope_id(
                int(record["campaign_id"]),
                int(record["nm_id"]),
                str(record["normalized_keyword"]),
            ),
            campaign_id=int(record["campaign_id"]),
            nm_id=int(record["nm_id"]),
            placement="search",
            norm_query=str(record["norm_query"]),
            previous_value_json={
                "test_id": previous["test_id"],
                "status": previous["status"],
                "hypothesis": previous["hypothesis"],
                "notes": previous["notes"],
            },
            requested_value_json={
                "test_id": record["test_id"],
                "status": record["status"],
                "hypothesis": record["hypothesis"],
                "notes": record["notes"],
            },
            reason=notes or hypothesis,
            rule_name="search_keyword_experiment_lock_1.0",
            dry_run=False,
            requires_approval=False,
            approval_status="not_required",
            idempotency_key=f"keyword_experiment:{record['test_id']}:update_draft_plan",
        ),
        status="applied",
    )
    record_audit_event(
        db,
        AuditEvent(
            action_request_id=request_id,
            event_type="local_state_changed",
            status="applied",
            message="Keyword experiment draft plan changed; no WB bid write was sent.",
            payload_json={"test_id": record["test_id"], "status": record["status"]},
            actor=requested_by,
        ),
    )
    return record


def reserve_experiment_cooldown_lock(
    db: sqlite3.Connection,
    test_id: str,
    requested_by: str,
    now: datetime,
    notes: str = "",
) -> dict[str, Any]:
    """Reserve an exact keyword from normal writes until its 24-hour guard ends.

    A reservation never sends a WB bid write and never starts a test.  It
    remains a local `draft` plus an exact `cooling` write lock until a human
    explicitly activates the experiment after `eligible_at`.
    """

    experiment = get_keyword_experiment(db, test_id)
    if experiment["status"] != "draft":
        raise ValueError("only a draft experiment can reserve a cooling lock")
    existing = keyword_experiment_locks(
        db,
        int(experiment["campaign_id"]),
        int(experiment["nm_id"]),
        now,
    ).get(normalize_keyword(str(experiment["norm_query"])))
    if existing is not None:
        raise ValueError("another experiment lock already owns this exact keyword scope")
    row = db.execute(
        """
        SELECT checked_at
        FROM bid_actions
        WHERE campaign_id = ?
          AND nm_id = ?
          AND placement = 'search'
          AND norm_query = ?
          AND action IN ('set_keyword_bid', 'set_experiment_keyword_bid')
          AND success = 'true'
          AND dry_run = 'false'
        ORDER BY checked_at DESC, id DESC
        LIMIT 1
        """,
        (int(experiment["campaign_id"]), int(experiment["nm_id"]), str(experiment["norm_query"])),
    ).fetchone()
    if row is None:
        raise ValueError("a prior real keyword bid action is required for a cooling reservation")
    last_action_at = datetime.fromisoformat(str(row[0]))
    if last_action_at.tzinfo is None and now.tzinfo is not None:
        last_action_at = last_action_at.replace(tzinfo=now.tzinfo)
    reservation = create_keyword_experiment_cooldown_lock(
        db,
        test_id,
        int(experiment["campaign_id"]),
        int(experiment["nm_id"]),
        str(experiment["norm_query"]),
        now,
        last_action_at + timedelta(hours=24),
        last_action_at,
        requested_by,
        notes,
    )
    audit_record = dict(experiment)
    audit_record["status"] = "cooling"
    audit_record["expires_at"] = reservation["eligible_at"]
    _audit_local_change(
        db,
        "reserve_keyword_experiment_cooldown_lock",
        requested_by,
        audit_record,
        notes or "hold normal writes until the 24-hour experiment guard is complete",
    )
    return {"experiment": experiment, "cooldown_lock": reservation}


def activate_experiment(
    db: sqlite3.Connection,
    test_id: str,
    duration_hours: float,
    requested_by: str,
    now: datetime,
    notes: str = "",
) -> dict[str, Any]:
    if not 1 <= duration_hours <= 168:
        raise ValueError("duration_hours must be between 1 and 168")
    reservation = get_keyword_experiment_cooldown_lock(db, test_id)
    if reservation is not None:
        eligible_at = datetime.fromisoformat(str(reservation["eligible_at"]))
        if eligible_at.tzinfo is None and now.tzinfo is not None:
            eligible_at = eligible_at.replace(tzinfo=now.tzinfo)
        if now < eligible_at:
            raise ValueError("cooldown reservation is not eligible for activation yet")
    record = activate_keyword_experiment(
        db,
        test_id,
        now + timedelta(hours=duration_hours),
        now,
        notes,
    )
    if reservation is not None:
        delete_keyword_experiment_cooldown_lock(db, test_id)
    _audit_local_change(db, "activate_keyword_experiment", requested_by, record, notes or record["hypothesis"])
    return record


def close_experiment(
    db: sqlite3.Connection,
    test_id: str,
    requested_by: str,
    now: datetime,
    notes: str = "",
) -> dict[str, Any]:
    record = close_keyword_experiment(db, test_id, now, notes)
    delete_keyword_experiment_cooldown_lock(db, test_id)
    _audit_local_change(db, "close_keyword_experiment", requested_by, record, notes)
    return record


def experiment_status(db: sqlite3.Connection, now: datetime) -> list[dict[str, Any]]:
    return list_keyword_experiments(db, now)


def experiment_by_id(db: sqlite3.Connection, test_id: str) -> dict[str, Any]:
    return get_keyword_experiment(db, test_id)


__all__ = [
    "activate_experiment",
    "close_experiment",
    "create_experiment_draft",
    "reserve_experiment_cooldown_lock",
    "update_experiment_draft_plan",
    "experiment_by_id",
    "experiment_status",
]
