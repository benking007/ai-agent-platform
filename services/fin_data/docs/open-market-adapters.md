# 开放平台市场数据第二批：来源与验收

本批只读取既有主档和 `market_*` 产品表，不在请求中回补、采集或写审计表。公开方法、路径、参数名与返回字段采用完整 300 接口参照；未能核验的字段不返回占位值，目录标记为“部分”。

| 参照 | 公开路径（`/api/compat/v1` 后） | 固定源读 | 已实现语义 |
| --- | --- | --- | --- |
| 010 | GET `/stock/all` | `/api/open-data/v1/stock/basic-info` | 治理 active、equity、非指数、沪深京、CNY 交易的 A 股主档；真实总数和稳定 symbol 分页。B 股未开放。 |
| 013 | POST `/stock/adjusted-quotes` | `/stock/adjusted-daily` | 单股票、有界必填窗口；前复权 OHLC、原成交量及成交额。 |
| 016 | POST `/stock/val-indicators` | `/stock/daily-basic` | 交易日、TTM PE、PB、TTM PS、总/流通市值和自由流通换手率。 |
| 024 | POST `/stock/turnover-rates` | `/stock/daily-basic` | 原始单日换手率，百分数；没有已计算的历史均线便不返回均线。 |
| 076 | GET `/stock/finance/valuation` | `/stock/valuation` | 最新已存交易日 PE_TTM/PS_TTM/PB；响应 `data` 为对象，`f2250/f2280/f2290` 按参照为字符串。 |
| 156 | POST `/index/basic-info` | `/index/basic-info` | 治理 active 的沪深京指数代码、简称、市场及币种；代码与股票主档分别解析。 |
| 176 | POST `/hk-stock/basic-info` | `/hk-stock/basic-info` | 治理 active 的 HK equity 简称、英文简称、板块、币种、上市/摘牌日；排除 ETF 和指数。 |

`stockCode` 可以是裸六位代码或 `.SH/.SZ/.BJ` 后缀；裸代码必须在限定产品域唯一解析，不能按首位数字猜市场。指数支持单个或最多 20 个代码，港股支持最多 20 个五位代码（可以带 `.HK`）。行情、估值日序列和换手率本批只支持单个股票及必填起止日，超出实际支持的 `stockCodes` 等参数返回参数错误，不静默忽略。

## 来源与单位证据

- `core_instruments` 的 `instrument_type/governance_flag/is_index/market/currency` 约束产品域；`name/name_en/list_board/list_date/delist_date` 直接投影。没有公司全称或每手股数的已核验列，不返回这些字段。
- `data_mirror/_read_source.py` 的 `a_daily`、`a_daily_basic`、`adj_factor` canonical 投影分别读取 `market_daily_kline`、`market_daily_basic`、`market_adj_factor`，沿用存储的 Tushare 数值单位。`sync/canonical_sink.py` 是对应写入依据。
- [Tushare 每日指标官方定义](https://tushare.pro/document/2?doc_id=32)：`total_mv/circ_mv` 是万元，公开市值元乘 10000；`pe` 与 `pe_ttm`、`ps` 与 `ps_ttm` 不是同一口径。真实参考接口 016 的 `pe/ps` 经披露日核算为 TTM，因此分别映射源 `pe_ttm/ps_ttm`；`pb` 保持原口径，不以静态 `pe/ps` 回退。单日换手率保留百分数。源响应显式提供 `market_value=10k_CNY`、`ratios=percent`，网关在换算前校验。
- [Tushare 日线官方定义](https://tushare.pro/document/2?doc_id=27)：成交量手数乘 100 为股，成交金额千元乘 1000 为元。它们不参与价格复权。
- [Tushare A 股复权官方说明](https://tushare.pro/document/2?doc_id=146)：按指定 `end_date` 往前复权。本实现以查询 `endDate` 前最后一条已存交易日为统一锚，`P_adj(t) = P_raw(t) × factor(t) / factor(anchor)`。整个窗口先核验每日价格与因子，再统一计算并分页，不能以当前页最后一行为锚。每个价格交易日必须有正且有限的因子，缺失、重复、不一致或非有限价格均返回产品未就绪。

076 是“平台最新已存交易日”快照，不声明盘中实时性。内部返回 `as_of`，网关要求它与原记录交易日一致。预测 PE、行业排名、现金流估值等不能从现有三项比率推出，继续省略。

016 的实测口径回归保存在 `services/fin_data_compat/tests/fixtures/investoday_observations_20261105.json`。观测日为 2026-10-30，2026Q3 报告于 10-31 才披露，不能纳入当日 TTM。以已披露的 FY2025 − H1_2025 + H1_2026 归母利润核算，市值 1740176092672.05 元对应 PE_TTM ≈21.36916286，匹配参考 `pe=21.3692`；同样以营业总收入 TTM 核算 PS≈10.04497429，匹配参考 `ps=10.045`。静态年度 PE≈21.139148、PS≈10.114117 均不匹配。该样例用于验证字段语义，不参与生产取数或回退，也不在网关以未来披露的最新财报重算历史估值。

## 明确未做的映射

- 007 的参考 `listStatus` 是发行、首次流通、恢复、暂停、ST 等事件枚举；主档仅有 L/D/P，不具备一一对应依据。保持未支持，不将 L 冒充首次流通 1。
- 014 要求除权事件及单次事件因子。`market_adj_factor.adj_factor` 是累计日因子，不可用改名发布。
- 指数日线/估值暂未证明对应的本地 canonical 同步链与字段单位，不复用股票路由、不从在线 provider 透传来补空接口。
- 港股日线复权因子公式与 A 股不同，主档开放不意味着把 A 股公式直接套用到港股。

## 隔离测试

从各自服务目录执行：

```bash
# fin_data：SQLite 主档、实际 canonical/mirror SQL、全窗口核验、跨页复权锚、产品隔离。
DB_TYPE=sqlite PYTHONPATH=. python -m pytest tests/test_open_data_routes.py -q

# 网关：真实 FastAPI HTTP、API Key/配额生命周期、类型/单位/标的/分页/目录合同。
PYTHONPATH=. python -m pytest tests/test_market_expansion.py tests/test_reference_alignment.py -q
```

测试使用临时 SQLite 与 HTTP source-shaped fixtures，不连接生产数据、不调用付费供应商。接口方法、路径、字段和目录核验通过不代表生产每个产品都有可用数据；生产需分别确认源服务已部署、主档治理与目标日期的 `market_*` 覆盖。
