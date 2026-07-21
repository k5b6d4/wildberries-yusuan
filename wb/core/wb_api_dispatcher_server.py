"""Local, read-only IPC server for the phase-2 WB dispatcher.

The server is intentionally opt-in. Nothing starts it automatically, and no
live caller uses it unless ``WB_API_DISPATCHER_READS=1`` is explicitly set.
It accepts loopback JSON-lines requests, loads the WB token in the dispatcher
process, and never writes the token or request body to the queue/audit store.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import random
import socket
import socketserver
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from wb.core.wb_api_dispatcher import (
    DispatchRequest,
    DispatcherStore,
    QueueLease,
    RequestPriority,
    utc_now,
)
from wb.core.api_write_intent import WriteIntent, WriteVerificationRequired
from wb.core.security import load_dotenv


MAX_MESSAGE_BYTES = 2_000_000
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
FULLSTATS_ENDPOINT = "/adv/v3/fullstats"
DEFAULT_FULLSTATS_CACHE_TTL_SECONDS = 180.0
DEFAULT_FULLSTATS_MIN_INTERVAL_SECONDS = 60.0
DEFAULT_FULLSTATS_429_COOLDOWN_SECONDS = 60.0
DEFAULT_MAX_TRANSPORT_ATTEMPTS = 3
DEFAULT_TRANSPORT_RETRY_DELAYS_SECONDS = (5.0, 15.0)


def priority_for_source(source: str) -> RequestPriority:
    return {
        "budget": RequestPriority.P1_BUDGET,
        "bid": RequestPriority.P2_BID,
        "web": RequestPriority.P3_WEB,
    }.get(source, RequestPriority.P3_WEB)


def cache_key_for_read(method: str, url: str, body: dict[str, Any] | None) -> str:
    """Return a non-secret identity key for one read request."""

    payload = json.dumps(
        {"method": method.upper(), "url": url, "body": body or {}},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def coalesce_key_for_read(method: str, url: str, body: dict[str, Any] | None) -> str:
    """Return a batch identity only for WB endpoints with an ``ids`` union API."""

    if method.upper() != "GET" or body:
        return ""
    parsed = urlsplit(url)
    if parsed.path not in {"/api/advert/v2/adverts", FULLSTATS_ENDPOINT}:
        return ""
    query = parse_qsl(parsed.query, keep_blank_values=True)
    ids = [value for key, value in query if key == "ids" and value]
    if not ids:
        return ""
    fixed = sorted((key, value) for key, value in query if key != "ids")
    return json.dumps(
        {"path": parsed.path, "query": fixed},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def fullstats_window_cache_key(coalesce_key: str) -> str:
    """Return the safe cache key for one fullstats date window.

    The normal cache key includes campaign IDs, which correctly distinguishes
    exact responses. This second key deliberately excludes IDs, allowing a
    cached superset for the same date window to satisfy a later subset.
    """

    if not coalesce_key:
        return ""
    digest = hashlib.sha256(coalesce_key.encode("utf-8")).hexdigest()
    return f"fullstats-window:{digest}"


def _ids_from_url(url: str) -> list[int]:
    values = [value for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True) if key == "ids"]
    ids: set[int] = set()
    for value in values:
        for part in value.split(","):
            if part.strip().isdigit():
                ids.add(int(part))
    return sorted(ids)


def batched_url(first_url: str, urls: list[str]) -> str:
    """Create a union-ID URL while retaining the caller's exact time window."""

    ids = sorted({item for url in urls for item in _ids_from_url(url)})
    if not ids:
        return first_url
    parsed = urlsplit(first_url)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "ids"]
    query.append(("ids", ",".join(map(str, ids))))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


def split_batched_payload(payload: Any, url: str) -> Any:
    """Return the response subset for one original ``ids`` request."""

    requested = set(_ids_from_url(url))
    if not requested:
        return payload

    if isinstance(payload, list):
        return [item for item in payload if _campaign_id(item) in requested]
    if not isinstance(payload, dict):
        return payload
    result = dict(payload)
    for field in ("adverts", "data"):
        values = payload.get(field)
        if isinstance(values, list):
            result[field] = [item for item in values if _campaign_id(item) in requested]
            return result
    return payload


def _campaign_id(item: Any) -> int | None:
    if not isinstance(item, dict):
        return None
    value = item.get("id") or item.get("advertId")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _merge_fullstats_items(previous: list[Any], latest: list[Any]) -> list[Any]:
    """Merge fullstats lists by campaign while retaining the newest item."""

    ordered_ids: list[int] = []
    indexed: dict[int, Any] = {}
    unkeyed: list[Any] = []
    for item in [*previous, *latest]:
        campaign_id = _campaign_id(item)
        if campaign_id is None:
            unkeyed.append(item)
            continue
        if campaign_id not in indexed:
            ordered_ids.append(campaign_id)
        indexed[campaign_id] = item
    return [indexed[campaign_id] for campaign_id in ordered_ids] + unkeyed


def _merge_fullstats_payload(previous: Any, latest: Any) -> tuple[Any, bool]:
    """Merge two sliceable fullstats responses, failing safe for unknown shapes."""

    if previous is None:
        return latest, True
    if isinstance(previous, list) and isinstance(latest, list):
        return _merge_fullstats_items(previous, latest), True
    if isinstance(previous, dict) and isinstance(latest, dict):
        for field in ("adverts", "data"):
            previous_items = previous.get(field)
            latest_items = latest.get(field)
            if isinstance(previous_items, list) and isinstance(latest_items, list):
                merged = dict(latest)
                merged[field] = _merge_fullstats_items(previous_items, latest_items)
                return merged, True
    return latest, False


def default_read_cache_ttl(endpoint: str) -> float:
    """Return conservative defaults for reusable safe reads."""

    if endpoint == "/api/advert/v2/adverts":
        return 10.0
    if endpoint == FULLSTATS_ENDPOINT:
        # Same-day advertising statistics are eventually consistent. A short
        # shared snapshot is safe and avoids duplicate per-campaign pulls.
        return DEFAULT_FULLSTATS_CACHE_TTL_SECONDS
    return 0.0


def default_token_provider(root: Path) -> str:
    load_dotenv(root / ".env")
    token = os.environ.get("WB_API_TOKEN")
    if not token:
        raise RuntimeError("WB_API_TOKEN is not set in dispatcher process")
    return token


@dataclass
class PendingRead:
    url: str
    body: dict[str, Any] | None
    cache_ttl_seconds: float
    coalesce_key: str
    ready_at: float
    done: threading.Event = field(default_factory=threading.Event)
    payload: Any = None
    error: Exception | None = None


@dataclass
class PendingWrite:
    url: str
    body: dict[str, Any] | None
    intent: WriteIntent
    done: threading.Event = field(default_factory=threading.Event)
    payload: Any = None
    error: Exception | None = None


class ReadDispatcher:
    """Executes serialised safe reads for all local client processes."""

    def __init__(
        self,
        store: DispatcherStore,
        root: Path,
        transport: Callable[[str, str, str, dict[str, Any] | None], Any],
        token_provider: Callable[[Path], str] = default_token_provider,
        min_interval_seconds: float = 2.0,
        max_attempts: int = 4,
        max_transport_attempts: int = DEFAULT_MAX_TRANSPORT_ATTEMPTS,
        transport_retry_delays_seconds: tuple[float, ...] = DEFAULT_TRANSPORT_RETRY_DELAYS_SECONDS,
        coalesce_window_seconds: float = 0.075,
        fullstats_min_interval_seconds: float = DEFAULT_FULLSTATS_MIN_INTERVAL_SECONDS,
        fullstats_429_cooldown_seconds: float = DEFAULT_FULLSTATS_429_COOLDOWN_SECONDS,
    ) -> None:
        if min_interval_seconds < 0:
            raise ValueError("min_interval_seconds cannot be negative")
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if max_transport_attempts < 1:
            raise ValueError("max_transport_attempts must be positive")
        if not transport_retry_delays_seconds or any(delay < 0 for delay in transport_retry_delays_seconds):
            raise ValueError("transport_retry_delays_seconds must contain non-negative delays")
        if coalesce_window_seconds < 0:
            raise ValueError("coalesce_window_seconds cannot be negative")
        if fullstats_min_interval_seconds < 0:
            raise ValueError("fullstats_min_interval_seconds cannot be negative")
        if fullstats_429_cooldown_seconds <= 0:
            raise ValueError("fullstats_429_cooldown_seconds must be positive")
        self.store = store
        self.root = root
        self.transport = transport
        self.token_provider = token_provider
        self.min_interval_seconds = min_interval_seconds
        self.max_attempts = max_attempts
        self.max_transport_attempts = max_transport_attempts
        self.transport_retry_delays_seconds = transport_retry_delays_seconds
        self.coalesce_window_seconds = coalesce_window_seconds
        self.fullstats_min_interval_seconds = fullstats_min_interval_seconds
        self.fullstats_429_cooldown_seconds = fullstats_429_cooldown_seconds
        self._pending: dict[str, PendingRead | PendingWrite] = {}
        self._pending_by_cache_key: dict[str, str] = {}
        self._pending_lock = threading.RLock()
        self._store_lock = threading.RLock()
        self._service_lock = threading.RLock()
        self._last_request_at = 0.0

    def execute(self, message: dict[str, Any], timeout_seconds: float = 180.0) -> Any:
        source = str(message.get("source") or "unknown").strip() or "unknown"
        url = str(message.get("url") or "")
        method = str(message.get("method") or "").upper()
        body = message.get("body")
        if method not in {"GET", "HEAD", "OPTIONS", "POST"}:
            raise ValueError("phase-2 dispatcher accepts only declared read methods")
        if not url.startswith("https://"):
            raise ValueError("dispatcher accepts only HTTPS URLs")
        if body is not None and not isinstance(body, dict):
            raise ValueError("dispatcher read body must be an object")

        parsed = urlsplit(url)
        endpoint = parsed.path
        cache_key = cache_key_for_read(method, url, body)
        coalesce_key = coalesce_key_for_read(method, url, body)
        cache_ttl_seconds = float(message.get("cache_ttl_seconds") or default_read_cache_ttl(endpoint))
        with self._pending_lock:
            existing_id = self._pending_by_cache_key.get(cache_key)
            if existing_id and (existing := self._pending.get(existing_id)) is not None:
                pending = existing
            else:
                with self._store_lock:
                    if cache_ttl_seconds > 0:
                        cached = self.store.get_cache("default", cache_key)
                        if cached is not None:
                            return cached.payload
                        cached_subset = self._fullstats_cached_subset(coalesce_key, url)
                        if cached_subset is not None:
                            return cached_subset
                    now = utc_now()
                    request = self.store.enqueue(
                        DispatchRequest(
                        source=source,
                        endpoint=endpoint,
                        method=method,
                        priority=priority_for_source(source),
                        operation_kind="read",
                            cache_key=cache_key,
                            coalesce_key=coalesce_key,
                            payload_fingerprint=cache_key,
                        ),
                        now,
                        now + timedelta(seconds=self.coalesce_window_seconds) if coalesce_key else None,
                    )
                pending = PendingRead(
                    url=url,
                    body=body,
                    cache_ttl_seconds=max(0.0, cache_ttl_seconds),
                    coalesce_key=coalesce_key,
                    ready_at=time.monotonic() + self.coalesce_window_seconds,
                )
                self._pending[request.request_id] = pending
                self._pending_by_cache_key[cache_key] = request.request_id

        deadline = time.monotonic() + timeout_seconds
        while not pending.done.is_set():
            self.service_one()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out waiting for local WB dispatcher")
            pending.done.wait(min(0.05, remaining))
        if pending.error is not None:
            raise pending.error
        return pending.payload

    def execute_write(self, message: dict[str, Any], timeout_seconds: float = 180.0) -> Any:
        source = str(message.get("source") or "unknown").strip() or "unknown"
        url = str(message.get("url") or "")
        method = str(message.get("method") or "").upper()
        body = message.get("body")
        wire_intent = message.get("intent")
        if not method or not url.startswith("https://"):
            raise ValueError("dispatcher write requires an HTTPS method and URL")
        if body is not None and not isinstance(body, dict):
            raise ValueError("dispatcher write body must be an object")
        if not isinstance(wire_intent, dict):
            raise ValueError("dispatcher write intent is required")
        intent = WriteIntent(
            action_type=str(wire_intent.get("action_type") or "").strip(),
            idempotency_key=str(wire_intent.get("idempotency_key") or "").strip(),
            campaign_id=wire_intent.get("campaign_id"),
            nm_id=wire_intent.get("nm_id"),
            placement=str(wire_intent.get("placement") or ""),
            norm_query=str(wire_intent.get("norm_query") or ""),
            target_value=str(wire_intent.get("target_value") or ""),
        )
        if not intent.action_type or not intent.idempotency_key:
            raise ValueError("dispatcher write intent needs action_type and idempotency_key")

        endpoint = urlsplit(url).path
        with self._pending_lock:
            with self._store_lock:
                existing = self.store.idempotency_status("default", intent.idempotency_key)
                if existing is None:
                    request = self.store.enqueue(
                        DispatchRequest(
                            source=source,
                            endpoint=endpoint,
                            method=method,
                            priority=RequestPriority.P0_ACTION,
                            operation_kind="write",
                            campaign_id=int(intent.campaign_id) if intent.campaign_id is not None else None,
                            nm_id=int(intent.nm_id) if intent.nm_id is not None else None,
                            idempotency_key=intent.idempotency_key,
                            payload_fingerprint=hashlib.sha256(
                                json.dumps(intent.as_wire(), ensure_ascii=False, sort_keys=True).encode("utf-8")
                            ).hexdigest(),
                        )
                    )
                    status = "queued"
                else:
                    request, status = existing
            current = self._pending.get(request.request_id)
            if current is None:
                if status == "needs_verification":
                    raise WriteVerificationRequired(request.request_id)
                if status == "succeeded":
                    return {"dispatcher_duplicate": "already_succeeded", "request_id": request.request_id}
                if status == "failed":
                    raise RuntimeError("previous idempotent write attempt failed")
                if existing is not None:
                    raise WriteVerificationRequired(request.request_id, "previous write attempt is not safe to replay")
                pending = PendingWrite(url=url, body=body, intent=intent)
                self._pending[request.request_id] = pending
            elif not isinstance(current, PendingWrite):
                raise RuntimeError("dispatcher request id type mismatch")
            else:
                pending = current

        deadline = time.monotonic() + timeout_seconds
        while not pending.done.is_set():
            self.service_one()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out waiting for local WB write dispatcher")
            pending.done.wait(min(0.05, remaining))
        if pending.error is not None:
            raise pending.error
        return pending.payload

    def service_one(self) -> bool:
        with self._service_lock:
            return self._service_one_locked()

    def _service_one_locked(self) -> bool:
        with self._pending_lock:
            with self._store_lock:
                lease = self.store.claim_next("default", f"dispatcher-{os.getpid()}", 240)
            if lease is None:
                return False
            pending = self._pending.get(lease.request.request_id)
            if isinstance(pending, PendingWrite):
                return self._service_write(lease, pending)
            batch = self._batch_for_lease(lease, pending)
        if pending is None:
            with self._store_lock:
                self.store.fail_read(lease, "dispatcher_restart_missing_read_envelope")
            return True

        self._respect_global_interval()
        try:
            token = self.token_provider(self.root)
            request_url = batched_url(pending.url, [item.url for _, item in batch]) if len(batch) > 1 else pending.url
            payload = self.transport(lease.request.method, request_url, token, pending.body)
        except Exception as exc:
            self._handle_failure(lease, pending, exc)
            return True

        with self._pending_lock:
            with self._store_lock:
                for request_id, item in batch:
                    response_payload = split_batched_payload(payload, item.url) if len(batch) > 1 else payload
                    if request_id == lease.request.request_id:
                        self.store.complete(lease)
                    else:
                        self.store.complete_coalesced(request_id, lease.request.request_id)
                    if item.cache_ttl_seconds > 0:
                        self.store.put_cache(
                            lease.request.seller_scope,
                            cache_key_for_read(lease.request.method, item.url, item.body),
                            response_payload,
                            utc_now() + timedelta(seconds=item.cache_ttl_seconds),
                        )
                    item.payload = response_payload
                    item.done.set()
                    self._pending.pop(request_id, None)
                    self._pending_by_cache_key.pop(cache_key_for_read(lease.request.method, item.url, item.body), None)
                self._update_fullstats_window_cache(lease, request_url, payload, batch)
                self._apply_success_cooldown(lease.request)
        return True

    def _batch_for_lease(self, lease: QueueLease, pending: PendingRead | PendingWrite | None) -> list[tuple[str, PendingRead]]:
        if pending is None or not pending.coalesce_key or lease.attempt_count != 1:
            return [(lease.request.request_id, pending)] if pending is not None else []
        batch = [
            (request_id, item)
            for request_id, item in self._pending.items()
            if isinstance(item, PendingRead)
            and item.coalesce_key == pending.coalesce_key
            and not item.done.is_set()
        ]
        return batch or [(lease.request.request_id, pending)]

    def resolve_write_verification(self, message: dict[str, Any]) -> None:
        request_id = str(message.get("request_id") or "").strip()
        if not request_id:
            raise ValueError("dispatcher verification request_id is required")
        verification = message.get("verification") or {}
        if not isinstance(verification, dict):
            raise ValueError("dispatcher verification payload must be an object")
        with self._store_lock:
            self.store.resolve_write_verification(
                request_id,
                bool(message.get("verified")),
                verification,
            )

    def _service_write(self, lease: QueueLease, pending: PendingWrite) -> bool:
        self._respect_global_interval()
        try:
            token = self.token_provider(self.root)
            payload = self.transport(lease.request.method, pending.url, token, pending.body)
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            wb_request_id = str(getattr(exc, "wb_request_id", "") or "")
            with self._store_lock:
                if isinstance(status_code, int) and 400 <= status_code < 500 and status_code != 429:
                    self.store.fail_write(
                        lease,
                        _safe_error_summary(exc),
                        status_code=status_code,
                        wb_request_id=wb_request_id,
                    )
                    pending.error = exc
                else:
                    if status_code == 429:
                        retry_after = getattr(exc, "retry_after_seconds", None)
                        cooldown = float(retry_after) if isinstance(retry_after, (int, float)) and retry_after > 0 else 5.0
                        self.store.open_circuit(
                            "default",
                            utc_now() + timedelta(seconds=cooldown),
                            "HTTP 429 during write",
                        )
                    self.store.mark_ambiguous_write(
                        lease,
                        _safe_error_summary(exc),
                        status_code=status_code,
                        wb_request_id=wb_request_id,
                    )
                    pending.error = WriteVerificationRequired(lease.request.request_id)
            pending.done.set()
            with self._pending_lock:
                self._pending.pop(lease.request.request_id, None)
            return True

        with self._store_lock:
            self.store.complete(lease)
            self._apply_success_cooldown(lease.request)
        pending.payload = payload
        pending.done.set()
        with self._pending_lock:
            self._pending.pop(lease.request.request_id, None)
        return True

    def _respect_global_interval(self) -> None:
        wait_seconds = self.min_interval_seconds - (time.monotonic() - self._last_request_at)
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        self._last_request_at = time.monotonic()

    def _fullstats_cached_subset(self, coalesce_key: str, url: str) -> Any | None:
        if not coalesce_key:
            return None
        requested_ids = set(_ids_from_url(url))
        if not requested_ids:
            return None
        cached = self.store.get_cache("default", fullstats_window_cache_key(coalesce_key))
        if cached is None or not isinstance(cached.payload, dict):
            return None
        if cached.payload.get("schema") != "fullstats-window-v1":
            return None
        cached_ids = cached.payload.get("campaign_ids")
        payload = cached.payload.get("payload")
        if not isinstance(cached_ids, list):
            return None
        try:
            cached_id_set = {int(value) for value in cached_ids}
        except (TypeError, ValueError):
            return None
        if not requested_ids.issubset(cached_id_set):
            return None
        return split_batched_payload(payload, url)

    def _update_fullstats_window_cache(
        self,
        lease: QueueLease,
        request_url: str,
        payload: Any,
        batch: list[tuple[str, PendingRead]],
    ) -> None:
        if lease.request.endpoint != FULLSTATS_ENDPOINT:
            return
        coalesce_key = coalesce_key_for_read(lease.request.method, request_url, None)
        cache_key = fullstats_window_cache_key(coalesce_key)
        request_ids = set(_ids_from_url(request_url))
        if not cache_key or not request_ids:
            return
        existing = self.store.get_cache(lease.request.seller_scope, cache_key)
        existing_ids: set[int] = set()
        existing_payload: Any = None
        if existing is not None and isinstance(existing.payload, dict):
            if existing.payload.get("schema") == "fullstats-window-v1":
                try:
                    existing_ids = {int(value) for value in existing.payload.get("campaign_ids") or []}
                except (TypeError, ValueError):
                    existing_ids = set()
                existing_payload = existing.payload.get("payload")
        combined_payload, retained_existing_coverage = _merge_fullstats_payload(existing_payload, payload)
        ttl_seconds = max((item.cache_ttl_seconds for _, item in batch), default=0.0)
        if ttl_seconds <= 0:
            return
        self.store.put_cache(
            lease.request.seller_scope,
            cache_key,
            {
                "schema": "fullstats-window-v1",
                "campaign_ids": sorted((existing_ids | request_ids) if retained_existing_coverage else request_ids),
                "payload": combined_payload,
            },
            utc_now() + timedelta(seconds=ttl_seconds),
        )

    def _apply_success_cooldown(self, request: DispatchRequest) -> None:
        cooldown = self._endpoint_cooldown_seconds(request.endpoint, attempt=1, status_code=None)
        if cooldown <= 0:
            return
        self.store.set_endpoint_cooldown(
            request,
            utc_now() + timedelta(seconds=cooldown),
            "normal_endpoint_pacing",
        )

    def _endpoint_cooldown_seconds(self, endpoint: str, *, attempt: int, status_code: int | None) -> float:
        if endpoint != FULLSTATS_ENDPOINT:
            return 0.0
        if status_code == 429:
            return min(120.0, self.fullstats_429_cooldown_seconds * (2 ** max(0, attempt - 1)))
        return self.fullstats_min_interval_seconds

    def _handle_failure(self, lease: QueueLease, pending: PendingRead, exc: Exception) -> None:
        status_code = getattr(exc, "status_code", None)
        wb_request_id = str(getattr(exc, "wb_request_id", "") or "")
        retry_after = getattr(exc, "retry_after_seconds", None)
        transport_error = bool(getattr(exc, "transport_error", False))
        status_retryable = status_code in RETRYABLE_STATUS_CODES
        retryable = (
            (status_retryable and lease.attempt_count < self.max_attempts)
            or (transport_error and lease.attempt_count < self.max_transport_attempts)
        )
        if retryable:
            if transport_error:
                base = self._transport_retry_delay_seconds(lease.attempt_count)
            else:
                base = float(retry_after) if isinstance(retry_after, (int, float)) and retry_after > 0 else min(
                    60.0,
                    5.0 * (2 ** (lease.attempt_count - 1)),
                )
            endpoint_cooldown = self._endpoint_cooldown_seconds(
                lease.request.endpoint,
                attempt=lease.attempt_count,
                status_code=status_code,
            )
            base = max(base, endpoint_cooldown)
            jitter_limit = base * 0.2 if transport_error else max(1.0, base * 0.2)
            wait_seconds = base + random.uniform(0.0, jitter_limit)
            if status_code == 429:
                with self._store_lock:
                    self.store.open_circuit("default", utc_now() + timedelta(seconds=wait_seconds), "HTTP 429")
                    self.store.set_endpoint_cooldown(
                        lease.request,
                        utc_now() + timedelta(seconds=wait_seconds),
                        "HTTP 429 endpoint backoff",
                    )
            with self._store_lock:
                self.store.fail_read(
                    lease,
                    _safe_error_summary(exc),
                    retry_wait_seconds=wait_seconds,
                    status_code=status_code,
                    wb_request_id=wb_request_id,
                )
            return

        with self._store_lock:
            self.store.fail_read(
                lease,
                _safe_error_summary(exc),
                status_code=status_code,
                wb_request_id=wb_request_id,
            )
        pending.error = exc
        pending.done.set()
        with self._pending_lock:
            self._pending.pop(lease.request.request_id, None)
            self._pending_by_cache_key.pop(lease.request.cache_key, None)

    def _transport_retry_delay_seconds(self, attempt: int) -> float:
        index = min(max(0, attempt - 1), len(self.transport_retry_delays_seconds) - 1)
        return self.transport_retry_delays_seconds[index]


def _safe_error_summary(exc: Exception) -> str:
    status_code = getattr(exc, "status_code", None)
    if status_code:
        return f"HTTP {status_code}"
    if getattr(exc, "transport_error", False):
        kind = str(getattr(exc, "transport_error_kind", "network") or "network")
        return f"transport_error:{kind}"
    return f"{type(exc).__name__}: {str(exc)[:300]}"


class _JsonLineHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        try:
            raw = self.rfile.readline(MAX_MESSAGE_BYTES + 1)
            if not raw or len(raw) > MAX_MESSAGE_BYTES:
                raise ValueError("invalid dispatcher message size")
            message = json.loads(raw.decode("utf-8"))
            if not isinstance(message, dict):
                raise ValueError("unsupported dispatcher message")
            if message.get("type") == "read":
                payload = self.server.dispatcher.execute(message)  # type: ignore[attr-defined]
                response = {"ok": True, "payload": payload}
            elif message.get("type") == "write":
                payload = self.server.dispatcher.execute_write(message)  # type: ignore[attr-defined]
                response = {"ok": True, "payload": payload}
            elif message.get("type") == "verify_write":
                self.server.dispatcher.resolve_write_verification(message)  # type: ignore[attr-defined]
                response = {"ok": True, "payload": {}}
            else:
                raise ValueError("unsupported dispatcher message")
        except WriteVerificationRequired as exc:
            response = {"ok": False, "error": _safe_error_summary(exc), "request_id": exc.request_id}
        except Exception as exc:
            response = {"ok": False, "error": _safe_error_summary(exc)}
        self.wfile.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")


class LocalReadDispatcherServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], dispatcher: ReadDispatcher) -> None:
        self.dispatcher = dispatcher
        super().__init__(address, _JsonLineHandler)


def create_local_read_dispatcher(
    address: tuple[str, int],
    state_path: Path | str,
    root: Path,
    transport: Callable[[str, str, str, dict[str, Any] | None], Any],
    token_provider: Callable[[Path], str] = default_token_provider,
    min_interval_seconds: float = 3.0,
    fullstats_min_interval_seconds: float = DEFAULT_FULLSTATS_MIN_INTERVAL_SECONDS,
    fullstats_429_cooldown_seconds: float = DEFAULT_FULLSTATS_429_COOLDOWN_SECONDS,
) -> LocalReadDispatcherServer:
    store = DispatcherStore(state_path)
    store.abandon_orphaned_reads()
    dispatcher = ReadDispatcher(
        store,
        root,
        transport,
        token_provider=token_provider,
        min_interval_seconds=min_interval_seconds,
        fullstats_min_interval_seconds=fullstats_min_interval_seconds,
        fullstats_429_cooldown_seconds=fullstats_429_cooldown_seconds,
    )
    return LocalReadDispatcherServer(address, dispatcher)


class LocalDispatcherClient:
    """Small loopback client used by ``wb_api_client`` when explicitly enabled."""

    def __init__(self, host: str, port: int, timeout_seconds: float = 190.0) -> None:
        self.host = host
        self.port = port
        self.timeout_seconds = timeout_seconds

    def read(
        self,
        *,
        source: str,
        method: str,
        url: str,
        body: dict[str, Any] | None,
    ) -> Any:
        message = {
            "type": "read",
            "source": source,
            "method": method,
            "url": url,
            "body": body,
        }
        response = self._round_trip(message)
        return response.get("payload")

    def write(
        self,
        *,
        source: str,
        method: str,
        url: str,
        body: dict[str, Any] | None,
        intent: WriteIntent,
    ) -> Any:
        response = self._round_trip(
            {
                "type": "write",
                "source": source,
                "method": method,
                "url": url,
                "body": body,
                "intent": intent.as_wire(),
            }
        )
        return response.get("payload")

    def resolve_write_verification(
        self,
        request_id: str,
        verified: bool,
        verification: dict[str, Any] | None = None,
    ) -> None:
        self._round_trip(
            {
                "type": "verify_write",
                "request_id": request_id,
                "verified": bool(verified),
                "verification": verification or {},
            }
        )

    def _round_trip(self, message: dict[str, Any]) -> dict[str, Any]:
        with socket.create_connection((self.host, self.port), timeout=self.timeout_seconds) as connection:
            connection.settimeout(self.timeout_seconds)
            wire = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
            connection.sendall(wire)
            data = _read_line(connection)
        response = json.loads(data.decode("utf-8"))
        if not isinstance(response, dict) or not response.get("ok"):
            request_id = str((response or {}).get("request_id") or "")
            if request_id:
                raise WriteVerificationRequired(request_id, str((response or {}).get("error") or ""))
            raise RuntimeError(str((response or {}).get("error") or "local dispatcher failed"))
        return response


def _read_line(connection: socket.socket) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = connection.recv(4096)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_MESSAGE_BYTES:
            raise RuntimeError("dispatcher response exceeds maximum size")
        if b"\n" in chunk:
            break
    line = b"".join(chunks).split(b"\n", 1)[0]
    if not line:
        raise RuntimeError("empty response from local dispatcher")
    return line


__all__ = [
    "LocalDispatcherClient",
    "LocalReadDispatcherServer",
    "ReadDispatcher",
    "cache_key_for_read",
    "create_local_read_dispatcher",
    "default_read_cache_ttl",
    "default_token_provider",
    "fullstats_window_cache_key",
    "priority_for_source",
]
