"""Campaign service helpers."""

from typing import Any

from wb.core.wb_api_client import get_adverts


def configured_campaigns(config: dict[str, Any], enabled_only: bool = False) -> list[dict[str, Any]]:
    campaigns = list(config.get("campaigns", []))
    if enabled_only:
        campaigns = [item for item in campaigns if item.get("enabled", True)]
    return campaigns


def validate_campaign_exists(token: str, campaign_id: int) -> dict[str, Any]:
    advert = get_adverts(token, [campaign_id]).get(campaign_id)
    if not advert:
        raise ValueError(f"API did not find campaign {campaign_id}")
    return advert


def campaign_name(advert: dict[str, Any], fallback: str = "") -> str:
    return str((advert.get("settings") or {}).get("name") or fallback)


__all__ = ["configured_campaigns", "validate_campaign_exists", "campaign_name"]
