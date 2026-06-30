"""Config loading helpers."""

import json
from pathlib import Path
from typing import Any


def load_config(path: str | Path) -> dict[str, Any]:
    """Load a JSON config file with UTF-8 BOM tolerance."""
    with Path(path).open("r", encoding="utf-8-sig") as f:
        return json.load(f)


legacy_load_config = load_config

__all__ = ["load_config", "legacy_load_config"]
