"""Bid monitor job entrypoint."""

import argparse
from datetime import datetime
import os
from pathlib import Path
import time
from zoneinfo import ZoneInfo

from wb.bids.bid_models import bid_rules
from wb.core.api_request_context import api_request_context
from wb.core.config_schema import load_validated_config
from wb.core.process_lock import SingleInstanceLock
from wb.core.runtime import write_heartbeat
from wb.core.runtime_coordination import bid_initial_phase_delay_seconds
from wb.core.security import load_dotenv
from wb.core.wb_api_client import ApiError
from wb.services.bid_service import run_bid_check_once
from wb.storage.bid_sqlite_store import init_bid_db

check_once = run_bid_check_once
BID_HEARTBEAT_FILE = "bid_monitor.heartbeat"


def parse_campaign_ids(values: list[str] | None) -> set[int]:
    result: set[int] = set()
    for value in values or []:
        for part in value.split(","):
            part = part.strip()
            if part:
                result.add(int(part))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Monitor and adjust WB manual CPM bids.")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--once", action="store_true", help="Run one check and exit")
    parser.add_argument("--apply", action="store_true", help="Apply bid changes. Default is monitor-only.")
    parser.add_argument("--campaign-id", action="append", help="Campaign ID to process. May be repeated or comma-separated.")
    parser.add_argument("--search-only", action="store_true", help="Run only search keyword bid rules")
    parser.add_argument("--recommendation-only", action="store_true", help="Run only recommendation placement bid rules")
    parser.add_argument(
        "--apply-both-bid-scopes",
        action="store_true",
        help="With --apply, explicitly allow both search keyword and recommendation placement writes.",
    )
    parser.add_argument("--interval-seconds", type=int, help="Override continuous-loop interval")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    config_path = (root / args.config).resolve() if not Path(args.config).is_absolute() else Path(args.config)
    load_dotenv(root / ".env")
    token = os.environ.get("WB_API_TOKEN")
    if not token:
        raise SystemExit("WB_API_TOKEN is not set.")

    selected_ids = parse_campaign_ids(args.campaign_id)
    if args.search_only and args.recommendation_only:
        raise SystemExit("Use only one of --search-only or --recommendation-only.")
    if args.apply_both_bid_scopes and (args.search_only or args.recommendation_only):
        raise SystemExit("--apply-both-bid-scopes cannot be combined with --search-only or --recommendation-only.")
    run_search = not args.recommendation_only
    run_recommendations = not args.search_only
    if args.apply and not (args.search_only or args.recommendation_only or args.apply_both_bid_scopes):
        raise SystemExit("--apply requires --search-only, --recommendation-only, or --apply-both-bid-scopes.")
    config = load_validated_config(config_path)
    db = init_bid_db(root)

    lock = SingleInstanceLock(root / "logs" / "bid_monitor.lock")
    lock.acquire()

    initial_delay = bid_initial_phase_delay_seconds()
    if initial_delay:
        timezone = ZoneInfo(config.get("timezone", "Europe/Moscow"))
        write_heartbeat(root, datetime.now(timezone), BID_HEARTBEAT_FILE)
        print(f"dispatcher read coordination: delaying first bid run by {initial_delay}s")
        time.sleep(initial_delay)

    while True:
        try:
            config = load_validated_config(config_path)
        except Exception as exc:
            print(f"config_reload_failed_using_previous_config: {exc}")
        timezone = ZoneInfo(config.get("timezone", "Europe/Moscow"))
        write_heartbeat(root, datetime.now(timezone), BID_HEARTBEAT_FILE)
        try:
            with api_request_context("bid"):
                run_bid_check_once(
                    config,
                    token,
                    root,
                    db,
                    selected_ids,
                    bool(args.apply),
                    run_search,
                    run_recommendations,
                )
            write_heartbeat(root, datetime.now(timezone), BID_HEARTBEAT_FILE)
        except ApiError as exc:
            write_heartbeat(root, datetime.now(timezone), BID_HEARTBEAT_FILE)
            print(f"API error: {exc}")
        except Exception as exc:
            write_heartbeat(root, datetime.now(timezone), BID_HEARTBEAT_FILE)
            print(f"bid_check_failed: {exc}")
        if args.once:
            break
        interval = args.interval_seconds or int(bid_rules(config)["monitor_interval_seconds"])
        time.sleep(interval)


__all__ = ["BID_HEARTBEAT_FILE", "check_once", "parse_campaign_ids", "main"]


if __name__ == "__main__":
    main()
