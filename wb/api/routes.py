"""Future API route handlers.

These are pure handler helpers, not an enabled HTTP server. Write-like requests
only enqueue audit/action requests; they do not execute live WB writes.
"""

from pathlib import Path
import sqlite3
from typing import Any

from wb.actions.action_queue import enqueue_action_request
from wb.actions.audit_log import ActionRequest
from wb.api.schemas import ActionRequestPayload, failure, success
from wb.core.config_loader import load_config
from wb.core.config_schema import ConfigValidationError, validate_config
from wb.services.config_service import campaign_ids


def get_config(config_path: str | Path) -> dict[str, Any]:
    try:
        config = load_config(Path(config_path))
        validate_config(config)
        return success({"config": config})
    except (OSError, ConfigValidationError, ValueError) as exc:
        return failure(str(exc))


def list_campaigns(config_path: str | Path, enabled_only: bool = False) -> dict[str, Any]:
    try:
        config = validate_config(load_config(Path(config_path)))
        return success({"campaign_ids": campaign_ids(config, enabled_only=enabled_only)})
    except (OSError, ConfigValidationError, ValueError) as exc:
        return failure(str(exc))


def create_action_request(db: sqlite3.Connection, payload: ActionRequestPayload) -> dict[str, Any]:
    try:
        request_id = enqueue_action_request(
            db,
            ActionRequest(
                action_type=payload.action_type,
                source=payload.source,
                requested_by=payload.requested_by,
                campaign_id=payload.campaign_id,
                nm_id=payload.nm_id,
                placement=payload.placement,
                norm_query=payload.norm_query,
                requested_value_json=payload.requested_value_json,
                reason=payload.reason,
                rule_name=payload.rule_name,
                dry_run=payload.dry_run,
                requires_approval=True,
                approval_status="pending",
            ),
        )
        return success({"action_request_id": request_id, "status": "queued"})
    except Exception as exc:
        return failure(str(exc))


ROUTES = {
    "GET /config": get_config,
    "GET /campaigns": list_campaigns,
    "POST /actions": create_action_request,
}


__all__ = ["ROUTES", "get_config", "list_campaigns", "create_action_request"]
