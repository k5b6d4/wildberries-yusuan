"""Budget automation models and status constants."""

from dataclasses import dataclass

STATUS_ACTIVE = 9
STATUS_PAUSED = 11


@dataclass
class Decision:
    should_topup: bool
    should_start: bool
    reason: str
    blockers: list[str]


LegacyBudgetDecision = Decision

__all__ = ["STATUS_ACTIVE", "STATUS_PAUSED", "Decision", "LegacyBudgetDecision"]
