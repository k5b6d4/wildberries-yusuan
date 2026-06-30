"""Shared scheduler helpers for local monitor jobs."""

import time
from typing import Callable


def run_periodic(task: Callable[[], None], interval_seconds: int, once: bool = False) -> None:
    """Run a zero-argument task once or forever with a fixed interval."""
    while True:
        task()
        if once:
            return
        time.sleep(interval_seconds)


__all__ = ["run_periodic"]
