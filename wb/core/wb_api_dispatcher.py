"""Inactive foundation for a cross-process Wildberries API dispatcher.

This module deliberately performs no HTTP I/O and is not imported by the live
budget, bid, or dashboard paths yet.  Phase 1 only establishes the persistent
queue, cache, circuit-breaker, and audit contracts needed by a later local
dispatcher process.

Security boundary: request bodies, Authorization values, tokens, cookies, and
raw WB error responses are not stored in the queue or audit tables. The queue
keeps only metadata and a caller-supplied non-secret payload fingerprint. A
future read cache may hold an explicitly supplied API payload, but never
credentials or request headers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import IntEnum
import json
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4


class RequestPriority(IntEnum):
    """Lower values are dispatched before higher values."""

    P0_ACTION = 0
    P1_BUDGET = 1
    P2_BID = 2
    P3_WEB = 3


READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "needs_verification"})


@dataclass(frozen=True)
class DispatchRequest:
    """Non-secret metadata for one future WB API transport operation."""

    source: str
    endpoint: str
    method: str
    priority: RequestPriority
    operation_kind: str = ""
    seller_scope: str = "default"
    campaign_id: int | None = None
    nm_id: int | None = None
    cache_key: str = ""
    coalesce_key: str = ""
    idempotency_key: str = ""
    payload_fingerprint: str = ""
    request_id: str = ""

    @property
    def is_read(self) -> bool:
        if self.operation_kind:
            return self.operation_kind == "read"
        return self.method.upper() in READ_METHODS

    @property
    def is_write(self) -> bool:
        return not self.is_read

    def normalized(self) -> "DispatchRequest":
        method = self.method.upper().strip()
        endpoint = self.endpoint.strip()
        source = self.source.strip()
        seller_scope = self.seller_scope.strip()
        operation_kind = self.operation_kind.strip().lower() or ("read" if method in READ_METHODS else "write")
        if not source:
            raise ValueError("dispatcher request source is required")
        if not endpoint.startswith("/"):
            raise ValueError("dispatcher endpoint must be a path beginning with '/'")
        if not method:
            raise ValueError("dispatcher HTTP method is required")
        if not seller_scope:
            raise ValueError("dispatcher seller_scope is required")
        if operation_kind not in {"read", "write"}:
            raise ValueError("dispatcher operation_kind must be read or write")
        if self.is_write and not self.idempotency_key.strip():
            raise ValueError("write requests require an idempotency_key")
        return DispatchRequest(
            source=source,
            endpoint=endpoint,
            method=method,
            priority=RequestPriority(self.priority),
            operation_kind=operation_kind,
            seller_scope=seller_scope,
            campaign_id=self.campaign_id,
            nm_id=self.nm_id,
            cache_key=self.cache_key.strip(),
            coalesce_key=self.coalesce_key.strip(),
            idempotency_key=self.idempotency_key.strip(),
            payload_fingerprint=self.payload_fingerprint.strip(),
            request_id=self.request_id.strip() or uuid4().hex,
        )


@dataclass(frozen=True)
class QueueLease:
    request: DispatchRequest
    owner: str
    lease_expires_at: datetime
    attempt_count: int
    queue_wait_seconds: float


@dataclass(frozen=True)
class CacheEntry:
    cache_key: str
    payload: Any
    expires_at: datetime


@dataclass(frozen=True)
class DispatchAudit:
    request_id: str
    event_type: str
    source: str
    endpoint: str
    priority: RequestPriority
    attempt: int
    queue_wait_seconds: float
    retry_wait_seconds: float
    status_code: int | None = None
    wb_request_id: str = ""
    error_summary: str = ""
    verification_json: str = ""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("dispatcher timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_stamp(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)


class DispatcherStore:
    """SQLite-backed coordination state for the future single dispatcher.

    The store is usable from independent processes.  It has no default path on
    purpose: phase 1 must not create or modify the live ``logs/monitor.db``.
    A later runtime owner will choose an isolated state database explicitly.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self.connection = sqlite3.connect(
            self.path,
            timeout=10,
            isolation_level=None,
            check_same_thread=False,
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self._create_schema()

    def close(self) -> None:
        self.connection.close()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS wb_api_dispatch_requests (
                request_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                seller_scope TEXT NOT NULL,
                source TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                method TEXT NOT NULL,
                priority INTEGER NOT NULL,
                operation_kind TEXT NOT NULL DEFAULT '',
                campaign_id INTEGER,
                nm_id INTEGER,
                cache_key TEXT NOT NULL DEFAULT '',
                coalesce_key TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT NOT NULL DEFAULT '',
                payload_fingerprint TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                owner TEXT NOT NULL DEFAULT '',
                lease_expires_at TEXT,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                deferred_until TEXT,
                completed_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_wb_api_dispatch_ready
            ON wb_api_dispatch_requests (seller_scope, status, priority, created_at);

            CREATE UNIQUE INDEX IF NOT EXISTS idx_wb_api_dispatch_idempotency
            ON wb_api_dispatch_requests (seller_scope, idempotency_key)
            WHERE idempotency_key <> '';

            CREATE TABLE IF NOT EXISTS wb_api_dispatch_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                event_type TEXT NOT NULL,
                source TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                priority INTEGER NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 0,
                queue_wait_seconds REAL NOT NULL DEFAULT 0,
                retry_wait_seconds REAL NOT NULL DEFAULT 0,
                status_code INTEGER,
                wb_request_id TEXT NOT NULL DEFAULT '',
                error_summary TEXT NOT NULL DEFAULT '',
                verification_json TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (request_id) REFERENCES wb_api_dispatch_requests(request_id)
            );

            CREATE INDEX IF NOT EXISTS idx_wb_api_dispatch_audit_request
            ON wb_api_dispatch_audit (request_id, id);

            CREATE TABLE IF NOT EXISTS wb_api_dispatch_circuits (
                seller_scope TEXT PRIMARY KEY,
                blocked_until TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS wb_api_dispatch_endpoint_gates (
                seller_scope TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                blocked_until TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (seller_scope, endpoint)
            );

            CREATE TABLE IF NOT EXISTS wb_api_dispatch_cache (
                seller_scope TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (seller_scope, cache_key)
            );
            """
        )
        columns = {
            str(row["name"])
            for row in self.connection.execute("PRAGMA table_info(wb_api_dispatch_requests)").fetchall()
        }
        if "coalesce_key" not in columns:
            self.connection.execute(
                "ALTER TABLE wb_api_dispatch_requests ADD COLUMN coalesce_key TEXT NOT NULL DEFAULT ''"
            )
        if "operation_kind" not in columns:
            self.connection.execute(
                "ALTER TABLE wb_api_dispatch_requests ADD COLUMN operation_kind TEXT NOT NULL DEFAULT ''"
            )
        audit_columns = {
            str(row["name"])
            for row in self.connection.execute("PRAGMA table_info(wb_api_dispatch_audit)").fetchall()
        }
        if "verification_json" not in audit_columns:
            self.connection.execute(
                "ALTER TABLE wb_api_dispatch_audit ADD COLUMN verification_json TEXT NOT NULL DEFAULT ''"
            )

    def enqueue(
        self,
        request: DispatchRequest,
        now: datetime | None = None,
        deferred_until: datetime | None = None,
    ) -> DispatchRequest:
        request = request.normalized()
        now = now or utc_now()
        created_at = _stamp(now)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if request.idempotency_key:
                existing = self.connection.execute(
                    """
                    SELECT * FROM wb_api_dispatch_requests
                    WHERE seller_scope = ? AND idempotency_key = ?
                    """,
                    (request.seller_scope, request.idempotency_key),
                ).fetchone()
                if existing is not None:
                    self.connection.execute("COMMIT")
                    return self._request_from_row(existing)
            self.connection.execute(
                """
                INSERT INTO wb_api_dispatch_requests (
                    request_id, created_at, seller_scope, source, endpoint, method,
                    priority, operation_kind, campaign_id, nm_id, cache_key, coalesce_key,
                    idempotency_key, payload_fingerprint, status, deferred_until
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)
                """,
                (
                    request.request_id,
                    created_at,
                    request.seller_scope,
                    request.source,
                    request.endpoint,
                    request.method,
                    int(request.priority),
                    request.operation_kind,
                    request.campaign_id,
                    request.nm_id,
                    request.cache_key,
                    request.coalesce_key,
                    request.idempotency_key,
                    request.payload_fingerprint,
                    _stamp(deferred_until) if deferred_until else None,
                ),
            )
            self._insert_audit(
                DispatchAudit(
                    request_id=request.request_id,
                    event_type="queued",
                    source=request.source,
                    endpoint=request.endpoint,
                    priority=request.priority,
                    attempt=0,
                    queue_wait_seconds=0,
                    retry_wait_seconds=0,
                ),
                now,
            )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return request

    def claim_next(
        self,
        seller_scope: str,
        owner: str,
        lease_seconds: float,
        now: datetime | None = None,
    ) -> QueueLease | None:
        if not owner.strip():
            raise ValueError("dispatcher lease owner is required")
        if lease_seconds <= 0:
            raise ValueError("dispatcher lease_seconds must be positive")
        now = now or utc_now()
        now_stamp = _stamp(now)
        lease_expires_at = now + timedelta(seconds=lease_seconds)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            circuit = self.connection.execute(
                "SELECT blocked_until FROM wb_api_dispatch_circuits WHERE seller_scope = ?",
                (seller_scope,),
            ).fetchone()
            if circuit is not None and _parse_stamp(circuit["blocked_until"]) > now:
                self.connection.execute("COMMIT")
                return None

            self.connection.execute(
                """
                UPDATE wb_api_dispatch_requests
                SET status = 'queued', owner = '', lease_expires_at = NULL
                WHERE seller_scope = ? AND status = 'leased' AND lease_expires_at <= ?
                """,
                (seller_scope, now_stamp),
            )
            row = self.connection.execute(
                """
                SELECT r.* FROM wb_api_dispatch_requests r
                LEFT JOIN wb_api_dispatch_endpoint_gates g
                  ON g.seller_scope = r.seller_scope AND g.endpoint = r.endpoint
                WHERE r.seller_scope = ?
                  AND r.status = 'queued'
                  AND (r.deferred_until IS NULL OR r.deferred_until <= ?)
                  AND (g.blocked_until IS NULL OR g.blocked_until <= ?)
                ORDER BY r.priority ASC, r.created_at ASC, r.request_id ASC
                LIMIT 1
                """,
                (seller_scope, now_stamp, now_stamp),
            ).fetchone()
            if row is None:
                self.connection.execute("COMMIT")
                return None

            attempt_count = int(row["attempt_count"]) + 1
            self.connection.execute(
                """
                UPDATE wb_api_dispatch_requests
                SET status = 'leased', owner = ?, lease_expires_at = ?, attempt_count = ?
                WHERE request_id = ?
                """,
                (owner, _stamp(lease_expires_at), attempt_count, row["request_id"]),
            )
            request = self._request_from_row(row)
            wait_seconds = max(0.0, (now - _parse_stamp(row["created_at"])).total_seconds())
            self._insert_audit(
                DispatchAudit(
                    request_id=request.request_id,
                    event_type="leased",
                    source=request.source,
                    endpoint=request.endpoint,
                    priority=request.priority,
                    attempt=attempt_count,
                    queue_wait_seconds=wait_seconds,
                    retry_wait_seconds=0,
                ),
                now,
            )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return QueueLease(request, owner, lease_expires_at, attempt_count, wait_seconds)

    def complete(
        self,
        lease: QueueLease,
        *,
        status_code: int | None = None,
        wb_request_id: str = "",
        now: datetime | None = None,
    ) -> None:
        now = now or utc_now()
        self._transition_lease(
            lease,
            status="succeeded",
            event_type="succeeded",
            status_code=status_code,
            wb_request_id=wb_request_id,
            error_summary="",
            retry_wait_seconds=0,
            now=now,
        )

    def complete_coalesced(
        self,
        request_id: str,
        leader_request_id: str,
        *,
        status_code: int | None = None,
        wb_request_id: str = "",
        now: datetime | None = None,
    ) -> None:
        """Complete a queued read that was served by another batched request."""

        now = now or utc_now()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute(
                "SELECT * FROM wb_api_dispatch_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None or row["status"] != "queued":
                self.connection.execute("COMMIT")
                return
            cursor = self.connection.execute(
                """
                UPDATE wb_api_dispatch_requests
                SET status = 'succeeded', completed_at = ?, owner = '', lease_expires_at = NULL
                WHERE request_id = ? AND status = 'queued'
                """,
                (_stamp(now), request_id),
            )
            if cursor.rowcount != 1:
                self.connection.execute("COMMIT")
                return
            self._insert_audit(
                DispatchAudit(
                    request_id=request_id,
                    event_type="coalesced",
                    source=str(row["source"]),
                    endpoint=str(row["endpoint"]),
                    priority=RequestPriority(row["priority"]),
                    attempt=0,
                    queue_wait_seconds=max(0.0, (now - _parse_stamp(row["created_at"])).total_seconds()),
                    retry_wait_seconds=0,
                    status_code=status_code,
                    wb_request_id=wb_request_id[:200],
                    error_summary=f"served_by={leader_request_id}"[:1000],
                ),
                now,
            )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def fail_read(
        self,
        lease: QueueLease,
        error_summary: str,
        retry_wait_seconds: float = 0,
        status_code: int | None = None,
        wb_request_id: str = "",
        now: datetime | None = None,
    ) -> None:
        if not lease.request.is_read:
            raise ValueError("write requests must use mark_ambiguous_write, not fail_read")
        now = now or utc_now()
        next_status = "queued" if retry_wait_seconds > 0 else "failed"
        self._transition_lease(
            lease,
            status=next_status,
            event_type="retry_scheduled" if next_status == "queued" else "failed",
            status_code=status_code,
            wb_request_id=wb_request_id,
            error_summary=error_summary,
            retry_wait_seconds=max(0.0, retry_wait_seconds),
            now=now,
        )

    def fail_write(
        self,
        lease: QueueLease,
        error_summary: str,
        status_code: int | None = None,
        wb_request_id: str = "",
        now: datetime | None = None,
    ) -> None:
        if not lease.request.is_write:
            raise ValueError("only write requests can use fail_write")
        self._transition_lease(
            lease,
            status="failed",
            event_type="failed",
            status_code=status_code,
            wb_request_id=wb_request_id,
            error_summary=error_summary,
            retry_wait_seconds=0,
            now=now or utc_now(),
        )

    def mark_ambiguous_write(
        self,
        lease: QueueLease,
        error_summary: str,
        status_code: int | None = None,
        wb_request_id: str = "",
        now: datetime | None = None,
    ) -> None:
        if not lease.request.is_write:
            raise ValueError("only write requests can be marked ambiguous")
        self._transition_lease(
            lease,
            status="needs_verification",
            event_type="needs_verification",
            status_code=status_code,
            wb_request_id=wb_request_id,
            error_summary=error_summary,
            retry_wait_seconds=0,
            now=now or utc_now(),
        )

    def resolve_write_verification(
        self,
        request_id: str,
        verified: bool,
        verification: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> None:
        """Finish an ambiguous write after its domain-specific read-back check."""

        now = now or utc_now()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute(
                "SELECT * FROM wb_api_dispatch_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row is None:
                raise ValueError("unknown dispatcher write request")
            if row["status"] != "needs_verification":
                self.connection.execute("COMMIT")
                return
            status = "succeeded" if verified else "failed"
            self.connection.execute(
                """
                UPDATE wb_api_dispatch_requests
                SET status = ?, completed_at = ?, owner = '', lease_expires_at = NULL
                WHERE request_id = ?
                """,
                (status, _stamp(now), request_id),
            )
            self._insert_audit(
                DispatchAudit(
                    request_id=request_id,
                    event_type="verification_succeeded" if verified else "verification_failed",
                    source=str(row["source"]),
                    endpoint=str(row["endpoint"]),
                    priority=RequestPriority(row["priority"]),
                    attempt=int(row["attempt_count"]),
                    queue_wait_seconds=0,
                    retry_wait_seconds=0,
                    verification_json=json.dumps(verification or {}, ensure_ascii=False, sort_keys=True),
                ),
                now,
            )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def open_circuit(
        self,
        seller_scope: str,
        blocked_until: datetime,
        reason: str,
        now: datetime | None = None,
    ) -> None:
        if blocked_until.tzinfo is None:
            raise ValueError("blocked_until must be timezone-aware")
        now = now or utc_now()
        self.connection.execute(
            """
            INSERT INTO wb_api_dispatch_circuits (seller_scope, blocked_until, reason, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(seller_scope) DO UPDATE SET
                blocked_until = CASE
                    WHEN wb_api_dispatch_circuits.blocked_until > excluded.blocked_until
                    THEN wb_api_dispatch_circuits.blocked_until
                    ELSE excluded.blocked_until
                END,
                reason = CASE
                    WHEN wb_api_dispatch_circuits.blocked_until > excluded.blocked_until
                    THEN wb_api_dispatch_circuits.reason
                    ELSE excluded.reason
                END,
                updated_at = excluded.updated_at
            """,
            (seller_scope, _stamp(blocked_until), reason[:500], _stamp(now)),
        )

    def circuit_blocked_until(self, seller_scope: str, now: datetime | None = None) -> datetime | None:
        now = now or utc_now()
        row = self.connection.execute(
            "SELECT blocked_until FROM wb_api_dispatch_circuits WHERE seller_scope = ?",
            (seller_scope,),
        ).fetchone()
        if row is None:
            return None
        blocked_until = _parse_stamp(row["blocked_until"])
        return blocked_until if blocked_until > now else None

    def set_endpoint_cooldown(
        self,
        request: DispatchRequest,
        blocked_until: datetime,
        reason: str,
        now: datetime | None = None,
    ) -> None:
        """Persist a per-endpoint cooldown without delaying unrelated endpoints.

        The seller-wide circuit still protects WB's global limiter after a 429.
        This narrower gate additionally prevents a high-cost endpoint such as
        ``fullstats`` from consuming the next available global slot.
        """

        if blocked_until.tzinfo is None:
            raise ValueError("blocked_until must be timezone-aware")
        now = now or utc_now()
        wait_seconds = max(0.0, (blocked_until - now).total_seconds())
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                """
                INSERT INTO wb_api_dispatch_endpoint_gates (
                    seller_scope, endpoint, blocked_until, reason, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(seller_scope, endpoint) DO UPDATE SET
                    blocked_until = CASE
                        WHEN wb_api_dispatch_endpoint_gates.blocked_until > excluded.blocked_until
                        THEN wb_api_dispatch_endpoint_gates.blocked_until
                        ELSE excluded.blocked_until
                    END,
                    reason = CASE
                        WHEN wb_api_dispatch_endpoint_gates.blocked_until > excluded.blocked_until
                        THEN wb_api_dispatch_endpoint_gates.reason
                        ELSE excluded.reason
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    request.seller_scope,
                    request.endpoint,
                    _stamp(blocked_until),
                    reason[:500],
                    _stamp(now),
                ),
            )
            self._insert_audit(
                DispatchAudit(
                    request_id=request.request_id,
                    event_type="endpoint_cooldown",
                    source=request.source,
                    endpoint=request.endpoint,
                    priority=request.priority,
                    attempt=0,
                    queue_wait_seconds=0,
                    retry_wait_seconds=wait_seconds,
                    error_summary=reason[:1000],
                ),
                now,
            )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def endpoint_blocked_until(
        self,
        seller_scope: str,
        endpoint: str,
        now: datetime | None = None,
    ) -> datetime | None:
        now = now or utc_now()
        row = self.connection.execute(
            """
            SELECT blocked_until FROM wb_api_dispatch_endpoint_gates
            WHERE seller_scope = ? AND endpoint = ?
            """,
            (seller_scope, endpoint),
        ).fetchone()
        if row is None:
            return None
        blocked_until = _parse_stamp(row["blocked_until"])
        return blocked_until if blocked_until > now else None

    def abandon_orphaned_reads(self, now: datetime | None = None) -> int:
        """Terminally record read envelopes lost across a dispatcher restart.

        Request metadata is persistent by design, but HTTP bodies are not. A
        previous process therefore cannot safely replay these reads after a
        crash or a disconnected client. Writes are deliberately excluded and
        retain their existing idempotency/verification state.
        """

        now = now or utc_now()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            rows = self.connection.execute(
                """
                SELECT * FROM wb_api_dispatch_requests
                WHERE status IN ('queued', 'leased') AND operation_kind = 'read'
                ORDER BY created_at ASC, request_id ASC
                """
            ).fetchall()
            for row in rows:
                self.connection.execute(
                    """
                    UPDATE wb_api_dispatch_requests
                    SET status = 'failed', owner = '', lease_expires_at = NULL,
                        deferred_until = NULL, completed_at = ?
                    WHERE request_id = ? AND status IN ('queued', 'leased')
                    """,
                    (_stamp(now), row["request_id"]),
                )
                request = self._request_from_row(row)
                self._insert_audit(
                    DispatchAudit(
                        request_id=request.request_id,
                        event_type="abandoned_after_restart",
                        source=request.source,
                        endpoint=request.endpoint,
                        priority=request.priority,
                        attempt=int(row["attempt_count"]),
                        queue_wait_seconds=max(0.0, (now - _parse_stamp(row["created_at"])).total_seconds()),
                        retry_wait_seconds=0,
                        error_summary="dispatcher_restart_missing_read_envelope",
                    ),
                    now,
                )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        return len(rows)

    def put_cache(
        self,
        seller_scope: str,
        cache_key: str,
        payload: Any,
        expires_at: datetime,
        now: datetime | None = None,
    ) -> None:
        if not cache_key:
            raise ValueError("cache_key is required")
        if expires_at.tzinfo is None:
            raise ValueError("cache expiry must be timezone-aware")
        now = now or utc_now()
        self.connection.execute(
            """
            INSERT INTO wb_api_dispatch_cache (seller_scope, cache_key, payload_json, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(seller_scope, cache_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                expires_at = excluded.expires_at,
                created_at = excluded.created_at
            """,
            (seller_scope, cache_key, json.dumps(payload, ensure_ascii=False), _stamp(expires_at), _stamp(now)),
        )

    def get_cache(
        self,
        seller_scope: str,
        cache_key: str,
        now: datetime | None = None,
    ) -> CacheEntry | None:
        now = now or utc_now()
        row = self.connection.execute(
            """
            SELECT cache_key, payload_json, expires_at
            FROM wb_api_dispatch_cache
            WHERE seller_scope = ? AND cache_key = ?
            """,
            (seller_scope, cache_key),
        ).fetchone()
        if row is None:
            return None
        expires_at = _parse_stamp(row["expires_at"])
        if expires_at <= now:
            self.connection.execute(
                "DELETE FROM wb_api_dispatch_cache WHERE seller_scope = ? AND cache_key = ?",
                (seller_scope, cache_key),
            )
            return None
        return CacheEntry(row["cache_key"], json.loads(row["payload_json"]), expires_at)

    def audit_events(self, request_id: str) -> list[DispatchAudit]:
        rows = self.connection.execute(
            """
            SELECT request_id, event_type, source, endpoint, priority, attempt,
                   queue_wait_seconds, retry_wait_seconds, status_code,
                   wb_request_id, error_summary, verification_json
            FROM wb_api_dispatch_audit
            WHERE request_id = ?
            ORDER BY id ASC
            """,
            (request_id,),
        ).fetchall()
        return [
            DispatchAudit(
                request_id=row["request_id"],
                event_type=row["event_type"],
                source=row["source"],
                endpoint=row["endpoint"],
                priority=RequestPriority(row["priority"]),
                attempt=int(row["attempt"]),
                queue_wait_seconds=float(row["queue_wait_seconds"]),
                retry_wait_seconds=float(row["retry_wait_seconds"]),
                status_code=row["status_code"],
                wb_request_id=row["wb_request_id"],
                error_summary=row["error_summary"],
                verification_json=row["verification_json"],
            )
            for row in rows
        ]

    def request_status(self, request_id: str) -> str | None:
        row = self.connection.execute(
            "SELECT status FROM wb_api_dispatch_requests WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        return str(row["status"]) if row is not None else None

    def idempotency_status(self, seller_scope: str, idempotency_key: str) -> tuple[DispatchRequest, str] | None:
        row = self.connection.execute(
            """
            SELECT * FROM wb_api_dispatch_requests
            WHERE seller_scope = ? AND idempotency_key = ?
            """,
            (seller_scope, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        return self._request_from_row(row), str(row["status"])

    def _transition_lease(
        self,
        lease: QueueLease,
        *,
        status: str,
        event_type: str,
        status_code: int | None,
        wb_request_id: str,
        error_summary: str,
        retry_wait_seconds: float,
        now: datetime,
    ) -> None:
        deferred_until = now + timedelta(seconds=retry_wait_seconds) if retry_wait_seconds else None
        completed_at = _stamp(now) if status in TERMINAL_STATUSES else None
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = self.connection.execute(
                """
                UPDATE wb_api_dispatch_requests
                SET status = ?, owner = '', lease_expires_at = NULL,
                    deferred_until = ?, completed_at = ?
                WHERE request_id = ? AND status = 'leased' AND owner = ?
                """,
                (
                    status,
                    _stamp(deferred_until) if deferred_until else None,
                    completed_at,
                    lease.request.request_id,
                    lease.owner,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("dispatcher lease is no longer owned by this worker")
            self._insert_audit(
                DispatchAudit(
                    request_id=lease.request.request_id,
                    event_type=event_type,
                    source=lease.request.source,
                    endpoint=lease.request.endpoint,
                    priority=lease.request.priority,
                    attempt=lease.attempt_count,
                    queue_wait_seconds=lease.queue_wait_seconds,
                    retry_wait_seconds=retry_wait_seconds,
                    status_code=status_code,
                    wb_request_id=wb_request_id[:200],
                    error_summary=error_summary[:1000],
                ),
                now,
            )
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def _insert_audit(self, event: DispatchAudit, now: datetime) -> None:
        self.connection.execute(
            """
            INSERT INTO wb_api_dispatch_audit (
                request_id, occurred_at, event_type, source, endpoint, priority,
                attempt, queue_wait_seconds, retry_wait_seconds, status_code,
                wb_request_id, error_summary, verification_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.request_id,
                _stamp(now),
                event.event_type,
                event.source,
                event.endpoint,
                int(event.priority),
                event.attempt,
                event.queue_wait_seconds,
                event.retry_wait_seconds,
                event.status_code,
                event.wb_request_id[:200],
                event.error_summary[:1000],
                event.verification_json[:4000],
            ),
        )

    @staticmethod
    def _request_from_row(row: sqlite3.Row) -> DispatchRequest:
        return DispatchRequest(
            request_id=row["request_id"],
            source=row["source"],
            endpoint=row["endpoint"],
            method=row["method"],
            priority=RequestPriority(row["priority"]),
            operation_kind=row["operation_kind"],
            seller_scope=row["seller_scope"],
            campaign_id=row["campaign_id"],
            nm_id=row["nm_id"],
            cache_key=row["cache_key"],
            coalesce_key=row["coalesce_key"],
            idempotency_key=row["idempotency_key"],
            payload_fingerprint=row["payload_fingerprint"],
        )


__all__ = [
    "CacheEntry",
    "DispatchAudit",
    "DispatchRequest",
    "DispatcherStore",
    "QueueLease",
    "RequestPriority",
    "READ_METHODS",
    "TERMINAL_STATUSES",
    "utc_now",
]
