"""Runtime state helpers."""

from datetime import datetime
from pathlib import Path


def write_heartbeat(root: Path, now: datetime, filename: str = "monitor.heartbeat") -> None:
    heartbeat = root / "logs" / filename
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    heartbeat.write_text(now.isoformat(timespec="seconds"), encoding="utf-8")


__all__ = ["write_heartbeat"]
