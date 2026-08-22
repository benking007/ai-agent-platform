# A 股市场看板（A_SHARE_PM）

> 更新：2026-08-22。阶段 2：11 个 composite 端点 + 宽度表破净/低价列 + 前端 11 tab。
> 并发模型：同步聚合走线程池。读链：**进程内 30min 缓存 → 当日 `a_share_market_snapshot` → 实时聚合**。
> 不写 ifund。上游失败该项 `null` + `note`，不伪造。

## 1. 定位

把 A 股盘面做成市场级只读视图：指数/涨跌家数/温度计、宽基估值分位、申万一涨跌榜、北向/两融/龙虎榜/大宗/ETF、涨跌停与宽度、资讯三列；阶段 2 增加个股筛选、龙虎榜深度、估值风险、供需行动、智能洞察。
大表聚合（`market_daily_kline` 宽度/新高新低 + `market_daily_basic` 破净/低价）只在 crawl 落表，端点只读。

相关页面：dashboard「A股」→「A股市场」（`page_a_share.js`）。

## 2. 数据源

| 源 | 路径 / 表 | 用途 | 写？ |
|---|---|---|---|
| 腾讯实时 | `/api/v1/realtime/quotes` | 8 宽基盘口 | 否 |
| tushare daily | `/api/v1/tushare/stock/quote/daily` | 涨跌家数 / 两市成交额 | crawl 写 breadth |
| tushare index_dailybasic | `/api/v1/tushare/stock/index-daily-basic` | 8 指数 PE/PB | crawl 写 valuation |
| tushare limit | `/api/v1/tushare/stock/limit/{list,step,cpt}` | 涨跌停 / 连板 / 最强板块 | 否 |
| 北向 | `/api/v1/realtime/hsgt/intraday` + `/hsgt` | 净流入；盘后归零改日频 | 否 |
| 两融 | `/api/v1/tushare/flow/margin` | 融资/融券余额 | 否 |
| 北向十大 | `/api/v1/tushare/flow/hsgt/top10` | 十大成交 | 否 |
| 大宗 | `/api/v1/tushare/flow/block-trade` | 当日 top10 | 否 |
| 本地 | `market_daily_kline` + `core_instruments` | 宽度 / 新高新低（crawl） | 只读 |
| 本地 | `mirror_sw_sector_daily` | 申万一涨跌榜 + PE/PB | 只读 |
| 本地 | `flow_dragon_tiger` | 龙虎榜上榜家数/净买（seat_name=上榜理由） | 只读 |
| 本地 | `eastmoney_org_trade` | 机构净买个股 + 近 5 日趋势 | 只读 |
| 本地 | `core_instrument_industry_map` + `core_industry_classification` | 申万一筛选映射（SW/L1） | 只读 |
| 本地 | `market_daily_basic` | 筛选 PE/PB/市值/换手；crawl 破净/低价 | 只读 |
| tushare | `new_share` / `share_float` / `stk_holdertrade` / `repurchase` / `hm_detail` | IPO / 解禁 / 增减持 / 回购 / 游资 | 否 |
| 基金看板 | `/api/v1/composite/fund-market-etf` | 资金流向 tab ETF 份额 | 否 |
| 本地 | `text_news_flash` / `text_announcement` / `text_research_report` | 资讯三列 | 只读 |
| 本地 | `bond_curve_daily.cn_10y` | 风险溢价 | 只读 |
| 情绪 | `/api/v1/sentiment/analysis` | composite_score 温度计 30% | 否 |
| fin-data MySQL | `a_share_market_snapshot` | 6 端点预聚合 JSON | cron / 实时回写 |
| fin-data MySQL | `a_share_breadth_daily` | 每日一行宽度 | crawl |
| fin-data MySQL | `index_valuation_daily` | 8 指数近 3 年估值 | crawl |

## 3. 读链与快照

```
GET /a-share-*
  │
  ├─ 进程内 _cache（成功 30min / 失败 5min）命中 → _cached=true
  ├─ 当日 a_share_market_snapshot (snap_date, endpoint) 命中
  │     → source=db_snapshot + fetched_at
  └─ miss → core.a_share_market 实时聚合
        → 成功则幂等 upsert 快照（失败仅日志）
```

- 表：`a_share_market_snapshot`（`UNIQUE(snap_date, endpoint)`）
- 11 键：`overview` / `indices` / `sectors` / `flows` / `sentiment` / `news` / `screener` / `dragon_tiger` / `valuation_risk` / `supply_demand` / `insights`
- 宽度/估值不在端点现算；端点读表，缺则 tushare daily 兜底**不回写**

## 4. 预热

| 项 | 内容 |
|---|---|
| 脚本 | `crawl/crawl_a_share.py`（`--force` 重跑） |
| cron | `cron_tasks.source_id=a_share_market_snapshot` |
| 表达式 | `30 16 * * 0-4`（本仓库 APScheduler 0=周一，即工作日 16:30） |
| 步骤 A | tushare daily → up/down/flat/amount + 涨跌停家数 → `a_share_breadth_daily` |
| 步骤 B | `market_daily_kline` 窗口聚合 → breadth20 / 新高新低；**追加** `market_daily_basic` 破净/低价<3/<5（同日合并写） |
| 步骤 C | 8 指数 `index_dailybasic`：首跑 `start=20230822`，后续近 14 日增量 |
| 步骤 D | 调 11 builder → 快照；screener 快照=默认无过滤 top30 市值 |

## 5. 端点（`/api/v1/composite/`）

| 路径 | 说明 |
|---|---|
| `/a-share-overview` | 8 指数、涨跌家数、成交额、北向、两融、温度计、100–200 字摘要 |
| `/a-share-indices` | 行情 + PE/PB + 近 3 年分位 + 估值等级 + 风险溢价 + 近 1 年 PE points |
| `/a-share-sectors` | 申万一 top10/bottom10 + PE/PB + 自身近 3 年分位；当日缺则 note「截至 X」 |
| `/a-share-flows` | 北向 / 十大 / 两融 / 龙虎榜 / 大宗；主力资金市场级排行暂缺 |
| `/a-share-sentiment` | 涨跌停/炸板、连板分布、最强板块、宽度、温度计因子明细 |
| `/a-share-news` | 快讯 / 公告 / 研报 各 10 条 |
| `/a-share-screener` | 个股筛选。query：`industry`（申万一中文名）/`min_mv`/`max_mv`（亿）/`min_pe`/`max_pe`/`min_pct`/`max_pct`/`min_turnover`/`max_turnover`/`top_n`/`sort=mv\|pct`。SQL 走 `market_daily_basic.trade_date` 索引 + SW L1 map。默认条件走快照；带过滤实时查。无结果 `items=[]` + note |
| `/a-share-dragon-tiger` | 上榜家数/涨跌分布/净买合计 + 机构净买 top + 游资（tushare `hm_detail`，本地 seat_name 非营业部）+ 近 5 日机构趋势 |
| `/a-share-valuation-risk` | 破净/低价<3/<5（breadth 当日列）+ 31 行业 PE 分位热力图 + 指数 PE 分位 + 股债性价比 `100/pe_ttm−10Y` |
| `/a-share-supply-demand` | 未来 30 日 IPO（`new_share`）/ 解禁（`share_float`×最新 close）/ 近 10 日增减持 / 近 30 日回购 |
| `/a-share-insights` | 申万一近 5 日排名变化 mover + 昨日涨停今日均涨/红盘率 + 宽度近 20 日序列 + 今日涨停 top10/连板分布 |

## 6. 温度计（0–100，规则透明）

| 因子 | 权重 | 映射 |
|---|---|---|
| sentiment | 30% | `/sentiment/analysis` 的 `composite_score`（0–100） |
| up_down | 20% | 上涨/(上涨+下跌)×100 |
| limit_up | 20% | min(100, 涨停家数/80×100) |
| amount | 15% | 50+(成交额/20日均−1)×50，夹到 0–100；20 日均不含当日且至少 5 日 |
| hsgt | 15% | 50+北向净流入亿/200×50，夹到 0–100 |

缺项按剩余权重重归一，`thermometer.missing` + `note` 标明。等级：<30 冰点 / <45 偏冷 / <55 中性 / <70 偏热 / ≥70 过热。

## 7. 摘要模板

规则拼接，引用真实数值，截断 200 字：

`今日{偏多/偏空/震荡}（上证±x.xx%），两市成交N亿（约20日均x.xx倍），北向±x.x亿，情绪{等级}（温度计S），涨A/跌B，站上20日均线p%。`

缺项跳过该分句，不编造。

## 8. 分位与风险溢价

- PE 分位：当前 `pe_ttm`（缺则 `pe`）在该指数近 3 年日线中 `count(hist<=x)/n×100`
- 等级：<20 低 / 20–40 中低 / 40–60 中 / 60–80 中高 / >80 高
- 风险溢价（百分点）=`100/pe_ttm − cn_10y`（`bond_curve_daily`）
- 行业 PE/PB 分位：`mirror_sw_sector_daily` 近 3 年自身历史；**不**调 `industry-valuation` 成分股聚合（过重）

## 9. 缺口 note（如实）

- 主力资金市场级排行暂缺（东财直连受限），个股级走 ASPD
- 行业日线常 T+1：note「行业数据截至 X」
- 成交额 20 日均不足 5 日：量能因子缺省并重归一
- 250 日窗口不足的标的不计入 250 日新高新低
- tushare / 实时失败：该项 null + note
- 北向 intraday 盘后 `status=3` 归零 → 改走 `/realtime/hsgt` 日频

## 10. 前端

- `apps/dashboard/static/findata/page_a_share.js`，`FD.registerPage('a-share-market', init)`
- 导航：A股分类第一项「A股市场」
- 3 组 11 tab：市场（总览/指数估值/行业）+ 资金与情绪（流向含 ETF/情绪/资讯）+ 筛选与深度（筛选/龙虎榜/估值风险/供需/洞察）
- ECharts PE / 情绪折线：先 dispose 再 init，不对图表容器 innerHTML 清空后复用旧实例
- 行业估值热力图：色阶表格（蓝低红高），非 ECharts heatmap
- 静态资源版本 `?v=20260822193000`（`index.html` + `new_index.html`）
