"""Manual local controls for search-keyword experiment locks.

This command never sends a Wildberries API write. It only creates, activates,
closes, or lists exact keyword auto-write pauses in the local bid database.
"""

import argparse
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from wb.core.config_schema import load_validated_config
from wb.services.keyword_experiment_service import (
    activate_experiment,
    close_experiment,
    create_experiment_draft,
    experiment_status,
    reserve_experiment_cooldown_lock,
    update_experiment_draft_plan,
)
from wb.services.keyword_experiment_baseline_service import (
    capture_active_experiment_snapshot,
    prepare_experiment,
)
from wb.storage.bid_sqlite_store import init_bid_db, open_bid_db_readonly


def _now(root: Path, config_name: str) -> datetime:
    config = load_validated_config(root / config_name)
    return datetime.now(ZoneInfo(config.get("timezone", "Europe/Moscow")))


def _print(record: object) -> None:
    print(json.dumps(record, ensure_ascii=False, indent=2, default=str))


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage local search-keyword experiment locks and local observations.")
    parser.add_argument("--config", default="config.json", help="Path relative to the repository root")
    subcommands = parser.add_subparsers(dest="command", required=True)

    create = subcommands.add_parser("create", help="Create a draft. It does not pause any write.")
    create.add_argument("--test-id", required=True)
    create.add_argument("--campaign-id", required=True, type=int)
    create.add_argument("--nm-id", required=True, type=int)
    create.add_argument("--keyword", required=True)
    create.add_argument("--hypothesis", required=True)
    create.add_argument("--requested-by", default="local-user")

    start = subcommands.add_parser("start", help="Activate a draft and pause its automatic keyword writes.")
    start.add_argument("--test-id", required=True)
    start.add_argument("--duration-hours", required=True, type=float)
    start.add_argument("--requested-by", default="local-user")
    start.add_argument("--notes", default="")

    close = subcommands.add_parser("close", help="Close an active or review-pending experiment and release its lock.")
    close.add_argument("--test-id", required=True)
    close.add_argument("--requested-by", default="local-user")
    close.add_argument("--notes", default="")

    reserve = subcommands.add_parser(
        "reserve",
        help="Hold only this draft's normal keyword writes until its 24-hour guard is eligible.",
    )
    reserve.add_argument("--test-id", required=True)
    reserve.add_argument("--requested-by", default="local-user")
    reserve.add_argument("--notes", default="")

    update_plan = subcommands.add_parser(
        "update-plan",
        help="Update a draft experiment hypothesis/notes. It never sends a WB bid write.",
    )
    update_plan.add_argument("--test-id", required=True)
    update_plan.add_argument("--hypothesis", required=True)
    update_plan.add_argument("--notes", default="")
    update_plan.add_argument("--requested-by", default="local-user")

    subcommands.add_parser("list", help="List local keyword experiment records.")

    prepare = subcommands.add_parser(
        "prepare",
        help="Read local history, resolve one exact scope, and build a baseline without a WB API call.",
    )
    prepare.add_argument("--campaign-id", required=True, type=int)
    prepare.add_argument("--placement", required=True, choices=["search"])
    prepare.add_argument("--keyword", required=True)
    prepare.add_argument("--create-draft", action="store_true", help="Also create a local draft experiment record.")
    prepare.add_argument("--test-id", default="")
    prepare.add_argument("--hypothesis", default="")
    prepare.add_argument("--requested-by", default="local-user")

    snapshot = subcommands.add_parser(
        "snapshot",
        help="Write one local daily snapshot for an active experiment. No WB API call is available from this command.",
    )
    snapshot.add_argument("--test-id", required=True)
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    now = _now(root, args.config)
    read_only_prepare = args.command == "prepare" and not args.create_draft
    db = open_bid_db_readonly(root) if read_only_prepare else init_bid_db(root)
    try:
        if args.command == "create":
            record = create_experiment_draft(
                db,
                args.test_id,
                args.campaign_id,
                args.nm_id,
                args.keyword,
                args.hypothesis,
                args.requested_by,
                now,
            )
        elif args.command == "start":
            record = activate_experiment(
                db,
                args.test_id,
                args.duration_hours,
                args.requested_by,
                now,
                args.notes,
            )
        elif args.command == "close":
            record = close_experiment(db, args.test_id, args.requested_by, now, args.notes)
        elif args.command == "reserve":
            record = reserve_experiment_cooldown_lock(
                db,
                args.test_id,
                args.requested_by,
                now,
                args.notes,
            )
        elif args.command == "update-plan":
            record = update_experiment_draft_plan(
                db,
                args.test_id,
                args.hypothesis,
                args.notes,
                args.requested_by,
            )
        elif args.command == "prepare":
            record = prepare_experiment(
                db,
                args.campaign_id,
                args.placement,
                args.keyword,
                now,
                args.test_id,
                args.hypothesis,
                args.requested_by,
                args.create_draft,
            )
        elif args.command == "snapshot":
            record = capture_active_experiment_snapshot(db, args.test_id, now)
        else:
            record = experiment_status(db, now)
        _print(record)
    finally:
        db.close()


if __name__ == "__main__":
    main()
