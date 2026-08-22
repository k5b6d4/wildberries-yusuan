# Web Analytics Design

Purpose: maintain the design for dashboard statistics, reporting views, and web-facing data composition without mixing UI work into budget or bid decision logic.

This document is for web/dashboard data design only. It must not store tokens, cookies, passwords, account credentials, SQLite data dumps, CSV exports, or local runtime logs.

## Scope

The web dashboard should help operators inspect:

- budget monitor state;
- campaign whitelist state;
- budget top-up and campaign-start history;
- bid monitor recommendations and actions;
- action/audit history;
- daily campaign snapshots;
- combined budget and bid diagnostics.

The dashboard may show decisions, blockers, warnings, and recommendations. It must not bypass services or call raw write APIs directly.

## Non-Goals

- Do not implement WB API writes from the web layer.
- Do not expose WB API tokens or seller portal cookies.
- Do not make web forms the source of business rules without service validation and audit.
- Do not merge budget top-up rules with bid adjustment rules.
- Do not treat seller-wide order data as a budget automation signal until its source is validated.

## Runtime Boundary

```text
wb/web/dashboard.py
        |
        v
wb/services/
        |
        +--> wb/budget/
        +--> wb/bids/
        +--> wb/analytics/
        +--> wb/actions/
        |
        v
wb/storage/ + wb/core/
```

The web layer owns presentation, filters, pagination, and user-facing labels. Services own data composition and validation. Domain packages own decision rules.

## Local URL Contract

Local dashboard ports are part of the web app operating model:

- `http://127.0.0.1:8787/`: formal local dashboard entrypoint for day-to-day use.
- `http://127.0.0.1:8788/`: preview and test entrypoint for dashboard changes before promoting them to `8787`.

`web_dashboard.py` defaults to port `8787`. Preview runs should set `WB_DASHBOARD_PORT=8788`.

Documentation should reference `8787` as the stable user-facing URL and mention `8788` only as the preview/test URL. Do not create separate dashboard code paths for the two ports; they should run the same web entrypoint with different runtime port configuration.

## Data Sources

Primary local sources:

- `config.json`: whitelist and rule configuration.
- `logs/monitor.db`: checks, actions, campaign snapshots, bid decisions, and action audit tables when migrations are applied.
- `logs/monitor.heartbeat`: budget monitor heartbeat timestamp.
- `logs/bid_monitor.heartbeat`: bid monitor heartbeat timestamp.
- `logs/checks.csv`: derived diagnostic export.
- `logs/actions.csv`: derived action export.
- `logs/daily_campaign_history.csv`: derived daily snapshot export.

External API data should reach the dashboard through services only. The dashboard must not hold raw tokens or cookies.

Bid monitor fields displayed by the web layer come from stored bid checks and actions. In particular, post-change effect data should be read from `bid_checks.stats_json.bid_effect` and `bid_actions.message` when present. The web layer may translate and group those fields, but it must not recalculate bid decisions.

## View Plan

### Current Phase 1 Navigation

The local dashboard is a single-page app with these sections:

- Overview;
- Budget Monitor;
- Bid Monitor;
- Config Status.

Bid action records belong under Bid Monitor, not as a separate top-level page. This keeps recommendation context and submitted bid action history in the same operator workflow.

High-risk audit records are display-only. They should appear as compact summaries in Overview and as config-change audit records in Config Status, not as a separate top-level navigation page.

### Overview

Purpose: fast operational summary.

Suggested cards and tables:

- monitor heartbeat age;
- enabled campaign count;
- active/paused campaign counts;
- today's successful top-up amount;
- today's top-up attempt count;
- today's bid action count;
- budget monitor heartbeat state;
- bid monitor heartbeat state;
- campaigns blocked by risk rules;
- latest warnings, including negative budget and repeated top-up guardrails.
- recent failed operations with Chinese operator-facing labels;
- recent high-risk actions from the action/audit tables.

Token/API status may be displayed as configured or missing, but token values must never be rendered.

### Budget Monitor

Purpose: explain why each campaign did or did not top up.

Suggested fields:

- campaign id and name;
- status;
- SKU / nm id;
- budget total;
- stock quantity;
- today's spend;
- order amount;
- spend share;
- decision;
- blockers;
- last top-up time;
- 20-minute and 1-hour top-up attempt counts;
- daily amount and count usage.

Current UI notes:

- The Budget Monitor enable button toggles the campaign whitelist `enabled` state.
- A disabled whitelist campaign renders this control as `禁用`.
- The button must not call campaign-start functions.
- Blocking reasons and decisions are translated for operators when possible.

### Bid Monitor

Purpose: inspect bid recommendations before any live bid write.

Suggested fields:

- campaign id;
- nm id;
- placement;
- norm query;
- current bid;
- target bid;
- score and grade;
- R50 / R61 / R76 where available;
- recommendation bid decision;
- cooldown state;
- apply status;
- verification status.

Current UI notes:

- Campaigns are grouped first. Each campaign row is clickable and opens its bid detail section.
- Campaign grouping shows latest active search keyword count, latest recommendation-placement count, change count, disable-candidate count, effect-alert count, and monitor-only/apply state.
- Details show only the latest active search keyword state per `campaign_id + nm_id + keyword`; repeated historical check rows must not appear in this table.
- The keyword detail table shows current bid, keyword grade, current R price band derived from `current_bid` against R50/R61/R76, historical bid, latest submitted bid, `bid_effect.status`, `bid_effect.score`, `bid_effect.reason`, latest check time, latest action time, and monitor-only/apply mode.
- Historical bid and latest submitted bid should be composed from stored `bid_actions` for the same keyword when available. The web layer may fall back to `stats_json.bid_effect.last_previous_bid`, `last_new_bid`, and `last_action_at`, but must not recalculate bid decisions.
- Effect statuses such as pending window, provisional positive, invalid sample, window mismatch, counter regression, funnel inconsistency, inconclusive hold, downshift, waste watch, disable watch, effective, neutral, and lockout are display-only signals.
- Recommendation observation stages must distinguish `locked_until_24h`, `extended_to_48h`, `extended_to_72h`, and `inconclusive_hold`; the UI must not label every post-24-hour window as locked until 24h.
- Disable candidates are display-only unless a backend action/audit flow explicitly allows execution.
- Bid action records are displayed below the bid recommendation detail and include action type, old bid, submitted bid, target band, API result summary, verification result, and failure reason.

### Audit Records

Purpose: inspect high-risk action lifecycle when needed without making audit logs a primary operator workflow.

Suggested fields:

- action id;
- source;
- requested by;
- action type;
- scope;
- previous value;
- requested value;
- final value;
- approval status;
- execution status;
- verification status;
- error message.

Current high-risk action families:

- `budget_topup`;
- `campaign_start`;
- `set_keyword_bid`;
- `set_recommendation_bid`;
- `config_update`;
- `campaign_whitelist_add`;
- `campaign_whitelist_update`;
- `campaign_whitelist_delete`.

Current UI notes:

- There is no top-level Action Audit page in Phase 1.
- Overview may show recent high-risk actions as a compact read-only table.
- Config Status may show config and whitelist audit records below the configuration panels.

### Reports

Purpose: compare trends without changing automation behavior.

Suggested reports:

- daily campaign spend trend;
- top-up frequency by campaign;
- blockers by day;
- bid recommendation changes by campaign;
- bid action impact after cooldown windows;
- budget and bid combined campaign diagnostics.

### Config Status

Purpose: inspect configuration state and operator-editable whitelist scope.

Suggested fields:

- whitelisted campaign id and name;
- enabled flag;
- budget-zero auto-start allowance;
- budget dry-run/live state;
- bid monitor-only/apply state;
- keyword cooldown, legacy daily limit, and normal/safety/hard daily write-attempt limits;
- keyword write delay;
- keyword early-adjustment thresholds;
- keyword effect scoring enablement, observation window, lockout window, and sample thresholds;
- keyword disable enablement and minimum view/click thresholds;
- recommendation-placement step, daily limit, maximum observation hours, and maximum extensions;
- token configured/missing status without exposing token values.

Current UI notes:

- Whitelist add uses a modal.
- The add flow must validate through services and write config-change audit records.
- Config status may show safe threshold values, but sensitive credentials and runtime data dumps must not be displayed.

## Metrics Rules

- Use Moscow business day boundaries unless a view explicitly says otherwise.
- Keep budget and bid metrics separate by default.
- Label delayed or incomplete WB statistics clearly.
- Prefer campaign-level promotion metrics for budget diagnostics.
- Use seller-wide order data only as informational context until source alignment is validated.

## UI Safety

The dashboard must not directly call:

- budget top-up functions;
- campaign start functions;
- keyword bid write functions;
- recommendation bid write functions;
- raw config writes for sensitive fields.

Any future write-like UI action must go through services and action/audit helpers.

Buttons allowed in the current dashboard:

- navigation buttons;
- filters and placement selectors;
- read-only status buttons;
- campaign detail entry buttons;
- whitelist add modal controls routed through the existing config service and audit helpers.

Buttons that should not exist until the backend action/audit flow explicitly allows them:

- top up now;
- start campaign now;
- set keyword bid now;
- set recommendation bid now;
- disable keyword now;
- switch live/apply mode for bid automation.

Web rendering may display monitor-only/apply state, but it must not change dry-run/apply/live semantics.

## Maintenance Checklist

When adding or changing dashboard statistics:

1. Identify the data source and owner.
2. Confirm whether the metric is read-only or action-driving.
3. Add service-level composition before UI wiring.
4. Add labels for stale, missing, or delayed data.
5. Add tests for formatter/service behavior where practical.
6. Verify no tokens, cookies, DB files, CSV exports, or logs are committed.
7. Confirm the change works on preview port `8788` before promoting the same code to formal port `8787`.

## Current Implementation Snapshot

As of the current Phase 1 dashboard update:

- `8787` is the formal local dashboard URL.
- `8788` is the preview/test URL.
- Dashboard navigation uses Overview, Budget Monitor, Bid Monitor, and Config Status.
- Recent failed operations are translated to Chinese operator-facing text.
- Budget Monitor shows monitoring enablement as a colored config toggle button. Disabled whitelist campaigns render this control as `禁用`.
- Bid Monitor groups rows by campaign and lets operators open each campaign detail.
- Bid Monitor detail headers include ascending and descending sort controls.
- Bid action records are nested inside Bid Monitor.
- Bid Monitor reads `stats_json` so it can show target band, bid-effect status, effect score, effect reason, disable candidates, and effect alerts.
- Config Status has a whitelist add modal and records whitelist changes through the configured service/audit path.
- The web layer still does not expose direct budget top-up, campaign-start, keyword-bid, recommendation-bid, or keyword-disable execution buttons.

## Open Questions

- Whether dashboard statistics should use only SQLite or also live-read some WB state through services.
- Whether action/audit tables should become the only source for action history after migrations are auto-run.
- Whether bid action impact should be evaluated outside `wb/bids/`; the current dashboard only renders stored `bid_effect` results.
- Whether remote access will be supported; if yes, authentication must be designed before binding beyond localhost.
