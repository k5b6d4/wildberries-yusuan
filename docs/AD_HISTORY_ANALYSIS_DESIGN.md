# Advertising History Analysis Design

Purpose: define the ownership, source-of-truth data contract, and safety
requirements for the advertising-history analysis role. This role turns local
monitor history into reproducible analysis; it does not operate monitors or
change live advertising state.

This document contains no token, cookie, account credential, SQLite dump, CSV
export, runtime log, or seller data. Those local artifacts must never be
committed.

## Role Boundary

The advertising-history analysis role may:

- read a local copy of the persisted history using read-only database access;
- define metrics, quality checks, report queries, and visual analysis plans;
- add analysis-only code under `wb/analytics/` and focused tests when that work
  is explicitly requested;
- produce reports that identify the date range, filters, source tables, metric
  definitions, and data limitations.

The role must not:

- call a WB write API or run a command with `--apply`;
- start, stop, reconfigure, or concurrently access a running monitor;
- change budget top-up rules, campaign-start behavior, bid rules, or web UI
  behavior;
- edit `config.json`, `.env`, `logs/`, a SQLite database, or CSV runtime data;
- persist credentials, raw API responses, or copied production datasets in the
  repository.

`docs/WEB_ANALYTICS_DESIGN.md` owns dashboard presentation and web-facing data
composition. This document owns historical-analysis method and metric
definitions. `docs/WB_PROMOTION_RULES.md` and
`docs/BID_AUTOMATION_RULES.md` remain the business-rule authorities.

## Canonical Local Sources

The current monitor stores its durable local history in
`logs/monitor.db`. SQLite is the analytical source of truth. The following CSV
files are diagnostic exports only and must not be treated as an independent
source of truth:

- `logs/checks.csv`
- `logs/actions.csv`
- `logs/daily_campaign_history.csv`

`config.json` is useful for current campaign labels and rule context, but it is
not a historical configuration snapshot. An analysis must not infer that the
current configuration was in effect for every historical row.

If `logs/monitor.db` does not exist, a table is absent, or its requested period
has no rows, the report must say that the required history is unavailable. It
must not fabricate a zero-filled business result.

## Persisted Tables And Grain

### Budget Monitoring

| Table | Grain | Current fields useful for analysis | Correct use |
|---|---|---|---|
| `checks` | One budget-monitor observation per campaign per check cycle | `checked_at`, `date`, campaign identity, stock, `budget_total`, `spend`, `order_sum`, `orders`, `views`, `ctr`, `spend_share_pct`, `decision`, `blockers`, `dry_run` | Intraday state and decision timeline. |
| `daily_campaign_history` | One latest observation for each `(date, campaign_id)` | Same budget, inventory, statistics, decision, and blocker fields as `checks` | Daily campaign snapshot and daily trend source. It is updated during the day, not an immutable end-of-day close. |
| `actions` | One budget top-up or campaign-start attempt/verification | `action_date`, `checked_at`, campaign identity, `action`, `amount`, `dry_run`, `success`, `message` | Operation history, success/failure rate, and confirmed spending actions. |
| `system_events` | One monitor operational event | `checked_at`, `level`, `message` | Availability and diagnostic context only, not a commercial KPI source. |

`spend`, `order_sum`, `orders`, and `views` are current-day cumulative WB
statistics when the monitor checks a campaign. Never sum them across multiple
`checks` rows. For daily reporting, use the one row in
`daily_campaign_history` per campaign and date, then disclose that it is the
last observed snapshot rather than an independently reconciled close.

### Bid Monitoring

| Table | Grain | Current fields useful for analysis | Correct use |
|---|---|---|---|
| `bid_checks` | One evaluated bid context per rule, campaign, item, placement, and optional normalized query | `checked_at`, `date`, `rule_name`, campaign and item identity, `placement`, `norm_query`, bids, `delta`, score, grade, decision, reason, rank fields, `stats_json`, `dry_run` | Decision volume, recommendation distribution, and context timeline. |
| `bid_actions` | One submitted bid action attempt | `action_date`, `checked_at`, rule/context identity, `action`, `previous_bid`, `new_bid`, `delta`, `dry_run`, `success`, `message` | Applied-change, failure, and cooldown analysis. |

`stats_json` is an implementation detail with no versioned analytics schema.
Before using it, the analysis must inspect the available shape, validate every
field, and report missing or incompatible values. It must not assume a field is
available for all historical rows.

### Optional Audit Tables

When action-audit migrations have been applied, the database can also contain
`action_requests`, `action_audit_events`, and `action_verifications`. Their
meaning and retention are governed by `docs/ACTION_AUDIT_DESIGN.md`. Use them to
explain approved high-risk action lifecycles, not to invent a second record of
budget or bid outcomes.

## Metric Contract

Every analysis must label its scope with a date range, timezone, campaign/item
filters, dry-run treatment, and the tables used. The configured timezone is
normally `Europe/Moscow`; stored timestamps are text and must be parsed before
aggregation.

### Budget Metrics

- Daily spend, order amount, order count, views, CTR, and spend share: aggregate
  daily snapshots only across the selected campaign set. Do not add repeated
  intraday values from `checks`.
- Budget and stock trend: use `daily_campaign_history` for daily comparison and
  `checks` only when a clearly marked intraday timeline is needed.
- Top-up amount and count: filter `actions` to `action = 'topup'`, then report
  attempted, successful, failed, and dry-run counts separately. Production
  results require `dry_run = 'false'`; a success metric requires
  `success = 'true'` unless the report explicitly analyzes uncertain outcomes.
- Campaign start behavior: report `start_request` and `start_verify` events
  separately. A request is not proof that a campaign became active.
- Decisions and blockers: count the stored values as observed monitor outputs;
  do not reinterpret them as a recommendation to change the underlying rules.

### Bid Metrics

- Recommendation volume: group `bid_checks` by `rule_name`, placement, decision,
  grade, and reason, retaining campaign/item/query context where relevant.
- Applied bid changes: filter `bid_actions` to `dry_run = 'false'` and separate
  successful and failed writes. Use `previous_bid`, `new_bid`, and `delta` for
  distribution analysis, not as revenue or cost figures.
- Dry-run recommendations must be reported separately from live actions.
- Any effectiveness claim requires an explicit before/after window, a stated
  attribution limitation, and validated compatible statistics. A bid action by
  itself does not prove an effect on spend, orders, or CTR.
- Search-keyword checks contain cumulative counters for their requested date
  window. Preserve signed before/after deltas and reject mismatched windows,
  counter regressions, and impossible incremental funnels before classifying an
  action as effective, neutral, or harmful; never sum cumulative checks.

## Data Quality And Safety Checks

Before publishing an analysis, verify:

1. Required tables exist and the selected date range has expected coverage.
2. Campaign IDs, item IDs, placements, rule names, and normalized queries are
   used as dimensions rather than display labels alone.
3. Timestamps are parsed consistently in the configured timezone.
4. Missing, null, malformed, negative, or stale values are counted and
   disclosed rather than silently converted to zero.
5. `dry_run` is explicitly filtered or segmented in every action metric.
6. Database and CSV data are not combined in a way that double-counts the same
   monitor event.
7. Action messages and `stats_json` are treated as untrusted structured text;
   do not expose their raw contents in reports, logs, or Git commits.

Use a read-only SQLite connection and `PRAGMA query_only = ON`. The analysis
must never run migrations, issue writes, change journal settings, or hold a
long transaction against the live monitor database. When a consistent snapshot
is required, work from an operator-provided copy outside the repository.

## Deliverables

Analysis deliverables should normally include:

- a source inventory and coverage check;
- reproducible read-only query or analysis code without real data;
- a metric dictionary and aggregation logic;
- report tables or chart specifications;
- a limitations section covering monitor cadence, daily-snapshot semantics,
  missing data, dry-run rows, and non-causal interpretation.

Any proposal to add retention, new persistence fields, a warehouse, new
dashboard endpoints, or automated rule changes is outside this role's default
scope. It requires a separate approved design and implementation task.

## Change Checklist

Before the role commits code or documents:

1. Confirm the work is analysis-only and does not alter budget, bid, web, or
   dispatcher behavior.
2. Confirm no `logs/`, `.env`, database file, CSV export, token, cookie,
   password, key, or local cache is staged.
3. Review the staged file list and diff; never use `git add .` in a dirty
   workspace.
4. Run focused tests or a read-only syntax check for changed analysis code.
5. Report the exact metrics added and their data-quality limitations.
