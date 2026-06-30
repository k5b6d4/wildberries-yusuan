"""Backward-compatible entrypoint for the local WB dashboard."""

from wb.web.dashboard import (
    CONFIG_PATH,
    DB_PATH,
    HEARTBEAT_PATH,
    HTML,
    ROOT,
    SUPERVISOR_LOG,
    DashboardHandler,
    db_connect,
    latest_checks_by_campaign,
    main,
    read_json_body,
    save_config,
    today_string,
    validate_campaign_with_api,
)

__all__ = [
    "CONFIG_PATH",
    "DB_PATH",
    "HEARTBEAT_PATH",
    "HTML",
    "ROOT",
    "SUPERVISOR_LOG",
    "DashboardHandler",
    "db_connect",
    "latest_checks_by_campaign",
    "main",
    "read_json_body",
    "save_config",
    "today_string",
    "validate_campaign_with_api",
]


if __name__ == "__main__":
    main()
