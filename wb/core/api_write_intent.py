"""Credential-free idempotency metadata for WB write operations."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any


@dataclass(frozen=True)
class WriteIntent:
    action_type: str
    idempotency_key: str
    campaign_id: int | None = None
    nm_id: int | None = None
    placement: str = ""
    norm_query: str = ""
    target_value: str = ""

    def as_wire(self) -> dict[str, Any]:
        return {
            "action_type": self.action_type,
            "idempotency_key": self.idempotency_key,
            "campaign_id": self.campaign_id,
            "nm_id": self.nm_id,
            "placement": self.placement,
            "norm_query": self.norm_query,
            "target_value": self.target_value,
        }


class WriteVerificationRequired(RuntimeError):
    """The write may have reached WB; callers must read back before retrying."""

    def __init__(self, request_id: str, message: str = "WB write outcome requires verification") -> None:
        super().__init__(message)
        self.request_id = request_id


def make_write_intent(
    action_type: str,
    *,
    execution_key: str,
    campaign_id: int | None = None,
    nm_id: int | None = None,
    placement: str = "",
    norm_query: str = "",
    target_value: str = "",
) -> WriteIntent:
    """Create a deterministic, non-secret idempotency key for one action attempt."""

    payload = {
        "action_type": action_type,
        "execution_key": execution_key,
        "campaign_id": campaign_id,
        "nm_id": nm_id,
        "placement": placement,
        "norm_query": norm_query,
        "target_value": target_value,
    }
    fingerprint = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return WriteIntent(
        action_type=action_type,
        idempotency_key=f"{action_type}:{fingerprint}",
        campaign_id=campaign_id,
        nm_id=nm_id,
        placement=placement,
        norm_query=norm_query,
        target_value=target_value,
    )


__all__ = ["WriteIntent", "WriteVerificationRequired", "make_write_intent"]
