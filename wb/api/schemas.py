"""API data schemas for future web and external clients."""

from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class ApiResponse:
    ok: bool
    data: dict[str, Any] | list[Any] | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ApiContext:
    root: str
    config_path: str
    db_path: str


@dataclass
class ActionRequestPayload:
    action_type: str
    source: str
    requested_by: str
    campaign_id: int | None = None
    nm_id: int | None = None
    placement: str = ""
    norm_query: str = ""
    requested_value_json: dict[str, Any] | None = None
    reason: str = ""
    rule_name: str = ""
    dry_run: bool = True


def success(data: dict[str, Any] | list[Any] | None = None) -> dict[str, Any]:
    return ApiResponse(True, data=data).to_dict()


def failure(error: str) -> dict[str, Any]:
    return ApiResponse(False, error=error).to_dict()


__all__ = [
    "ApiResponse",
    "ApiContext",
    "ActionRequestPayload",
    "success",
    "failure",
]
