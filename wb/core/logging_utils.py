"""Compatibility exports for CSV and system logging helpers."""

from wb.storage.csv_exporter import (
    append_csv,
    csv_safe_row,
    csv_safe_value,
    upsert_csv,
)
from wb.storage.sqlite_store import log_system_event

legacy_append_csv = append_csv
legacy_csv_safe_row = csv_safe_row
legacy_csv_safe_value = csv_safe_value
legacy_log_system_event = log_system_event
legacy_upsert_csv = upsert_csv

__all__ = [
    "append_csv",
    "csv_safe_row",
    "csv_safe_value",
    "log_system_event",
    "upsert_csv",
    "legacy_append_csv",
    "legacy_csv_safe_row",
    "legacy_csv_safe_value",
    "legacy_log_system_event",
    "legacy_upsert_csv",
]
