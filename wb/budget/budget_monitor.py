"""Compatibility entrypoint for the budget monitor job."""

from wb.jobs.budget_job import check_once, main

legacy_check_once = check_once
legacy_main = main

__all__ = ["check_once", "legacy_check_once", "main", "legacy_main"]


if __name__ == "__main__":
    main()
