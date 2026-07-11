"""Budget monitor job entrypoint."""

import argparse
from datetime import datetime
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo

from wb.core.api_request_context import api_request_context
from wb.core.config_schema import load_validated_config
from wb.core.process_lock import SingleInstanceLock
from wb.core.runtime import write_heartbeat
from wb.core.security import load_dotenv
from wb.services.budget_service import run_budget_check_once
from wb.storage.sqlite_store import init_db, log_system_event

check_once = run_budget_check_once


def main() -> None:
    parser = argparse.ArgumentParser(description="Monitor WB ad budgets and top up eligible campaigns.")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--once", action="store_true", help="Run one check and exit")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    load_dotenv(root / ".env")
    config_path = (root / args.config).resolve() if not Path(args.config).is_absolute() else Path(args.config)
    config = load_validated_config(config_path)
    token = os.environ.get("WB_API_TOKEN")
    if not token:
        raise SystemExit("WB_API_TOKEN is not set.")

    lock = SingleInstanceLock(root / "logs" / "monitor.lock")
    lock.acquire()
    db = init_db(root)
    timezone = ZoneInfo(config["timezone"])

    while True:
        try:
            try:
                config = load_validated_config(config_path)
            except Exception as exc:
                now = datetime.now(timezone)
                message = f"config_reload_failed_using_previous_config: {exc}"
                log_system_event(db, now.isoformat(timespec="seconds"), "error", message)
                print(message)
            with api_request_context("budget"):
                run_budget_check_once(config, token, root, db)
        except Exception as exc:
            now = datetime.now(timezone)
            message = f"check_once_failed: {exc}"
            log_system_event(db, now.isoformat(timespec="seconds"), "error", message)
            write_heartbeat(root, now)
            print(message)
        if args.once:
            return
        time.sleep(int(config["check_interval_seconds"]))


__all__ = ["check_once", "main"]


if __name__ == "__main__":
    main()
