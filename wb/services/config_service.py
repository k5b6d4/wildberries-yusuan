"""Config service helpers.

The dashboard still uses its legacy config write path until the web migration
phase. These helpers define the service boundary for future audited config
updates.
"""

from datetime import datetime
import json
from pathlib import Path
import shutil
from typing import Any
import os

from wb.core.config_loader import load_config
from wb.core.config_schema import validate_config


def read_config(config_path: str | Path) -> dict[str, Any]:
    return validate_config(load_config(Path(config_path)))


def write_config_atomic(config: dict[str, Any], config_path: str | Path, backup_dir: str | Path | None = None) -> Path:
    validate_config(config)
    path = Path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup_dir is not None and path.exists():
        backups = Path(backup_dir)
        backups.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.copy2(path, backups / f"{path.stem}_{stamp}{path.suffix}")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def campaign_ids(config: dict[str, Any], enabled_only: bool = False) -> list[int]:
    campaigns = config.get("campaigns", [])
    if enabled_only:
        campaigns = [item for item in campaigns if item.get("enabled", True)]
    return [int(item["id"]) for item in campaigns]


__all__ = ["read_config", "write_config_atomic", "campaign_ids"]
