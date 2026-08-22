# Bid Automation Rules

Last updated: 2026-07-10, Europe/Moscow.

Purpose: local decision rules for WB promotion bid automation. This document contains project-owned strategy. WB official behavior, payment modes, placement definitions, and source-page references stay in `docs/WB_PROMOTION_RULES.md`.

Do not store tokens, cookies, logs, database files, or exported CSV data in this document or in Git.

## Scope

- Budget automation and bid automation are separate business areas.
- Search keyword bid automation and recommendation placement bid automation are separate sub-areas.
- CPM manual search keyword rules are currently validated through the open WB API.
- Recommendation placement bid rules are conservative because no separate recommendation-placement competitive/leader/top recommended price has been confirmed through the open API.
- Unified CPM and CPC automation are not covered by these rules yet.

## Local Program

Current local entrypoint:

```powershell
python wb_bid_monitor.py --once --campaign-id 37073953
```

Default behavior is monitor-only. Live bid writes require both:

```powershell
--apply
--campaign-id <campaign_id>
--search-only, --recommendation-only, or --apply-both-bid-scopes
```

`--apply-both-bid-scopes` is intentionally separate from the default monitor
path. Use it only when both search keyword writes and recommendation-placement
writes are explicitly approved for the selected campaign ids.

Applying to all enabled campaigns is blocked unless `config.json` explicitly sets:

```json
"bid_automation": {
  "allow_apply_all_campaigns": true
}
```

Search keyword and recommendation placement rules can be run separately:

```powershell
python wb_bid_monitor.py --once --campaign-id 37073953 --search-only
python wb_bid_monitor.py --once --campaign-id 37073953 --recommendation-only
```

Approved live run for the two current manual CPM search campaigns:

```powershell
python wb_bid_monitor.py --apply --apply-both-bid-scopes --campaign-id 36275031 --campaign-id 37073953
```

## Search Keyword Bid 1.0

Chinese rule name: `搜索关键词出价 1.0`.

Confirmed locally on 2026-06-30 for manual CPM search campaigns.

- Current search and recommendation placement bids are readable from `GET /api/advert/v2/adverts` in `nm_settings[].bids_kopecks`.
- Search-level recommendation values are readable from `GET /api/advert/v0/bids/recommendations` in `base.competitiveBid`, `base.leadersBid`, and `base.top2`.
- Search keyword/cluster recommendation values are readable from `normQueries[]`:
  - `reachMin.bidKopecks` = `R50`, coverage around 50-60%.
  - `reachMedium.bidKopecks` = `R61`, coverage around 61-75%.
  - `reachMax.bidKopecks` = `R76`, coverage around 76-100%.
- Active and excluded keyword clusters are readable from `POST /adv/v0/normquery/list`.
- Current keyword-specific bids are readable from `POST /adv/v0/normquery/get-bids`.
- Keyword bids are writable through `POST /adv/v0/normquery/bids`.
- Keyword exclusion is writable through `POST /adv/v0/normquery/set-minus` after first reading and preserving the existing minus list.
- Keyword bid updates can be asynchronous; verify after a delay before treating the action as complete.
- The tested keyword bid API enforces a minimum keyword bid of `350 RUB`; never submit a keyword bid below that value unless a later API response proves the minimum has changed.

### Score Inputs

Build keyword scores from this campaign's own historical distribution, not from fixed cross-campaign thresholds.

- Long window: from campaign creation date to today, or the maximum API window available.
- Recent window: last 7 days.
- Baseline sample: active keywords with at least 10 clicks.
- Metrics:
  - clicks
  - CTR
  - cart-add rate (`atbs / clicks`)
  - click-to-order rate (`orders / clicks`)
  - CPC
  - recent 7-day trend
  - no-order spend distribution
- Minimum data for automatic keyword bid changes: `100` impressions/views for that keyword cluster. Low-volume keywords are scored and logged, but held until enough data exists.

Keyword score:

```text
10% click volume
+15% CTR
+25% cart-add rate
+35% click-to-order rate
+10% CPC control
+ 5% recent 7-day trend
+ order bonuses
- wasted-spend penalties
```

### Score Grades And Actions

```text
A: score >= 75
B: 60 <= score < 75
C: 45 <= score < 60
D: 30 <= score < 45
E: score < 30
```

- A core:
  - Keep.
  - Use keyword `R76 + buffer`.
  - Do not cap A keywords by the search-level leader recommendation because strong keywords can legitimately need an R76 above the search-level average.
  - If an A keyword has no orders for 7 days but still has strong cart adds, downgrade to B instead of disabling.
  - If an A keyword has no orders for 14 days and cart-add quality declines, downgrade to C or D.
- B keep:
  - Strong B: use keyword `R76 + buffer` only when score is at least `70` and the keyword has order proof, meaning recent 7-day orders exist or historical orders are at least 3.
  - Ordinary B: use keyword `R61 + buffer`.
  - Cost-heavy or sub-70 B: use keyword `R61 + buffer` even if some historical order signal exists.
  - Do not apply `R76 + buffer` to all B keywords by default.
- C observe:
  - Keep for more data.
  - If score is at least `55` and cart-add signal exists, use keyword `R61 + buffer`.
  - Otherwise use keyword `R50 + buffer`.
  - If it reaches 20-30 additional clicks with no cart adds or orders, downgrade to D.
- D lower:
  - Lower to keyword `R50 + buffer`, respecting the API minimum bid.
  - Observe for 7 days after lowering.
  - If the keyword still has no cart adds or orders after the observation window, downgrade to E.
- E disable candidate:
  - Prefer disabling when the keyword has clear wasted spend or semantic mismatch.
  - If not disabling yet, set no higher than keyword `R50 + buffer` or the API minimum bid.

### Non-A/B Abnormal Recommendation Guard

Keyword recommendations are real-time market observations, not unconditional
targets. `A` and `B` terms continue to use their grade rules. For `C`, `D`, and
`E` terms, a target recommendation of `1500 RUB` or more is abnormal:

- Do not raise a C/D/E keyword toward that recommendation.
- Keep an existing bid below the guard unchanged.
- Lower an existing C/D/E bid above the guard to `1495 RUB` as an audited
  safety downshift.
- A recommendation below `1500 RUB` is handled by the normal grade rule.

The default is `keyword_non_ab_high_bid_threshold=1500`. It is intentionally a
defaulted optional configuration key, so adding this guard does not require an
immediate production `config.json` edit.

Automatic disable uses a 30-day zero-order waste rule plus the semantic mismatch rule.
The 30-day spend thresholds are dynamic: use the campaign's no-order spend
distribution when available, but never below the configured safety floors.

```text
high_spend = max(keyword_disable_high_spend_min, no_order_spend_p90)
medium_spend = max(keyword_disable_medium_spend_min, no_order_spend_p75)
high_r50 = keyword_disable_high_r50_threshold
```

Direct automatic disable is allowed for high-confidence cases:

- E + orders = 0 + clicks >= 15 + spend >= high_spend + score <= 30.
- E + orders = 0 + clicks >= 15 + spend >= medium_spend + recent 7-day cart adds = 0 + recent 7-day orders = 0.
- E + the legacy no-cart/no-order sample gate: views >= 300, clicks >= 20, cart adds = 0, recent cart adds = 0, recent orders = 0.
- D/E broad expensive terms: orders = 0, clicks >= 20, spend >= high_spend, recent cart adds/orders = 0, high R50, and at least 6 successful prior bid writes.
- D terms: orders = 0, clicks >= 20, spend >= high_spend, recent cart adds/orders = 0. These still wait for the post-change observation lock to end.
- C terms: orders = 0, clicks >= 20, spend >= 500, recent cart adds/orders = 0. These also wait for the post-change observation lock.

High-confidence E waste may bypass the post-change observation lock because the
decision is based on longer 30-day evidence rather than the last write only.
D/C disables do not bypass the observation lock.

Zero-order terms with cart-add or CTR signal are not disabled only because they
have no orders. If a C/D/E term has orders = 0, clicks >= 10, and no-order spend
above the medium threshold, the bid target is capped to keyword `R50 + buffer`
instead of `R61/R76`. This keeps related exploratory terms from chasing expensive
traffic while preserving low-price observation.

Semantic mismatch direct disable is a separate manually configured safety rule:

- If `keyword_semantic_mismatch_disable_enabled=true` and an active keyword matches a full phrase in `keyword_semantic_mismatch_phrases`, mark it as `disable` immediately.
- Use this only for phrases manually confirmed to be completely unrelated to the product intent, for example material-seeking phrases such as `кусок металла` for a towel rack product.
- Do not put broad-but-possibly-related phrases such as `металлический держатель` into this list; those need a separate broad-term bid cap rule, not direct disable.
- This rule bypasses score, sample-size, cooldown, and post-change observation gates, but live changes still require `--apply` and still go through the normal `set-minus`, audit, and verification path.

Disable writes use `POST /adv/v0/normquery/set-minus`. The implementation must
first read `POST /adv/v0/normquery/get-minus`, preserve the existing minus list,
append only the new disabled keyword clusters, then verify the keyword appears
in minus after the write.

### Buffer And Bid Rounding

Use a small buffer above the chosen real-time recommendation to avoid sitting exactly on the recommendation threshold.

```text
buffer = min(10 RUB, max(5 RUB, recommendation * 1%))
target_bid = round_to_5(recommendation + buffer)
target_bid = max(target_bid, 350 RUB)
```

Implementation detail: search keyword targets are rounded up to the next 5 RUB step after adding the buffer, so the final target does not fall below the selected real-time recommendation plus buffer.

Examples:

```text
350 -> 355
485 -> 490
870 -> 880
1005 -> 1015
1500 -> 1510
```

The buffer should not be used to rescue weak keywords. It is a stability margin around the chosen grade-based target.

### Post-Change Effect Score

Base keyword score and post-change effect score are separate:

- Base keyword score decides whether the keyword is A/B/C/D/E.
- Post-change effect score decides whether the current bid band is worth keeping after a real bid write.

Every successful live keyword bid write creates one persistent `keyword_bid_observations` record after WB verification. Its baseline is the same keyword's current natural-day cumulative snapshot. Post-bid attribution never subtracts two rolling 30-day totals. Raw signed deltas are retained before any score is calculated; cumulative counters are never independently clamped to zero.

Daily observation counters are stored separately from average position. WB can
return views, clicks, cart adds, orders, and spend before it returns `avgPos`;
those rows remain usable for a bid baseline. Average position is recorded only
when available. The in-progress current Moscow day is partial and is not a
missing completed-day snapshot; completed natural days still require a daily
row before an effect can be evaluated.

For legacy actions that predate the daily-baseline recorder, a missing baseline
is recovered only from that exact keyword's latest persisted daily row. This is
explicitly marked as a new local rebaseline; it does not claim to measure the
old write's historical effect.

```text
post views
post clicks
post cart adds
post orders
post spend
post CTR
post cart-add rate
post order conversion rate
post CPC
```

The fixed-day formula is: action-day latest cumulative snapshot minus the verified action-time baseline, plus one latest `keyword_rank_history` snapshot for each later natural day. Same-day reads are replaced, not summed. The rolling long/recent windows remain score inputs only and never enter post-bid increment arithmetic.

Before scoring, the sample is rejected when the action baseline is unavailable, a required daily snapshot is missing, the action-day cumulative counter regresses, spend regresses by more than `0.05 RUB`, or the incremental funnel is contradictory (`clicks > views`, `atbs > clicks`, or `orders > clicks`). Rejected samples keep `decision=hold`, preserve raw metrics/deltas and quality errors in the observation record and `stats_json.bid_effect.data_quality`, and never reach the WB write path.

Post-change evaluation uses a staged observation window instead of a fixed wait:

- `0-6h`: observation lock. Do not follow normal small R-price changes; orders or strong clicks protect the current price rather than triggering another chase.
- `6-12h`: evaluate early only when there is a strong signal: at least `20` post-action clicks or any order.
- `12-24h`: evaluate once there are at least `10` post-action clicks.
- `24-48h`: low samples remain locked while the monitor waits for fixed-day snapshots.
- `48h+`: a valid but insufficient sample becomes `low_sample_hold` and keeps the current bid. `baseline_unavailable`, `missing_daily_snapshot`, counter regression, and funnel inconsistency remain hard holds; do not chase the current recommendation as a low-sample release.

One post-change order is not automatically `effective`. If the effect score is below `70`, it is `provisional_positive` until at least 24 hours or 20 clicks; formal effectiveness requires either at least two orders without material CPC/conversion deterioration, or score `>=70` with sufficient sample and no material deterioration.

Effect score starts from 50 and is adjusted by post-action orders, cart adds, wasted clicks, CPC deterioration, and conversion deterioration versus the action-time baseline.

Grade-specific follow-up rules:

- A after R76:
  - From 6 to 24 hours, two or more post-change cart adds with no order keep the keyword at its current bid so delayed conversion can be observed through the full 24-hour window.
  - If R76 brings clicks/spend but no orders and weak cart adds, downshift to `R61 + buffer` even if the base score is still A.
  - After an effect downshift, do not immediately chase R76 again during the lockout window.
- B after R76:
  - If R76 does not produce orders after enough clicks, downshift to `R61 + buffer`.
  - B should not keep R76 only because historical base score remains B.
- C after R61:
  - If R61 does not produce cart adds or orders after enough clicks, downshift to `R50 + buffer`.
- D after R50:
  - If R50 still spends clicks without cart adds/orders, keep it under waste watch; do not test R61/R76 from D directly.
- E:
  - Use the conservative disable rule. Effect score is used only as additional evidence, not as a reason to raise bids.

Effect evaluation is logged into `bid_checks.stats_json.bid_effect`, including raw metrics, signed deltas, source windows, and data-quality errors. `stats_json` remains backward compatible because these are additive fields.

Legacy actions whose old rolling windows are already incomparable are not unlocked in bulk. A bounded local-only `rebaseline` creates one `rebaseline_observing` record at the current bid using a current daily snapshot. It submits no WB write and creates no synthetic `bid_action`. After 24-48 hours of valid fixed-day data it completes as `rebaseline_complete`, allowing normal scoring to resume; missing baseline data remains a hard hold.

### Search-Level Recommendations

Search-level `competitiveBid` and `leadersBid` are campaign-level environment signals. They do not replace keyword-level `R50/R61/R76`.

- A keywords:
  - Do not hard-cap by search-level `leadersBid`.
  - Use keyword `R76 + buffer` unless the keyword has recently deteriorated.
- Strong B keywords:
  - May use keyword `R76 + buffer` only under the strict score and order-proof condition.
- Ordinary or cost-heavy B keywords:
  - Prefer keyword `R61 + buffer`.
- C keywords:
  - Prefer keyword `R50/R61 + buffer`; search-level `leadersBid` can be used as a soft ceiling.
- D/E keywords:
  - Search-level `competitiveBid` is a strong ceiling.
  - Do not chase high keyword `R76` values for weak keywords.

When keyword recommendations are missing:

- A: use search-level `leadersBid + buffer` only if recent orders confirm quality; otherwise keep current bid.
- B: use search-level `competitiveBid` to `leadersBid` depending on recent orders.
- C: use search-level `competitiveBid` or keep current bid until more data is available.
- D/E: use the API minimum bid or disable, depending on semantic fit and wasted spend.

### Time-Of-Day Bid Guard

The first version uses local Moscow time and the historical hourly pattern from the two manual CPM search campaigns. The local sample showed the weakest traffic from `01:00` to `06:00`, a recovery window from `06:00` to `09:00`, and the strongest traffic around `20:00` to `23:00`.

Search keyword dayparting:

- `01:00-06:00` low traffic:
  - Do not perform any automatic increase, regardless of target band.
  - Do not rewrite an A/B keyword from R76 to R61 only because of the clock.
  - Formal safety decreases such as effect downshift, waste rollback, or an explicit no-conversion control may still run.
- `06:00-09:00` transition:
  - A keywords use the normal rule and can still use `R76 + buffer`.
  - B keywords do not chase `R76`; strong B is capped at `R61 + buffer`.
  - C/D/E keywords keep their normal logic.
- `09:00-00:00` normal traffic:
  - Use the grade and post-change effect rules without daypart caps.
- `20:00-23:00` high traffic:
  - A and strictly qualified B keywords may use high-band targets under the normal score gates.

The end of the low-traffic period does not generate a price-restoration action. At `06:00` the keyword simply returns to normal scoring and observation rules. A daypart hold does not trigger `early_adjustment` and does not consume a write quota.

### Cooldowns And Execution Limits

- Monitor recommendations and scores every 30 minutes.
- Default keyword bid observation protection: 24 hours for formal evaluation and up to 48 hours for invalid or insufficient samples.
- The 90-minute technical cooldown remains as a short safety fallback, but staged post-change observation takes precedence.
- During observation protection, record recommendation changes but do not follow normal small R-price fluctuations.
- There is no per-run upward or downward RUB cap. Once a keyword passes the score, sample, cooldown, and daily-limit gates, its target is written directly to the selected real-time keyword recommendation band plus buffer.
- During the first `0-6h`, early adjustment is allowed only for extreme R-price movement: at least `500 RUB`, at least `50%`, and a direction that matches the keyword grade.
- From `6h` onward inside the observation lock, early adjustment is allowed only when the new target differs from the current bid by at least `20%` and at least `200 RUB`, and the action direction matches the keyword grade:
  - A/B: early upward adjustment allowed only for strong keywords.
  - D/E: early downward adjustment allowed; do not early chase upward movement.
- New split-limit mode uses the exact `campaign_id + nm_id + placement + norm_query + action_date` scope: at most 2 normal live attempts, 1 safety live attempt, and 3 total live attempts per day. Both successful and failed `dry_run=false` attempts count; `dry_run=true` and hold decisions do not.
- Normal actions include R50/R61/R76 tracking, ordinary grade-driven movement, and small recommendation changes. Safety actions include effect downshift, waste rollback, and ordinary effect-based disable. Experiment writes are audited as `action_class=experiment` and remain subject to the hard limit.
- `semantic_mismatch_force_disable` is audited as `action_class=force_disable`, bypasses normal/safety class limits, remains subject to the hard limit and experiment lock, and does not submit a duplicate minus-keyword write.
- Existing configs that contain only `keyword_daily_change_limit` keep the legacy single-limit behavior. Split semantics activate only when all three new keys are explicitly configured.
- There is no per-run keyword count cap. If multiple keywords need changes in one check, process all eligible keyword changes.
- Live keyword bid writes are submitted one keyword per request with a 5-second delay between keywords.
- Disable actions should not be auto-reversed within 24 hours; re-enable only after review or a separate recovery rule.

### Keyword Rank History

- Each search-keyword check reads the last `recent_days` of WB keyword daily statistics; the current value is 7 days.
- `stat.avgPos` is stored in `logs/monitor.db.keyword_rank_history` with the statistic date, keyword, impressions, clicks, cart adds, orders, units, spend, and collection time.
- The log is unique per campaign, product, keyword, and statistic date. Later reads refresh the same day rather than creating 30-minute duplicates; earlier dates remain available for trend analysis.
- `avgPos` is the paid promotion average display position. It is not the product's organic search rank and does not change bid decisions by itself.

### Keyword Experiment Lock

Use a keyword experiment lock when a separate test needs to observe how a manually selected bid affects traffic. The lock scope is exact: `campaign_id + nm_id + normalized keyword`.

- An active lock continues all normal reads, scoring, recommendation-price capture, paid-position history, and bid-check logging for that keyword.
- It blocks only automatic search-keyword writes for that exact keyword: normal bid changes, semantic-mismatch disables, and score-based disables. It does not pause the campaign or change recommendation-placement bidding.
- A lock is created as `draft`, then must be explicitly started. No keyword experiment lock is enabled by default.
- After its configured duration, an active lock changes to `awaiting_review` and remains write-blocked until explicitly closed. This prevents an automatic write from ending a traffic observation before its result is reviewed.
- Local lifecycle changes are recorded in `action_requests` and `action_audit_events`. They do not send a Wildberries bid write.

The local control command is intentionally separate from the bid monitor:

```powershell
python -m wb.jobs.keyword_experiment_job create --test-id traffic-test-001 --campaign-id 37073953 --nm-id <nm_id> --keyword "<keyword>" --hypothesis "manual bid traffic test"
python -m wb.jobs.keyword_experiment_job start --test-id traffic-test-001 --duration-hours 24
python -m wb.jobs.keyword_experiment_job close --test-id traffic-test-001 --notes "review completed"
python -m wb.jobs.keyword_experiment_job list
```

Do not start a lock until the operator explicitly identifies the campaign, SKU, keyword, hypothesis, and observation duration.

### Required Logging

Every keyword bid or exclusion action must log:

- campaign id
- nm id
- keyword/norm query
- active or excluded state before and after
- current bid
- target bid
- `R50`, `R61`, `R76` at decision time
- search-level competitive and leader values when available
- score and grade
- historical window and recent window
- previous value, new value, delta
- API response and verification result

## Recommendation Placement Bid 1.0

Chinese rule name: `推荐出价 1.0`.

Purpose: manage manual CPM recommendation-placement bids when WB does not expose a separate recommendation-placement competitive/leader/top recommendation price.

Confirmed locally on 2026-06-30 for manual CPM campaigns:

- Current recommendation placement bid is readable from `GET /api/advert/v2/adverts` in `nm_settings[].bids_kopecks.recommendations`.
- Current search placement bid is separately readable in `nm_settings[].bids_kopecks.search`.
- `GET /api/advert/v0/bids/recommendations` exposes search-level and search keyword recommendations, but no separate recommendation-placement competitive/leader/top value was confirmed.
- Therefore recommendation-placement automation must not use search keyword `R50/R61/R76` as recommendation-placement targets.

### Operating Principle

Use small controlled bid tests based on recommendation-placement performance. Do not chase search recommendation prices.

- Recommendation placement is currently in conservative price-discovery mode. The live runtime uses `recommendation_daily_change_limit = 2`; the safe example configuration keeps `0`, which disables recommendation-placement writes.
- Each adjustment must be no more than `60 RUB` up or down.
- Default adjustment step should be smaller than the maximum, for example `20-30 RUB`; use `60 RUB` only when evidence is strong.
- Never change recommendation bid more often than every 2 hours.
- A successful recommendation write opens a persistent observation window. Normal recommendation changes are blocked until the observation reaches a decision.
- If data is weak or attribution is unclear, hold the bid rather than changing it.

### Recommendation Performance Inputs

Use the longest available recent history, but make the decision from a combination of long-window and recent-window evidence.

- Long window: from campaign creation date to today, or maximum API window available.
- Recent window: last 7 days.
- Minimum evidence before changing:
  - prefer at least 500 recommendation impressions, or
  - at least 20 recommendation clicks, or
  - clear orders/cart-adds from recommendation placement.

Metrics:

- recommendation impressions
- recommendation clicks
- recommendation CTR
- recommendation CPC/CPM
- recommendation cart adds
- recommendation orders and shks when available
- spend without orders
- recent 7-day direction compared with long-window baseline

If the open API cannot split recommendation-placement statistics from search statistics for a campaign, keep recommendation automation in monitor-only until the placement split is validated.

### Adjustment Rules

Increase recommendation bid only when recommendation-placement traffic appears valuable and under-supplied:

- recent 7-day recommendation orders exist, or
- cart-add rate is above this campaign's recommendation baseline and spend is controlled, or
- CTR and cart-add trend improve while impressions remain low.

Increase step:

```text
normal increase: +20 to +30 RUB
maximum increase: +60 RUB
```

Decrease recommendation bid when recommendation-placement traffic is weak or expensive:

- meaningful spend with no orders and weak cart adds
- CTR below this campaign's recommendation baseline
- CPC/CPM rising while cart-add/order signal does not improve
- recent 7 days deteriorate versus long-window baseline

Decrease step:

```text
normal decrease: -20 to -30 RUB
maximum decrease: -60 RUB
```

Hold the bid when:

- data volume is too low
- recommendation-placement statistics cannot be separated from search
- results are mixed, for example cart adds exist but no orders yet
- a bid was changed within the cooldown window

### Post-Change Observation

- `0-12h`: lock the recommendation bid. Continue 30-minute reads and local logging, but do not make a normal price change.
- `12h`: run a downside-only checkpoint. Keep observing when results improve, stay mixed, or lack sample. Permit only a rollback to the pre-change bid when deterioration is severe and the normal write guards allow it.
- `12-24h`: keep the bid locked.
- `24h`: formally keep, roll back, or extend the observation. An insufficient or low-quality sample extends the same observation by another 24 hours.
- `24-48h`: first extension, reported as `recommendation_observation_extended_to_48h`.
- `48-72h`: second and final extension, reported as `recommendation_observation_extended_to_72h`.
- `72h`: finish as `recommendation_observation_max_duration_inconclusive`, keep the current bid, and stop moving the checkpoint.
- A successful rollback starts a 24-hour stabilization observation; it cannot immediately reverse back to the failed test price.
- The 2-hour cooldown remains a secondary write guard. The observation lock takes precedence, so ordinary operation normally produces no more than one recommendation test per 24 hours.

The 12-hour severe-deterioration checks use a minimum of 300 views or 10 clicks and require strong waste, CTR-collapse, or CPC-increase evidence before rollback. The 24-hour sample is sufficient when it has at least 500 views and 20 clicks, at least 2 cart adds, or an order.

Because current campaign statistics are not placement-split, observation quality is at most `medium`. More than three live search-keyword writes during the recommendation observation, or an inactive campaign, marks the window `low`; low-quality windows extend instead of making an effect-based price decision. After an inconclusive finish, automatic retesting requires quality recovery or the configured retest cooldown; an explicit user-created test may use its separate authorization path.

### Guardrails

- Per-change absolute limit: `60 RUB`.
- Per-day change count limit: the live runtime is `2`; `0` disables writes. The limit counts same-day live write attempts for the campaign/nm recommendation placement, including failed verification attempts.
- Cooldown: 2 hours per campaign/nm recommendation placement.
- Per-keyword/search bid automation must stay separate from recommendation-placement automation.
- Do not use search keyword `R76` to raise recommendation-placement bids.
- During `01:00-06:00` low traffic, do not automatically increase recommendation-placement bids. If the controlled experiment direction is down, a small decrease is still allowed.
- Do not let recommendation bid changes interfere with budget top-up rules.
- Use campaign-level min/max recommendation bid guardrails once configured; until then, require manual review before large day-over-day drift accumulates.
- Log every recommendation bid decision, including hold decisions.

Required log fields:

- campaign id
- nm id
- previous recommendation bid
- new recommendation bid, if changed
- delta
- decision: increase, decrease, hold
- long-window metrics
- recent 7-day metrics
- reason
- daily change count
- last change time
- API response and verification result
