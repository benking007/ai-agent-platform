# 单品详情的数据接入核对

核对日期：2026-11-02。用户已确认页面结构方向；本文件按仓库内路由、适配器、数据契约和已有测试核对数据覆盖。没有把路由声明等同于线上逐标的数据完整性，也未执行生产采集、回补或数据库变更。

## 结论

五类详情页的主体可以使用项目已有数据体系，不需要重新建设一套行情服务。A 股已有接近完整的 Onepage 聚合；港美股已有个股聚合、财务报表、前瞻估值与历史行情出口；黄金已有报价及宏观/持仓数据。公募基金的权威详情、净值和持仓应使用现有 iFund 侧车 HTTP 服务。

正式接入的主要工作是 MyBot 聚合与展示适配、证券身份/单位/时间口径统一、已有响应字段补透出，以及少量专题字段补全。Demo 中的每一个示例指标并非都已有同名标准 API，不能直接把演示值替换成任意近似字段。

## 1. 数据出口地图

下表路径为 HTTP 消费出口；不要跨服务直查底表。新引用使用公共 `findata` 品牌前缀。

| 对象 | 已有出口 | 可用于详情页 | 证据 |
| --- | --- | --- | --- |
| 证券身份 | `/api/v1/instruments`、`/api/v1/instruments/{market}/{code}` | 标准代码、中英文名称、证券类别、币种、交易场所、上市状态与治理标记 | `services/fin_data/routes/instrument_routes.py`、`core/instrument_api.py` |
| 盘中报价 | `/api/v1/realtime/quotes` | A/H/美报价、涨跌、开高低、成交量等；按原响应的实际时间与字段可用性展示 | `routes/realtime_routes.py`；MyFund 已有 `/api/quote/batch` 代理 |
| A 股完整 Onepage | `/api/v1/composite/onepage?code=600036` | snapshot、日线/成交量、fundamental、valuation、风险、资金、事件、预测、研报、公告、基金持股、三表/主营构成、行业与研究画像、指标卡片、逐源 errors/cache 元数据 | `onepage/routes.py` 的 `onepage()` 与 result 构造 |
| A 股轻量档案 | `/api/v1/composite/stock-dossier?code=600036&preset=fundamentals` | 报价、PE/PB/换手/市值、经营指标、财务、EPS 预测、研报、股东；`include` 可按需选字段 | `composite_routes/stock_dossier.py` |
| A 股日线与估值事实 | `/api/v1/findata/stock/quote/daily`、`/stock/daily-basic`、`/stock/quote/adj-factor` | 日线、日频估值与复权；需要遵守单证券产品窗口和来源标记 | `docs/l5-main-dependency-whitelist.md`、`docs/api-contract-product-vs-tushare-passthrough.md` |
| 港股档案 | `/api/v1/composite/hk-stock-dossier?code=00700` | 报价、财务摘要、近五日、港股通前十记录 | `composite_routes/hk_stock_dossier.py`；注意 `ggt/top10` 不是完整持股比例 |
| 港股扩展 | `/api/v1/findata/hk/quote/daily`、`/quote/daily-adj`、`/fina/indicator`、`/fina/income`、`/fina/balancesheet`、`/fina/cashflow`、`/ggt/top10` | 历史行情、财务报表与港股通辅助信息；有字段级时效和覆盖限制 | `routes/tushare_hk_routes.py` |
| 美股档案 | `/api/v1/composite/us-stock-dossier?symbol=NVDA` | 日线报价摘要、最新季报指标、近五日 | `composite_routes/us_stock_dossier.py`；其 quote 来自 daily，不能直接标“盘中” |
| 美股扩展 | `/api/v1/findata/us/quote/daily`、`/quote/daily-adj`、`/fina/indicator`、三表；`/api/v1/finnhub/profile`、`/financials`、`/metrics` | 历史、行业/公司概况、财务与补充指标 | `routes/tushare_us_routes.py`、`routes/finnhub_routes.py`；Finnhub 配置与上游覆盖需运行时检查 |
| 港美前瞻估值补充 | `/api/v1/web/quote?symbol=...&market=HK|US` | `forward_pe`、`eps_forward`、历史 PE/EPS、目标价区间、分析师意见数、52 周高低、beta 等 | `routes/web_quote_routes.py`、`clients/web_quote_yf.py` |
| 公募基金权威 | iFund `/api/fund/list`、`/api/fund/{code}`、`/nav`、`/holdings` | 权威类型、详情、净值、持仓、规模、经理、策略、业绩/风险等实际披露字段 | `services/invstbot/app/tasksdk/ifund_client.py`；`fin_data/docs/l5-main-dependency-whitelist.md` |
| 基金兼容入口 | `/api/v1/findata/fund/basic`、`/fund/portfolio` | 已有 iFund-first 的基础档案与持仓映射，返回来源 `meta.source` | `routes/tushare_fund_routes.py`、`tests/test_ifund_fund_routes.py`；映射未涵盖 iFund 详情全部风险/费率字段 |
| ETF | `/api/v1/findata/etf/basic`、`/etf/daily`，可辅用 `/composite/fund-dossier` | 交易所行情、跟踪指数、管理人与费率等已披露字段；场内价格与基金净值分开 | `routes/tushare_etf_routes.py`、`composite_routes/fund_dossier.py` |
| 黄金实时报价 | `/api/v1/realtime/precious-metals`、`/realtime/sge` | 国际金银、期货、上金所等产品报价；响应含单位、实际日期/更新时间与 field_flags | `routes/realtime_routes.py`、`services/realtime_precious_metals.py` |
| 黄金宏观/持仓 | `/api/v1/composite/gold-context`、`/gold-market-extra`、`/metals-etf-flow`、`/gold-cot-history` | 金银比、历史分位、TIPS 实际利率、DXY、COT、GLD/SLV 等持仓与流量、仓单 | `composite_routes/gold_context.py`、`gold_market_extra.py`、`metals_etf_flow.py` |
| 黄金历史 | `/api/v1/composite/gold-snapshot`、`/gold-extra-history`；`/api/v1/findata/fx/daily`、`/spot/gold/daily` | 不同报价/指标的历史序列；必须区分现货、期货、境内与境外，保留原单位和日期 | `gold_market_extra.py`、`routes/tushare_spot_fx_routes.py` |

## 2. 八套研究模板的实际数据依据

| 模板 | 当前可复用 | 仍需处理 |
| --- | --- | --- |
| 盈利成长 | A 股 EPS 预测/多年度前瞻 PE、收入/利润增长、利润率、三表；港美股 forward PE/EPS 和季报指标 | 明确预测年度/期间、覆盖度与会计口径；前瞻 PE 不冒充 NTM；经营现金流与资本开支需同口径计算 FCF |
| 未盈利成长 | 利润、毛利率、收入、现金和债务、现金流表等基础数据 | 不把缺失 PE 判为亏损；EV/Sales 与现金跑道需有可比的市值/净债务、现金消耗和期间依据；未找到完整标准化专题输出 |
| 质量复利 | ROE、三表、利润率、收入增长、现金流历史；Onepage 已有现金质量和资本开支相关指标 | ROIC、FCF 收益率、增量资本回报统一分子分母与报告期间，不从不同季度随意拼接 |
| 银行价值 | A 股 PB、ROE、股息率、利润与资产负债表 | 当前 Onepage 明确把净息差、不良率、拨备覆盖列为不可用。未找到 CET1 的标准化输出；需要专项补映射/采集或按缺失展示，不能由 PB 推算 |
| 分红现金流 | 股息率、分红/回购事件、现金流、债务、资本开支 | 常规与特别分红分开；股息覆盖计算需披露口径。金融公司的现金流与监管资本不能套非金融公司的 FCF 公式 |
| 周期与资源 | 现有行业分类、三表、历史利润/估值、资本开支与现金流指标；商品/金属辅助数据 | “正常化 PE”是研究计算，不是直接取一个 PE 字段；需显示周期区间与利润假设。商品暴露、产能与库存需要对应行业字段验证 |
| 权益 REIT | 公司/证券身份、财报、部分持仓及债务基础数据 | 仓库中未找到完整的 FFO/AFFO/NAV/出租率标准化专题出口；AFFO 还需公司调节项。保留框架、按实际字段渐进补全，不能用净利润冒充 FFO |
| 特殊情形/多元业务 | 分部/主营信息、财报、公告、回购与股权事件、现金和债务 | SOTP、修复/重组情景属于有前提的分析结果，不能包装成一个现成报价指标；缺少分部数据时明确边界 |

## 3. 需要在正式适配时处理的现有行为

### 3.1 前瞻 PE 的年份和回退

`onepage/cards.py` 的 `_build_price_card()` 当前优先选第三个预测年度 EPS；缺第三年则选最近可用年度。`current_eps = primary_eps` 后，主指标带对应年度。缺预测时可出现 `fallback_static_pe` / “回退静态 PE”。

因此 MyBot 应读取 `year`、`forecast_forward_pe`、`n_institutions`、`low_coverage` 和 `fallback_static_pe`，分别显示如“2028E PE”“预测不足”“静态 PE”，不把所有值统一标成“NTM PE”。`web/quote` 的 forward PE 当前没有明确预测期间，也应保留供应商口径说明。

### 3.2 缺失不等于亏损

现有 `_build_price_card()` 的 `loss_making = pe is None or ...` 将缺少 PE 也带入亏损分支。正式适配要把“数据缺失”“已披露亏损/非正 EPS”“指标不适用”分开。低覆盖预测与负增长也不能无条件生成 PEG。

### 3.3 银行专项字段已有明确缺口

`onepage/cards.py` 691–702 行给净息差、不良率和拨备覆盖返回 unavailable，并注明没有对应路由。Demo 中的银行专项示例不能当作现有生产字段。PB、ROE 等可先展示，专项数据待实际来源接通。

### 3.4 研究画像的阶段是规则默认值

`onepage/profile.py` 的 `_cycle_for_class()` 从 `profile_rules.json.default_cycle_by_class` 取得阶段，`cycle_source=rules_default`。该配置把成长型默认成长期、周期型默认衰退期，不是对公司当前景气/生命周期的实证识别。

因此复用 `industry_class`、`core_metrics`、规则版本作为研究建议，阶段标签另需经营证据；金融型还包含银行、保险、证券，不能整个映射成银行模板。用户切换的是研究视角，不是改写行业事实。

### 3.5 有行情并不代表有同等质量的分时

MyFund 当前 `/api/kline` 明确返回 `available=false`，并写明 XTick 停采。fin-data 仍有港股分钟 API 和一些历史分钟兼容查询，但其覆盖、授权配置与时效需逐项验证。

正式页可以优先使用已验证的日线；分时不可用时明确提示。不得用日线点插值成分时，也不得把旧 XTick 历史标成实时。美股 dossier 的 quote 当前源自日线，盘前/盘后必须另取有明确 session/time 的报价。

### 3.6 净值、收益与持仓日期分开

公募以 iFund HTTP 为权威；不能因为 fin-data `/fund/nav` 有响应，就将其 mirror 净值当主链路。已存在 iFund schema 对照与测试，包含 `nav/acc_nav/adj_nav`、区间业绩、回撤/夏普、经理任期和季度持仓等数据，但兼容 basic 响应不会完整透出这些字段。

单位净值曲线可直接展示单位净值；收益表现优先使用披露区间收益或已说明口径的复权净值，不能把累计净值简单归一当作含分红再投资的总回报。持仓标记报告期，不跟随当天净值刷新日期。

### 3.7 港美股字段补透出及代码身份

HK dossier 的财务函数在 Tushare 指标有数据时直接返回，不会保证再补 Yahoo 前瞻 PE；需要单独补取或改为合并，而非假设 dossier 一定包含预测估值。`clients/web_quote_yf.py` 当前仅透出一组字段，没有完整 PB、ROIC、现金流等标准字段。

同一适配器的 US 归一化目前会在第一个点截断代码，`BRK.B` 类股份代码需修正并验证供应商格式；不能静默查询成 `BRK`。应沿用项目证券身份解析和主档，避免按名称或前缀强猜交易所。

`n_analysts` 当前映射 `numberOfAnalystOpinions`，不能直接充当某财年的 EPS 预测覆盖家数；需要目标价意见数与盈利预测覆盖度分列。

### 3.8 日历和公告的范围

`/composite/watchlist-calendar` 已组合 A 股预测/快报/财报披露/分红/解禁/公告；这不等于港美股财报日历或全球宏观发布时间表。宏观数值与时间序列已有出口，但本次未找到通用经济事件日历的完整标准 API。Demo 的宏观日期和美股预计财报日不能原样转正式数据。

## 4. 接入架构

```mermaid
flowchart LR
  UI[MyBot 五类详情页] --> API[MyFund 鉴权聚合层]
  API --> ID[fin-data 证券主档]
  API --> Q[盘中行情辅助出口]
  API --> E[A/H/US 日线与财务]
  API --> G[黄金报价与宏观/持仓]
  API --> F[iFund 权威基金 HTTP]
  API --> N[统一字段、单位、来源、日期、缺失原因]
  N --> UI
```

建议将报价、历史、研究资料分开请求，避免慢研报/三表拖住首屏。

- 报价：可见时每 15 秒静默刷新，保留上一份成功值及真实数据时间。
- 历史：按选中周期加载，注明是否复权；不可用时不造线。
- 财务/画像/持仓：使用其披露频率和已有缓存，不每 15 秒重拉整份 dossier。
- 指标契约：`value / unit / currency / period / as_of / source / available / missing_reason / derived_method`。预测另加目标年度/期间、覆盖度与会计口径。
- 局部失败：独立错误/重试；返回 200 但子字段 error、available=false 或 stale 仍不能当完整数据成功。
- A 股产品三件套遇到 canonical 503 时保留降级，不改打 raw/旧透传凑成功；港美兼容出口按原数据来源与时效展示，不冒充产品 SLA。
- 前端只访问 MyFund 鉴权 API，不携带 fin-data/iFund 服务凭据。后续 Bot 可读取同一规范化数据契约，保持页面与分析口径一致。

## 5. 正式落地的顺序与验收

1. 统一证券身份、轻报价、日线；从自选点击进入详情并返回原分组/滚动位置。
2. 接入 A 股已有 Onepage 原始指标/财务/事件，校正预测口径与缺失语义。
3. 接入港美档案、独立预测估值和报表；对特殊代码、外币财务和 session 做契约测试。
4. 基金使用 iFund 详情/NAV/持仓；黄金复用 context/extra/flow/history，分开现货/期货/单位。
5. 按实际字段覆盖排序研究指标；银行专项、REIT 与通用经济日历按明确缺口单独补齐。

验收样本应至少包含：A 股银行、盈利成长、亏损成长、消费、资源周期；港股盈利/亏损公司；普通美股及含点号股份代码；普通公募/QDII/ETF；国际现货金与上金所品种。逐项验证日期、单位、币种、预测年度、缺失值、局部失败、复权、手机布局和返回状态。

本文件的接入方案已落实为正式详情组件与 MyFund 聚合接口，并用原始上游形状的合成响应做契约与页面测试。未声称线上所有标的字段齐全；生产数据覆盖和服务鉴权仍需在部署环境联调。
