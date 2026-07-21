"""Explicit, test-id-bound Wildberries write entry point for one experiment.

This is intentionally separate from the ordinary bid monitor.  `preflight`
does not write or call WB.  `activate-and-apply` is the only command that can
send the single experiment bid request, and it requires a concrete test id and
test price on its command line.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from wb.bids.bid_models import bid_rules
from wb.core.config_schema import load_validated_config
from wb.core.security import load_dotenv
from wb.services.keyword_experiment_bid_service import (
    MAX_EXPERIMENT_HOURS,
    ExperimentBidPreflightError,
    activate_and_apply_experiment_bid,
    preflight_experiment_bid,
)
from wb.storage.bid_sqlite_store import init_bid_db, open_bid_db_readonly


def _print(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _now(config: dict[str, object]) -> datetime:
    return datetime.now(ZoneInfo(str(config.get("timezone", "Europe/Moscow"))))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the formal, test-id-bound single-keyword experiment bid path."
    )
    parser.add_argument("--config", default="config.json", help="Path relative to the repository root")
    subcommands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("preflight", "Read local eligibility checks only; does not activate or write."),
        ("activate-and-apply", "Activate one eligible draft and submit its only experiment bid write."),
    ):
        sub = subcommands.add_parser(command, help=help_text)
        sub.add_argument("--test-id", required=True)
        sub.add_argument("--test-bid", required=True, type=int)
        sub.add_argument("--duration-hours", type=int, default=MAX_EXPERIMENT_HOURS)
        if command == "activate-and-apply":
            sub.add_argument("--requested-by", default="local-user")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    config_path = (root / args.config).resolve() if not Path(args.config).is_absolute() else Path(args.config)
    config = load_validated_config(config_path)
    rules = bid_rules(config)
    now = _now(config)
    try:
        if args.command == "preflight":
            db = open_bid_db_readonly(root)
            try:
                result = preflight_experiment_bid(
                    db,
                    args.test_id,
                    args.test_bid,
                    now,
                    rules,
                    args.duration_hours,
                )
            finally:
                db.close()
            _print(result)
            return

        load_dotenv(root / ".env")
        token = os.environ.get("WB_API_TOKEN")
        if not token:
            raise SystemExit("WB_API_TOKEN is not set.")
        db = init_bid_db(root)
        try:
            result = activate_and_apply_experiment_bid(
                db,
                token,
                args.test_id,
                args.test_bid,
                args.requested_by,
                now,
                rules,
                args.duration_hours,
            )
        finally:
            db.close()
        _print(result)
    except ExperimentBidPreflightError as exc:
        _print({"test_id": args.test_id, "status": "blocked", "reason": str(exc)})
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
