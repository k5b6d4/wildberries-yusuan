# WB 广告预算监控

这个程序按俄罗斯时间当天 `00:00` 到当前时刻的数据监控白名单广告计划。满足规则时，会自动充值 `1000` 卢布；如果计划是预算烧完导致暂停，会充值后尝试重新启动。

项目架构、业务规则和历史决策整理见：

```text
docs/ARCHITECTURE.md
docs/CURRENT_CONTEXT.md
docs/MIGRATION_PLAN.md
docs/ACTION_AUDIT_DESIGN.md
docs/DATA_SOURCES.md
docs/WEB_ANALYTICS_DESIGN.md
docs/AD_HISTORY_ANALYSIS_DESIGN.md
docs/WB_PROMOTION_RULES.md
docs/BID_AUTOMATION_RULES.md
docs/PROJECT_AREAS.md
```

## 当前规则

- 只处理 `config.json` 里的白名单计划。
- `dry_run` 已按要求设为 `false`，运行后会真实充值和启动。
- 每次充值金额：`1000` 卢布。
- 进行中计划：预算余额 `<150` 才充值。
- 暂停计划：预算余额 `=0` 且其他条件通过时，充值后启动。
- 非 `RDYJ` SKU：可售库存 `quantity >= 30`。
- `RDYJ` SKU：跳过库存判断。
- 有订单金额时：今日付费占比 `<=22%`；`36847390`、`36847387` 单独为 `<=20%`，`37285761` 单独为 `<=18%`。
- 无订单金额时：`今日费用 + 1000 < 2200`。
- `37285761` 无订单时：当天广告费用达到 `1000` 后不再自动充值。
- 同一计划 5 分钟内成功充值过，不重复充值。
- 同一个型号/SKU 对应多个计划时，只允许今日广告费用最高的那条进入预算判断，其余同型号计划直接跳过。

## 运行

程序会优先读取本机 `.env` 里的 WB token。当前目录已经配置好 `.env`，正常情况下不需要每次手动输入 token。

如果以后要临时覆盖 token，可以在当前 PowerShell 窗口设置：

```powershell
$env:WB_API_TOKEN="你的WB API token"
```

只跑一次检查：

```powershell
python wb_ad_budget_monitor.py --once
```

持续运行，每 5 分钟检查一次：

```powershell
python wb_ad_budget_monitor.py
```

## 本地出价监控

手动 CPM 搜索关键词出价和推荐位出价使用独立程序，不和预算充值主程序混在一起。默认只监控并记录建议，不会写 WB 后台：

```powershell
python wb_bid_monitor.py --once --campaign-id 37073953
```

只跑搜索关键词规则：

```powershell
python wb_bid_monitor.py --once --campaign-id 37073953 --search-only
```

只跑推荐位规则：

```powershell
python wb_bid_monitor.py --once --campaign-id 37073953 --recommendation-only
```

真实改价必须显式加 `--apply`，并且必须指定计划 ID 和写价范围：

```powershell
python wb_bid_monitor.py --once --apply --campaign-id 37073953 --search-only
```

出价监控带自动重启守护运行，默认仍然是 monitor-only，不会真实改价：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_bid_monitor_supervisor.ps1
```

出价守护脚本会启动 `wb_bid_monitor.py`；如果出价程序断开、报错退出或心跳超时，会等待几秒后自动重启。守护日志和心跳写入：

```text
logs/bid_monitor_supervisor.log
logs/bid_monitor.heartbeat
```

预算监控带自动重启守护运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_monitor_supervisor.ps1
```

守护脚本会启动主程序；如果主程序断开、报错退出或窗口内进程结束，守护脚本会等待几秒后自动重启。守护日志写入：

```text
logs/monitor_supervisor.log
```

启动本地网页控制台：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_dashboard.ps1
```

浏览器打开：

```text
http://127.0.0.1:8787
```

网页控制台可以查看：

```text
实时状态
白名单计划实时数据
充值/启动操作历史
每日历史快照
```

也可以手动维护白名单：

```text
添加计划ID
停用/启用计划
删除计划
```

添加计划时会调用 WB API 验证计划存在；保存后会写入 `config.json`，主监控每一轮都会热加载配置，最多 5 分钟自动生效。

## 历史数据

日志会写入 `logs/` 目录：

```text
logs/checks.csv                 # 每次检查流水，适合排查当时为什么加/不加
logs/actions.csv                # 实际充值和启动操作历史
logs/daily_campaign_history.csv # 每日每条计划最新快照，适合长期分析
logs/monitor.db                 # SQLite 主日志库，CSV 是同步导出
logs/monitor.heartbeat          # 主程序心跳，供守护脚本判断是否卡死
logs/monitor.lock               # 单实例锁，防止重复运行导致重复充值
logs/bid_monitor.heartbeat      # 出价监控心跳，供出价守护脚本判断是否卡死
logs/bid_monitor.lock           # 出价监控单实例锁
logs/bid_monitor_supervisor.log # 出价守护脚本日志
```

### checks.csv

每次程序检查都会追加一行，包含：

```text
时间、日期、计划ID、计划名称、状态、SKU、nm_id、库存、预算余额、今日费用、订单金额、订单数、展示、CTR、付费占比、判断结果、拦截原因
```

### actions.csv

只有真实操作或 dry-run 模拟操作时才写入，包含：

```text
时间、计划ID、计划名称、动作类型、金额、是否 dry-run、是否成功、接口返回信息
```

动作类型包括：

```text
topup
start
```

### daily_campaign_history.csv

按 `日期 + 计划ID` 保存每天最新一条快照。程序当天多次运行时，会覆盖同一天同一计划的旧快照，只保留当天最新状态。

这个文件适合以后分析：

```text
每天每个计划费用变化
每天付费占比
预算不足频率
库存和广告表现关系
哪些计划经常被系统暂停
```

## 风控保护

程序现在有这些硬保护：

```text
单实例锁：同一目录只能运行一个主监控程序
接口限频退避：429/5xx 会重试并退避
SQLite 日志库：操作历史优先写入 logs/monitor.db
CSV 防公式注入：导出到 CSV 前会处理 Excel 公式前缀
充值确认：充值后最多等待 120 秒确认预算入账，确认后才启动
启动复查：启动请求后会按配置复查状态
心跳监控：守护脚本发现心跳超时会杀掉并重启主程序
同型号去重：同一 SKU 多个计划只处理今日费用最高的计划
```

每日充值上限在 `config.json` 里：

```json
"account_daily_topup_limit": 100000,
"campaign_daily_topup_limit": 30000,
"campaign_daily_topup_count_limit": 30
```

暂停计划自动重启不是默认全开。只有计划配置里显式写了：

```json
"auto_start_zero_budget": true
```

才会在 `状态=暂停` 且 `预算=0` 时自动充值并启动。当前白名单内所有计划都已开启这个权限，但仍必须先通过库存和付费占比规则。
