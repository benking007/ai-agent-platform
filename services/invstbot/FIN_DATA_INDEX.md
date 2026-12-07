# myfund harness 金融数据轻量索引（自动生成）

> 请勿手改；版本 `eb0e15a1ed90`，生成时间 2026-09-07T00:00:00+08:00（Asia/Shanghai）。
> 数据源：仓库内 OpenAPI 基线 + fin-data 当前代码路由 + 经核验的 243 调用名清单；只注入顶层能力，不注入全量 schema。
> 公共 HTTP 前缀是 `/api/v1/findata`；`/api/v1/tushare` 是同一 handler 的过渡别名。

## 使用规则

1. 高频场景优先用专用工具：`quote_*`、`kline_*`、`web_quote`、`stock_dossier`、`moneyflow`、`fina_*`、`research`、`news`、`fund_*`、`ifund_*`。
2. 不确定能力时先调用 `data_index_search` 做语义检索；它按用途、标签、参数和路径返回少量候选，不挂载全量 schema。
3. 需要浏览分类时调用 `fin_data_catalog`：无参数看分类；`group` 或 `keyword` 展开，单次返回不超过 2KB。
4. 索引给出路径后才用 `fin_data_query`；它只允许本地索引中的 GET，并做 OpenAPI 成员校验。404/禁写/自动化开关拒绝均为结构化错误，禁止反复猜路径。
5. 所有内部路径仅用于工具参数，不得在面向用户的答案中展示；不得调用 admin/任务触发/写入端点。

## 工作流画布已改走开放库的读取

画布里已经逐列核对过的只读条目，路径是 `GET /v1/datasets/{id}/rows`，A 股实时是 `GET /v1/realtime/rt_k`。小数保持上游原类型。不带代码的全量列表、指数、港股、美股、周线月线、ETF、贵金属、组合写入、筛选、模拟盘、转融资、集合竞价、转债利率和转股结果、期权日线和分钟、期货周月线、带 exchange 的涨跌停列表、带 SSE 的转债基础查询、hk_ggt 仍用下面的 fin-data 路径。`fin_data_query` 的索引仍保留这些旧路径。

## Tushare 覆盖（243 调用名 / 250 路径）

| 分类 | 调用名数 | 代表能力 |
|---|---:|---|
| 股票数据 | 102 | A股基础、行情、财务、资金、特色数据 |
| 指数专题 | 20 | 指数行情、权重、行业分类与成分 |
| 宏观经济 | 19 | 国内外宏观、景气、价格与货币指标 |
| 债券专题 | 17 | 可转债、回购、收益率与债券交易 |
| ETF专题 | 13 | ETF基础、行情、份额、篮子与实时数据 |
| 期货数据 | 13 | 合约、行情、持仓、结算与仓单 |
| 港股数据 | 11 | 港股行情、财务与港股通 |
| 公募基金 | 9 | 基金列表、净值、持仓、经理与规模 |
| 美股数据 | 9 | 美股基础、行情与财务 |
| 大模型语料 | 9 | 公告、研报、新闻与政策语料 |
| 现有补充 | 8 | 资金通道、基金与港股通补充 |
| 自选组合 | 4 | 组合只读查询（写操作禁用） |
| 期权数据 | 3 | 合约、日线与分钟行情 |
| 现货数据 | 2 | 上海黄金基础与日行情 |
| 外汇数据 | 2 | 外汇基础与日行情 |
| 量化因子库 | 2 | 因子目录与因子值 |

口径：243 个唯一调用名对应 247 条清单业务路径，另有 3 条补充路径（诊断与银行指标），共 250；90 条 `raw` 为 88 GET + 2 POST。`p_save`/`p_delete` 是写操作，普通只读对话和自动化均不可调用。

## 通用查询安全口径

- `fin_data_query` 白名单共 438 个真实可查询 GET 成员，其中 11 个路径模板支持安全的具体值替换。
- 语义索引覆盖 438 个可查询成员；每项包含作用、关键参数、返回结构要点、示例调用和典型用途标签，OpenAPI 缺失项使用带来源标记的通用回退。
- 已排除 85 条：非 `/api/v1/` 5 条、非 GET 30 条、admin/任务/执行/配置类 30 条、deprecated 20 条。
- 每个成员均显式映射到 `market_quotes`、`financials`、`capital_flows`、`research_news`、`funds_etf`、`catalog_watchlist` 六类开关之一或多个；`general_data_web` 仅控制通用查询工具本身。

## iFund 与自动化

- iFund 只读 11 工具：`ifund_list`、`ifund_search`、`ifund_types`、`ifund_detail`、`ifund_nav`、`ifund_holdings`、`ifund_industry_map`、`ifund_trade_calendar`、`ifund_trade_dates_latest`、`ifund_linkage`、`ifund_health`；归入 `funds_etf` 开关。
- `ifund_ai_analyze` 会写 `fund_ai_analysis`：非只读、自动化不可用。
- 自动化 child 常驻 `data_index_search` + `fin_data_catalog` + `fin_data_query`，以固定小 schema 面获得全部已批准只读数据的动态发现与查询能力；写/交互工具仍不开放。
- 自动化 child 的 `fin_data_query` 除自身受 `general_data_web` 控制外，还按端点分类校验 `market_quotes`、`financials`、`capital_flows`、`research_news`、`funds_etf`、`catalog_watchlist`；普通 invest 对话不受自动化开关影响。

## 一致性状态

- 代码侧：250 条 Tushare 路径（含 raw=90），catalog 已完整覆盖全部 438 个可查询成员。
- 当前 OpenAPI 快照：250 条 Tushare 路径（raw=90），已与代码侧一致。
- 部署状态：fin-data 已加载完整 Tushare 路由，无待部署端点。

## 已剔除的 deprecated 端点

agent 可见 catalog 已剔除以下 20 个 `deprecated=True` 端点（管理可见，勿对普通对话推荐）：

| 路径 | 来源 |
|---|---|
| `/api/v1/composite/a-share-ai-sentiment-cycle` | services/fin_data/composite_routes/a_share_market_dashboard.py |
| `/api/v1/composite/a-share-dragon-tiger` | services/fin_data/composite_routes/a_share_market_dashboard.py |
| `/api/v1/composite/a-share-sentiment` | services/fin_data/composite_routes/a_share_market_dashboard.py |
| `/api/v1/composite/a-share-valuation-risk` | services/fin_data/composite_routes/a_share_market_dashboard.py |
| `/api/v1/decision/run` | services/fin_data/routes/decision_routes.py |
| `/api/v1/decision/score/{stock_code}` | services/fin_data/routes/decision_routes.py |
| `/api/v1/decision/strategies` | services/fin_data/routes/decision_routes.py |
| `/api/v1/findata/etf/cache-stats` | services/fin_data/routes/tushare_etf_routes.py |
| `/api/v1/findata/etf/health` | services/fin_data/routes/tushare_etf_routes.py |
| `/api/v1/sources/tushare_finance/financial-indicator` | services/fin_data/routes/api_routes.py |
| `/api/v1/sources/tushare_finance/income` | services/fin_data/routes/api_routes.py |
| `/api/v1/sources/tushare_finance/index-daily` | services/fin_data/routes/api_routes.py |
| `/api/v1/sources/tushare_finance/stock-daily` | services/fin_data/routes/api_routes.py |
| `/flash` | services/fin_data/routes/flash_routes.py |
| `/flash/latest` | services/fin_data/routes/flash_routes.py |
| `/flash/meta/count` | services/fin_data/routes/flash_routes.py |
| `/flash/meta/dates` | services/fin_data/routes/flash_routes.py |
| `/flash/premarket` | services/fin_data/routes/flash_routes.py |
| `/flash/search` | services/fin_data/routes/flash_routes.py |
| `/flash/{flash_id}` | services/fin_data/routes/flash_routes.py |

能力缺口检查：未发现仅由被剔除端点覆盖的重要 use_case；日线 / 财务 / 龙虎榜 / 情绪等仍由现行 Tushare 或 composite 成员覆盖。


生成命令：`cd services/invstbot && .venv/bin/python scripts/generate_fin_data_index.py`
