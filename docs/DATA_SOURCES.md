# Data Sources

本文记录当前项目和未来 App 可使用的数据源、认证方式、读写风险和使用边界。不得在本文或 Git 中保存 token、cookie、日志、SQLite DB、CSV、账号密码或密钥。

## Local Files

| Source | Role | Contains Sensitive Data | Git Policy |
|---|---|---:|---|
| `config.json` | Business rules and campaign whitelist | campaign IDs and operational switches | committed for now, no secrets |
| `config.example.json` | Safe example config | no | committed |
| `.env` | local WB token | yes | never commit |
| `logs/monitor.db` | SQLite runtime and audit data | may contain campaign history | never commit |
| `logs/*.csv` | diagnostic exports | may contain campaign history | never commit |
| `logs/*.log` | process logs | may contain operational details | never commit |
| `logs/*.lock`, `logs/*.heartbeat` | process control | no meaningful business data | never commit |
| `logs/bid_monitor.heartbeat` | bid monitor process heartbeat | no meaningful business data | never commit |
| `logs/bid_monitor_supervisor.log` | bid monitor restart log | may contain operational details | never commit |

## Wildberries Open API

Current code uses WB API token through the `Authorization` header. Token is loaded from `.env` or environment variable `WB_API_TOKEN`.

| Endpoint | Current Use | Read/Write | Risk |
|---|---|---|---|
| `GET /api/advert/v2/adverts` | campaign state, settings, current bids | read | medium |
| `GET /adv/v1/budget` | campaign budget | read | medium |
| `POST /adv/v1/budget/deposit` | top up campaign budget | write | critical |
| `GET /adv/v0/start` | start campaign | write | critical |
| `GET /adv/v3/fullstats` | campaign stats | read | medium |
| `GET /api/v1/supplier/stocks` | product stock | read | medium |
| `POST /adv/v0/normquery/list` | active/excluded search clusters | read | medium |
| `POST /adv/v0/normquery/get-bids` | current keyword bids | read | medium |
| `GET /api/advert/v0/bids/recommendations` | search-level and keyword recommendations | read | medium |
| `POST /adv/v0/normquery/bids` | set search keyword bids | write | critical |
| `PATCH /api/advert/v1/bids` | set placement bids | write | critical |
| `POST /adv/v1/normquery/stats` | keyword stats | read | medium |

## Seller Portal/Internal API

Current docs mention seller portal internal endpoint examples such as `/api/v1/advert/bids`. These are not currently implemented.

If future work requires seller portal cookie/session access:

- keep cookie storage outside Git;
- isolate it from WB open API token storage;
- put loading and redaction in `wb/core/security.py`;
- create a separate client such as `seller_portal_client.py`;
- never return cookies to UI/API responses;
- never write raw cookies to logs, SQLite, CSV, docs, or screenshots;
- require explicit approval before any seller portal write operation.

## Data Freshness And Decision Use

Budget and campaign state can be asynchronous after write operations. Live actions must include read-back verification:

- top-up: verify budget increased;
- campaign start: verify campaign status;
- bid update: verify bid value after delay.

Campaign statistics can lag or differ from seller UI. Automation should prefer conservative decisions when data is missing or stale.

Keyword statistics in `bid_checks.stats_json.metrics` are cumulative for the requested API date window and must not be summed across checks. They are used for long/recent keyword scoring only. Post-bid attribution uses `keyword_bid_observations`: action-day latest cumulative metrics minus the verified action-time daily baseline, plus one latest daily counter snapshot for every later natural day. `keyword_daily_metrics` stores those daily counters independently from `keyword_rank_history`, because WB may omit `avgPos` while still returning valid funnel metrics. The in-progress current Moscow day is treated as partial rather than a missing completed date. It never subtracts two rolling-window totals. Missing completed-day snapshots, counter regression, and funnel contradictions remain explicit hard holds. The dashboard renders the stored result and must not repair or rescore these samples.

`bid_actions.message` stores additive write-audit fields for keyword actions: `action_class`, same-day normal/safety/total attempt counts before the write, and the applied limit. Failed `dry_run=false` calls are attempts and count toward limits; dry-run records and hold checks do not.

## Ownership

- `core/wb_api_client.py`: raw API transport and endpoint wrappers.
- `core/security.py`: token/cookie loading and redaction.
- `storage/sqlite_store.py`: SQLite persistence.
- `storage/csv_exporter.py`: CSV diagnostic exports.
- `services/*`: decision-ready data composition.
- `actions/*`: audited write execution.

## Future API Boundary

Phase 10 adds pure API route helpers under `wb/api/`. These helpers are not an
enabled HTTP server. Write-like API requests currently enqueue action/audit
records only; they do not execute WB budget top-ups, campaign starts, or bid
updates.
