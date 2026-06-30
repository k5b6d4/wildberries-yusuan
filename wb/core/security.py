"""Local credential loading helpers.

This module must never log raw tokens or cookies.
"""

import os
from pathlib import Path


def load_dotenv(path: str | Path) -> None:
    """Load simple KEY=VALUE lines into the process environment."""
    env_path = Path(path)
    if not env_path.exists():
        return
    with env_path.open("r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


legacy_load_dotenv = load_dotenv

__all__ = ["load_dotenv", "legacy_load_dotenv"]
