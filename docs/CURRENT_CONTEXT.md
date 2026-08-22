# 当前上下文更新

更新时间：2026-07-01，时区：Europe/Moscow

本文记录最近一次同步到 GitHub 前的项目状态、业务规则和已确认结论。运行日志、数据库、CSV、API token 不提交仓库。

## 当前运行目标

项目用于监控 Wildberries 广告计划预算、库存、广告付费占比和计划状态。符合风控条件时，程序会从统一账户余额给广告计划追加预算，并在预算烧完导致计划暂停时尝试重新启动计划。

本地控制台：

```text
http://127.0.0.1:8787
```

## 文档和业务区域分工

当前仓库按“未来 WB 推广运营 app”的方向整理文档：

```text
docs/WB_PROMOTION_RULES.md   # WB 官方推广规则、接口结论、平台约束
docs/BID_AUTOMATION_RULES.md # 本地出价自动化策略版本：搜索关键词出价 1.0、推荐出价 1.0
docs/PROJECT_AREAS.md        # 预算、搜索出价、推荐出价、数据源、网页 app 的业务边界
```

当前已新增独立本地出价程序 `wb_bid_monitor.py`，不塞进预算监控主脚本。默认是 monitor-only，只记录搜索关键词和推荐位出价建议；真实写价必须显式使用 `--apply --campaign-id <计划ID>` 和明确范围参数。

出价监控已新增独立心跳和守护脚本：

```text
run_bid_monitor_supervisor.ps1
logs/bid_monitor.heartbeat
logs/bid_monitor_supervisor.log
logs/bid_monitor.lock
```

出价守护脚本只负责拉起和重启默认 monitor-only 的 `wb_bid_monitor.py`，不带 `--apply`，不改变真实写价安全语义。

2026-07-01 已补充出价真实执行保护：

```text
默认仍是 monitor-only
真实 apply 必须显式指定 campaign-id
搜索和推荐单独 apply 时使用 --search-only 或 --recommendation-only
搜索+推荐双范围 apply 必须显式使用 --apply-both-bid-scopes
当前允许真实 apply 的范围只包含：
  36275031
  37073953
apply 全部计划仍被 config 和守护脚本阻止
```

2026-07-01 direct search keyword bid update:

```text
Single-run RUB increase/decrease caps are removed for search keywords.
Eligible keywords now move directly to the selected live keyword band plus buffer.
Strict score gates choose the band:
  A: R76 + buffer
  B: R76 + buffer only when score >= 70 and order proof exists; otherwise R61 + buffer
  C: R61 + buffer only when score >= 55 and cart-add proof exists; otherwise R50 + buffer
  D/E: R50 + buffer or disable by the conservative E disable rule
Low-volume, cooldown, daily action limit, and apply scope protections still remain active.
```

2026-07-01 post-change effect scoring:

```text
Base keyword score decides A/B/C/D/E.
Post-change effect score decides whether the current bid band is worth keeping.
Evaluation uses the last successful set_keyword_bid action and the bid_checks snapshot from that action time.
Observation gate is staged:
  0-6h: hold normal changes and only collect post-action data
  6-12h: evaluate only with a strong signal, meaning at least 20 post-action clicks or any order
  12-24h: evaluate once there are at least 10 post-action clicks
  24h+: release the observation lock; if clicks are still below 10, mark low_sample rather than treating 50 as a real effect verdict
A after R76 can downshift to R61 if R76 brings clicks/spend but no conversion lift.
B after R76 can downshift to R61 if R76 does not produce orders.
C after R61 can downshift to R50 if it does not produce cart adds/orders.
D after R50 is marked waste_watch when it keeps spending without cart adds/orders.
E continues to use the conservative disable rule.
Effect downshifts have a 48-hour lockout before re-chasing a higher band.

2026-07-10 search keyword observation-lock update:

```text
Monitor cadence: 30 minutes.
Same campaign/nm/keyword daily successful write cap: 6.
After a real keyword bid write, normal small R-price following is protected by a staged observation lock:
  0-6h: hold
  6-12h: evaluate only if clicks >= 20 or orders > 0
  12-24h: evaluate if clicks >= 10
  24h+: release lock; clicks < 10 becomes low_sample
Early adjustment exception during the observation lock:
  0-6h requires target change >= 500 RUB and >= current bid 50%
  6h+ requires target change >= 200 RUB and >= current bid 20%
  A/B: upward only
  D/E: downward only
  C: no early exception
The legacy 90-minute cooldown remains only as a short technical fallback after the observation gate allows a write.
```

2026-07-03 search and recommendation dayparting guard:

```text
Time zone: Europe/Moscow.
Low traffic window: 01:00-06:00.
  Search keywords: do not chase R76; A/B are capped at R61 + buffer.
  Recommendation placement: do not automatically increase; controlled decreases remain allowed.
Transition window: 06:00-09:00.
  A keywords follow the normal rule and can still use R76 when eligible.
  B keywords do not chase R76 and are capped at R61 + buffer.
  C/D/E keep their normal lower-band logic.
Normal/high traffic: 09:00-00:00, including 20:00-23:00 evening peak.
  Existing grade, effect, cooldown, and daily-limit gates apply normally.

2026-07-03 recommendation placement price-discovery update:

Recommendation placement is separate from search keyword bidding.
The current goal is to discover a suitable recommendation bid, not to cap spend.
recommendation_daily_change_limit = 2, so each campaign/nm recommendation placement permits at most two live write attempts per day.
recommendation_cooldown_seconds = 7200, so the same campaign/nm recommendation bid can change at most once every 2 hours.
Successful recommendation writes now start a persistent 12h/24h observation window. Normal writes stay locked for 24 hours; the 12-hour checkpoint may only request a severe-deterioration rollback, and insufficient or confounded 24-hour samples extend by another 24 hours.
Per-change step and maximum step still apply.
Low-traffic guard still blocks automatic recommendation bid increases during 01:00-06:00; controlled decreases remain allowed.
```
```

保守版搜索关键词自动禁用条件：

```text
grade = E
views >= 300
clicks >= 20
orders = 0
atbs = 0
recent_orders = 0
recent_atbs = 0
```

禁用动作会先读取 WB 当前 minus list，再追加新禁用词并写回，避免覆盖已有禁用词。

当前搜索关键词出价时间规则：

```text
监控周期：30 分钟
同计划同关键词默认冷却：90 分钟
提前调整例外：目标价变化 >= 200 卢布且 >= 当前价 20%，并且方向符合等级
A/B：只允许提前向上
D/E：只允许提前向下
同计划同关键词每日成功改价上限：20 次
单轮不限制关键词总数，符合条件就改
真实写价时每个关键词间隔：5 秒
```

## 当前核心规则

```text
检查周期：5 分钟
统计日：俄罗斯时间当天 00:00 到当前时刻
单次自动充值：1000 卢布
进行中计划触发线：预算余额 < 300
暂停计划触发线：预算余额 = 0，并且 auto_start_zero_budget=true
普通 SKU 库存阈值：可售库存 quantity >= 30
RDYJ 开头 SKU：跳过库存判断
有广告订单金额：广告费用 / 广告订单金额 <= 22%
计划 36847390、36847387 单独覆盖为：广告费用 / 广告订单金额 <= 20%
计划 37285761 单独覆盖为：广告费用 / 广告订单金额 <= 18%
无广告订单金额：今日广告费用 + 1000 < 2200
计划 37285761 无订单时：当天广告费用达到 1000 后不再自动充值
账户每日自动充值上限：100000 卢布
单计划每日自动充值上限：30000 卢布
单计划每日自动充值次数上限：30 次
同一计划 5 分钟内成功充值过则不重复充值
```

同 SKU/型号如果对应多个广告计划，只让当天广告花费最高的一条进入预算判断，其余同型号计划直接跳过。

## 当前配置变化

本次本地配置中，以下计划相对上一版仓库状态已经启用：

```text
37801122 浴室层架-30GG-自-推荐
35895438 浴室层架 40G
```

这些属于当前 `config.json` 的白名单配置状态，不是运行日志。

## 广告出价接口结论

当前实际出价可以通过开放广告 API 读取，例如 `GET /api/advert/v2/adverts` 中的 `nm_settings[].bids_kopecks`。

后台页面展示的：

```text
竞争出价
领先者出价
头部出价
```

不是开放接口 `bids/recommendations` 的同一口径。已从 WB 推广前端代码确认，后台页面口径来自内部接口：

```text
/api/v1/advert/bids
```

字段对应关系：

```text
competitive / reachMin   = 竞争出价
leader / reachMedium     = 领先者出价
top / reachMax           = 头部出价
```

该内部接口用普通 WB API token 直接请求会返回 401，需要后台登录态/cookie。后续如果做出价监控，不能直接使用开放接口 `bids/recommendations` 当作后台页面的竞争出价。

已由后台页面对齐过的示例：

```text
37801122：竞争出价 194，领先者出价 204，头部出价 750
37454970：竞争出价 194，领先者出价 204，头部出价 750
37648081：竞争出价 198，领先者出价 207，头部出价 750
```

## 订单与销售额接口结论

开放统计订单接口与后台“订单列表/活跃订单/今日销售额”口径不完全一致。

2026-06-29 用户导出的订单列表 Excel 与开放统计 API 对比后，发现部分订单在开放统计 API 中缺失，不是简单 30 分钟延迟。因此当前自动预算逻辑继续使用“单广告计划付费占比”作为风控标准，不使用全店实时销售额作为自动充值条件。

## 2026-06-29 充值审查结论

针对计划 `37454970 浴室层架-40GG-自-推荐`：

```text
2026-06-29 自动充值 9 次
单次金额 1000 卢布
合计 9000 卢布
最短两次充值间隔约 53 分钟
没有发现几分钟内重复扣款或重复充值 bug
```

每次充值前均满足当时规则：余额低于 150 或暂停且余额为 0，库存通过，付费占比低于 25%。

当天全账户自动充值：

```text
自动充值 21 次
合计 21000 卢布
低于账户每日上限 100000 卢布
```

## 已确认但暂不修复的问题

### 初始阶段启动失败

2026-06-29 10:01 附近有两条启动请求失败：

```text
36847390 浴巾架XL2-自-推荐
35889688 浴巾架 C1-50
```

错误：

```text
advert has no budget to start
```

判断原因：程序初始阶段充值后 WB 预算到账存在异步延迟，启动请求过早。后续没有看到持续复现。当前结论是不属于必须修复的问题，暂不改业务逻辑。

### 付费占比贴近阈值

示例：`37454970` 在 2026-06-29 20:14 时付费占比为 24.79%，低于当前阈值 25%，所以程序按规则充值。下一轮超过 25% 后被拦截。

这是当前规则允许范围，不是程序 bug。是否增加安全边际，例如 24.5%，暂不执行。

## 操作历史显示说明

网页“操作历史”只记录真实动作：

```text
充值
启动请求
启动复查
```

监控程序每 5 分钟的普通判断不会全部写进“操作历史”。如果没有触发充值或启动，操作历史不会新增。每轮判断流水保存在 `logs/checks.csv` 和 SQLite 的 `checks` 表中，日志目录不提交 GitHub。

## 当前不提交内容

```text
.env
logs/
*.pyc
__pycache__/
```

`.env` 中包含 WB API token，必须只保留在本机。
