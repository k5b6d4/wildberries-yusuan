# WB Aggregation App Architecture

本文描述从当前本地 Wildberries 广告预算监控项目演进到小型聚合运营 App 的目标架构。当前阶段只定义边界和迁移方向，不改变现有业务逻辑。

## Current State

当前仓库仍以脚本为中心：

- `wb_ad_budget_monitor.py`: 预算监控主程序，包含 WB API 请求、配置读取、预算判断、真实充值、启动广告、SQLite/CSV 日志、心跳和单实例锁。
- `wb_bid_monitor.py`: 出价监控程序，包含搜索关键词出价规则、推荐位出价规则、统计读取、建议生成、真实改价和出价日志。
- `web_dashboard.py`: 本地 Web 控制台，展示状态、读取 SQLite、读写 `config.json` 白名单。
- `config.json`: 当前业务控制面，包含预算规则、出价规则、白名单和 `dry_run`。
- `logs/`: 本地运行数据，不进入 Git。
- `docs/`: 当前业务规则、上下文和项目边界文档。

当前最大架构风险是基础设施、规则、真实写操作、日志和 UI 编排混在大脚本中。迁移必须分阶段完成，避免同时存在两套完整可执行的预算或出价逻辑。

## Target Principles

1. 安全优先：任何真实充值、启动广告、改价、批量配置修改都必须可审计、可确认、可回滚。
2. 单一真实写入口：所有会改变 WB 后台或本地关键配置的操作最终必须经过 `wb/actions/`。
3. UI 不直连高风险函数：Web/API 只能调用 services，不能直接调用 `topup_campaign`、`start_campaign`、`set_keyword_bids`、`set_recommendation_bid`。
4. 预算和出价保持分离：预算自动化不依赖关键词评分，出价自动化不混入预算充值判断。
5. 新结构先做 wrapper：第一阶段只建立目录和转发层，不移动核心逻辑，不改 import，不改默认运行行为。
6. token/cookie 隔离：WB token 只从本地环境或本地 secret 文件读取，不进入 Git、日志、SQLite、CSV、配置或 UI 响应。

## Target Runtime Layers

```text
web / api / jobs
        |
        v
services
        |
        +--> budget rules / bid rules / analytics
        |
        v
actions / audit
        |
        v
core wb_api_client / storage
        |
        v
Wildberries APIs / local SQLite / local CSV
```

## Package Responsibilities

### `wb/core/`

通用基础能力：

- WB API client
- config loader
- config schema
- DB connection helpers
- migrations runner
- logging helpers
- time helpers
- security and credential loading

不得放入预算判断、出价策略或 UI 逻辑。

### `wb/budget/`

预算业务域：

- 预算读取和监控
- 库存、付费占比、每日充值上限等预算规则
- 充值和启动广告的动作模型
- 预算任务需要的业务模型

不得依赖关键词评分、推荐位出价规则或 Web handler。

### `wb/bids/`

出价业务域：

- 搜索关键词出价规则
- 推荐位出价规则
- 出价建议、冷却、每日次数限制
- 真实改价动作的业务模型

搜索关键词和推荐位必须继续分开。不得混入预算充值判断。

### `wb/services/`

业务编排层：

- 给 Web、API、jobs 提供稳定调用面
- 组合 config、rules、storage、actions
- 执行前做权限、dry-run、审批、范围校验

UI/API/jobs 不应越过 services 调用底层高风险函数。

### `wb/actions/`

真实写操作统一入口：

- 广告预算充值
- 广告计划启动
- 搜索关键词改价
- 推荐位改价
- 批量配置修改

所有 action 必须生成审计记录。未来可以扩展为 action queue、审批流和重放/补偿机制。

### `wb/jobs/`

周期任务层：

- budget job
- bid job
- report job
- scheduler

jobs 只负责调度和错误处理，不写业务规则。

### `wb/api/`

未来统一后端 API：

- 面向本地 Web、小程序或其他前端
- 不直接持有 WB token
- 不直接执行 WB API 写操作
- 所有写操作走 services/actions

### `wb/web/`

本地控制台：

- 展示状态
- 展示历史和审计
- 发起配置变更或动作请求

Web 层不直接执行真实充值、启动广告或改价。

### `wb/storage/`

本地存储：

- SQLite store
- CSV exporter
- snapshots
- export/report helpers

storage 不做业务判断。

## Target Directory

```text
wb/
  core/
  budget/
  bids/
  analytics/
  services/
  actions/
  jobs/
  api/
  web/
  storage/
docs/
tests/
migrations/
config.json
config.example.json
```

## Phase 1 Compatibility Policy

本阶段新增的 `wb/` 模块只做轻量 wrapper 或占位骨架：

- 不复制旧业务逻辑。
- 不移动旧文件。
- 不替换旧入口。
- 不改变 `dry_run` 或 `--apply` 语义。
- 不让 UI 增加真实花钱入口。
- 不产生第二套完整可执行预算逻辑或出价逻辑。

后续阶段只有在测试覆盖和审计设计到位后，才逐步把函数从旧脚本迁移到新模块。

## Current Migration Snapshot

As of phase 8 on `architecture-refactor`:

- root monitor files are compatibility entrypoints;
- budget and bid orchestration live in `wb/services/`;
- local job loops live in `wb/jobs/`;
- dashboard implementation lives in `wb/web/dashboard.py`;
- action/audit exists as a blocked recording skeleton and does not execute live writes;
- config schema, migrations, and API route helpers exist but are not automatically enabled at runtime.
