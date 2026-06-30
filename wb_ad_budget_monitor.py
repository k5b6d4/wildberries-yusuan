"""Backward-compatible entrypoint for the WB ad budget monitor.

The implementation now lives under `wb/` as part of the staged architecture
refactor. This root file remains the stable command used by existing scripts.
"""

from wb.budget.budget_actions import (
    start_campaign,
    topup_campaign,
    verify_campaign_active,
    wait_for_budget_increase,
)
from wb.budget.budget_models import Decision, STATUS_ACTIVE, STATUS_PAUSED
from wb.budget.budget_monitor import check_once, main
from wb.budget.budget_rules import (
    campaign_ids,
    campaign_stock_context,
    cap_allows,
    decide,
    duplicate_model_policy,
    enabled_campaigns,
    model_key_for_campaign,
    recent_action_exists,
    stat_spend,
)
from wb.core.config_loader import load_config
from wb.core.process_lock import SingleInstanceLock
from wb.core.runtime import write_heartbeat
from wb.core.security import load_dotenv
from wb.core.wb_api_client import (
    ADVERT_API,
    STATISTICS_API,
    ApiError,
    get_adverts,
    get_budget,
    get_stats,
    get_stock_by_nm,
    request_json,
)
from wb.storage.csv_exporter import (
    CSV_FORMULA_PREFIXES,
    append_csv,
    csv_safe_row,
    csv_safe_value,
    upsert_csv,
)
from wb.storage.sqlite_store import (
    ACTION_FIELDS,
    CHECK_FIELDS,
    daily_topup_usage,
    init_db,
    log_action,
    log_check,
    log_system_event,
    recent_topup_exists,
    row_values,
)

__all__ = [
    "ACTION_FIELDS",
    "ADVERT_API",
    "ApiError",
    "CHECK_FIELDS",
    "CSV_FORMULA_PREFIXES",
    "Decision",
    "STATISTICS_API",
    "STATUS_ACTIVE",
    "STATUS_PAUSED",
    "SingleInstanceLock",
    "append_csv",
    "campaign_ids",
    "campaign_stock_context",
    "cap_allows",
    "check_once",
    "csv_safe_row",
    "csv_safe_value",
    "daily_topup_usage",
    "decide",
    "duplicate_model_policy",
    "enabled_campaigns",
    "get_adverts",
    "get_budget",
    "get_stats",
    "get_stock_by_nm",
    "init_db",
    "load_config",
    "load_dotenv",
    "log_action",
    "log_check",
    "log_system_event",
    "main",
    "model_key_for_campaign",
    "recent_action_exists",
    "recent_topup_exists",
    "request_json",
    "row_values",
    "start_campaign",
    "stat_spend",
    "topup_campaign",
    "upsert_csv",
    "verify_campaign_active",
    "wait_for_budget_increase",
    "write_heartbeat",
]


if __name__ == "__main__":
    main()
