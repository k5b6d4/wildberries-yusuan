"""Bid write operations and verification helpers.

UI/API code must not call these directly. Future live writes should route
through `wb.actions` after the action/audit layer is implemented.
"""

from datetime import datetime
import json
import sqlite3
import time
from typing import Any

from wb.bids.bid_api import get_adverts, get_keyword_bids
from wb.bids.bid_models import (
    CampaignContext,
    KeywordPlan,
    RECOMMENDATION_RULE_NAME,
    RecommendationPlan,
    SEARCH_RULE_NAME,
    rub_from_kopecks,
)
from wb.core.wb_api_client import ADVERT_API, request_json
from wb.storage.bid_sqlite_store import log_bid_action


def set_keyword_bids(
    token: str,
    campaign_id: int,
    nm_id: int,
    plans: list[KeywordPlan],
    write_delay_seconds: float = 5,
) -> dict[str, Any]:
    result = {"success": [], "failed": []}
    changes = [plan for plan in plans if plan.decision == "change" and plan.target_bid is not None]
    for index, plan in enumerate(changes):
        body = {
            "bids": [
                {
                    "advert_id": campaign_id,
                    "nm_id": nm_id,
                    "norm_query": plan.keyword,
                    "bid": int(plan.target_bid),
                }
            ]
        }
        payload = request_json("POST", f"{ADVERT_API}/adv/v0/normquery/bids", token, body)
        result["success"].extend(payload.get("success") or [])
        result["failed"].extend(payload.get("failed") or [])
        if index < len(changes) - 1 and write_delay_seconds > 0:
            time.sleep(write_delay_seconds)
    return result


def set_recommendation_bid(token: str, plan: RecommendationPlan) -> dict[str, Any]:
    body = {
        "bids": [
            {
                "advert_id": plan.campaign_id,
                "nm_bids": [
                    {
                        "nm_id": plan.nm_id,
                        "bid_kopecks": int(plan.target_bid or 0) * 100,
                        "placement": "recommendations",
                    }
                ],
            }
        ]
    }
    return request_json("PATCH", f"{ADVERT_API}/api/advert/v1/bids", token, body)


def verify_keyword_bids(
    token: str,
    campaign_id: int,
    nm_id: int,
    plans: list[KeywordPlan],
    delays: list[int],
) -> dict[str, int | None]:
    expected = {plan.keyword: int(plan.target_bid) for plan in plans if plan.decision == "change" and plan.target_bid is not None}
    if not expected:
        return {}
    actual: dict[str, int | None] = {}
    for index, delay in enumerate(delays or [10]):
        if index > 0 or delay > 0:
            time.sleep(delay)
        bids = get_keyword_bids(token, campaign_id, nm_id)
        actual = {
            keyword: int(bids[keyword]["bid"]) if keyword in bids and bids[keyword].get("bid") is not None else None
            for keyword in expected
        }
        if all(actual.get(keyword) == target for keyword, target in expected.items()):
            break
    return actual


def verify_recommendation_bid(token: str, plan: RecommendationPlan, delays: list[int]) -> float | None:
    if plan.target_bid is None:
        return None
    actual: float | None = None
    for index, delay in enumerate(delays or [10]):
        if index > 0 or delay > 0:
            time.sleep(delay)
        adverts = get_adverts(token, [plan.campaign_id])
        advert = adverts.get(plan.campaign_id) or {}
        for nm in advert.get("nm_settings") or []:
            if int(nm.get("nm_id") or 0) == plan.nm_id:
                actual = rub_from_kopecks((nm.get("bids_kopecks") or {}).get("recommendations"))
                break
        if actual == plan.target_bid:
            break
    return actual


def apply_keyword_plans(
    db: sqlite3.Connection,
    token: str,
    ctx: CampaignContext,
    plans: list[KeywordPlan],
    rules: dict[str, Any],
    now: datetime,
    day: str,
) -> None:
    changes = [plan for plan in plans if plan.decision == "change" and plan.target_bid is not None]
    if not changes:
        return
    response = set_keyword_bids(
        token,
        ctx.campaign_id,
        ctx.nm_id,
        changes,
        float(rules["keyword_write_delay_seconds"]),
    )
    success_keywords = {item.get("norm_query") for item in response.get("success") or []}
    failed_by_keyword = {item.get("norm_query"): item for item in response.get("failed") or []}
    verified = verify_keyword_bids(token, ctx.campaign_id, ctx.nm_id, changes, [int(x) for x in rules["verify_delays_seconds"]])
    for plan in changes:
        api_success = plan.keyword in success_keywords
        actual_bid = verified.get(plan.keyword)
        success = api_success and actual_bid == plan.target_bid
        message = {
            "api_response": "success" if api_success else failed_by_keyword.get(plan.keyword),
            "verified_bid": actual_bid,
            "reason": plan.reason,
            "score": plan.score,
            "grade": plan.grade,
            "r50": plan.r50,
            "r61": plan.r61,
            "r76": plan.r76,
        }
        log_bid_action(
            db,
            {
                "action_date": day,
                "checked_at": now.isoformat(timespec="seconds"),
                "rule_name": SEARCH_RULE_NAME,
                "campaign_id": plan.campaign_id,
                "campaign_name": plan.campaign_name,
                "nm_id": plan.nm_id,
                "placement": "search",
                "norm_query": plan.keyword,
                "action": "set_keyword_bid",
                "previous_bid": plan.current_bid,
                "new_bid": plan.target_bid,
                "delta": plan.delta,
                "dry_run": "false",
                "success": str(success).lower(),
                "message": json.dumps(message, ensure_ascii=False),
            },
        )


def apply_recommendation_plan(
    db: sqlite3.Connection,
    token: str,
    plan: RecommendationPlan,
    rules: dict[str, Any],
    now: datetime,
    day: str,
) -> None:
    if plan.decision != "change" or plan.target_bid is None:
        return
    try:
        response = set_recommendation_bid(token, plan)
        actual_bid = verify_recommendation_bid(token, plan, [int(x) for x in rules["verify_delays_seconds"]])
        success = actual_bid == plan.target_bid
        message = {
            "api_response": response,
            "verified_bid": actual_bid,
            "reason": plan.reason,
            "stats": plan.stats,
        }
    except Exception as exc:
        success = False
        message = {"error": str(exc), "reason": plan.reason}
    log_bid_action(
        db,
        {
            "action_date": day,
            "checked_at": now.isoformat(timespec="seconds"),
            "rule_name": RECOMMENDATION_RULE_NAME,
            "campaign_id": plan.campaign_id,
            "campaign_name": plan.campaign_name,
            "nm_id": plan.nm_id,
            "placement": "recommendations",
            "norm_query": "",
            "action": "set_recommendation_bid",
            "previous_bid": plan.current_bid,
            "new_bid": plan.target_bid,
            "delta": plan.delta,
            "dry_run": "false",
            "success": str(success).lower(),
            "message": json.dumps(message, ensure_ascii=False),
        },
    )


legacy_apply_keyword_plans = apply_keyword_plans
legacy_apply_recommendation_plan = apply_recommendation_plan
legacy_set_keyword_bids = set_keyword_bids
legacy_set_recommendation_bid = set_recommendation_bid
legacy_verify_keyword_bids = verify_keyword_bids
legacy_verify_recommendation_bid = verify_recommendation_bid

__all__ = [
    "set_keyword_bids",
    "set_recommendation_bid",
    "verify_keyword_bids",
    "verify_recommendation_bid",
    "apply_keyword_plans",
    "apply_recommendation_plan",
    "legacy_apply_keyword_plans",
    "legacy_apply_recommendation_plan",
    "legacy_set_keyword_bids",
    "legacy_set_recommendation_bid",
    "legacy_verify_keyword_bids",
    "legacy_verify_recommendation_bid",
]
