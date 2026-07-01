# Project Areas

Last updated: 2026-06-30, Europe/Moscow.

Purpose: keep this repository organized as it grows from a budget monitor into a broader WB promotion operations app.

## Current Product Direction

Long-term target: one local app or small dashboard for WB promotion aggregation and automation.

The app should eventually combine:

- budget monitoring and auto top-up
- campaign state monitoring
- search keyword bid scoring and bid automation
- recommendation placement bid testing
- reporting and diagnostics
- configuration and whitelist management

## Business Areas

### 1. Budget Automation

Responsibility:

- monitor whitelisted campaigns
- check budget balance and campaign status
- top up campaign budget when budget rules pass
- start paused campaigns when budget is zero and auto-start is allowed

Current files:

- `wb_ad_budget_monitor.py`
- `web_dashboard.py`
- `config.json`
- `README.md`
- `docs/CURRENT_CONTEXT.md`

Rules:

- Budget rules stay independent from bid rules.
- Budget automation may reuse shared API and logging code, but its decision logic must not depend on keyword bid scores.
- Existing stock, spend-share, no-order-spend, duplicate-SKU, cooldown, and top-up cap rules remain budget-specific.

Future module direction:

```text
budget/
  monitor.py
  rules.py
  actions.py
```

### 2. Search Keyword Bid Automation

Responsibility:

- read manual CPM search keyword clusters
- score active keywords from historical and recent performance
- read real-time keyword `R50/R61/R76` recommendation values
- update keyword bids according to `搜索关键词出价 1.0`
- optionally disable poor keyword clusters after explicit rule validation

Current file:

- `wb_bid_monitor.py`

Rules:

- Source of truth: `docs/BID_AUTOMATION_RULES.md`.
- This area must stay separate from recommendation placement bidding.
- Search keyword recommendations must not be used as recommendation placement targets.

Future module direction:

```text
bids/
  search_keyword_rules.py
  search_keyword_monitor.py
  search_keyword_actions.py
```

### 3. Recommendation Placement Bid Automation

Responsibility:

- read recommendation placement current bid
- monitor recommendation placement performance when placement-level statistics are validated
- make small controlled recommendation bid changes according to `推荐出价 1.0`

Current file:

- `wb_bid_monitor.py`

Rules:

- No separate recommendation-placement competitive/leader/top recommendation price has been confirmed through the open API.
- Do not use search keyword `R50/R61/R76` as recommendation placement targets.
- Default behavior is small step testing, not recommendation-price following.

Future module direction:

```text
bids/
  recommendation_rules.py
  recommendation_monitor.py
  recommendation_actions.py
```

### 4. Data Sources And API Access

Responsibility:

- document what can be read from the open WB API
- document what requires seller-portal login state/cookies
- isolate API request logic and retry behavior
- avoid leaking tokens, cookies, logs, or DB files

Known split:

- Open API can read current campaign bids, search keyword recommendations, keyword lists, current keyword bids, keyword statistics, and budget/campaign data.
- Seller portal internal API is required for backend-page-only bid cards such as `/api/v1/advert/bids` when exact seller-portal card values are needed.
- `.env`, cookies, `logs/`, SQLite DB, and CSV exports must not be committed.

Future module direction:

```text
core/
  wb_api_client.py
  config_loader.py
  db.py
  time_utils.py
```

Optional future document:

```text
docs/DATA_SOURCES.md
```

### 5. Analytics And Reporting

Responsibility:

- keyword scoring
- campaign performance summaries
- recommendation-price history once locally collected
- bid action impact analysis
- budget and bid combined reporting without merging their decision rules

Future module direction:

```text
analytics/
  keyword_scoring.py
  campaign_reports.py
  bid_history.py
```

### 6. Web App / Dashboard

Responsibility:

- show live state, rules, recommendations, and action history
- allow explicit user-controlled actions
- keep live-spend operations visible and auditable

Current file:

- `web_dashboard.py`

Future module direction:

```text
web/
  dashboard.py
  static/
  templates/
```

## Document Areas

Use these documents as the project memory layout:

- `docs/ARCHITECTURE.md`: target runtime layers, package responsibilities, compatibility policy, and migration snapshot.
- `docs/MIGRATION_PLAN.md`: phased migration plan, hard limits, completed phases, and remaining architecture work.
- `docs/ACTION_AUDIT_DESIGN.md`: action queue, audit fields, approval policy, and write-safety boundaries.
- `docs/DATA_SOURCES.md`: exact endpoint inventory, payload notes, authentication requirements, and data ownership.
- `docs/WEB_ANALYTICS_DESIGN.md`: dashboard statistics, reporting views, web data boundaries, and UI safety rules.
- `docs/CURRENT_CONTEXT.md`: current repository state, latest operational decisions, and temporary context.
- `docs/WB_PROMOTION_RULES.md`: WB official promotion behavior, source links, stable API conclusions, and constraints from WB docs.
- `docs/BID_AUTOMATION_RULES.md`: project-owned bid scoring, bid action rules, cooldowns, and execution guardrails.
- `docs/PROJECT_AREAS.md`: business-area classification and future module boundaries.

Current supporting documents:

- Budget top-up and campaign start rules are currently covered by `README.md`, `docs/CURRENT_CONTEXT.md`, and the budget sections of `docs/WB_PROMOTION_RULES.md`; split them into a dedicated document only if that file is created later.
- `docs/DATA_SOURCES.md`: exact endpoint inventory, payload notes, and authentication requirements.

## Implementation Policy

- Keep budget automation and bid automation in separate modules.
- Use shared `core/` helpers for API requests, config, DB, logging, and time handling.
- Every live-spend action must have a monitor-only path first.
- Every automatic action must be logged with input data, decision, previous value, new value, API response, and verification result.
- Keep generated data out of Git:
  - `.env`
  - `logs/`
  - `logs/monitor.db`
  - `logs/*.csv`
  - `__pycache__/`
  - `*.pyc`
