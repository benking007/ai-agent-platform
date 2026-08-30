# myfund harness — 金融数据端点索引（fin-data + iFund）

> 由 app/agent_prompts.py 每次调用时读取并注入（invest / creator / executor 角色）。
> 用途：让 agent 直接知道有哪些数据可用、怎么调。
> 本文件只读注入，不参与写操作；所有端点为 GET 只读。
> 覆盖范围：A 股 + 可转债 + ETF/基金 + 宏观 + 利率债券 + 贵金属/外汇 + 指数 + iFund 基金库。

## 用法速记

- **fin-data 数据**：优先用下方自建专用工具（行情按市场拆分）；
  **无通用透传** `query` / `catalog`，覆盖不到的场景按专用工具或写明数据缺口。
- **iFund 基金数据**（:8003）：用 `mcp_ifund_fund_*` 专用工具，**不走** fin-data 透传。
- **A 股 / 港股 / 美股是三个独立市场**，代码形态不同，见各自章节：
  - A 股：6 位数字（`600519`）/ 带后缀（`600519.SH`）/ 带前缀（`sh600519`）
  - 港股：5 位数字（`00700`）/ Tushare 后缀（`00700.HK`）/ 腾讯前缀（`hk00700`）
  - 美股：字母代码（`AAPL`）/ Tushare 财务（`AAPL`）
- 日期格式：`YYYYMMDD`（fin-data 的 trade_date / start_date / end_date）；
  iFund 的日期为 `YYYY-MM-DD`（如 2026-08-28）。
- 无参数端点直接调即可；`limit` 控制返回条数。

---

## 一、fin-data 专用工具（自建运行时已注入）

| 工具名 | 能力 | 入参 |
|---|---|---|
| `quote_a_realtime` | A 股实时行情（价/涨跌/成交额） | `symbol=600519` / `sh600519`（多只逗号分隔） |
| `quote_hk_realtime` | 港股实时行情 | `symbol=00700` / `hk00700` |
| `quote_us_realtime` | 美股实时行情 | `symbol=AAPL` / `usAAPL` |
| `moneyflow` | 个股资金流向（主力/超大/大/中/小单） | `code=600519, granularity=daily\|minute` |
| `research` | 券商研报（标题/机构/评级/EPS） | `code=600519, max_pages=1-5` |
| `news` | 财经资讯（flash 同花快讯/global 东财 7×24） | `source=flash\|global, limit, q` |
| `kline_a_daily` | A 股日线（开高低收/量） | `symbol=600519` / `600519.SH` |
| `web_quote` | 港/美/CN 综合行情+一致预期（A 股可传 market=CN） | `symbol=600519, market=CN` |
| `fund_nav` | 公募/场内基金净值（**兜底**：iFund 不可用或交叉验证时） | `ts_code=510300.SH\|000001.OF` |
| `etf_daily` | ETF 日线 | `ts_code=510300.SH` |
| `stock_dossier` | **A 股个股综述**（行情/估值/财务/资金聚合，首选） | `code=600519` |
| （无通用透传） | catalog / query 已下线 | 无通用透传，按专用工具 |
| `kline_hk_daily` / `hk_ggt` | 港股日K / 南向（A 股用不到） | `symbol=00700` / `ts_code=00700.HK` |

---

## 二、iFund 专用 MCP 工具（9 个，独立 MCP server，harness 已注入）

**公募基金数据一律以 iFund 为准**（主源）：基金类型 / 详情 / 净值 / 持仓 / 仓位，优先用下方
`mcp_ifund_*` 工具；fin-data 的 `fund/*`（Tushare）仅作**兜底 / 交叉验证**（见十二章），
禁止绕过 iFund 直接以 Tushare 为主。**场内 ETF 用 fin-data 的 `etf_daily`**（iFund 无场内行情）。

iFund 是**独立基金数据库**（http://localhost:8003，27,387 只基金 / 620 万+净值记录），通过独立
`ifund` MCP server 接入。`/api/health` 免认证；**业务端点需 JWT/PAT**（MCP server 侧已配置 token）。
桥只做只读，无写操作。所有工具名带 `mcp_ifund_` 前缀。iFund 的日期参数格式为 `YYYY-MM-DD`。

> **权威类型字段**：基金类型以 `mcp_ifund_fund_list` 的 `type` 字段为准
> （`股票型 / 混合型-灵活 / 指数型-股票 / 债券型-长债 / 货币型 / QDII-*` 等）；
> detail 的 `fund_type` 恒为 `non_stock` **无区分度，禁止用于分类**。

| 工具名 | 能力 | 入参 | 对应 HTTP 端点 |
|---|---|---|---|
| `mcp_ifund_fund_list` | 基金列表（分页/关键词/类型/排序） | `skip`（默认0）、`limit`、`keyword`、`fund_types`（逗号分隔）、`order` | `GET /api/fund/list` |
| `mcp_ifund_fund_search` | 按代码/名称模糊搜索 | `keyword`*（必填）、`limit` | `GET /api/fund/search?keyword=` |
| `mcp_ifund_fund_types` | 基金分类列表 | 无参 | `GET /api/fund/types` |
| `mcp_ifund_fund_detail` | 基金详情（102 字段） | `code`*（如 000001） | `GET /api/fund/{code}` |
| `mcp_ifund_fund_nav` | 净值时序 | `code`*、`limit`、`start_date`、`end_date` | `GET /api/fund/{code}/nav` |
| `mcp_ifund_fund_holdings` | 最近一期前十大持仓 | `code`* | `GET /api/fund/{code}/holdings` |
| `mcp_ifund_fund_industry_map` | 股票/行业映射 | `keyword`（可选） | `GET /api/stock_industry/list?keyword=` |
| `mcp_ifund_trade_calendar` | 交易日历 | `limit`、`start_date`、`end_date` | `GET /api/trade_calendar/dates` |
| `mcp_ifund_ifund_health` | iFund 服务健康检查 | 无参 | `GET /api/health` |

调用示例：

```
# 用户问「搜一下沪深300相关的基金」
→ mcp_ifund_fund_search { keyword: "沪深300", limit: 10 }

# 用户问「000001 华夏成长的净值走势」
→ mcp_ifund_fund_nav { code: "000001", limit: 30 }

# 用户问「某只基金重仓什么」
→ mcp_ifund_fund_holdings { code: "000001" }
```

---

## 三、港股（独立市场）

> 港股是独立市场：代码用 5 位数字（`00700`），Tushare 代码带 `.HK` 后缀（`00700.HK`）。
> 实时行情用 `hk` 前缀（`hk00700`，腾讯接口）。港股 Tushare 日线可能 T+1 延迟，实时优先用 quote_hk_realtime / kline_hk_daily。

### 港股专用工具

| 工具名 | 能力 | 入参 |
|---|---|---|
| `kline_hk_daily` | 港股日K线（xtick，Tushare 限频时自动回退） | `symbol=00700` / `hk00700`，`limit` |
| `hk_ggt` | 港股通（南向）成交 | `trade_date` / `ts_code`，`limit` |
| `web_quote` | **港股核心**：现价/PE/市值/52周高低/目标价/一致预期 | `symbol=00700, market=HK` |
| `quote_hk_realtime` | 港股实时行情 | `symbol=hk00700` |

### 港股行情端点（tushare-hk，query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/hk/quote/daily` | `ts_code=00700.HK` / `trade_date` / `start_date` / `end_date` / `limit` | 港股日线 |
| `/api/v1/tushare/hk/quote/daily-adj` | 同上 | 港股复权日线 |
| `/api/v1/tushare/hk/quote/adj-factor` | `ts_code` / `trade_date` / `limit` | 港股复权因子 |
| `/api/v1/tushare/hk/quote/realtime` | `ts_code`*（必填）/ `limit` | 港股实时行情 |
| `/api/v1/tushare/hk/quote/mins` | `ts_code`* / `freq`*（如 1/5/15/30/60）/ `limit` | 港股分钟线 |
| `/api/v1/tushare/hk/trade-cal` | `start_date` / `end_date` / `is_open` | 港股交易日历 |
| `/api/v1/tushare/hk/basic` | `ts_code` / `list_status` / `limit` | 港股基础信息（上市状态/货币/交易单位） |

### 港股财务端点（tushare-hk fina，query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/hk/fina/income` | `ts_code`* / `period` / `start_date` / `end_date` / `limit` | 港股利润表 |
| `/api/v1/tushare/hk/fina/balancesheet` | 同上 | 港股资产负债表 |
| `/api/v1/tushare/hk/fina/cashflow` | 同上 | 港股现金流量表 |
| `/api/v1/tushare/hk/fina/indicator` | `ts_code`* / `period` / `limit` | 港股财务指标（ROE/毛利率等） |

### 港股通（南向）端点（query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/hk/ggt/top10` | `trade_date` / `ts_code` / `market_type` / `limit` | 港股通十大成交 |
| `/api/v1/tushare/hk/ggt/daily` | `trade_date` / `start_date` / `end_date` / `limit` | 港股通每日成交统计 |
| `/api/v1/tushare/hk/ggt/monthly` | `month` / `start_month` / `end_month` / `limit` | 港股通每月成交统计 |

### 港股调用示例

```
# 用户问「00700 腾讯今天怎么样」
→ quote_hk_realtime { symbol: "hk00700" }
→ web_quote { symbol: "00700", market: "HK" }

# 用户问「腾讯最近一个月走势」
→ kline_hk_daily { symbol: "hk00700", limit: 30 }

# 用户问「腾讯 ROE 和毛利率」
→ 无通用透传，按专用工具（港股财务无独立工具时写数据缺口；可用 web_quote 补 PE）
```

---

## 四、美股（独立市场）

> 美股是独立市场：代码用字母（`AAPL`、`MSFT`），Tushare 财务用 `AAPL` 形式。
> **注意**：`us-market-board/overview` 与 `ai-summary` 当前数据源为空，返回空结果；美股大盘请用 us-temperature 系列。

### 美股专用工具

| 工具名 | 能力 | 入参 |
|---|---|---|
| `web_quote` | **美股核心**：现价/PE/市值/52周高低/目标价/一致预期（yfinance，失败回退 Google Finance） | `symbol=AAPL, market=US` |
| `quote_us_realtime` | 美股实时行情 | `symbol=usAAPL` |

### 美股行情端点（tushare-us，query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/us/quote/daily` | `ts_code=AAPL` / `trade_date` / `start_date` / `end_date` / `limit` | 美股日线 |
| `/api/v1/tushare/us/quote/daily-adj` | 同上（多 `exchange` / `offset` / `page_limit`） | 美股复权日线 |
| `/api/v1/tushare/us/quote/adj-factor` | `ts_code` / `trade_date` / `limit` | 美股复权因子 |
| `/api/v1/tushare/us/trade-cal` | `start_date` / `end_date` / `is_open` / `limit` | 美股交易日历 |
| `/api/v1/tushare/us/basic` | `ts_code` / `classify` / `limit` | 美股列表/基础信息 |

### 美股财务端点（tushare-us fina，query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/us/fina/income` | `ts_code`* / `period` / `report_type` / `limit` | 美股利润表 |
| `/api/v1/tushare/us/fina/balancesheet` | 同上 | 美股资产负债表 |
| `/api/v1/tushare/us/fina/cashflow` | 同上 | 美股现金流量表 |
| `/api/v1/tushare/us/fina/indicator` | `ts_code`* / `period` / `limit` | 美股财务指标（ROE/毛利率等） |

### 美股大盘 / 温度（composite us-*，query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/composite/us-temperature/snapshot` | `index`（默认 SPX） | 美股温度快照（估值分位/200日均线宽度/波动/回撤五因子） |
| `/api/v1/composite/us-temperature/breadth` | `index` / `limit` | 市场宽度 |
| `/api/v1/composite/us-temperature/put-call-ratio` | — | 看跌看涨比（CBOE，T+1） |
| `/api/v1/composite/us-temperature/credit-spreads` | `limit` | 信用利差 |
| `/api/v1/composite/us-temperature/spy-holdings` | — | SPY 持仓 |
| `/api/v1/composite/us-market-board/overview` | — | 美股市场一览（**当前数据源为空**） |
| `/api/v1/composite/us-market-board/ai-summary` | — | AI 市场回顾（**当前数据源为空**） |

### 美股牛熊回测（us-backtest，query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/us-backtest/regime` | `symbol`*（如 SPY）/ `start_date` / `end_date` | 牛熊判定（200日均线+52周回撤） |
| `/api/v1/us-backtest/run` | `symbol`* / `start_date` / `end_date` / `initial_capital` / `bull_weight` / `bear_weight` / `range_weight` | 牛熊回测 |
| `/api/v1/us-backtest/summary` | `symbol`* | 周期定位摘要 |

### 全球指数（含美股大盘指数，query 可触达）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/index/quote/global` | `ts_code=SPX` / `NDX` / `DJI` / `HSI` / `trade_date` / `limit` | 全球主要指数日线 |
| `/api/v1/web/quote` | `symbol=SPX` / `market=US` | 指数综合行情（yfinance） |
| `/api/v1/web/history` | `symbol`* / `market` / `days` | 指数/个股历史走势（yfinance） |

### 美股调用示例

```
# 用户问「AAPL 现在值多少钱，分析师怎么看」
→ web_quote { symbol: "AAPL", market: "US" }

# 用户问「苹果的 ROE 和利润率」
→ 无通用透传，按专用工具（美股财务无独立工具时写数据缺口；可用 web_quote 补 PE）

# 用户问「美股现在整体温度怎么样」
→ 无通用透传，按专用工具（美股温度无独立工具，写数据缺口）

# 用户问「标普 500 最近走势」
→ web_quote { symbol: "SPX", market: "US" }
```

---

## 五、行情 / K 线（fin-data，A 股）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/stock/quote/daily` | `ts_code`（如 600519.SH）/ `trade_date` / `start_date` / `end_date` / `limit` | A 股日线（开高低收/量/额） |
| `/api/v1/tushare/stock/quote/weekly` | 同上 | A 股周线 |
| `/api/v1/tushare/stock/quote/monthly` | 同上 | A 股月线 |
| `/api/v1/tushare/stock/quote/adj-factor` | `ts_code` / `trade_date` / `limit` | 复权因子 |
| `/api/v1/aspd/quote/realtime` | `codes=600519` / `symbols=` / `ts_code=` | A 股实时盘口（ASPD 直连，免 key） |
| `/api/v1/kline/stock/{code}` | `code`（6 位） | 红K线统计（连红/强势） |
| `/api/v1/kline/top` | `by` / `limit` / `min_consecutive` / `min_red_days` / `date` | 强势股排行（红K线） |
| `/api/v1/kline/summary` | — | K线整体统计 |
| `/api/v1/realtime/quotes` | `symbols=sh600519` | 腾讯实时行情（多标的批量） |

## 六、财务（fin-data，tushare-fina）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/fina/income` | `ts_code`*（必填）/ `period` / `start_date` / `end_date` / `limit` | 利润表 |
| `/api/v1/tushare/fina/balancesheet` | 同上 | 资产负债表 |
| `/api/v1/tushare/fina/cashflow` | 同上 | 现金流量表 |
| `/api/v1/tushare/fina/indicator` | `ts_code`* / `period` / `limit` | 财务指标（ROE/毛利率/负债率等） |
| `/api/v1/tushare/fina/mainbz` | `ts_code`* / `period` / `type` / `limit` | 主营业务构成（产品/地区/行业） |
| `/api/v1/tushare/fina/forecast` | `ts_code` / `period` / `type` / `limit` | 业绩预告（预增/预减/扭亏等） |
| `/api/v1/tushare/fina/express` | `ts_code`* / `period` / `limit` | 业绩快报 |
| `/api/v1/tushare/fina/dividend` | `ts_code` / `ex_date` / `record_date` / `limit` | 分红送股（含除权除息日） |
| `/api/v1/tushare/fina/repurchase` | `ann_date` / `start_date` / `end_date` / `limit` | 股票回购 |
| `/api/v1/tushare/fina/pledge-detail` | `ts_code`* / `limit` | 股权质押明细 |
| `/api/v1/tushare/fina/holdernumber` | `ts_code`* / `start_date` / `end_date` / `limit` | 股东户数变化 |
| `/api/v1/tushare/fina/disclosure-date` | `ts_code` / `end_date` / `pre_date` / `actual_date` | 财报披露日历 |
| `/api/v1/tushare/fina/audit` | `ts_code`* / `period` / `limit` | 财务审计意见 |

## 七、公司基本面 / 公告（fin-data，tushare-stock + aspd）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/stock/basic` | `ts_code` / `name` / `market` / `list_status` / `is_hs` | 股票基础信息（上市状态/行业/总股本） |
| `/api/v1/tushare/stock/company` | `ts_code` / `exchange` | 公司概况（注册地/董事长/经营范围） |
| `/api/v1/tushare/stock/managers` | `ts_code` / `ann_date` / `limit` | 管理层名单 |
| `/api/v1/tushare/stock/anns` | `ts_code` / `ann_date` / `start_date` / `end_date` | 公司公告列表 |
| `/api/v1/tushare/stock/namechange` | `ts_code` / `start_date` / `end_date` | 曾用名 |
| `/api/v1/tushare/stock/st-list` | `ts_code` / `trade_date` | ST 名单 |
| `/api/v1/tushare/stock/trade-cal` | `exchange` / `start_date` / `end_date` / `is_open` | 交易日历 |
| `/api/v1/aspd/f10` | `code=600519` / `categories` / `type` | F10 公司资料（9 大类文本） |
| `/api/v1/aspd/announcements` | `code` / `page_size` / `page_num` / `search_key` | 巨潮公告（标题/类型/日期/URL） |
| `/api/v1/aspd/eps-forecast` | `code=600519` | **机构一致预期 EPS**（未来 1-3 年） |
| `/api/v1/aspd/research/reports` | `code` / `max_pages` | 券商研报列表（评级/EPS 预测） |

## 八、资金流 / 龙虎榜 / 两融（fin-data，tushare-flow + aspd）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/aspd/moneyflow/daily120` | `code=600519` | 个股资金流向（主力/超大/大/中/小单，近 120 日） |
| `/api/v1/aspd/moneyflow/minute` | `code` | 盘中分钟级资金流（上游偶发 503，失败自动回退 daily120） |
| `/api/v1/aspd/transaction/recent` | `code` / `codes` / `offset` | 近期异动/大宗成交 |
| `/api/v1/tushare/flow/top-list` | `trade_date`*（必填，如 20260828）/ `ts_code` | 龙虎榜每日榜单 |
| `/api/v1/tushare/flow/top-inst` | `trade_date`* / `ts_code` | 龙虎榜机构席位 |
| `/api/v1/tushare/flow/hm-detail` | `ts_code` / `trade_date` / `hm_name` | 游资明细（知名席位） |
| `/api/v1/tushare/flow/margin` | `trade_date` / `start_date` / `end_date` / `exchange_id` | 两融汇总 |
| `/api/v1/tushare/flow/margin-detail` | `ts_code` / `trade_date` / `limit` | 两融个股明细 |
| `/api/v1/tushare/flow/margin-secs` | `trade_date` / `limit` | 两融标的列表 |
| `/api/v1/tushare/flow/slb` | `trade_date` / `start_date` / `end_date` | 转融券 |
| `/api/v1/tushare/flow/block-trade` | `ts_code` / `trade_date` / `start_date` / `end_date` | 大宗交易 |

## 九、沪深港通 / 北向（fin-data）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/flow/hsgt/top10` | `trade_date` / `ts_code` / `market_type` / `limit` | 沪深股通十大成交 |
| `/api/v1/tushare/flow/hsgt/hold` | `ts_code` / `trade_date` / `limit` | 沪深股通持股明细 |
| `/api/v1/tushare/flow/hsgt/list` | `trade_date` / `limit` | 沪深港通标的名单 |
| `/api/v1/realtime/hsgt` | `trade_date` | 北向资金实时/当日 |
| `/api/v1/realtime/hsgt/history` | `start_date`* / `end_date`* | 北向历史区间 |

## 十、盘面 / 情绪 / 策略 / 选股（fin-data）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/realtime/market-breadth` | — | 全市场涨跌分布（涨/跌/平家数） |
| `/api/v1/realtime/market-flow` | — | 大盘资金流 |
| `/api/v1/realtime/conditions` | `strategy` / `q` / `limit` / `add_index` | 条件选股（按形态/主题/行业/市值） |
| `/api/v1/sentiment/market` | — | 市场情绪总览 |
| `/api/v1/sentiment/analysis` | — | 情绪分析 |
| `/api/v1/sentiment/advice` | — | 情绪建议 |
| `/api/v1/sentiment/factors` | — | 情绪因子 |
| `/api/v1/strategies` | — | 策略观察池总览 |
| `/api/v1/strategies/flash_driven` | `date` / `limit` | 快讯驱动题材 |
| `/api/v1/strategies/org_consensus` | `date`* / `top` | 机构共识 |
| `/api/v1/strategies/topic_leaders` | `date`* / `max_topics` / `stocks_per_topic` | 题材龙头 |
| `/api/v1/strategies/emo_strength` | `date` / `limit` | 情绪强度 |
| `/api/v1/strategies/popular_org` | `date` / `limit` | 人气+资金共振 |
| `/api/v1/industry-leaders/leaders` | `industry` / `tier` / `tag` / `listing` / `active` / `limit` | 行业龙头池 |
| `/api/v1/industry-leaders/by-stock/{stock_code}` | `stock_code` | 个股所属龙头分类 |
| `/api/v1/industry-leaders/categories` | — | 龙头分类树 |

## 十一、快讯（fin-data，flash / 同花）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/flash/latest` | `limit` | 最新同花快讯 |
| `/flash/search` | `q`* / `limit` | 快讯搜索 |
| `/flash/premarket` | — | 盘前快讯 |
| `/api/v1/news/global`（经 news 工具 source=global） | `limit` | 东财 7×24 全球财经资讯 |

## 十二、ETF / 可转债（fin-data）+ 基金兜底

> **基金数据优先级**：公募基金（类型/详情/净值/持仓/仓位）一律走 **iFund `mcp_ifund_*` 工具**（第二章）；
> 下方 `fund/*` 端点仅作**兜底 / 交叉验证**（iFund 不可用、或需季报全持仓合并时）。
> 已知限制：`fund/basic` 在 fin-data 仅**局部缓存**（部分基金查不到，如 000628），不可作类型主源。

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/etf/daily` | `ts_code=510300.SH` / `trade_date` / `limit` | ETF 日线（场内，主源） |
| `/api/v1/tushare/fund/nav` | `ts_code=000001.OF` / `nav_date` / `limit` | 基金净值（兜底：iFund `/api/fund/{code}/nav`） |
| `/api/v1/tushare/fund/basic` | `ts_code` / `market` / `status` / `fields` | 基金基础信息（兜底，仅局部缓存） |
| `/api/v1/tushare/fund/div` | `ts_code` / `ex_date` / `pay_date` | 基金分红（兜底） |
| `/api/v1/tushare/fund/portfolio` | `ts_code` / `period` / `ann_date` / `limit` | 基金季报**全持仓**（补充合并用，非前十大） |
| `/api/v1/tushare/fund/manager` | `ts_code` / `name` / `ann_date` | 基金经理（兜底） |
| `/api/v1/tushare/cb/basic` | `ts_code` / `list_date` / `limit` | 可转债基础信息 |
| `/api/v1/tushare/cb/daily` | `ts_code` / `trade_date` / `start_date` / `end_date` | 可转债日线 |
| `/api/v1/tushare/cb/factor` | `ts_code` / `trade_date` / `limit` | 可转债技术因子 |
| `/api/v1/tushare/cb/call` | `ts_code` / `ann_date` / `limit` | 可转债赎回（强赎/回售） |
| `/api/v1/tushare/cb/issue` | `ts_code` / `ann_date` / `limit` | 可转债发行 |
| `/api/v1/tushare/cb/rate` | `ts_code`*（必填）/ `limit` | 可转债票面利率 |
| `/api/v1/tushare/cb/share` | `ts_code`* / `ann_date`* | 可转债转股结果 |
| `/api/v1/tushare/cb/price-chg` | `ts_code`*（必填）/ `limit` | 可转债转股价变动 |

## 十三、宏观（fin-data，tushare-macro + composite 看板）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/macro/gdp` | `q` / `start_q` / `end_q` / `limit` | GDP（季度） |
| `/api/v1/tushare/macro/m` | `m`（如 202608）/ `start_m` / `end_m` | 货币供应量 M0/M1/M2（月度） |
| `/api/v1/tushare/macro/pmi` | `m` / `start_m` / `end_m` | PMI 采购经理指数（月度） |
| `/api/v1/tushare/macro/sf` | `m` / `start_m` / `end_m` | 社融增量（月度） |
| `/api/v1/composite/macro-overview` | — | 宏观总览（美林时钟/五维评分） |
| `/api/v1/composite/macro-brief` | — | 宏观简报 |
| `/api/v1/composite/macro-diagnostics` | — | 宏观异动归因 |
| `/api/v1/composite/macro-indicators` | `country` | 指标目录 |
| `/api/v1/composite/macro-series` | `country` / `indicator`*（必填）/ `limit` | 原始序列 |
| `/api/v1/composite/macro-freshness` | `country` / `months` | 数据新鲜度 |
| `/api/v1/composite/macro-money` / `macro-growth` / `macro-inflation` / `macro-fiscal` / `macro-fincond` / `macro-property` / `macro-employment` / `macro-external` / `macro-leading` | — | 九大模块趋势 |

## 十四、利率 / 债券（fin-data）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/rate/shibor` | `date` / `start_date` / `end_date` / `limit` | Shibor 货币市场利率 |
| `/api/v1/tushare/rate/libor` | `curr_type` / `start_date` / `end_date` | Libor（USD/EUR/JPY/GBP/CHF） |
| `/api/v1/tushare/rate/hibor` | `date` / `start_date` / `end_date` | Hibor |
| `/api/v1/tushare/rate/lpr` | `date` / `start_date` / `end_date` | LPR 贷款基础利率 |
| `/api/v1/tushare/rate/yc-cb` | `ts_code` / `curve_type` / `curve_term` / `trade_date` | 国债收益率曲线 |
| `/api/v1/tushare/rate/us-tbr` / `us-tycr` / `us-tltr` / `us-trltr` / `us-trycr` | `date` / `start_date` / `end_date` | 美债收益率（多期限） |
| `/api/v1/tushare/bond/repo` | `ts_code` / `trade_date` / `start_date` / `end_date` | 债券回购日行情 |
| `/api/v1/tushare/bond/otc-quote` | `ts_code` / `bank` / `trade_date` | 柜台流通式债券双边报价 |
| `/api/v1/tushare/bond/otc-best-quote` | `ts_code` / `trade_date` | 债券最优报价 |
| `/api/v1/composite/bond-overview` | — | 债券看板总览（中债/美债/信用利差） |
| `/api/v1/composite/bond-curve` | `curve` / `days` | 收益率曲线 |
| `/api/v1/composite/bond-credit-curve` | `curve` / `days` | 信用利差曲线（中票/城投） |
| `/api/v1/composite/bond-spreads` | `days` | 利差价差 |
| `/api/v1/composite/bond-news-sentiment` | `limit` / `min_abs_score` | 债市新闻情绪 |

## 十五、贵金属 / 外汇（fin-data）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/realtime/precious-metals` | `products` | 贵金属实时价格（伦敦金/银/铂/钯/黄金T+D） |
| `/api/v1/tushare/spot/gold/basic` | `ts_code` / `limit` | 上金所现货合约信息 |
| `/api/v1/tushare/spot/gold/daily` | `ts_code` / `trade_date` / `limit` | 上金所现货日行情（Au99.99 等） |
| `/api/v1/tushare/fx/basic` | `ts_code` / `classify` / `exchange` | 外汇货币对基础信息 |
| `/api/v1/tushare/fx/daily` | `ts_code` / `trade_date` / `start_date` / `end_date` | 外汇日线 |
| `/api/v1/composite/gold-snapshot` | `start_date` / `end_date` / `limit` | 黄金快照历史 |
| `/api/v1/composite/gold-context` | `window_years` / `fund_code` | 黄金多空背景 |
| `/api/v1/composite/gold-cross-ratios` | — | 金铜/金油/金银比价 |
| `/api/v1/composite/gold-spread` | `trade_date` | 内外盘价差 |
| `/api/v1/composite/gold-news-sentiment` | `limit` / `min_abs_score` | 黄金新闻情绪 |

## 十六、指数（fin-data，A 股大盘/行业）

| 端点 | 参数 | 用途 |
|---|---|---|
| `/api/v1/tushare/index/basic` | `ts_code` / `name` / `market` / `category` | 指数基础信息（含申万分类） |
| `/api/v1/tushare/index/quote/daily` | `ts_code=000001.SH` / `trade_date` / `limit` | 指数日线 |
| `/api/v1/tushare/index/quote/realtime` | `ts_code`*（必填）/ `limit` | 指数实时行情 |
| `/api/v1/tushare/index/weight` | `index_code` / `trade_date` / `limit` | 指数成分股权重 |
| `/api/v1/tushare/index/member/sw` / `member/ci` | `l1_code` / `l2_code` / `l3_code` / `ts_code` | 申万/中信行业成分 |
| `/api/v1/tushare/index/sector/sw` / `sector/dc` / `sector/ths` / `sector/ci` | `ts_code` / `trade_date` / `level` | 行业/概念指数行情（申万/东财/同花顺/中信） |

---

## 调用示例（agent 参考）

```
# 用户问「600519 今天资金流向怎么样」
→ moneyflow { code: "600519", granularity: "daily" }

# 用户问「600519 最近一个季度的 ROE 和毛利率」
→ fina_indicator { symbol: "600519", limit: 4 }

# 用户问「今天哪些股票龙虎榜上榜了」
→ flow_trade { type: "top-list", trade_date: "20260828", limit: 20 }

# 用户问「市场今天整体情绪怎么样」
→ 无通用透传，按专用工具（情绪总览无独立工具，写数据缺口）

# 用户问「600519 的一致预期 EPS」
→ 无通用透传，按专用工具（可用 web_quote / research 补预期与评级）

# 用户问「搜沪深300相关的基金」（iFund）
→ mcp_ifund_fund_search { keyword: "沪深300", limit: 10 }

# 用户问「000001 的净值走势」（iFund）
→ mcp_ifund_fund_nav { code: "000001", limit: 30 }

# 用户问「00700 腾讯今天怎么样」（港股）
→ quote_hk_realtime { symbol: "hk00700" }
→ web_quote { symbol: "00700", market: "HK" }

# 用户问「腾讯 ROE」（港股财务）
→ 无通用透传，按专用工具（港股财务无独立工具；可用 web_quote 补 PE）

# 用户问「AAPL 分析师怎么看」（美股）
→ web_quote { symbol: "AAPL", market: "US" }

# 用户问「美股整体温度」（美股大盘）
→ 无通用透传，按专用工具（美股温度无独立工具，写数据缺口）
```

## 优先级建议

1. **stock_dossier**（个股综述，聚合行情/估值/财务/资金）→ A 股最快全貌；港股/美股用 `web_quote`（基本面+目标价）
2. **公募基金 → iFund `mcp_ifund_*` 工具优先**（类型/详情/净值/持仓/仓位）；fin-data `fund/*` 仅兜底；场内 ETF 用 `etf_daily`
3. **专用工具**：港股 `kline_hk_daily`/`hk_ggt`/`quote_hk_realtime`，美股 `web_quote`/`quote_us_realtime`，A 股 `quote_a_realtime`/`kline_a_daily`/`moneyflow`
4. **无通用透传**：财务表、龙虎榜等已有专用工具（`fina_indicator`/`fina_statement`/`flow_trade`）；其余未覆盖场景写数据缺口
5. 数据缺口时（Tushare 限频/空）→ 换备用源（web_quote / news），不硬等
