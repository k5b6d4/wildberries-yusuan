import argparse
import atexit
import csv
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


ADVERT_API = "https://advert-api.wildberries.ru"
STATISTICS_API = "https://statistics-api.wildberries.ru"

STATUS_ACTIVE = 9
STATUS_PAUSED = 11

CHECK_FIELDS = [
    "checked_at", "date", "campaign_id", "configured_name", "api_name", "status", "skus", "nm_ids",
    "quantity", "quantity_full", "budget_total", "spend", "order_sum", "orders", "views", "ctr",
    "spend_share_pct", "decision", "blockers", "dry_run",
]

ACTION_FIELDS = [
    "action_date", "checked_at", "campaign_id", "campaign_name", "action", "amount", "dry_run",
    "success", "message",
]

CSV_FORMULA_PREFIXES = ("=", "+", "-", "@")


class ApiError(RuntimeError):
    pass


class SingleInstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+", encoding="utf-8")
        try:
            import msvcrt

            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise SystemExit(f"Another monitor instance is already running. lock={self.path}") from exc
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(f"pid={os.getpid()}\nstarted_at={datetime.now().isoformat(timespec='seconds')}\n")
        self.handle.flush()
        atexit.register(self.release)

    def release(self) -> None:
        if not self.handle:
            return
        try:
            import msvcrt

            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            self.handle.close()
        except Exception:
            pass
        self.handle = None


@dataclass
class Decision:
    should_topup: bool
    should_start: bool
    reason: str
    blockers: list[str]


def request_json(method: str, url: str, token: str, body: dict[str, Any] | None = None, tries: int = 4) -> Any:
    data = None
    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "User-Agent": "wb-ad-budget-monitor/1.0",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    last_error: Exception | None = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            if exc.code in {429, 500, 502, 503, 504} and attempt < tries - 1:
                retry_after = exc.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = int(retry_after)
                else:
                    delay = min(60, 2 ** attempt * 5)
                time.sleep(delay)
                continue
            raise ApiError(f"HTTP {exc.code}: {raw}") from exc
        except Exception as exc:
            last_error = exc
            time.sleep(2 + attempt)

    raise ApiError(str(last_error))


def load_config(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    with path.open("r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def csv_safe_value(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return value
    if value.startswith(CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_safe_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: csv_safe_value(value) for key, value in row.items()}


def append_csv(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", encoding="utf-8-sig", newline="") as f:
        safe_row = csv_safe_row(row)
        writer = csv.DictWriter(f, fieldnames=list(safe_row.keys()))
        if not exists:
            writer.writeheader()
        writer.writerow(safe_row)


def upsert_csv(path: Path, row: dict[str, Any], key_fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)

    def same_key(existing: dict[str, Any]) -> bool:
        return all(str(existing.get(key, "")) == str(row.get(key, "")) for key in key_fields)

    rows = [existing for existing in rows if not same_key(existing)]
    rows.append(csv_safe_row(row))

    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerows(rows)


def init_db(root: Path) -> sqlite3.Connection:
    db_path = root / "logs" / "monitor.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checked_at TEXT NOT NULL,
            date TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            configured_name TEXT,
            api_name TEXT,
            status INTEGER,
            skus TEXT,
            nm_ids TEXT,
            quantity INTEGER,
            quantity_full INTEGER,
            budget_total REAL,
            spend REAL,
            order_sum REAL,
            orders INTEGER,
            views INTEGER,
            ctr REAL,
            spend_share_pct REAL,
            decision TEXT,
            blockers TEXT,
            dry_run TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_campaign_history (
            checked_at TEXT NOT NULL,
            date TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            configured_name TEXT,
            api_name TEXT,
            status INTEGER,
            skus TEXT,
            nm_ids TEXT,
            quantity INTEGER,
            quantity_full INTEGER,
            budget_total REAL,
            spend REAL,
            order_sum REAL,
            orders INTEGER,
            views INTEGER,
            ctr REAL,
            spend_share_pct REAL,
            decision TEXT,
            blockers TEXT,
            dry_run TEXT,
            PRIMARY KEY (date, campaign_id)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_date TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            campaign_id INTEGER NOT NULL,
            campaign_name TEXT,
            action TEXT NOT NULL,
            amount REAL,
            dry_run TEXT,
            success TEXT,
            message TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS system_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            checked_at TEXT NOT NULL,
            level TEXT NOT NULL,
            message TEXT NOT NULL
        )
        """
    )
    db.commit()
    return db


def row_values(row: dict[str, Any], fields: list[str]) -> list[Any]:
    return [row.get(field) for field in fields]


def log_check(db: sqlite3.Connection, checks_log: Path, daily_history_log: Path, row: dict[str, Any]) -> None:
    placeholders = ", ".join("?" for _ in CHECK_FIELDS)
    fields = ", ".join(CHECK_FIELDS)
    update_clause = ", ".join(f"{field}=excluded.{field}" for field in CHECK_FIELDS if field not in {"date", "campaign_id"})
    with db:
        db.execute(f"INSERT INTO checks ({fields}) VALUES ({placeholders})", row_values(row, CHECK_FIELDS))
        db.execute(
            f"""
            INSERT INTO daily_campaign_history ({fields}) VALUES ({placeholders})
            ON CONFLICT(date, campaign_id) DO UPDATE SET {update_clause}
            """,
            row_values(row, CHECK_FIELDS),
        )
    try:
        append_csv(checks_log, row)
        upsert_csv(daily_history_log, row, ["date", "campaign_id"])
    except OSError as exc:
        log_system_event(db, row["checked_at"], "warning", f"csv_check_log_failed: {exc}")


def log_action(db: sqlite3.Connection, actions_log: Path, row: dict[str, Any]) -> None:
    placeholders = ", ".join("?" for _ in ACTION_FIELDS)
    fields = ", ".join(ACTION_FIELDS)
    with db:
        db.execute(f"INSERT INTO actions ({fields}) VALUES ({placeholders})", row_values(row, ACTION_FIELDS))
    try:
        append_csv(actions_log, row)
    except OSError as exc:
        log_system_event(db, row["checked_at"], "warning", f"csv_action_log_failed: {exc}")


def log_system_event(db: sqlite3.Connection, checked_at: str, level: str, message: str) -> None:
    with db:
        db.execute(
            "INSERT INTO system_events (checked_at, level, message) VALUES (?, ?, ?)",
            (checked_at, level, message),
        )


def enabled_campaigns(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in config["campaigns"] if item.get("enabled", True)]


def campaign_ids(config: dict[str, Any]) -> list[int]:
    return [int(item["id"]) for item in enabled_campaigns(config)]


def get_adverts(token: str, ids: list[int]) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({"ids": ",".join(map(str, ids))})
    payload = request_json("GET", f"{ADVERT_API}/api/advert/v2/adverts?{qs}", token)
    adverts = payload.get("adverts", []) if isinstance(payload, dict) else payload
    return {int(item["id"]): item for item in adverts}


def get_budget(token: str, campaign_id: int) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"id": campaign_id})
    return request_json("GET", f"{ADVERT_API}/adv/v1/budget?{qs}", token)


def get_stats(token: str, ids: list[int], day: str) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({
        "ids": ",".join(map(str, ids)),
        "beginDate": day,
        "endDate": day,
    })
    payload = request_json("GET", f"{ADVERT_API}/adv/v3/fullstats?{qs}", token)
    result: dict[int, dict[str, Any]] = {}
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("adverts") or payload.get("data") or []
    else:
        items = []

    for item in items:
        advert_id = item.get("advertId") or item.get("id")
        if advert_id:
            result[int(advert_id)] = item
    return result


def get_stock_by_nm(token: str) -> dict[int, dict[str, Any]]:
    qs = urllib.parse.urlencode({"dateFrom": "2019-01-01"})
    payload = request_json("GET", f"{STATISTICS_API}/api/v1/supplier/stocks?{qs}", token)
    result: dict[int, dict[str, Any]] = {}
    for item in payload or []:
        nm_id = item.get("nmId")
        if nm_id is None:
            continue
        row = result.setdefault(int(nm_id), {"quantity": 0, "quantityFull": 0, "skus": set()})
        row["quantity"] += item.get("quantity") or 0
        row["quantityFull"] += item.get("quantityFull") or 0
        if item.get("supplierArticle"):
            row["skus"].add(str(item["supplierArticle"]))
    return result


def stat_spend(stat: dict[str, Any]) -> float:
    return float(stat.get("sum") or 0)


def campaign_stock_context(
    advert: dict[str, Any],
    stock_by_nm: dict[int, dict[str, Any]],
) -> tuple[list[int], int, int, list[str]]:
    nm_ids = [x.get("nm_id") for x in advert.get("nm_settings", []) if x.get("nm_id")]
    quantity = 0
    quantity_full = 0
    sku_set: set[str] = set()
    for nm_id in nm_ids:
        stock = stock_by_nm.get(int(nm_id), {"quantity": 0, "quantityFull": 0, "skus": set()})
        quantity += stock["quantity"]
        quantity_full += stock["quantityFull"]
        sku_set.update(stock["skus"])
    return nm_ids, quantity, quantity_full, sorted(sku_set)


def model_key_for_campaign(nm_ids: list[int], skus: list[str], campaign_id: int) -> str:
    if skus:
        return "sku:" + "|".join(skus)
    if nm_ids:
        return "nm:" + "|".join(map(str, nm_ids))
    return f"campaign:{campaign_id}"


def duplicate_model_policy(
    config: dict[str, Any],
    adverts: dict[int, dict[str, Any]],
    stats_by_id: dict[int, dict[str, Any]],
    stock_by_nm: dict[int, dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    if not config["rules"].get("dedupe_same_sku_by_spend", True):
        return {}

    groups: dict[str, list[dict[str, Any]]] = {}
    for index, item in enumerate(enabled_campaigns(config)):
        campaign_id = int(item["id"])
        advert = adverts.get(campaign_id)
        if not advert:
            continue
        nm_ids, _, _, skus = campaign_stock_context(advert, stock_by_nm)
        key = model_key_for_campaign(nm_ids, skus, campaign_id)
        groups.setdefault(key, []).append({
            "campaign_id": campaign_id,
            "spend": stat_spend(stats_by_id.get(campaign_id, {})),
            "index": index,
        })

    result: dict[int, dict[str, Any]] = {}
    for key, campaigns in groups.items():
        if len(campaigns) == 1:
            result[campaigns[0]["campaign_id"]] = {
                "allowed": True,
                "model_key": key,
                "winner_campaign_id": campaigns[0]["campaign_id"],
                "winner_spend": campaigns[0]["spend"],
            }
            continue

        winner = max(campaigns, key=lambda row: (row["spend"], -row["index"]))
        for row in campaigns:
            result[row["campaign_id"]] = {
                "allowed": row["campaign_id"] == winner["campaign_id"],
                "model_key": key,
                "winner_campaign_id": winner["campaign_id"],
                "winner_spend": winner["spend"],
                "own_spend": row["spend"],
            }
    return result


def recent_action_exists(actions_log: Path, campaign_id: int, cooldown_seconds: int, now: datetime) -> bool:
    if not actions_log.exists():
        return False
    cutoff = now - timedelta(seconds=cooldown_seconds)
    with actions_log.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if str(row.get("campaign_id")) != str(campaign_id):
                continue
            if row.get("action") != "topup":
                continue
            if row.get("success") != "true":
                continue
            try:
                action_time = datetime.fromisoformat(row["checked_at"])
            except Exception:
                continue
            if action_time >= cutoff:
                return True
    return False


def recent_topup_exists(db: sqlite3.Connection, campaign_id: int, cooldown_seconds: int, now: datetime) -> bool:
    cutoff = (now - timedelta(seconds=cooldown_seconds)).isoformat(timespec="seconds")
    row = db.execute(
        """
        SELECT 1
        FROM actions
        WHERE campaign_id = ?
          AND action = 'topup'
          AND success = 'true'
          AND dry_run = 'false'
          AND checked_at >= ?
        LIMIT 1
        """,
        (campaign_id, cutoff),
    ).fetchone()
    return row is not None


def daily_topup_usage(db: sqlite3.Connection, day: str, campaign_id: int) -> dict[str, float]:
    account = db.execute(
        """
        SELECT COALESCE(SUM(amount), 0), COUNT(*)
        FROM actions
        WHERE action_date = ?
          AND action = 'topup'
          AND success = 'true'
          AND dry_run = 'false'
        """,
        (day,),
    ).fetchone()
    campaign = db.execute(
        """
        SELECT COALESCE(SUM(amount), 0), COUNT(*)
        FROM actions
        WHERE action_date = ?
          AND campaign_id = ?
          AND action = 'topup'
          AND success = 'true'
          AND dry_run = 'false'
        """,
        (day, campaign_id),
    ).fetchone()
    return {
        "account_amount": float(account[0] or 0),
        "account_count": float(account[1] or 0),
        "campaign_amount": float(campaign[0] or 0),
        "campaign_count": float(campaign[1] or 0),
    }


def cap_allows(cap: Any, current: float, amount: float) -> bool:
    if cap is None:
        return True
    cap_value = float(cap)
    if cap_value <= 0:
        return True
    return current + amount <= cap_value


def start_campaign(token: str, campaign_id: int) -> None:
    qs = urllib.parse.urlencode({"id": campaign_id})
    request_json("GET", f"{ADVERT_API}/adv/v0/start?{qs}", token)


def topup_campaign(token: str, campaign_id: int, amount: int) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"id": campaign_id})
    body = {"sum": amount, "type": 1, "return": True}
    return request_json("POST", f"{ADVERT_API}/adv/v1/budget/deposit?{qs}", token, body)


def wait_for_budget_increase(
    token: str,
    campaign_id: int,
    before_total: float,
    timeout_seconds: int,
    interval_seconds: int,
    root: Path,
    timezone: ZoneInfo,
) -> tuple[bool, float | None]:
    deadline = time.monotonic() + timeout_seconds
    last_total: float | None = None
    while time.monotonic() <= deadline:
        budget = get_budget(token, campaign_id)
        last_total = budget.get("total") if isinstance(budget, dict) else None
        if isinstance(last_total, (int, float)) and last_total > before_total:
            return True, float(last_total)
        write_heartbeat(root, datetime.now(timezone))
        time.sleep(interval_seconds)
    return False, last_total


def verify_campaign_active(
    token: str,
    campaign_id: int,
    attempts: int,
    interval_seconds: int,
    root: Path,
    timezone: ZoneInfo,
) -> tuple[bool, int | None, float | None, list[dict[str, Any]]]:
    checks: list[dict[str, Any]] = []
    last_status: int | None = None
    last_total: float | None = None
    attempts = max(1, attempts)
    for attempt in range(1, attempts + 1):
        adverts = get_adverts(token, [campaign_id])
        budget = get_budget(token, campaign_id)
        last_status = adverts.get(campaign_id, {}).get("status")
        budget_total = budget.get("total") if isinstance(budget, dict) else None
        last_total = float(budget_total) if isinstance(budget_total, (int, float)) else None
        checks.append({"attempt": attempt, "status": last_status, "budget_total": last_total})
        if last_status == STATUS_ACTIVE:
            return True, last_status, last_total, checks
        write_heartbeat(root, datetime.now(timezone))
        if attempt < attempts:
            time.sleep(interval_seconds)
    return False, last_status, last_total, checks


def decide(
    status: int | None,
    budget_total: float | None,
    quantity: int,
    skus: list[str],
    spend: float,
    order_sum: float,
    rules: dict[str, Any],
    recent_action: bool,
    usage: dict[str, float],
    auto_start_zero_budget: bool,
) -> Decision:
    blockers: list[str] = []
    topup_amount = int(rules["topup_amount"])

    skip_stock = any(sku.startswith(tuple(rules["stock_skip_prefixes"])) for sku in skus)
    stock_ok = skip_stock or quantity >= int(rules["stock_min"])
    if not stock_ok:
        blockers.append("stock_below_threshold")

    if order_sum > 0:
        spend_share = spend / order_sum * 100
        performance_ok = spend_share < float(rules["spend_share_lt_pct"])
        if not performance_ok:
            blockers.append("spend_share_too_high")
    else:
        performance_ok = spend + topup_amount < float(rules["no_order_spend_plus_topup_lt"])
        if not performance_ok:
            blockers.append("no_order_spend_limit")

    if budget_total is None:
        blockers.append("budget_unreadable")

    if recent_action:
        blockers.append("recent_topup_cooldown")

    if not cap_allows(rules.get("account_daily_topup_limit"), usage["account_amount"], topup_amount):
        blockers.append("account_daily_topup_limit")

    if not cap_allows(rules.get("campaign_daily_topup_limit"), usage["campaign_amount"], topup_amount):
        blockers.append("campaign_daily_topup_limit")

    count_limit = rules.get("campaign_daily_topup_count_limit")
    if count_limit is not None and float(count_limit) > 0 and usage["campaign_count"] + 1 > float(count_limit):
        blockers.append("campaign_daily_topup_count_limit")

    base_ok = stock_ok and performance_ok and budget_total is not None and not recent_action and not blockers
    if not base_ok:
        return Decision(False, False, "blocked", blockers)

    if status == STATUS_ACTIVE:
        if budget_total < float(rules["budget_trigger_lt"]):
            return Decision(True, False, "active_budget_low", blockers)
        return Decision(False, False, "active_budget_enough", ["budget_not_low"])

    if status == STATUS_PAUSED:
        if not auto_start_zero_budget:
            return Decision(False, False, "paused_auto_start_not_allowed", ["auto_start_zero_budget_not_allowed"])
        if budget_total == 0:
            return Decision(True, True, "paused_zero_budget", blockers)
        return Decision(False, False, "paused_budget_positive", ["paused_budget_positive"])

    return Decision(False, False, "unsupported_status", [f"status_{status}"])


def write_heartbeat(root: Path, now: datetime) -> None:
    heartbeat = root / "logs" / "monitor.heartbeat"
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    heartbeat.write_text(now.isoformat(timespec="seconds"), encoding="utf-8")


def check_once(config: dict[str, Any], token: str, root: Path, db: sqlite3.Connection) -> None:
    timezone = ZoneInfo(config["timezone"])
    now = datetime.now(timezone)
    write_heartbeat(root, now)
    today = now.strftime("%Y-%m-%d")
    rules = config["rules"]
    ids = campaign_ids(config)
    dry_run = bool(config["dry_run"])

    checks_log = root / "logs" / "checks.csv"
    actions_log = root / "logs" / "actions.csv"
    daily_history_log = root / "logs" / "daily_campaign_history.csv"

    adverts = get_adverts(token, ids)
    stats_by_id = get_stats(token, ids, today)
    stock_by_nm = get_stock_by_nm(token)
    duplicate_policy = duplicate_model_policy(config, adverts, stats_by_id, stock_by_nm)

    for item in enabled_campaigns(config):
        campaign_id = int(item["id"])
        configured_name = item["name"]
        checked_at = now.isoformat(timespec="seconds")
        try:
            advert = adverts[campaign_id]
            status = advert.get("status")
            nm_ids, quantity, quantity_full, skus = campaign_stock_context(advert, stock_by_nm)

            budget = get_budget(token, campaign_id)
            budget_total = budget.get("total") if isinstance(budget, dict) else None
            if not isinstance(budget_total, (int, float)):
                budget_total = None

            stat = stats_by_id.get(campaign_id, {})
            spend = float(stat.get("sum") or 0)
            order_sum = float(stat.get("sum_price") or stat.get("sumPrice") or 0)
            orders = int(stat.get("orders") or 0)
            views = int(stat.get("views") or 0)
            ctr = float(stat.get("ctr") or 0)
            spend_share = None if order_sum <= 0 else spend / order_sum * 100

            duplicate_info = duplicate_policy.get(campaign_id)
            if duplicate_info and not duplicate_info["allowed"]:
                decision = Decision(
                    False,
                    False,
                    "duplicate_sku_lower_spend",
                    [
                        f"model_key={duplicate_info['model_key']}",
                        f"winner_campaign_id={duplicate_info['winner_campaign_id']}",
                        f"winner_spend={round(float(duplicate_info['winner_spend']), 2)}",
                        f"own_spend={round(float(duplicate_info['own_spend']), 2)}",
                    ],
                )
            else:
                recent_action = recent_topup_exists(
                    db,
                    campaign_id,
                    int(rules["recent_action_cooldown_seconds"]),
                    now,
                )
                usage = daily_topup_usage(db, today, campaign_id)
                auto_start_zero_budget = bool(item.get("auto_start_zero_budget", False))
                decision = decide(
                    status,
                    budget_total,
                    quantity,
                    skus,
                    spend,
                    order_sum,
                    rules,
                    recent_action,
                    usage,
                    auto_start_zero_budget,
                )

            check_row = {
                "checked_at": checked_at,
                "date": today,
                "campaign_id": campaign_id,
                "configured_name": configured_name,
                "api_name": advert.get("settings", {}).get("name", ""),
                "status": status,
                "skus": "|".join(skus),
                "nm_ids": "|".join(map(str, nm_ids)),
                "quantity": quantity,
                "quantity_full": quantity_full,
                "budget_total": budget_total,
                "spend": round(spend, 2),
                "order_sum": round(order_sum, 2),
                "orders": orders,
                "views": views,
                "ctr": ctr,
                "spend_share_pct": "" if spend_share is None else round(spend_share, 2),
                "decision": decision.reason,
                "blockers": "|".join(decision.blockers),
                "dry_run": str(dry_run).lower(),
            }
            log_check(db, checks_log, daily_history_log, check_row)

            if not decision.should_topup:
                print(f"{campaign_id}: skip ({decision.reason})")
                write_heartbeat(root, datetime.now(timezone))
                continue

            action_base = {
                "action_date": today,
                "checked_at": checked_at,
                "campaign_id": campaign_id,
                "campaign_name": configured_name,
                "action": "topup",
                "amount": int(rules["topup_amount"]),
                "dry_run": str(dry_run).lower(),
            }
            if dry_run:
                log_action(db, actions_log, {**action_base, "success": "true", "message": "dry_run"})
                print(f"{campaign_id}: dry-run topup {rules['topup_amount']}")
                write_heartbeat(root, datetime.now(timezone))
                continue

            # Re-read budget immediately before charging to avoid duplicate top-ups.
            fresh_budget = get_budget(token, campaign_id)
            fresh_total = fresh_budget.get("total") if isinstance(fresh_budget, dict) else None
            if status == STATUS_ACTIVE and isinstance(fresh_total, (int, float)) and fresh_total >= float(rules["budget_trigger_lt"]):
                log_action(db, actions_log, {**action_base, "success": "false", "message": "fresh_budget_no_longer_low"})
                print(f"{campaign_id}: skip, budget recovered before topup")
                write_heartbeat(root, datetime.now(timezone))
                continue
            if status == STATUS_PAUSED and fresh_total != 0:
                log_action(db, actions_log, {**action_base, "success": "false", "message": "fresh_budget_no_longer_zero"})
                print(f"{campaign_id}: skip, paused budget is no longer zero")
                write_heartbeat(root, datetime.now(timezone))
                continue
            if not isinstance(fresh_total, (int, float)):
                log_action(db, actions_log, {**action_base, "success": "false", "message": "fresh_budget_unreadable"})
                print(f"{campaign_id}: skip, fresh budget unreadable")
                write_heartbeat(root, datetime.now(timezone))
                continue

            topup_result = topup_campaign(token, campaign_id, int(rules["topup_amount"]))
            topup_ok, after_topup_total = wait_for_budget_increase(
                token,
                campaign_id,
                float(fresh_total),
                int(rules.get("topup_verify_timeout_seconds", 120)),
                int(rules.get("topup_verify_interval_seconds", 5)),
                root,
                timezone,
            )
            topup_message = json.dumps(
                {
                    "deposit_result": topup_result,
                    "before_budget_total": fresh_total,
                    "after_budget_total": after_topup_total,
                },
                ensure_ascii=False,
            )
            if not topup_ok:
                log_action(db, actions_log, {**action_base, "success": "false", "message": topup_message})
                print(f"{campaign_id}: topup validation failed")
                write_heartbeat(root, datetime.now(timezone))
                continue

            log_action(db, actions_log, {**action_base, "success": "true", "message": topup_message})
            print(f"{campaign_id}: topped up {rules['topup_amount']}")
            write_heartbeat(root, datetime.now(timezone))

            if decision.should_start:
                time.sleep(3)
                try:
                    start_campaign(token, campaign_id)
                    log_action(db, actions_log, {
                        "action_date": today,
                        "checked_at": datetime.now(timezone).isoformat(timespec="seconds"),
                        "campaign_id": campaign_id,
                        "campaign_name": configured_name,
                        "action": "start_request",
                        "amount": 0,
                        "dry_run": str(dry_run).lower(),
                        "success": "true",
                        "message": "started",
                    })
                    print(f"{campaign_id}: start requested")
                    start_requested_at = time.monotonic()
                    for delay in rules.get("start_verify_delays_seconds", []):
                        elapsed = time.monotonic() - start_requested_at
                        sleep_seconds = max(0, int(delay) - elapsed)
                        time.sleep(sleep_seconds)
                        verify_success, verify_status, verify_total, verify_checks = verify_campaign_active(
                            token,
                            campaign_id,
                            int(rules.get("start_verify_confirm_attempts", 3)),
                            int(rules.get("start_verify_confirm_interval_seconds", 10)),
                            root,
                            timezone,
                        )
                        log_action(db, actions_log, {
                            "action_date": today,
                            "checked_at": datetime.now(timezone).isoformat(timespec="seconds"),
                            "campaign_id": campaign_id,
                            "campaign_name": configured_name,
                            "action": "start_verify",
                            "amount": 0,
                            "dry_run": str(dry_run).lower(),
                            "success": str(verify_success).lower(),
                            "message": json.dumps(
                                {
                                    "delay_seconds": delay,
                                    "status": verify_status,
                                    "budget_total": verify_total,
                                    "confirm_attempts": verify_checks,
                                },
                                ensure_ascii=False,
                            ),
                        })
                        write_heartbeat(root, datetime.now(timezone))
                except Exception as exc:
                    log_action(db, actions_log, {
                        "action_date": today,
                        "checked_at": datetime.now(timezone).isoformat(timespec="seconds"),
                        "campaign_id": campaign_id,
                        "campaign_name": configured_name,
                        "action": "start_request",
                        "amount": 0,
                        "dry_run": str(dry_run).lower(),
                        "success": "false",
                        "message": str(exc),
                    })
                    print(f"{campaign_id}: start failed: {exc}")

        except Exception as exc:
            log_check(db, checks_log, daily_history_log, {
                "checked_at": checked_at,
                "date": today,
                "campaign_id": campaign_id,
                "configured_name": configured_name,
                "api_name": "",
                "status": "",
                "skus": "",
                "nm_ids": "",
                "quantity": "",
                "quantity_full": "",
                "budget_total": "",
                "spend": "",
                "order_sum": "",
                "orders": "",
                "views": "",
                "ctr": "",
                "spend_share_pct": "",
                "decision": "error",
                "blockers": str(exc),
                "dry_run": str(dry_run).lower(),
            })
            print(f"{campaign_id}: error: {exc}")

        write_heartbeat(root, datetime.now(timezone))
        time.sleep(0.2)


def main() -> None:
    parser = argparse.ArgumentParser(description="Monitor WB ad budgets and top up eligible campaigns.")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--once", action="store_true", help="Run one check and exit")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent
    load_dotenv(root / ".env")
    config_path = (root / args.config).resolve() if not Path(args.config).is_absolute() else Path(args.config)
    config = load_config(config_path)
    token = os.environ.get("WB_API_TOKEN")
    if not token:
        raise SystemExit("WB_API_TOKEN is not set.")

    lock = SingleInstanceLock(root / "logs" / "monitor.lock")
    lock.acquire()
    db = init_db(root)
    timezone = ZoneInfo(config["timezone"])

    while True:
        try:
            try:
                config = load_config(config_path)
            except Exception as exc:
                now = datetime.now(timezone)
                message = f"config_reload_failed_using_previous_config: {exc}"
                log_system_event(db, now.isoformat(timespec="seconds"), "error", message)
                print(message)
            check_once(config, token, root, db)
        except Exception as exc:
            now = datetime.now(timezone)
            message = f"check_once_failed: {exc}"
            log_system_event(db, now.isoformat(timespec="seconds"), "error", message)
            write_heartbeat(root, now)
            print(message)
        if args.once:
            return
        time.sleep(int(config["check_interval_seconds"]))


if __name__ == "__main__":
    main()
