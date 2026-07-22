"""Bid write operations and verification helpers.

UI/API code must not call these directly. Future live writes should route
through `wb.actions` after the action/audit layer is implemented.
"""

from datetime import datetime
import json
import sqlite3
import time
from typing import Any

from wb.core.api_write_intent import WriteVerificationRequired, make_write_intent
from wb.bids.bid_api import get_adverts, get_keyword_bids, get_keyword_minus, get_normquery_list
from wb.bids.bid_models import (
    CampaignContext,
    KeywordPlan,
    RECOMMENDATION_RULE_NAME,
    RecommendationPlan,
    SEARCH_RULE_NAME,
    rub_from_kopecks,
)
from wb.bids.recommendation_observation import start_observation_after_write
from wb.core.wb_api_client import ADVERT_API, request_json, resolve_write_verification
from wb.storage.bid_sqlite_store import (
    get_keyword_experiment,
    keyword_experiment_locks,
    log_bid_action,
    log_bid_check,
    normalize_keyword,
)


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
        try:
            intent = make_write_intent(
                "set_keyword_bid",
                execution_key=f"{datetime.now().date().isoformat()}:{campaign_id}:{nm_id}:{plan.keyword}:{plan.target_bid}",
                campaign_id=campaign_id,
                nm_id=nm_id,
                placement="search",
                norm_query=plan.keyword,
                target_value=str(plan.target_bid),
            )
            payload = request_json("POST", f"{ADVERT_API}/adv/v0/normquery/bids", token, body, write_intent=intent)
            if not isinstance(payload, dict):
                raise TypeError(f"unexpected keyword bid response: {type(payload).__name__}")
            result["success"].extend(payload.get("success") or [])
            result["failed"].extend(payload.get("failed") or [])
        except WriteVerificationRequired as exc:
            result["failed"].append({"norm_query": plan.keyword, "dispatcher_request_id": exc.request_id, "error": str(exc)})
        except Exception as exc:
            result["failed"].append({"norm_query": plan.keyword, "error": str(exc)})
        if index < len(changes) - 1 and write_delay_seconds > 0:
            time.sleep(write_delay_seconds)
    return result


def set_experiment_keyword_bid(
    token: str,
    test_id: str,
    plan: KeywordPlan,
) -> dict[str, Any]:
    """Submit exactly one test-id-bound search-keyword bid request.

    This is intentionally separate from the normal batch writer: the write
    intent and dispatcher idempotency key carry the experiment id, and the
    caller must have passed :func:`validate_experiment_keyword_write_lock`.
    """

    if not test_id.strip():
        raise PermissionError("an explicit test_id is required for an experiment keyword write")
    if plan.decision != "change" or plan.target_bid is None:
        raise ValueError("an experiment keyword write requires a concrete change plan")
    body = {
        "bids": [
            {
                "advert_id": plan.campaign_id,
                "nm_id": plan.nm_id,
                "norm_query": plan.keyword,
                "bid": int(plan.target_bid),
            }
        ]
    }
    intent = make_write_intent(
        "set_experiment_keyword_bid",
        execution_key=(
            f"{test_id.strip()}:{plan.campaign_id}:{plan.nm_id}:"
            f"{plan.keyword}:{int(plan.target_bid)}"
        ),
        campaign_id=plan.campaign_id,
        nm_id=plan.nm_id,
        placement="search",
        norm_query=plan.keyword,
        target_value=str(int(plan.target_bid)),
    )
    try:
        payload = request_json(
            "POST",
            f"{ADVERT_API}/adv/v0/normquery/bids",
            token,
            body,
            write_intent=intent,
        )
        if not isinstance(payload, dict):
            raise TypeError(f"unexpected keyword bid response: {type(payload).__name__}")
        return {
            "success": list(payload.get("success") or []),
            "failed": list(payload.get("failed") or []),
        }
    except WriteVerificationRequired as exc:
        return {
            "success": [],
            "failed": [
                {
                    "norm_query": plan.keyword,
                    "dispatcher_request_id": exc.request_id,
                    "error": str(exc),
                }
            ],
        }
    except Exception as exc:
        return {"success": [], "failed": [{"norm_query": plan.keyword, "error": str(exc)}]}


def validate_experiment_keyword_write_lock(
    db: sqlite3.Connection,
    test_id: str,
    campaign_id: int,
    nm_id: int,
    keyword: str,
    now: datetime,
) -> dict[str, Any]:
    """Second-check an explicit active experiment lock before any test write.

    Normal `--apply` never calls this path: it is blocked by
    :func:`apply_keyword_plans` when an experiment lock exists. Any future
    experiment-specific write must provide the matching `test_id` and pass this
    local check immediately before it calls a WB write helper.
    """

    if not test_id.strip():
        raise PermissionError("an explicit test_id is required for an experiment keyword write")
    experiment = get_keyword_experiment(db, test_id)
    if experiment["status"] != "active":
        raise PermissionError("only an active experiment may submit an experiment keyword write")
    if (
        int(experiment["campaign_id"]) != int(campaign_id)
        or int(experiment["nm_id"]) != int(nm_id)
        or str(experiment["normalized_keyword"]) != normalize_keyword(keyword)
    ):
        raise PermissionError("test_id does not match the requested exact keyword scope")
    lock = keyword_experiment_locks(db, campaign_id, nm_id, now).get(normalize_keyword(keyword))
    if lock is None or str(lock["test_id"]) != test_id.strip() or lock["status"] != "active":
        raise PermissionError("active experiment lock was not present at write time")
    return experiment


def apply_experiment_keyword_bid(
    db: sqlite3.Connection,
    token: str,
    test_id: str,
    plan: KeywordPlan,
    now: datetime,
    write_delay_seconds: float = 0,
) -> dict[str, Any]:
    """Submit through the formal test-id-bound experiment write path only."""

    if plan.decision != "change" or plan.target_bid is None:
        raise ValueError("an experiment keyword write requires a concrete change plan")
    validate_experiment_keyword_write_lock(
        db,
        test_id,
        plan.campaign_id,
        plan.nm_id,
        plan.keyword,
        now,
    )
    if write_delay_seconds:
        time.sleep(write_delay_seconds)
    return set_experiment_keyword_bid(token, test_id, plan)


def set_keyword_minus(token: str, campaign_id: int, nm_id: int, keywords: list[str]) -> dict[str, Any]:
    current_minus = get_keyword_minus(token, campaign_id, nm_id)
    requested = {keyword for keyword in keywords if keyword}
    merged = sorted(current_minus | requested)
    body = {
        "advert_id": campaign_id,
        "nm_id": nm_id,
        "norm_queries": merged,
    }
    intent = make_write_intent(
        "set_keyword_minus",
        execution_key=f"{datetime.now().date().isoformat()}:{campaign_id}:{nm_id}:{'|'.join(merged)}",
        campaign_id=campaign_id,
        nm_id=nm_id,
        placement="search",
        target_value="|".join(merged),
    )
    try:
        response = request_json("POST", f"{ADVERT_API}/adv/v0/normquery/set-minus", token, body, write_intent=intent)
    except WriteVerificationRequired as exc:
        response = {"_dispatcher_ambiguous_request_id": exc.request_id}
    return {
        "api_response": response,
        "previous_minus_count": len(current_minus),
        "submitted_minus_count": len(merged),
        "added": sorted(requested - current_minus),
    }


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
    intent = make_write_intent(
        "set_recommendation_bid",
        execution_key=f"{datetime.now().date().isoformat()}:{plan.campaign_id}:{plan.nm_id}:{plan.target_bid}",
        campaign_id=plan.campaign_id,
        nm_id=plan.nm_id,
        placement="recommendations",
        target_value=str(plan.target_bid),
    )
    try:
        return request_json("PATCH", f"{ADVERT_API}/api/advert/v1/bids", token, body, write_intent=intent)
    except WriteVerificationRequired as exc:
        return {"_dispatcher_ambiguous_request_id": exc.request_id}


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


def verify_keyword_disabled(
    token: str,
    campaign_id: int,
    nm_id: int,
    keywords: list[str],
    delays: list[int],
) -> dict[str, dict[str, bool]]:
    expected = {keyword for keyword in keywords if keyword}
    if not expected:
        return {}
    states: dict[str, dict[str, bool]] = {}
    for index, delay in enumerate(delays or [10]):
        if index > 0 or delay > 0:
            time.sleep(delay)
        minus = get_keyword_minus(token, campaign_id, nm_id)
        active, excluded = get_normquery_list(token, campaign_id, nm_id)
        states = {
            keyword: {
                "in_minus": keyword in minus,
                "active": keyword in active,
                "excluded": keyword in excluded,
            }
            for keyword in expected
        }
        if all(state["in_minus"] for state in states.values()):
            break
    return states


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
    # A second lookup closes the gap between planning and a real WB write.
    locks = keyword_experiment_locks(db, ctx.campaign_id, ctx.nm_id, now)
    blocked = [plan for plan in plans if normalize_keyword(plan.keyword) in locks and plan.decision in {"change", "disable"}]
    for plan in blocked:
        experiment = locks[normalize_keyword(plan.keyword)]
        plan.decision = "hold"
        plan.reason += f"|keyword_experiment_lock:{experiment['test_id']}:{experiment['status']}"
        plan.stats["experiment_lock"] = {
            "test_id": experiment["test_id"],
            "status": experiment["status"],
            "started_at": experiment["started_at"],
            "expires_at": experiment["expires_at"],
        }
        log_bid_check(
            db,
            {
                "checked_at": now.isoformat(timespec="seconds"),
                "date": day,
                "rule_name": SEARCH_RULE_NAME,
                "campaign_id": plan.campaign_id,
                "campaign_name": plan.campaign_name,
                "nm_id": plan.nm_id,
                "placement": "search",
                "norm_query": plan.keyword,
                "state": plan.state,
                "current_bid": plan.current_bid,
                "target_bid": plan.target_bid,
                "delta": plan.delta,
                "score": plan.score,
                "grade": plan.grade,
                "decision": "hold",
                "reason": plan.reason,
                "r50": plan.r50,
                "r61": plan.r61,
                "r76": plan.r76,
                "search_competitive": plan.search_competitive,
                "search_leader": plan.search_leader,
                "search_top2": plan.search_top2,
                "stats_json": json.dumps(plan.stats, ensure_ascii=False),
                "dry_run": "false",
            },
        )
    if blocked:
        print(f"{ctx.campaign_id}/{ctx.nm_id}: held {len(blocked)} keyword writes due to experiment locks")
    changes = [plan for plan in plans if plan.decision == "change" and plan.target_bid is not None]
    disables = [plan for plan in plans if plan.decision == "disable"]
    if changes:
        response = set_keyword_bids(
            token,
            ctx.campaign_id,
            ctx.nm_id,
            changes,
            float(rules["keyword_write_delay_seconds"]),
        )
        success_keywords = {item.get("norm_query") for item in response.get("success") or []}
        failed_by_keyword = {item.get("norm_query"): item for item in response.get("failed") or []}
        verification_error = ""
        try:
            verified = verify_keyword_bids(token, ctx.campaign_id, ctx.nm_id, changes, [int(x) for x in rules["verify_delays_seconds"]])
        except Exception as exc:
            verified = {}
            verification_error = str(exc)
        for plan in changes:
            api_success = plan.keyword in success_keywords
            actual_bid = verified.get(plan.keyword)
            success = actual_bid == plan.target_bid
            dispatcher_request_id = str((failed_by_keyword.get(plan.keyword) or {}).get("dispatcher_request_id") or "")
            if dispatcher_request_id:
                resolve_write_verification(
                    dispatcher_request_id,
                    success,
                    {"keyword": plan.keyword, "verified_bid": actual_bid, "target_bid": plan.target_bid},
                )
            message = {
                "api_response": "success" if api_success else failed_by_keyword.get(plan.keyword),
                "verified_bid": actual_bid,
                "verification_error": verification_error,
                "reason": plan.reason,
                "score": plan.score,
                "grade": plan.grade,
                "target_band": plan.stats.get("target_band"),
                "bid_effect": plan.stats.get("bid_effect"),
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
    if disables:
        disable_keywords = [plan.keyword for plan in disables]
        try:
            response = set_keyword_minus(token, ctx.campaign_id, ctx.nm_id, disable_keywords)
            verified = verify_keyword_disabled(token, ctx.campaign_id, ctx.nm_id, disable_keywords, [int(x) for x in rules["verify_delays_seconds"]])
        except Exception as exc:
            response = {"error": str(exc)}
            verified = {}
        dispatcher_request_id = str((response or {}).get("_dispatcher_ambiguous_request_id") or "")
        if dispatcher_request_id:
            resolve_write_verification(
                dispatcher_request_id,
                all(bool((verified.get(keyword) or {}).get("in_minus")) for keyword in disable_keywords),
                {"keywords": disable_keywords, "verified": verified},
            )
        for plan in disables:
            state = verified.get(plan.keyword) or {}
            success = bool(state.get("in_minus"))
            message = {
                "api_response": response,
                "verified_state": state,
                "reason": plan.reason,
                "score": plan.score,
                "grade": plan.grade,
                "target_band": plan.stats.get("target_band"),
                "bid_effect": plan.stats.get("bid_effect"),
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
                    "action": "disable_keyword",
                    "previous_bid": plan.current_bid,
                    "new_bid": None,
                    "delta": None,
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
        dispatcher_request_id = str((response or {}).get("_dispatcher_ambiguous_request_id") or "")
        if dispatcher_request_id:
            resolve_write_verification(
                dispatcher_request_id,
                success,
                {"verified_bid": actual_bid, "target_bid": plan.target_bid},
            )
        message = {
            "api_response": response,
            "verified_bid": actual_bid,
            "reason": plan.reason,
            "stats": plan.stats,
        }
    except Exception as exc:
        success = False
        message = {"error": str(exc), "reason": plan.reason}
    action_id = log_bid_action(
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
    if success and bool(rules.get("recommendation_observation_enabled", False)):
        start_observation_after_write(
            db,
            action_id=action_id,
            plan=plan,
            rules=rules,
            now=now,
        )


__all__ = [
    "set_keyword_bids",
    "set_experiment_keyword_bid",
    "validate_experiment_keyword_write_lock",
    "apply_experiment_keyword_bid",
    "set_keyword_minus",
    "set_recommendation_bid",
    "verify_keyword_bids",
    "verify_keyword_disabled",
    "verify_recommendation_bid",
    "apply_keyword_plans",
    "apply_recommendation_plan",
]
