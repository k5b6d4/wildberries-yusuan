"""Compatibility entrypoint for the bid monitor job."""

from wb.jobs.bid_job import check_once, main, parse_campaign_ids

__all__ = ["check_once", "parse_campaign_ids", "main"]


if __name__ == "__main__":
    main()
