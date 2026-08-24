# A 股市场看板（A_SHARE_PM）

> 更新：2026-08-24。盘中实时模式：overview / sentiment / flows 交易日 09:15–16:15 跳过快照、短 TTL 内存缓存、不写快照。
> 前端 **11 tab**：市场总览 / 指数估值 / 行业板块 / 资金流向 / 资讯事件 / 个股筛选 / 供需行动 / 智能洞察 / 智能日报 / 涨停复盘 / 轮动地图。另 4 个端点仅 OpenAPI `deprecated`（情绪 / 龙虎榜 / 估值风险 / 情绪周期），行为不变、响应不加 note。
> 并发模型：同步聚合走线程池。读链见 §3。不写 ifund。上游失败该项 `null` + `note`，不伪造。

## 1. 定位

把 A 股盘面做成市场级只读视图：指数/涨跌家数/温度计、宽基估值分位、申万一涨跌榜、北向/两融/龙虎榜/大宗/ETF、涨跌停与宽度、资讯三列；阶段 2 增加个股筛选、龙虎榜深度、估值风险、供需行动、智能洞察；阶段 3 增加 AI 日报 / 涨停复盘 / 行业轮动地图 / 情绪周期（规则生成，可选 DeepSeek 润色）。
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
| 本地 | `text_news_flash`（优先）/ 老表 `ths_flash` 回退 / `text_announcement` / `text_research_report` | 资讯三列快讯+公告+研报 | 只读 |
| 本地 | `bond_curve_daily.cn_10y` | 风险溢价 | 只读 |
| 情绪 | `/api/v1/sentiment/analysis` | composite_score 温度计 30% | 否 |
| fin-data MySQL | `a_share_market_snapshot` | 15 端点预聚合 JSON | cron / 实时回写 |
| fin-data MySQL | `a_share_breadth_daily` | 每日一行宽度 | crawl |
| fin-data MySQL | `index_valuation_daily` | 8 指数近 3 年估值 | crawl |

## 3. 读链与快照

```
GET /a-share-*
  │
  ├─ 盘中（intraday=True 且本地周一至五 09:15–16:15，datetime.now()）
  │     进程内 _cache 60s（仅接受 payload.intraday=true）→ _cached=true
  │     跳过 _try_snapshot；构建成功不 _write_snapshot
  ├─ 盘后 / 非 intraday 端点
  │     进程内 _cache（成功 30min / 失败 5min，不接受盘中 payload）
  │     当日 a_share_market_snapshot → source=db_snapshot + fetched_at
  └─ miss → core.a_share_market 实时聚合
        → 盘后成功则幂等 upsert 快照（失败仅日志）；盘中不写
```

- 表：`a_share_market_snapshot`（`UNIQUE(snap_date, endpoint)`）
- 15 键：`overview` / `indices` / `sectors` / `flows` / `sentiment` / `news` / `screener` / `dragon_tiger` / `valuation_risk` / `supply_demand` / `insights` / `ai_daily_brief` / `ai_limit_review` / `ai_rotation_map` / `ai_sentiment_cycle`
- 日报三节点额外键（不覆盖收盘 `ai_daily_brief`）：`ai_daily_brief_preview` / `ai_daily_brief_evening`
- **盘中启用端点**：`overview` / `sentiment` / `flows`（`_cached_endpoint(..., intraday=True)`）
- 宽度/估值不在端点现算；端点读表，缺则 tushare daily 兜底**不回写**
- 快照语义不变：收盘定稿。16:30 cron **`--force`**（`crawl_a_share.py --stage close --force`）覆盖当日 15 端点快照，避免午夜占位 / 探针脏行钉死。盘初 preview / 盘后 evening 只写独立日报 key。盘中窗口外回落原逻辑。探针请求（`probe=1` / `X-FinProbe`）不回写。

## 4. 预热

| 项 | 内容 |
|---|---|
| 脚本 | `crawl/crawl_a_share.py`（`--force` 重跑；`--stage preview\|close\|evening`，默认 close） |
| cron | 三节点：`a_share_market_preview` / `a_share_market_snapshot` / `a_share_market_evening` |
| 表达式 | preview `5 9 * * 0-4`（09:05）；close `30 16 * * 0-4`（16:30）；evening `35 20 * * 0-4`（20:35）。APScheduler 0=周一 |
| 步骤 A | tushare daily → up/down/flat/amount + 涨跌停家数 → `a_share_breadth_daily`（仅 close） |
| 步骤 B | `market_daily_kline` 窗口聚合 → breadth20 / 新高新低；**追加** `market_daily_basic` 破净/低价<3/<5（同日合并写）。close + evening；**幂等**：B 列已齐且非 `--force` 则跳过，缺列必跑 |
| 步骤 C | 8 指数 `index_dailybasic`：首跑 `start=20230822`，后续近 14 日增量。close + evening |
| 步骤 D | 调 15 builder → 快照；screener 快照=默认无过滤 top30 市值；AI 端点收盘后自动生成（仅 close）。close cron 带 `--force` |
| preview | 只 build overview/news（不写收盘 15 key）+ `build_ai_daily_brief` → `ai_daily_brief_preview`，标题「（盘初预览）」，note「盘初版·数据截至 09:05」 |
| evening | 重跑 LLM + 刷新 B/C 长周期表 → `ai_daily_brief_evening`，标题「（盘后定稿）」 |
| LLM | 复用现有 5s 超时不重试；失败 `summary_llm=null` + note，主流程不挂 |

## 5. 端点（`/api/v1/composite/`）

| 路径 | 说明 |
|---|---|
| `/a-share-overview` | 8 指数、涨跌家数、成交额、北向、两融、温度计、100–200 字摘要 |
| `/a-share-indices` | 行情 + PE/PB + 近 3 年分位 + 估值等级 + 风险溢价 + 近 1 年 PE points |
| `/a-share-sectors` | 申万一 top10/bottom10 + PE/PB + 自身近 3 年分位。涨跌/家数/成交额：腾讯全市场等权；**盘后=当日收盘聚合**。镜像表只补 PE/PB 分位 |
| `/a-share-flows` | 北向 / 十大 / 两融 / 龙虎榜 / 大宗；主力资金市场级排行暂缺 |
| `/a-share-sentiment` | **OpenAPI deprecated**。涨跌停/炸板、连板分布、最强板块、宽度、温度计因子明细。行为不变 |
| `/a-share-news` | 快讯 / 公告 / 研报 各 10 条 |
| `/a-share-screener` | 个股筛选。**行情实时 · 财务/估值 T+1**（`market_daily_basic` + 腾讯 last/change_pct）。query：`industry`（申万一中文名）/`min_mv`/`max_mv`（亿）/`min_pe`/`max_pe`/`min_pct`/`max_pct`/`min_turnover`/`max_turnover`/`top_n`/`sort=mv\|pct`。默认条件走快照；带过滤实时查。无结果 `items=[]` + note |
| `/a-share-dragon-tiger` | **OpenAPI deprecated**。T 日龙虎/机构净买由 `eastmoney_org_trade_eod` **17:00** 再抓并写 `dragon_tiger` 快照。行为不变 |
| `/a-share-valuation-risk` | **OpenAPI deprecated**。破净/低价<3/<5（breadth 当日列）+ 31 行业 PE 分位热力图 + 指数 PE 分位 + 股债性价比 `100/pe_ttm−10Y`。行为不变 |
| `/a-share-supply-demand` | 未来 30 日 IPO（`new_share`）/ 解禁（`share_float`×最新 close）/ 近 10 日增减持 / 近 30 日回购 |
| `/a-share-insights` | 申万一近 5 日排名变化 mover + 昨日涨停今日均涨/红盘率 + 宽度近 20 日序列 + 今日涨停 top10/连板分布 |
| `/a-share-ai-daily-brief` | 规则 6 节 markdown：今日概览 / 资金动向 / 行业轮动 / 涨停复盘摘要 / 供需动态 / 风险与关注。复用 overview/flows/sentiment/supply_demand/insights 快照或实时聚合。`summary_llm` 可选 DeepSeek 压成 100–150 字；5s 超时不重试，失败 `null` + note，`llm_used=false`，主流程不挂。三节点 payload 带 `stage`/`generated_at`/`title`；独立 key `ai_daily_brief_preview` / `ai_daily_brief` / `ai_daily_brief_evening`。读链 `?stage=` 由并行任务接 |
| `/a-share-ai-limit-review` | 涨停池 top20（名称/行业/封单/开板/连板）+ 连板天梯 2–7 板 + 炸板率=炸板/(涨停+炸板) + 最强板块 top5 + 昨涨停今表现（均涨/红盘率） |
| `/a-share-ai-rotation-map` | `mirror_sw_sector_daily` 近 60 交易日（不足则用现有历史+note）→ 申万一 1/5/20/60 日涨幅与排名矩阵 + 近 20 日排名升/降 top5 + 近 20 日涨幅相对全行业均值的强/弱 |
| `/a-share-ai-sentiment-cycle` | **OpenAPI deprecated**。温度计 0–100 映射极冷/偏冷/中性/偏热/极热（历史仅 1 日则 note「温度计历史自今日累积」）+ 宽基近 3 年 PE_TTM 分位 + 宽度 + 拐点规则。行为不变 |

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
- 快讯：`crawl_ths_flash.py` 在 `FIN_DATA_LEGACY_WRITE=0` 时只写 `text_news_flash`（`/a-share-news` 新表优先）。老表 `ths_flash` 停更属预期，不是采集挂了。上游问财/同花顺不可用时快讯可空，全球资讯仍走 ASPD `/api/v1/aspd/news/global`，不伪造。失败可在 `cron_logs`（source_id=`ths_flash`）和 `crawl/data/ths_flash/state.json` 的 `last_error` 观察。
- 行业日线常 T+1：note「行业数据截至 X」
- 成交额 20 日均不足 5 日：量能因子缺省并重归一
- 250 日窗口不足的标的不计入 250 日新高新低
- tushare / 实时失败：该项 null + note
- 北向 intraday 盘后 `status=3` 归零 → 改走 `/realtime/hsgt` 日频
- AI 日报 LLM：`DEEPSEEK_API_KEY` 缺失 / 5s 超时 / 空响应 → `summary_llm=null`、`llm_used=false` + note「LLM 摘要降级：…」，6 节规则正文仍返回。不重试。超时读 `FIN_DATA_AI_PICK_LLM_TIMEOUT`（默认 5），token 读 `DEEPSEEK_MAX_TOKENS`（默认 400）
- 温度计历史 / 宽度仅 1 日：情绪周期 note「温度计历史自今日累积」；行业日线不足 60 日：轮动地图按现有历史 + note

## 10. 盘中实时（overview / sentiment / flows）

窗口：本地时区周一至五 **09:15–16:15**（`datetime.now()`，含端点）。窗口外三端点回落 §3 盘后链。

| 字段 | 盘中源 | 失败回落 |
|---|---|---|
| 8 指数 last / change_percent / time | 腾讯 `/api/v1/realtime/quotes` | note，不伪造 |
| 涨跌家数 + 成交额 | tushare daily 当日（与 crawl 步骤 A 同路径） | 昨收快照/宽度行 + note「涨跌家数为盘前值」 |
| 涨停/炸板/跌停 | tushare `limit/list` 当日 | 昨收 + note |
| 温度计 | 实时涨跌比 + 当日涨停 + 成交额；宽度用昨日 breadth | note「宽度为昨日收盘」 |
| 北向 | 盘中无当日值 | 昨收快照 + note「北向为上一交易日」 |
| 两融 / 龙虎榜 / 大宗 | 本地表或 tushare **最新可用日**（无免费盘中源） | note 标注日期 |
| 新高新低 / 宽度 | 昨日 breadth 行 | note「新高新低/宽度为昨日收盘」 |

响应标记：`intraday: true`；overview 另给 `data_time`（腾讯 quotes 的 `time`）。盘中**不写** `a_share_market_snapshot`。

## 11. 前端

- `apps/dashboard/static/findata/page_a_share.js`，`FD.registerPage('a-share-market', init)`
- 导航：A股分类第一项「A股市场」
- **11 tab**：市场总览 / 指数估值 / 行业板块 / 资金流向 / 资讯事件 / 个股筛选 / 供需行动 / 智能洞察 / 智能日报 / 涨停复盘 / 轮动地图。情绪 / 龙虎榜 / 估值风险 / 情绪周期端点仍在，仅 OpenAPI deprecated
- 资金流向 tab 的 ETF 份额流入/流出名称可点，走 `FD.showFundDetail` 弹出 ifund 详情
- **股票名称/代码可点**：个股筛选 / 资金流向个股表 / 龙虎榜机构表 / 情绪最高板 / 供需（IPO/解禁代码/减持代码/回购代码）/ 涨停复盘池 / 智能洞察涨停复盘 / AI 日报行内 `名称(代码)` 带 `data-stock-code`，点击确认后跳转「个股报告」(`#onepage`) 并自动填码加载。行业轮动与估值风险无个股，不加链接。
- ECharts PE / 情绪折线：先 dispose 再 init，不对图表容器 innerHTML 清空后复用旧实例
- 行业估值热力图：色阶表格（蓝低红高），非 ECharts heatmap
- AI 日报：6 节列表渲染 + LLM 摘要卡（无 marked）；轮动矩阵按名次色阶
- **freshness 角标**（响应字段驱动，不硬编码日期）：行业 tab 从 `note`/`as_of`/`sector_date` 提取「行业截至 {日} · 当日收盘聚合」；个股筛选条件区上方从 screener `note`/`trade_date` 提取「行情实时 · 财务/估值截至 {日}（T+1）」；洞察 tab 昨涨停/涨停复盘在 `intraday=true` 时标「盘中实时」，轮动/趋势标「日频」。解析失败回退通用文案
- **智能日报三版本**：展示「版本：盘初/收盘/盘后 + 生成时间」（读 `stage`/`generated_at`/`as_of`）；无 stage 则只显示数据时间。三份并存时优先最新 stage，可小切换。`?stage=` 仅在默认响应已带 stage 时探测，避免旧端点重复打 LLM
- **盘中自动刷新**：交易日 09:15–16:15 启动 `setInterval` 60s 调 `refreshAll`（quiet，不闪 loading）；`document.hidden` 或 hash 不含 `a-share` 时跳过当次、不清 interval。页头徽标「数据时间 {data_time} · 自动刷新中 60s」（只在 overview 盘中且有 `data_time` 时显示）。刷新失败 `console.warn` 一次，不打断。
- 静态资源版本 `?v=20260824100000`（`index.html` + `new_index.html`；由 parent 统一 bump）
- AI 端点前端 `timeoutMs=45000`（LLM 5s 含在聚合线程内，不阻塞事件循环）
