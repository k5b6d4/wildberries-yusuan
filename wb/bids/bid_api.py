"""WB API helpers for bid automation."""

from datetime import datetime
from typing import Any
import urllib.parse

from wb.bids.bid_models import CampaignContext, rub_from_kopecks, selected_campaigns
from wb.core.wb_api_client import ADVERT_API, request_json


def get_adverts(token: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({"ids": ",".join(map(str, ids))})
    payload = request_json("GET", f"{ADVERT_API}/api/advert/v2/adverts?{qs}", token)
    adverts = payload.get("adverts", []) if isinstance(payload, dict) else payload
    return {int(item["id"]): item for item in adverts or []}


def campaign_contexts(config: dict[str, Any], token: str, selected_ids: set[int]) -> list[CampaignContext]:
    campaign_configs = selected_campaigns(config, selected_ids)
    ids = [int(item["id"]) for item in campaign_configs]
    if not ids:
        return []
    adverts = get_adverts(token, ids)
    contexts: list[CampaignContext] = []
    for item in campaign_configs:
        campaign_id = int(item["id"])
        advert = adverts.get(campaign_id)
        if not advert:
            continue
        settings = advert.get("settings") or {}
        if advert.get("bid_type") != "manual" or settings.get("payment_type") != "cpm":
            continue
        for nm in advert.get("nm_settings") or []:
            nm_id = nm.get("nm_id")
            if not nm_id:
                continue
            bids = nm.get("bids_kopecks") or {}
            contexts.append(
                CampaignContext(
                    campaign_id=campaign_id,
                    configured_name=item.get("name", str(campaign_id)),
                    api_name=settings.get("name", ""),
                    advert=advert,
                    nm_id=int(nm_id),
                    status=advert.get("status"),
                    search_bid=rub_from_kopecks(bids.get("search")),
                    recommendation_bid=rub_from_kopecks(bids.get("recommendations")),
                )
            )
    return contexts


def get_normquery_list(token: str, campaign_id: int, nm_id: int) -> tuple[set[str], set[str]]:
    payload = request_json(
        "POST",
        f"{ADVERT_API}/adv/v0/normquery/list",
        token,
        {"items": [{"advertId": campaign_id, "nmId": nm_id}]},
    )
    item = (payload.get("items") or [{}])[0] if isinstance(payload, dict) else {}
    norm_queries = item.get("normQueries") or {}
    return set(norm_queries.get("active") or []), set(norm_queries.get("excluded") or [])


def get_keyword_bids(token: str, campaign_id: int, nm_id: int) -> dict[str, dict[str, Any]]:
    payload = request_json(
        "POST",
        f"{ADVERT_API}/adv/v0/normquery/get-bids",
        token,
        {"items": [{"advert_id": campaign_id, "nm_id": nm_id}]},
    )
    return {item.get("norm_query"): item for item in (payload.get("bids") or []) if item.get("norm_query")}


def get_keyword_minus(token: str, campaign_id: int, nm_id: int) -> set[str]:
    payload = request_json(
        "POST",
        f"{ADVERT_API}/adv/v0/normquery/get-minus",
        token,
        {"items": [{"advert_id": campaign_id, "nm_id": nm_id}]},
    )
    items = (payload.get("items") or []) if isinstance(payload, dict) else []
    if not items:
        return set()
    return set(items[0].get("norm_queries") or [])


def get_bid_recommendations(token: str, campaign_id: int, nm_id: int) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"advertId": campaign_id, "nmId": nm_id})
    payload = request_json("GET", f"{ADVERT_API}/api/advert/v0/bids/recommendations?{qs}", token)
    base = payload.get("base") or {}
    norm_queries = {
        item.get("normQuery"): item
        for item in payload.get("normQueries") or []
        if item.get("normQuery")
    }
    return {"base": base, "norm_queries": norm_queries}


def collect_keyword_stats(
    token: str,
    campaign_id: int,
    nm_id: int,
    active_keywords: set[str],
    start: datetime,
    end: datetime,
) -> dict[str, dict[str, float]]:
    payload = request_json(
        "POST",
        f"{ADVERT_API}/adv/v1/normquery/stats",
        token,
        {
            "from": start.strftime("%Y-%m-%d"),
            "to": end.strftime("%Y-%m-%d"),
            "items": [{"advertId": campaign_id, "nmId": nm_id}],
        },
    )
    result = {
        keyword: {"views": 0, "clicks": 0, "atbs": 0, "orders": 0, "shks": 0, "spend": 0.0}
        for keyword in active_keywords
    }
    daily_stats = ((payload.get("items") or [{}])[0].get("dailyStats") or []) if isinstance(payload, dict) else []
    for row in daily_stats:
        stat = row.get("stat") or {}
        keyword = stat.get("normQuery")
        if keyword not in active_keywords:
            continue
        agg = result[keyword]
        agg["views"] += int(stat.get("views") or 0)
        agg["clicks"] += int(stat.get("clicks") or 0)
        agg["atbs"] += int(stat.get("atbs") or 0)
        agg["orders"] += int(stat.get("orders") or 0)
        agg["shks"] += int(stat.get("shks") or 0)
        agg["spend"] += float(stat.get("spend") or 0)
    return result


def campaign_stats_summary(token: str, campaign_id: int, start: datetime, end: datetime) -> dict[str, Any]:
    qs = urllib.parse.urlencode({
        "ids": str(campaign_id),
        "beginDate": start.strftime("%Y-%m-%d"),
        "endDate": end.strftime("%Y-%m-%d"),
    })
    payload = request_json("GET", f"{ADVERT_API}/adv/v3/fullstats?{qs}", token)
    if isinstance(payload, list):
        item = payload[0] if payload else {}
    elif isinstance(payload, dict):
        adverts = payload.get("adverts") or payload.get("data") or []
        item = adverts[0] if adverts else payload
    else:
        item = {}
    return {
        "views": int(item.get("views") or 0),
        "clicks": int(item.get("clicks") or 0),
        "atbs": int(item.get("atbs") or 0),
        "orders": int(item.get("orders") or 0),
        "shks": int(item.get("shks") or 0),
        "spend": float(item.get("sum") or item.get("spend") or 0),
        "source": "campaign_fullstats_not_placement_split",
    }


__all__ = [
    "get_adverts",
    "campaign_contexts",
    "get_normquery_list",
    "get_keyword_bids",
    "get_keyword_minus",
    "get_bid_recommendations",
    "collect_keyword_stats",
    "campaign_stats_summary",
]
