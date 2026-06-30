# Architecture Migration Plan

本文定义从当前脚本式项目迁移到聚合运营 App 架构的分阶段计划。迁移必须保证安全、可回滚、可单独测试，并且不改变当前真实充值和出价安全语义。

## Current Branch Status

`architecture-refactor` 当前已经完成：

- Phase 0: architecture, migration, action/audit, and data-source documents.
- Phase 1: target package skeleton, safe compatibility wrappers, `config.example.json`.
- Phase 2: shared budget-side core utilities extracted into `wb/core/` and `wb/storage/`.
- Phase 3: budget models, rules, actions, and monitor orchestration extracted into `wb/budget/`.
- Phase 4: bid models, source reads, search keyword rules, recommendation rules, bid actions, and monitor orchestration extracted into `wb/bids/`.
- Phase 5: budget and bid orchestration moved behind `wb/services/`; CLI modules now call service entrypoints.
- Phase 6: action/audit models, queue helpers, blocked executor skeleton, and `003_action_audit.sql` migration draft added. Live writes are not routed through the executor yet.
- Phase 7: budget and bid monitor loops organized under `wb/jobs/`; business packages keep compatibility entrypoints.
- Phase 8: dashboard implementation moved to `wb/web/dashboard.py`; root `web_dashboard.py` is now a compatibility wrapper and dashboard uses service helpers for config/campaign/report boundaries.
- Phase 9: config schema validation, SQLite migration runner, migration SQL files, and expanded tests added. Schema/migration code is available but not auto-wired into startup.
- Phase 10: future API schemas, local auth helpers, and pure route helpers added. API write-like requests enqueue audit/action requests only and do not execute live WB writes.

仍未迁移：

- API HTTP server is not enabled.
- config schema and SQLite migrations are not automatically run by monitor startup.
- action/audit 尚未接管真实充值、启动广告或改价执行。

## Hard Limits

1. 不直接修改 `main` 分支。
2. 不修改 `bid-docs-before-refactor` 快照分支。
3. 架构迁移从 `bid-docs-before-refactor` 新建 `architecture-refactor` 分支执行。
4. 第一阶段只允许文档和低风险结构准备。
5. 不允许同时做文件迁移和新增功能。
6. 不允许同时改预算逻辑和出价逻辑。
7. 不允许让 UI 直接调用真实花钱函数。
8. 不允许提交 `.env`、`logs/`、SQLite DB、CSV、token、cookie、账号密码或密钥。
9. 不允许改变 `dry_run` / `--apply` 的安全语义。
10. 不允许让默认运行变成真实出价。

## Phase 0: Documents Only

目标：

- 新增架构说明。
- 新增迁移计划。
- 新增 action/audit 设计。
- 新增数据源说明。

允许：

- 新增 `docs/ARCHITECTURE.md`
- 新增 `docs/MIGRATION_PLAN.md`
- 新增 `docs/ACTION_AUDIT_DESIGN.md`
- 新增 `docs/DATA_SOURCES.md`

禁止：

- 修改业务代码。
- 修改 `config.json`。
- 修改启动脚本。
- 移动文件。

验证：

```powershell
git diff --check
git status --short
```

## Phase 1: Package Skeleton And Wrappers

目标：

- 建立未来 `wb/` 包结构。
- 建立 `tests/`、`migrations/` 骨架。
- 添加只转发到旧脚本的 wrapper。
- 保持旧入口不变。

允许：

- 新增 `wb/` 子目录和 `__init__.py`。
- 新增 wrapper 模块，导入并转发旧函数。
- 新增 `config.example.json`，不得包含真实计划 ID、token 或账号信息。
- 新增 `.gitkeep` 或 README 占位文件。

禁止：

- 从旧脚本复制大段业务逻辑。
- 改旧脚本 import。
- 改 `run_monitor_supervisor.ps1` 或 `run_dashboard.ps1`。
- 改 `config.json`。
- 创建新的默认真实写入口。

验证：

```powershell
python -m compileall wb
python -c "from wb.budget.budget_monitor import legacy_check_once; from wb.bids.bid_monitor import legacy_check_once; print('wrappers ok')"
python -c "import json; json.load(open('config.example.json', encoding='utf-8-sig')); print('example config ok')"
```

## Phase 2: Extract Core Utilities

目标：

- 将 API client、config loader、security、DB helper、CSV helper、time helper 从旧脚本抽到 `wb/core/` 和 `wb/storage/`。
- 旧脚本改为从新模块导入。

限制：

- 不改变 API endpoint、请求 body、重试策略、日志字段。
- 不改变 token 来源。
- 每次只迁移一类通用能力。

## Phase 3: Extract Budget Module

目标：

- 把预算判断迁移到 `wb/budget/budget_rules.py`。
- 把预算 action 壳迁移到 `wb/budget/budget_actions.py`。
- 保留旧入口作为 wrapper。

限制：

- 不改变充值条件。
- 不改变启动条件。
- 不改变 `dry_run`。
- 不产生第二套可执行预算主循环。

## Phase 4: Extract Bid Module

目标：

- 把搜索关键词规则迁移到 `wb/bids/search_keyword_bid_rules.py`。
- 把推荐位规则迁移到 `wb/bids/recommendation_bid_rules.py`。
- 把真实改价动作迁移到 `wb/bids/bid_actions.py`。

限制：

- 搜索关键词和推荐位保持分开。
- 不改变 `--apply`、`--campaign-id`、`--search-only`、`--recommendation-only` 的安全语义。
- 不允许默认真实改价。

## Phase 5: Services Layer

目标：

- Web、jobs、未来 API 统一调用 services。
- `budget_service`、`bid_service`、`config_service` 提供稳定接口。

限制：

- services 可以编排流程，但不能绕过 actions 执行真实写操作。

## Phase 6: Actions And Audit

目标：

- 引入 action request、action executor、audit log。
- 所有真实写操作都有统一审计字段。

限制：

- 先记录审计和兼容旧执行路径。
- 不在同一阶段改变真实执行语义。

## Phase 7: Jobs

目标：

- 抽出 scheduler、budget job、bid job。
- 保留根目录 PowerShell 脚本兼容。

## Phase 8: Web Dashboard

目标：

- 拆出 dashboard 到 `wb/web/`。
- Web 只调用 services。
- 配置修改走 `config_service` 和 audit。

## Phase 9: Tests, Schema, Migrations

目标：

- 增加最小测试基线。
- 增加 config schema。
- 增加 SQLite migrations。

最小测试：

- 预算判断。
- 出价目标计算。
- cooldown 和 daily limit。
- dry-run/apply 保护。
- config schema。
- action safety。

## Phase 10: API And Future Frontends

目标：

- 再考虑给 Web、小程序或其他前端提供 API。
- API 层只暴露 services，不持有 token，不直连 WB 写操作。
