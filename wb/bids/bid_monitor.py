"""Compatibility entrypoint for the bid monitor job."""

from wb.jobs.bid_job import check_once, main, parse_campaign_ids

legacy_check_once = check_once
legacy_main = main

__all__ = ["check_once", "parse_campaign_ids", "main", "legacy_check_once", "legacy_main"]


if __name__ == "__main__":
    main()
