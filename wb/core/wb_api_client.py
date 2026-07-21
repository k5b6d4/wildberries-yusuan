"""Wildberries API transport and read helpers."""

import json
import os
import re
import socket
import ssl
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from wb.core.api_write_intent import WriteIntent, WriteVerificationRequired
ADVERT_API = "https://advert-api.wildberries.ru"
STATISTICS_API = "https://statistics-api.wildberries.ru"
SELLER_ANALYTICS_API = "https://seller-analytics-api.wildberries.ru"


class ApiError(RuntimeError):
    """WB transport error with optional safe-to-audit response metadata."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        wb_request_id: str = "",
        transport_error: bool = False,
        transport_error_kind: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.wb_request_id = wb_request_id
        self.transport_error = transport_error
        self.transport_error_kind = transport_error_kind


def _wb_request_id(raw: str) -> str:
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        match = re.search(r'"requestId"\s*:\s*"([^"\\]+)', raw or "")
        return match.group(1) if match else ""
    return str(payload.get("requestId") or "") if isinstance(payload, dict) else ""


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        parsed = float(value)
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def _transport_error_kind(exc: Exception) -> str:
    """Classify a safe-to-retry transport failure without retaining raw text."""

    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLError):
        return "ssl"
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(reason, ConnectionResetError):
        return "connection_reset"
    return "network"


def _dispatcher_reads_enabled() -> bool:
    return os.environ.get("WB_API_DISPATCHER_READS", "").strip().lower() in {"1", "true", "yes"}


def _dispatcher_writes_enabled() -> bool:
    return os.environ.get("WB_API_DISPATCHER_WRITES", "").strip().lower() in {"1", "true", "yes"}


def _read_dispatcher_address() -> tuple[str, int]:
    raw = os.environ.get("WB_API_DISPATCHER_ADDRESS", "").strip()
    if not raw or ":" not in raw:
        raise ApiError("WB_API_DISPATCHER_ADDRESS must be host:port when dispatcher reads are enabled")
    host, port_text = raw.rsplit(":", 1)
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ApiError("WB_API_DISPATCHER_ADDRESS port must be numeric") from exc
    if not host or not 1 <= port <= 65535:
        raise ApiError("WB_API_DISPATCHER_ADDRESS is invalid")
    return host, port


def request_json(
    method: str,
    url: str,
    token: str,
    body: dict[str, Any] | None = None,
    tries: int = 4,
    *,
    read_only: bool = False,
    write_intent: WriteIntent | None = None,
) -> Any:
    """Execute one WB request.

    Phase 2 routes only callers that explicitly declare themselves read-only,
    and only when the opt-in runtime flag is enabled.  Writes intentionally
    retain the legacy transport path until their idempotency/verification phase.
    """
    if write_intent is not None and _dispatcher_writes_enabled():
        from wb.core.api_request_context import current_request_context
        from wb.core.wb_api_dispatcher_server import LocalDispatcherClient

        source = current_request_context().source
        host, port = _read_dispatcher_address()
        return LocalDispatcherClient(host, port).write(
            source=source,
            method=method,
            url=url,
            body=body,
            intent=write_intent,
        )
    if not read_only and _dispatcher_writes_enabled():
        raise ApiError("dispatcher writes are enabled but this write has no idempotency intent")
    if read_only and _dispatcher_reads_enabled():
        from wb.core.api_request_context import current_request_context
        from wb.core.wb_api_dispatcher_server import LocalDispatcherClient

        source = current_request_context().source
        host, port = _read_dispatcher_address()
        try:
            return LocalDispatcherClient(host, port).read(
                source=source,
                method=method,
                url=url,
                body=body,
            )
        except Exception as exc:
            if isinstance(exc, ApiError):
                raise
            raise ApiError(f"local dispatcher read failed: {exc}") from exc
    return _direct_request_json(method, url, token, body, tries)


def resolve_write_verification(
    request_id: str,
    verified: bool,
    verification: dict[str, Any] | None = None,
) -> None:
    """Record a domain read-back result for an ambiguous dispatched write."""

    if not _dispatcher_writes_enabled() or not request_id:
        return
    from wb.core.wb_api_dispatcher_server import LocalDispatcherClient

    host, port = _read_dispatcher_address()
    LocalDispatcherClient(host, port).resolve_write_verification(request_id, verified, verification)


def _direct_request_json(
    method: str,
    url: str,
    token: str,
    body: dict[str, Any] | None = None,
    tries: int = 4,
) -> Any:
    if tries < 1:
        raise ValueError("tries must be positive")
    data = None
    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "User-Agent": "wb-ad-budget-monitor/1.0",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            if exc.code in {429, 500, 502, 503, 504} and attempt < tries - 1:
                retry_after = exc.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = int(retry_after)
                else:
                    delay = min(60, 2 ** attempt * 5)
                time.sleep(delay)
                continue
            raise ApiError(
                f"HTTP {exc.code}: {raw}",
                status_code=exc.code,
                retry_after_seconds=_retry_after_seconds(exc.headers.get("Retry-After")),
                wb_request_id=_wb_request_id(raw),
            ) from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, ssl.SSLError, OSError) as exc:
            if attempt < tries - 1:
                time.sleep(2 + attempt)
                continue
            kind = _transport_error_kind(exc)
            raise ApiError(
                f"transport error: {kind}",
                transport_error=True,
                transport_error_kind=kind,
            ) from exc


def get_adverts(token: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({"ids": ",".join(map(str, ids))})
    payload = request_json("GET", f"{ADVERT_API}/api/advert/v2/adverts?{qs}", token, read_only=True)
    adverts = payload.get("adverts", []) if isinstance(payload, dict) else payload
    return {int(item["id"]): item for item in adverts}


def get_budget(token: str, campaign_id: int) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"id": campaign_id})
    return request_json("GET", f"{ADVERT_API}/adv/v1/budget?{qs}", token, read_only=True)


def get_stats(token: str, ids: list[int], day: str) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({
        "ids": ",".join(map(str, ids)),
        "beginDate": day,
        "endDate": day,
    })
    payload = request_json("GET", f"{ADVERT_API}/adv/v3/fullstats?{qs}", token, read_only=True)
    result: dict[int, dict[str, Any]] = {}
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("adverts") or payload.get("data") or []
    else:
        items = []

    for item in items:
        advert_id = item.get("advertId") or item.get("id")
        if advert_id:
            result[int(advert_id)] = item
    return result


def get_campaign_stock_by_nm(token: str, nm_ids: list[int]) -> dict[int, dict[str, Any]]:
    if not nm_ids:
        return {}

    unique_nm_ids = sorted({int(nm_id) for nm_id in nm_ids})
    result: dict[int, dict[str, Any]] = {
        nm_id: {"quantity": 0, "quantityFull": 0, "skus": set()} for nm_id in unique_nm_ids
    }
    limit = 250000
    offset = 0
    while True:
        body = {"nmIds": unique_nm_ids, "limit": limit, "offset": offset}
        payload = request_json(
            "POST",
            f"{SELLER_ANALYTICS_API}/api/analytics/v1/stocks-report/wb-warehouses",
            token,
            body,
            read_only=True,
        )
        items = ((payload or {}).get("data") or {}).get("items") if isinstance(payload, dict) else []
        for item in items or []:
            nm_id = item.get("nmId")
            if nm_id is None:
                continue
            row = result.setdefault(int(nm_id), {"quantity": 0, "quantityFull": 0, "skus": set()})
            quantity = int(item.get("quantity") or 0)
            in_way_to_client = int(item.get("inWayToClient") or 0)
            in_way_from_client = int(item.get("inWayFromClient") or 0)
            row["quantity"] += quantity
            row["quantityFull"] += quantity + in_way_to_client + in_way_from_client
        if not items or len(items) < limit:
            break
        offset += limit
    return result


def get_stock_by_nm(token: str, nm_ids: list[int] | None = None) -> dict[int, dict[str, Any]]:
    if nm_ids is not None:
        return get_campaign_stock_by_nm(token, nm_ids)

    qs = urllib.parse.urlencode({"dateFrom": "2019-01-01"})
    payload = request_json("GET", f"{STATISTICS_API}/api/v1/supplier/stocks?{qs}", token, read_only=True)
    result: dict[int, dict[str, Any]] = {}
    for item in payload or []:
        nm_id = item.get("nmId")
        if nm_id is None:
            continue
        row = result.setdefault(int(nm_id), {"quantity": 0, "quantityFull": 0, "skus": set()})
        row["quantity"] += item.get("quantity") or 0
        row["quantityFull"] += item.get("quantityFull") or 0
        if item.get("supplierArticle"):
            row["skus"].add(str(item["supplierArticle"]))
    return result


legacy_api_request = request_json
legacy_request_json = request_json
legacy_get_adverts = get_adverts
legacy_get_budget = get_budget
legacy_get_stats = get_stats
legacy_get_stock_by_nm = get_stock_by_nm


__all__ = [
    "ADVERT_API",
    "STATISTICS_API",
    "SELLER_ANALYTICS_API",
    "ApiError",
    "WriteVerificationRequired",
    "request_json",
    "resolve_write_verification",
    "get_adverts",
    "get_budget",
    "get_stats",
    "get_campaign_stock_by_nm",
    "get_stock_by_nm",
    "legacy_api_request",
    "legacy_request_json",
    "legacy_get_adverts",
    "legacy_get_budget",
    "legacy_get_stats",
    "legacy_get_stock_by_nm",
]
