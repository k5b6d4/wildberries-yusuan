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

## Data Sources

Primary local sources:

- `config.json`: whitelist and rule configuration.
- `logs/monitor.db`: checks, actions, campaign snapshots, bid decisions, and action audit tables when migrations are applied.
- `logs/checks.csv`: derived diagnostic export.
- `logs/actions.csv`: derived action export.
- `logs/daily_campaign_history.csv`: derived daily snapshot export.

External API data should reach the dashboard through services only. The dashboard must not hold raw tokens or cookies.

## View Plan

### Overview

Purpose: fast operational summary.

Suggested cards and tables:

- monitor heartbeat age;
- enabled campaign count;
- active/paused campaign counts;
- today's successful top-up amount;
- today's top-up attempt count;
- campaigns blocked by risk rules;
- latest warnings, including negative budget and repeated top-up guardrails.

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

### Action Audit

Purpose: inspect high-risk action lifecycle.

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

### Reports

Purpose: compare trends without changing automation behavior.

Suggested reports:

- daily campaign spend trend;
- top-up frequency by campaign;
- blockers by day;
- bid recommendation changes by campaign;
- bid action impact after cooldown windows;
- budget and bid combined campaign diagnostics.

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

## Maintenance Checklist

When adding or changing dashboard statistics:

1. Identify the data source and owner.
2. Confirm whether the metric is read-only or action-driving.
3. Add service-level composition before UI wiring.
4. Add labels for stale, missing, or delayed data.
5. Add tests for formatter/service behavior where practical.
6. Verify no tokens, cookies, DB files, CSV exports, or logs are committed.

## Open Questions

- Whether dashboard statistics should use only SQLite or also live-read some WB state through services.
- Whether action/audit tables should become the only source for action history after migrations are auto-run.
- Whether bid action impact should be evaluated in web views or only in analytics/report jobs.
- Whether remote access will be supported; if yes, authentication must be designed before binding beyond localhost.
