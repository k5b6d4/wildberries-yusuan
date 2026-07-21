"""Budget write operations and verification helpers.

UI/API code must not call these directly. Future live writes should route
through `wb.actions` after the action/audit layer is implemented.
"""

from datetime import datetime
from pathlib import Path
import time
from typing import Any
import urllib.parse
from zoneinfo import ZoneInfo

from wb.core.api_write_intent import WriteVerificationRequired, make_write_intent
from wb.budget.budget_models import STATUS_ACTIVE
from wb.core.runtime import write_heartbeat
from wb.core.wb_api_client import ADVERT_API, get_adverts, get_budget, request_json


def start_campaign(token: str, campaign_id: int, execution_key: str = "") -> dict[str, Any] | None:
    qs = urllib.parse.urlencode({"id": campaign_id})
    intent = make_write_intent(
        "campaign_start",
        execution_key=execution_key or f"{campaign_id}:{datetime.now().isoformat(timespec='seconds')}",
        campaign_id=campaign_id,
    )
    try:
        return request_json("GET", f"{ADVERT_API}/adv/v0/start?{qs}", token, write_intent=intent)
    except WriteVerificationRequired as exc:
        return {"_dispatcher_ambiguous_request_id": exc.request_id}


def topup_campaign(token: str, campaign_id: int, amount: int, execution_key: str = "") -> dict[str, Any]:
    qs = urllib.parse.urlencode({"id": campaign_id})
    body = {"sum": amount, "type": 1, "return": True}
    intent = make_write_intent(
        "budget_topup",
        execution_key=execution_key or f"{campaign_id}:{amount}:{datetime.now().isoformat(timespec='seconds')}",
        campaign_id=campaign_id,
        target_value=str(amount),
    )
    try:
        return request_json("POST", f"{ADVERT_API}/adv/v1/budget/deposit?{qs}", token, body, write_intent=intent)
    except WriteVerificationRequired as exc:
        return {"_dispatcher_ambiguous_request_id": exc.request_id}


def wait_for_budget_increase(
    token: str,
    campaign_id: int,
    before_total: float,
    timeout_seconds: int,
    interval_seconds: int,
    root: Path,
    timezone: ZoneInfo,
) -> tuple[bool, float | None]:
    deadline = time.monotonic() + timeout_seconds
    last_total: float | None = None
    while time.monotonic() <= deadline:
        budget = get_budget(token, campaign_id)
        last_total = budget.get("total") if isinstance(budget, dict) else None
        if isinstance(last_total, (int, float)) and last_total > before_total:
            return True, float(last_total)
        write_heartbeat(root, datetime.now(timezone))
        time.sleep(interval_seconds)
    return False, last_total


def verify_campaign_active(
    token: str,
    campaign_id: int,
    attempts: int,
    interval_seconds: int,
    root: Path,
    timezone: ZoneInfo,
) -> tuple[bool, int | None, float | None, list[dict[str, Any]]]:
    checks: list[dict[str, Any]] = []
    last_status: int | None = None
    last_total: float | None = None
    attempts = max(1, attempts)
    for attempt in range(1, attempts + 1):
        adverts = get_adverts(token, [campaign_id])
        budget = get_budget(token, campaign_id)
        last_status = adverts.get(campaign_id, {}).get("status")
        budget_total = budget.get("total") if isinstance(budget, dict) else None
        last_total = float(budget_total) if isinstance(budget_total, (int, float)) else None
        checks.append({"attempt": attempt, "status": last_status, "budget_total": last_total})
        if last_status == STATUS_ACTIVE:
            return True, last_status, last_total, checks
        write_heartbeat(root, datetime.now(timezone))
        if attempt < attempts:
            time.sleep(interval_seconds)
    return False, last_status, last_total, checks


legacy_start_campaign = start_campaign
legacy_topup_campaign = topup_campaign
legacy_verify_campaign_active = verify_campaign_active
legacy_wait_for_budget_increase = wait_for_budget_increase

__all__ = [
    "start_campaign",
    "topup_campaign",
    "verify_campaign_active",
    "wait_for_budget_increase",
    "legacy_start_campaign",
    "legacy_topup_campaign",
    "legacy_verify_campaign_active",
    "legacy_wait_for_budget_increase",
]
