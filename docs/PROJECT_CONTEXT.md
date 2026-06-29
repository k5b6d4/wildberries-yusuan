# Wildberries 广告预算监控项目上下文

本文用于 GitHub 上下文管理，记录当前项目架构、业务规则、历史决策和运维注意事项。运行日志、API token、历史充值数据不进入仓库。

## 项目目标

本项目用于监控 Wildberries 广告计划的当日付费占比、预算余额、库存和计划状态。当计划满足风控规则时，自动追加广告预算，并在预算耗尽导致暂停时尝试重新启动计划。

统计口径统一为俄罗斯时间当天 `00:00` 到当前时刻。

## 当前文件结构

```text
wb_ad_budget_monitor.py       主监控程序，负责查询 API、判断、充值、启动、写日志
web_dashboard.py              本地网页控制台，查看实时数据、操作历史、管理白名单
run_monitor_supervisor.ps1    Windows 守护脚本，主监控退出或心跳超时后自动重启
run_dashboard.ps1             本地网页控制台启动脚本
config.json                   业务规则和广告计划白名单
README.md                     运行说明
.gitignore                    忽略密钥、日志、运行数据
logs/                         本地运行数据目录，不提交 GitHub
.env                          本地 WB API token，不提交 GitHub
```

## 运行组件

### 主监控

主监控由 `wb_ad_budget_monitor.py` 执行，通常通过 `run_monitor_supervisor.ps1` 启动。

主要职责：

```text
1. 每 5 分钟读取 config.json
2. 拉取广告计划详情、预算、当日统计、库存
3. 执行白名单、同型号去重、库存、付费占比、预算和每日上限判断
4. 满足条件时充值 1000 卢布
5. 预算到账确认后，如需要则启动计划
6. 记录 checks/actions/daily history/system events
```

### 本地网页控制台

`web_dashboard.py` 绑定本机：

```text
http://127.0.0.1:8787
```

功能：

```text
实时查看心跳、今日充值、白名单计划数据
查看充值和启动操作历史
查看每日历史快照
手动添加、启用、停用、删除白名单计划
```

网页只管理配置和查看数据，不直接手动充值。

## 当前核心规则

### 白名单

只处理 `config.json` 中 `campaigns` 里的计划，且 `enabled != false`。

### 同型号去重

如果同一个 SKU/型号对应多个广告计划：

```text
只允许俄罗斯时间当日广告费用最高的计划进入自动预算判断
其他同型号计划直接跳过
```

日志中的判断为：

```text
duplicate_sku_lower_spend
```

### 库存规则

```text
普通 SKU：可售库存 quantity >= 30
RDYJ 开头 SKU：跳过库存判断
```

网页库存显示为：

```text
可售库存 / 总库存
quantity / quantity_full
```

程序风控使用的是左侧可售库存 `quantity`。

### 付费占比规则

有订单金额时：

```text
付费占比 = 今日广告费用 / 今日广告订单金额 * 100%
付费占比 < 25% 才允许继续
```

无订单金额时：

```text
今日广告费用 + 1000 < 2200
```

### 预算规则

```text
进行中计划：预算余额 < 150 时，充值 1000 卢布
暂停/启动中计划：预算余额 = 0 时，充值 1000 卢布，然后尝试启动
暂停/启动中计划：预算余额 > 0 时，不重复处理
```

所有白名单计划当前都允许：

```json
"auto_start_zero_budget": true
```

### 每日风控上限

```text
全账户每日自动充值上限：100000 卢布
单计划每日自动充值上限：30000 卢布
单计划每日最多充值次数：30
同一计划 5 分钟内不重复充值
```

这些上限只统计程序自动充值，不统计人工后台充值。

## API 使用

主要使用 Wildberries 广告和统计接口：

```text
GET  /api/advert/v2/adverts
GET  /adv/v1/budget
POST /adv/v1/budget/deposit
GET  /adv/v0/start
GET  /adv/v3/fullstats
GET  /api/v1/supplier/stocks
```

充值资金来源实测使用：

```json
{"type": 1}
```

该来源对应账户中的 `net` 余额。

## 数据存储

程序主日志库：

```text
logs/monitor.db
```

同步导出 CSV：

```text
logs/checks.csv
logs/actions.csv
logs/daily_campaign_history.csv
```

这些运行数据不进入 GitHub。

## 守护和心跳

主监控写入：

```text
logs/monitor.heartbeat
```

守护脚本发现主程序退出或心跳超过配置时间未更新时，会重启主监控。

单实例锁：

```text
logs/monitor.lock
```

用于防止多个主监控同时运行导致重复充值。

## 已处理过的关键问题

1. **充值接口来源问题**
   - `type=0` 会报账户资金不足。
   - 实测 `type=1` 能从 `net` 余额扣款。

2. **充值预算到账延迟**
   - 某些充值接口初始返回 `total=0`，但几分钟后预算到账。
   - 当前逻辑会最多等待 120 秒确认预算增加，再继续启动。

3. **启动状态同步延迟**
   - WB 后台可能显示启动中，但 API 某一刻返回 `status=11`。
   - 当前逻辑会多次确认后才判定启动失败。

4. **同型号多计划重复烧预算**
   - 已加入同 SKU 去重，只保留当日广告费用最高的一条进入预算判断。

5. **网页表头遮挡**
   - 表头改为表格滚动区域内悬浮，避免遮挡数据。

6. **库存显示口径**
   - 页面显示 `可售/总库存`，风控使用 `可售库存 quantity`。

7. **英文判断不便阅读**
   - 网页端将判断和原因翻译成中文。

## 不提交到 GitHub 的内容

```text
.env
logs/
*.pyc
__pycache__/
```

`.env` 中包含 WB API token，必须只保留在本机。

## 常用命令

启动主监控守护：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_monitor_supervisor.ps1
```

启动网页控制台：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_dashboard.ps1
```

打开网页：

```text
http://127.0.0.1:8787
```

停止主监控和网页：

```powershell
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -match 'wb_ad_budget_monitor|run_monitor_supervisor|web_dashboard|run_dashboard' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

## 后续建议

```text
1. 如果计划数量明显增加，考虑把库存和广告统计拉取拆成更清晰的服务层。
2. 如果需要远程访问网页，必须先加认证，不要直接开放 0.0.0.0。
3. 如果要多人使用，建议把 config 管理从 JSON 文件升级到 SQLite 表。
4. 如果需要精细分析，可新增图表页和按 SKU 汇总页。
```
