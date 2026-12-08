---
name: fin-data-etf-basic
description: >-
  查询 ETF 基础信息：列表、跟踪指数、份额规模、复权因子。当用户问「有哪些 ETF」「沪深300ETF
  谁家管的」「ETF 跟踪什么指数」「ETF 份额变化」「复权因子」「某管理人旗下 ETF」时使用。
  数据源：Tushare（与开放式基金的 ttfund-* 系列互补）。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-etf-basic（ETF 基础数据）

ETF 基础数据和 ETF 日线这一批仍走 fin-data，不改到开放库。

## 何时使用

用户提到 **ETF 基础信息 / 列表 / 管理人 / 跟踪指数 / 份额规模 / 复权因子**，例如：
- 「华夏基金旗下都有哪些 ETF？」
- 「沪深300ETF 都有哪些产品在交易？」
- 「510330.SH 跟踪的是什么指数？」
- 「最近一个月 510330 的份额变化趋势」
- 「沪深300 指数有多少只 ETF 在跟踪？」
- 「ETF 复权因子怎么取？」

**不适用**：实时报价（用 `fin-data-etf-quote`）；开放式基金净值（用 `fin-data-fund-nav`）。

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/etf_basic/rows` — ETF 基础信息（etf_basic）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | ETF 代码 |
| `index_code` | string | ❌ | 跟踪指数代码 |
| `list_status` | string | ❌ | 上市状态，默认 L |
| `exchange` | string | ❌ | SH / SZ |
| `mgr` | string | ❌ | 管理人名称 |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限，≤5000 |
返回：`{count, items[{ts_code, csname, extname, cname, index_code, index_name, setup_date, list_date, list_status, exchange, mgr_name, custod_name, mgt_fee, etf_type}]}`

### `GET /v1/datasets/etf_index/rows` — ETF 跟踪基准指数（etf_index）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | ETF 代码 |
| `pub_date` | string | ❌ | 发布日期，格式 YYYYMMDD |
| `base_date` | string | ❌ | 基期日期，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, indx_name, indx_csname, pub_party_name, pub_date, base_date, bp, adj_circle}]`

### `GET /v1/datasets/etf_share_size/rows` — 每日份额规模（etf_share_size）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | ETF 代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `exchange` | string | ❌ | SSE / SZSE |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{trade_date, ts_code, etf_name, total_share(万份), total_size(万元), nav, close, exchange}]`
注：单日全市场或单只历史，二选一。19:00 后入库。

### `GET /v1/datasets/fund_adj/rows` — 复权因子（fund_adj）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | ETF 代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, trade_date, adj_factor}]`
后复权 = 当日价 × 当日 adj_factor；前复权 = 当日价 ÷ 最新 adj_factor。

---

## 步骤

1. 解析用户问的是「列表」「跟踪指数」「份额变化」还是「复权因子」→ 选对应端点。
2. 用 HTTP 工具请求；用户给的是产品名（如「沪深300ETF华夏」）则先 `/basic` 查 ts_code 再链式调用。
3. 摘要返回的 `items`（列表给前 N 行 + 总数；时间序列给首尾 + 关键变化）。
4. 上游错误（503）按原文反馈"Tushare 暂不可用 / 限频 / 积分不足"，**禁止编造数据**。
