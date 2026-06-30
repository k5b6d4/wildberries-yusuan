"""CSV export helpers."""

import csv
from pathlib import Path

CSV_FORMULA_PREFIXES = ("=", "+", "-", "@")


def csv_safe_value(value: object) -> object:
    if not isinstance(value, str) or not value:
        return value
    if value.startswith(CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_safe_row(row: dict[str, object]) -> dict[str, object]:
    return {key: csv_safe_value(value) for key, value in row.items()}


def append_csv(path: Path, row: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", encoding="utf-8-sig", newline="") as f:
        safe_row = csv_safe_row(row)
        writer = csv.DictWriter(f, fieldnames=list(safe_row.keys()))
        if not exists:
            writer.writeheader()
        writer.writerow(safe_row)


def upsert_csv(path: Path, row: dict[str, object], key_fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)

    def same_key(existing: dict[str, object]) -> bool:
        return all(str(existing.get(key, "")) == str(row.get(key, "")) for key in key_fields)

    rows = [existing for existing in rows if not same_key(existing)]
    rows.append(csv_safe_row(row))

    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerows(rows)


legacy_append_csv = append_csv
legacy_upsert_csv = upsert_csv

__all__ = [
    "CSV_FORMULA_PREFIXES",
    "csv_safe_value",
    "csv_safe_row",
    "append_csv",
    "upsert_csv",
    "legacy_append_csv",
    "legacy_upsert_csv",
]
