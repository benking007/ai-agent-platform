# L5 主依赖白名单

给 **myfund / Skill / Agent / dashboard** 接线的工程师：只经 HTTP 消费，不直连 `market_*` / `mirror_*` / ifund 底表。读完这一页应能决定「主链路绑哪几条、成功怎么判、失败怎么传」，不必扫完全量 OpenAPI。

契约分列与 sole-writer 见 [api-contract-product-vs-tushare-passthrough.md](./api-contract-product-vs-tushare-passthrough.md)。A 股三件套读开关与 503 见 [a-share-daily-triad-authority.md](./a-share-daily-triad-authority.md)。品牌双挂见 [findata-http-brand.md](./findata-http-brand.md)。

运行时默认前缀已切到 `/api/v1/findata`（优先级第 5 项，已落地）。这里只定「允许当主依赖」的消费契约。

---

## 怎么用

| 问 | 答 |
|---|---|
| 新产品 / 新 Skill 主链路绑什么？ | 只绑下表 **允许** 行。 |
| 成功怎么定义？ | 产品 HTTP 200 且（三件套）带 `_read_source=market`。禁止用 mirror 行数 / watermark / `cached_at` 定义成功。 |
| 缺口怎么处理？ | 三件套 503 `a_share_*_market_incomplete` 必须当硬失败上抛，不要改打透传或 raw「凑一条 200」。 |
| URL 写哪条？ | 新引用一律 `/api/v1/findata/...`。`/api/v1/tushare/...` 双挂窗口内可用，语义相同，不要当第二套 SLA。 |
| 不在白名单里的 300+ 条呢？ | 默认 **非主依赖**。可探查、可辅助，不能当产品成功标准。 |

`dependability` 标签尚未写进 catalog 运行时，见文末「后续 catalog 标签」。

---

## 允许作为主依赖（product）

这些路径可以出现在任务成功条件、Skill 主读、dashboard 产品事实源。

### A 股日频三件套（findata 前缀）

合格窗口：单个 `ts_code`、不含逗号、不传 `trade_date`（`daily-basic` 还不传 `fields`）。窗外落到 live wrap，**不再是产品读**。

| 路径 | 读源 | 缺口 | 别名（过渡） |
|---|---|---|---|
| `GET /api/v1/findata/stock/quote/daily` | `market_daily_kline` | 503 `a_share_quote_daily_market_incomplete` | `/api/v1/tushare/stock/quote/daily` |
| `GET /api/v1/findata/stock/daily-basic` | `market_daily_basic` | 503 `a_share_daily_basic_market_incomplete` | `/api/v1/tushare/stock/daily-basic` |
| `GET /api/v1/findata/stock/quote/adj-factor` | `market_adj_factor`（**仅 A 股这条**） | 503 `a_share_adj_factor_market_incomplete` | `/api/v1/tushare/stock/quote/adj-factor` |

港股 / 美股同名 `quote/daily`、`adj-factor` **不在**本表，仍是透传或 live wrap。

### 原生产品向出口（不在 tushare/findata 品牌前缀下）

| 路径 | 用途 | 权威底 |
|---|---|---|
| `GET /api/v1/instruments`、`GET /api/v1/instruments/{market}/{code}` | 标的主档 | `core_instruments` |
| `GET /api/v1/kline/top`、`/stock/{code}`、`/summary`、`/dates` | 红 K / 统计 | `market.kline_stats`（优先） |
| `GET /api/v1/xtick/kline-local`（`period=1d`） | 港股详情历史日线；兼容 URL，只读持续维护的本地日线，不请求已停采 XTick | `market_daily_kline`；`available` / `data_as_of` 表示实际返回覆盖，不承诺窗口完整；不复权 |
| `POST /api/v1/screen/execute` | 条件筛选 | ScreenSpecV1 只读规范表 |

主档运维见 [runbooks/product-master.md](./runbooks/product-master.md)。

### 公募：ifund（:8003），不是 fin-data `fund/nav`

公募净值 / 持仓 / 类型 / 详情以 **ifund** 为权威侧车。fin-data `GET /api/v1/findata/fund/nav` 是 mirror 透传，**禁止**当基金权威。

| ifund 路径 | 对应工具（若走 MCP） | 用途 |
|---|---|---|
| `GET /api/fund/list` | `ifund_list` | 列表；权威类型在 list 的 `type` |
| `GET /api/fund/search` | `ifund_search` | 搜索 |
| `GET /api/fund/types` | `ifund_types` | 类型枚举 |
| `GET /api/fund/{code}` | `ifund_detail` | 详情（`fund_type` 无区分度，类型仍看 list） |
| `GET /api/fund/{code}/nav` | `ifund_nav` | 净值序列 |
| `GET /api/fund/{code}/holdings` | `ifund_holdings` | 持仓（带 `quarter=`） |
| `GET /api/stock_industry/list` | `ifund_industry_map` | 行业映射 |
| `GET /api/trade_calendar/dates`、`GET /api/trade-dates/latest` | `ifund_trade_calendar` / `ifund_trade_dates_latest` | 交易日 |
| `GET /api/fund/{code}/linkage` | `ifund_linkage` | 关联 |
| `GET /api/health` | `ifund_health` | 探活，不是业务成功 |

`ifund_ai_analyze` 会写库，自动化默认不可用，不当只读主依赖。

---

## 禁止作为成功标准 / 主路径

| 表面 | 典型路径 | 为什么不能当主依赖 |
|---|---|---|
| 透传 `get_or_fetch` | `GET /api/v1/findata/fina/indicator`、`/hk/quote/daily`、`/us/quote/daily`、`/fund/nav`、`/index/sector/sw` 等 | 读 `mirror_*`，缺口打 Tushare；只服务额度缓存。港美日线 / 财务 **尚未**升格产品面 |
| raw 全量透传 | `GET /api/v1/findata/raw/{api_name}` | 上游直通，无产品缺口语义 |
| live wrap | 未在契约 §2.1 点名的 `/api/v1/findata/stock|fina|flow|macro|...` | 直打上游或 local-or-wrap；无 `_read_source=market` |
| 旧信封 | `/api/v1/tushare_finance/*` | deprecated 转调，不当第三套权威 |
| fin-data 基金透传 | `GET /api/v1/findata/fund/nav` 及 `/fund/*` wrap | 公募权威在 ifund |
| mirror 水位 | `mirror_written` / `cached_at` / mirror `ALL` / `POST /api/v1/mirror/refresh` | 描述缓存热度，**从不**定义产品成功 |

三件套在显式 `mirror` / `shadow` / `off`（以及 `quote/daily` 未设生产 `market`）时也会走 `get_or_fetch`。那是遗留读，接线时按产品窗口对待，不要把遗留 200 当成 market 齐。

---

## 辅源 / 次级（可调用，不可当 EOD 事实源）

### 实时：盘中辅助

| 路径 | 标签 | 用法 |
|---|---|---|
| `GET /api/v1/realtime/quotes` 及 `/conditions`、`/hsgt*`、`/market-breadth` 等 | **aux** | 盯盘、盘中辅助、条件选股。不可当日终 K 线 / 估值 / 持仓事实源 |

新鲜度随上游波动；失败语义未与三件套 503 对齐。产品 EOD 仍走三件套 / instruments / ifund。

### 因子：计算面，不是行情底表

| 路径 | 标签 | 用法 |
|---|---|---|
| `GET /api/v1/findata/factor/list` | **aux**（可选次级） | 目录；先查合法名再取值 |
| `GET /api/v1/findata/factor/value` | **aux**（可选次级） | 派生 / 本地计算 / 事件因子。复权底表仍是三件套 `adj-factor` + `quote/daily` |

因子可以出现在分析链路，不能替代日线 / 复权 / daily-basic 的产品成功条件。

---

## 失败语义（调用方必须遵守）

1. **产品 503 是硬失败。** slug：`a_share_quote_daily_market_incomplete` / `a_share_daily_basic_market_incomplete` / `a_share_adj_factor_market_incomplete`。上抛、降级展示或改日，**不要**改打 `get_or_fetch` / `/raw/...` / live wrap 来「补一条 200」。
2. **200 + 空 `items`**（三件套两边都空）不是 503，按空结果处理，不要发明行情。
3. **禁止用 mirror 计数定义产品成功。** `mirror_written`、mirror watermark、`cached_at`、21:00 预热行数只描述透传热度。
4. **窗口外请求不是产品 SLA。** 逗号多代码、只传 `trade_date`、`daily-basic` 带 `fields` → live wrap，即使 200 也不能当 market 权威。
5. **ifund 失败不要回落 fin-data `fund/nav` 当权威。** 补充对照可以，成功标准仍在 ifund。

---

## 迁移（双挂窗口）

| 阶段 | 调用方该做什么 | 本页是否覆盖 |
|---|---|---|
| 现在（#98 已部署） | 新代码 / 新文档写 `/api/v1/findata/...`；旧 `/api/v1/tushare/...` 仍打到同一 handler | 是（文档） |
| 优先级第 5 项（已落地） | myfund catalog / `FIN_DATA_INDEX` / `fin_data_query` 默认前缀切 findata | 是（本变更） |
| 双挂结束后 | 再弃用 tushare 前缀 | 否 |

品牌改名 **不** 改变读源。不要借切 URL 把港美 / fina 升格成产品面。

---

## 后续 catalog 标签（未实现）

建议将来在 myfund `FIN_DATA_CATALOG` / `fin_data_query` 成员上加：

```
dependability = product | passthrough | aux
```

| 值 | 含义 | 本页对应 |
|---|---|---|
| `product` | 允许主依赖 | 三件套 + instruments / kline / screen；公募走 ifund（ifund 不在 fin-data catalog 内，接线时同等对待） |
| `passthrough` | 禁止当成功标准 | `get_or_fetch`、`/raw/...`、live wrap、`fund/nav` |
| `aux` | 可调用、非 EOD 权威 | realtime、factor |

默认前缀已切到 findata。`dependability` 标签落地另开 PR；在此之前以本白名单为准。

消费侧端点清单（tasksdk）见 `services/invstbot/docs/fin-data-endpoints.md`，该页顶部有指向本文的备注。

---

## 明确不在本白名单

- 把港股 / 美股日线、fina 批量标成 `product`（须单条升格，见契约第 5 节）。
- 退役 mirror、设 `FIN_DATA_READ_SOURCE=canonical`、打开 `a_eod_bundle` / `API_CANONICAL_SINK`。
- 改 myfund 运行时默认前缀（优先级第 5 项已落地，见本仓库 L5 客户端变更）。
- 编辑 Library Canvas Pages。
