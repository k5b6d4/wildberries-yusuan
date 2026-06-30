# Action And Audit Design

本文定义未来真实写操作的统一入口和审计设计。当前阶段只做设计和骨架，不改变现有执行路径。

## Current Implementation Status

Phase 6 has added:

- `wb/actions/audit_log.py`: action request, audit event, and verification models plus SQLite helpers.
- `wb/actions/action_queue.py`: queue recording helper.
- `wb/actions/action_executor.py`: blocked executor stub that records intent but refuses live execution.
- `migrations/003_action_audit.sql`: draft audit table migration.

Current live budget and bid writes still use their existing paths. They are not routed through `action_executor.py` yet.

## Action Scope

必须进入 action/audit 的操作：

- 广告预算充值。
- 广告计划启动。
- 搜索关键词出价修改。
- 推荐位出价修改。
- 白名单、开关、阈值等关键配置修改。
- 未来批量配置修改。
- 未来 seller 后台 cookie 驱动的任何写操作。

不需要进入 action/audit 的操作：

- 普通只读状态查询。
- UI 静态页面访问。
- 技术日志写入。
- heartbeat 更新。

## Required Audit Fields

```text
id
created_at
requested_by
source
action_type
scope_type
scope_id
campaign_id
nm_id
placement
norm_query
previous_value_json
requested_value_json
final_value_json
reason
rule_name
dry_run
requires_approval
approval_status
approved_by
approved_at
executor
idempotency_key
status
wb_request_id
wb_response_json
verification_status
verification_json
error_message
```

## Action Types

```text
budget_topup
campaign_start
set_keyword_bid
set_recommendation_bid
config_update
campaign_whitelist_add
campaign_whitelist_update
campaign_whitelist_delete
```

## Execution Flow

```text
web/api/jobs
  -> services validate business request
  -> action_queue create action request
  -> audit_log record requested action
  -> action_executor checks dry_run, approvals, limits, idempotency
  -> domain action executes WB/local write
  -> verification reads back state
  -> audit_log records final result
```

## Approval Policy

Recommended defaults:

- `budget_topup`: automated approval allowed only when existing budget rules pass and config allows live mode.
- `campaign_start`: automated approval allowed only after top-up verification and `auto_start_zero_budget=true`.
- `set_keyword_bid`: requires explicit `--apply` or UI/API approval, explicit campaign scope, and search-only scope.
- `set_recommendation_bid`: requires explicit `--apply` or UI/API approval, explicit campaign scope, and recommendation-only scope.
- `config_update`: requires audit; changes to `dry_run`, thresholds, daily caps, white list enabled state, or `auto_start_zero_budget` require confirmation.

## UI Policy

UI must not directly call:

- `topup_campaign`
- `start_campaign`
- `set_keyword_bids`
- `set_recommendation_bid`

UI may only:

- show calculated decisions;
- show pending action requests;
- request an action through services;
- approve or reject action requests when authorization is implemented.

## Dry-Run And Apply Policy

Existing safety semantics are binding:

- Budget monitor uses `config.json` `dry_run`.
- Bid monitor defaults to monitor-only.
- Live bid writes require `--apply`.
- Live bid writes require explicit search or recommendation scope.
- Applying to all campaigns remains blocked unless `bid_automation.allow_apply_all_campaigns=true`.

Future APIs must preserve these semantics. Any UI/API command that maps to a live write must carry an explicit `dry_run=false` or approval state and must be rejected by default when ambiguous.

## Idempotency

Every write action should have an idempotency key based on:

- action type;
- campaign id;
- nm id where applicable;
- placement;
- norm query where applicable;
- target value;
- rule version;
- action date or cooldown window.

The executor must refuse duplicate live actions inside the configured cooldown unless an explicit override exists and is audited.

## Verification

Every live action must have a read-back verification step:

- budget top-up: re-read budget until increase or timeout;
- campaign start: re-read campaign status until active or timeout;
- keyword bid update: re-read keyword bids;
- recommendation bid update: re-read campaign `nm_settings[].bids_kopecks.recommendations`;
- config update: re-read config from disk and validate schema.

## Storage

Initial storage can remain in `logs/monitor.db`, but migrations should eventually create dedicated audit tables:

```text
action_requests
action_audit_events
action_verifications
```

CSV export can remain a derived diagnostic output. SQLite is the source of local audit history.
