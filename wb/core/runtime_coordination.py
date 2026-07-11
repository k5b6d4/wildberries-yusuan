"""Opt-in job phase controls for the shared WB read dispatcher.

These controls alter only a job's initial start phase after the read dispatcher
has been explicitly enabled. They do not change business intervals, rules, or
write permissions, and return zero while the dispatcher feature is disabled.
"""

from __future__ import annotations

import os


def dispatcher_reads_enabled() -> bool:
    return os.environ.get("WB_API_DISPATCHER_READS", "").strip().lower() in {"1", "true", "yes"}


def bid_initial_phase_delay_seconds() -> int:
    """Shift the 30-minute bid wave away from an immediate budget wave.

    A user can override the delay through the process environment. Invalid or
    negative values fail closed to the conservative default rather than making
    a live task start sooner than intended.
    """

    if not dispatcher_reads_enabled():
        return 0
    raw = os.environ.get("WB_API_DISPATCHER_BID_INITIAL_DELAY_SECONDS", "90").strip()
    try:
        value = int(raw)
    except ValueError:
        return 90
    return min(max(value, 0), 900)


__all__ = ["bid_initial_phase_delay_seconds", "dispatcher_reads_enabled"]
