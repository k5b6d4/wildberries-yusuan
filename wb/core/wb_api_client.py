"""Wildberries API transport and read helpers."""

import json
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

ADVERT_API = "https://advert-api.wildberries.ru"
STATISTICS_API = "https://statistics-api.wildberries.ru"
SELLER_ANALYTICS_API = "https://seller-analytics-api.wildberries.ru"


class ApiError(RuntimeError):
    pass


def request_json(
    method: str,
    url: str,
    token: str,
    body: dict[str, Any] | None = None,
    tries: int = 4,
) -> Any:
    data = None
    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "User-Agent": "wb-ad-budget-monitor/1.0",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    last_error: Exception | None = None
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
            raise ApiError(f"HTTP {exc.code}: {raw}") from exc
        except Exception as exc:
            last_error = exc
            time.sleep(2 + attempt)

    raise ApiError(str(last_error))


def get_adverts(token: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({"ids": ",".join(map(str, ids))})
    payload = request_json("GET", f"{ADVERT_API}/api/advert/v2/adverts?{qs}", token)
    adverts = payload.get("adverts", []) if isinstance(payload, dict) else payload
    return {int(item["id"]): item for item in adverts}


def get_budget(token: str, campaign_id: int) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"id": campaign_id})
    return request_json("GET", f"{ADVERT_API}/adv/v1/budget?{qs}", token)


def get_stats(token: str, ids: list[int], day: str) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({
        "ids": ",".join(map(str, ids)),
        "beginDate": day,
        "endDate": day,
    })
    payload = request_json("GET", f"{ADVERT_API}/adv/v3/fullstats?{qs}", token)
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
    payload = request_json("GET", f"{STATISTICS_API}/api/v1/supplier/stocks?{qs}", token)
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
    "request_json",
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
