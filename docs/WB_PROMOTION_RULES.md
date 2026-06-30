# WB Promotion Rules Reference

Source category: https://seller.wildberries.ru/instructions/ch/ch/subcategory/wb-promotion

Last reviewed by Codex: 2026-06-29, Europe/Moscow.

Purpose: local project reference for promotion-budget and future bid-monitoring automation. When implementing or changing WB promotion behavior, check this file and then re-check the original WB instruction pages if the rule can affect live spending, bids, campaign state, or reporting.

## Source Pages

- WB推广：付费模式与运作原理
  https://seller.wildberries.ru/instructions/ch/ch/material/wb-promotion-unified-prom-activities?categoryId=wb-promotion&goBackOption=prevRoute
- 热门搜索词集群
  https://seller.wildberries.ru/instructions/ch/ch/material/search-clusters-china?categoryId=wb-promotion&goBackOption=prevRoute
- 如何启动和编辑推广活动
  https://seller.wildberries.ru/instructions/ch/ch/material/how-to-start-promotion-on-wildberries?categoryId=wb-promotion&goBackOption=prevRoute
- 如何选择推广出价
  https://seller.wildberries.ru/instructions/ch/ch/material/how-to-choose-a-rate-for-promotion?categoryId=wb-promotion&goBackOption=prevRoute
- 推广活动的预算与支付
  https://seller.wildberries.ru/instructions/ch/ch/material/wb-promotion-account-replenishment-from-sellers-balance-in-china?categoryId=wb-promotion&goBackOption=prevRoute
- 搜索与推广常见问题解答
  https://seller.wildberries.ru/instructions/ch/ch/material/frequently-asked-questions-about-product-search-and-promotion?categoryId=wb-promotion&goBackOption=prevRoute
- 推广统计与管理
  https://seller.wildberries.ru/instructions/ch/ch/material/statistics-and-promotion-management-china?categoryId=wb-promotion&goBackOption=prevRoute

## Core Model

- WB promotion flow: create a campaign, choose payment mode, set budget, choose placement for manual CPM, add products, set bids, fund budget, then start.
- Promotion placements include search, catalog, and recommendations. Recommendations also include surfaces such as home page, similar products, image-search recommendations, favorites, related purchase blocks, and recovery blocks for unavailable pages.
- Payment modes:
  - CPM: pay per 1,000 impressions.
  - CPC: pay per click.
- Click events include entering the product card, quick preview actions, adding to cart from search results, and adding to favorites from search results.

## Bid Types And Placements

- CPM unified bid:
  - One bid for search, catalog, and recommendations.
  - Good default for broad promotion and for new users.
  - No separate placement selection.
- CPM manual bid:
  - Separate control for search/catalog and recommendations.
  - Suitable when the seller already understands which placements work.
  - Allows search query cluster bid management and exclusion.
- CPC:
  - Runs in search and catalog.
  - Bid is per click.
  - No separate placement selection.

Operational rule for this project:

- Before adding any bid automation, detect campaign payment type and bid type first.
- For unified CPM, treat the bid as combined placement.
- For manual CPM, track search/catalog and recommendation bids separately.
- Do not assume CPC supports the same controls as CPM.

## Campaign Creation And Editing

- A campaign can be created from `推广 -> WB 推广 -> 活动列表 -> 创建活动`.
- Campaign name is seller-visible only and can be edited.
- Budget must be funded before a campaign can run. When budget is exhausted, the campaign stops.
- Auto top-up can be enabled/disabled or edited in the campaign UI.
- Products can be added manually or by CSV/XLSX template.
- One campaign can contain up to 50 products from the same category.
- After launch, the seller can edit:
  - campaign name
  - auto top-up settings
  - product list
  - bid amount
  - excluded search requests for CPM
- After launch, campaign bid mode cannot be switched between unified and manual.

Automation constraint:

- Do not build automation that tries to convert an existing campaign from unified bid to manual bid or back. That is a campaign-structure decision, not a runtime adjustment.

## Search Query Clusters

- WB search works by clusters: a cluster groups similar buyer search phrases, synonyms, typos, and spelling variants.
- Search requests usually appear only after a campaign has run for some time. Higher bids can collect request data faster because impressions increase.
- For unified CPM campaigns, clusters can be excluded.
- For manual CPM campaigns, clusters can be excluded and cluster-level bids can be set.
- Cluster bid management is not available for unified-bid campaigns or CPC campaigns.
- A cluster must exceed 100 impressions before it appears in the popular search cluster module.
- If an excluded cluster later exceeds 100 impressions again, it may reappear.
- If a cluster has fewer than 100 impressions, it will not show until it crosses the threshold.

Automation constraint:

- Do not make decisions from low-volume query clusters. Use the 100-impression rule as a minimum threshold.
- If future automation edits exclusions or cluster bids, it must log cluster id/name, previous value, new value, impression volume, and reason.

## Choosing Bids

- Bids are shown in RUB in the WB promotion account.
- Higher bids can improve the chance of better visibility, but ranking is also affected by organic ranking factors such as delivery time and competitors' bids/ranking factors.
- WB calculates minimum and competitive bids per product category.
- When adding a product, the system may auto-fill a competitive bid. The seller can raise or lower it, but cannot go below the minimum bid.
- Competitive bid is calculated from other sellers' bids for similarly priced products, considering bids that actually generated impressions.
- Leader bid is based on sellers occupying leading positions and is shown as a 24-hour average including budget, impressions, and clicks.
- Recommended practical interpretation:
  - Use competitive bid when the goal is more impressions and the appropriate bid is not yet known.
  - Use leader/top bid when the goal is top visibility.
- Minimum bid = base bid * coefficient.
- Current coefficient was documented as 1 at review time, but WB can update coefficients and notify in the promotion account.
- If an active campaign keeps an old coefficient, existing bid may remain unchanged. If the campaign is paused/restarted, edited, or budget is replenished, the bid can update to the new minimum.
- CPM minimums:
  - unified CPM minimum depends on product category.
  - manual CPM minimum depends on category and placement.
  - catalog and recommendations may use a reducing coefficient.
- CPC minimum depends on product subcategory.
- Top bid:
  - Intended for the first two search result positions.
  - Test feature, not available for all subcategories.
  - Does not guarantee top two placement; organic ranking still matters.

Automation constraint:

- Never lower a bid below minimum.
- If a bid change API reports a minimum-bid conflict, refresh campaign/product bid metadata before retrying.
- If budget was just replenished or a campaign was just restarted, re-read the bid because WB may auto-adjust it to the current minimum.

## Budget And Payment

- Campaign budget is the amount planned for promotion. WB deducts spend from this budget.
- When campaign budget is exhausted, the campaign stops.
- Budget can be replenished before launch or while campaign is running.
- Payment sources include:
  - WB promotion account / seller balance
  - promotion credits
- Payment status:
  - success: funds credited
  - processing: payment still being processed; promotion-account payments can be same day, payment-system funds may take up to 5 business days
  - failed: payment problem

Current project rule alignment:

- The running monitor replenishes from unified account balance.
- After top-up, verify budget increase before treating it as success because WB budget changes may appear asynchronously.
- If budget reaches zero and the campaign is paused, restarting requires an explicit start action after replenishment.

## Statistics And Reporting

- Campaign list statistics include campaign id/name/status and metrics such as impressions, clicks, cart additions, orders, and spend.
- Important metric definitions:
  - impressions: buyer saw promoted product card.
  - clicks: buyer interacted from search result, including product card entry, quick preview, cart, or favorite. Product-card internal actions are not counted as search-result clicks.
  - CTR = clicks / impressions * 100.
  - CPC = cost per click.
  - CR = orders / clicks * 100.
  - spend: promotion cost. WB notes statistics may be imprecise because actual impression data can update within 3 days; finance section is the source for latest financial amounts.
  - cancellations: promoted goods ordered but not delivered for technical reasons, also including orders cancelled within 1 hour after clicking order.
  - cart additions: includes associated conversions where a buyer adds another seller product within 14 days after clicking the promoted product.
  - orders: includes associated conversions.
  - spend share = campaign spend / campaign product order amount including associated conversions * 100.
- Campaign detail statistics include:
  - charts
  - sales funnel
  - base statistics table
  - impressions, clicks, cart additions, orders, spend
  - average rank in search/catalog
  - order amount
  - campaign start/end dates
- Extended statistics include:
  - overall statistics
  - keyword statistics
  - catalog statistics
  - exposure/rank lift statistics
  - associated conversion statistics when available.

Automation constraint:

- Treat promotion statistics as operational, not final finance data.
- For this project, campaign spend share can be used for budget automation because it is the same WB promotion metric family as campaign spend and campaign order amount.
- Do not mix this metric with seller-wide order-list sales unless the data source is explicitly validated.

## Optimization Guidance From WB

- To increase impressions:
  - check keyword phrases and excluded phrases
  - remove overbroad exclusions when appropriate
  - review bids; low bids may lose to competition
  - improve ranking factors such as delivery speed
- To increase clicks:
  - compare product card quality against competitors
  - review buyer questions/comments
  - check price competitiveness
  - exclude low-CTR phrases after analysis
- To increase cart additions/orders:
  - improve product card content
  - add at least 5 high-quality images
  - use infographics for product advantages
  - encourage reviews
  - answer buyer questions quickly and politely
  - shorten delivery time by distributing stock closer to buyers

## FAQ Notes

- Natural search ranking is based on ranking factors including delivery time, sales, promo participation, product-card quality, rating, and reviews.
- Search conversion is dynamic and affected by trends, seasonality, price, and demand.
- Search results are personalized and can vary by buyer, region, history, and WB experiments.
- Promotion is a supplement to organic ranking. Paid bid can strengthen a product's natural rank, but a weak product card can still fail to reach high positions.
- Promoted search position is determined by both natural weight and bid weight.
- A product can grow through organic traffic alone if price, content, and buyer experience are strong enough.
- Ranking can be inspected in the `搜索请求：您的商品` report if Jam subscription is available, and in WB promotion extended statistics.
- New products often need higher bids than mature products with reviews, impressions, and orders.
- Suggested new-product flow from WB:
  - start with a unified-bid campaign
  - collect 5,000 to 7,000 impressions
  - analyze keyword phrases and conversion
  - move strong products into manual-bid campaigns
  - start with medium-frequency keywords and optimize over time
- Budget can burn fast because of high competition, seasonality, campaign settings, and low organic ranking that requires higher bids.
- Query clusters under 100 impressions are intentionally not manageable because the data is too noisy.

## Image Reference Counts

These are source image links from the instruction pages. Use the original pages for visual confirmation before implementing UI-sensitive or click-path automation.

- WB推广：付费模式与运作原理: 10 images
- 热门搜索词集群: 0 images
- 如何启动和编辑推广活动: 10 images
- 如何选择推广出价: 5 images
- 推广活动的预算与支付: 7 images
- 搜索与推广常见问题解答: 2 images
- 推广统计与管理: 10 images

## Project Decision Rules

- Before touching live budget or bid behavior, verify whether the action concerns CPM unified, CPM manual, or CPC.
- Keep budget automation separate from bid automation unless an explicit risk rule links them.
- Use campaign-level promotion spend share as the primary budget risk signal for now.
- Use seller-wide order data only after its source is aligned with the business definition.
- For any automatic bid changes:
  - start with monitor-only mode
  - log current bid, recommended bid, min/competitive/leader bid when available
  - require min/max bid guardrails per campaign or SKU
  - add cooldowns
  - never modify cluster bids until cluster data volume and mapping are validated

Project-owned bid strategy versions now live in:

```text
docs/BID_AUTOMATION_RULES.md
```

Current local bid rule versions:

```text
搜索关键词出价 1.0
推荐出价 1.0
```
