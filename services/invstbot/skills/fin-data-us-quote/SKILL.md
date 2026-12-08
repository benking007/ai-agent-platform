---
name: fin-data-us-quote
description: >-
  查询美股基础信息 / 交易日历 / 日线（不复权 + 复权）/ 复权因子。当用户问
  「苹果代码」「纳斯达克某天开市」「AAPL 走势」「特斯拉前复权 K 线」「美股复权因子」
  时使用。本 skill 走 Tushare HTTP。`ash-us-daily-momentum-report` 本仓未上线、**不得假设可用**。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-us-quote（美股·代码 / 日历 / 行情 / 复权）

## 何时使用

- 「苹果 / 微软 / 英伟达 美股代码？」
- 「纳斯达克 / 纽交所 5 月 18 日是否开市？」
- 「AAPL 4 月日线？」
- 「特斯拉前复权 K 线？」
- 「美股复权因子取哪？」
- 「纳斯达克市场单日全部股票收盘？」（用 `/quote/daily-adj?exchange=NAS&trade_date=...`）
- 「美股整体情绪 / QDII 风险 / 美股风险偏好？」（用 `/api/v1/composite/us-sentiment`）

**不适用**：
- 美股财务（收入 / 资产负债 / 现金流） → `fin-data-us-fina`
- 美股动量分析 → 本仓无独立动量 skill（`ash-us-daily-momentum-report` 未上线、不得假设可用）；可用本 skill 的日线 / `/api/v1/composite/us-sentiment` 做价量与情绪近似
- 美股新闻 / 事件 → `fin-data-aspd-news-global`（全球财经）。**finnhub 通道未配置，不得作为兜底路由**

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/us_basic/rows` — 美股基础信息（us_basic）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 美股代码，如 `AAPL` |
| `classify` | string | ❌ | 股票分类 |
| `offset` / `page_limit` | int | ❌ | Tushare 端分页 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, name, classify, list_date, delist_date, exchange(NAS/NYS/OTC), curr_iso}]`

### `GET /v1/datasets/us_tradecal/rows` — 美股交易日历（us_tradecal）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `start_date` / `end_date` | string | ❌ | 日期区间，格式 YYYYMMDD |
| `is_open` | string | ❌ | `0` 休市 / `1` 交易 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{cal_date, is_open}]`
注：美股有自己的休市日历（Memorial Day, Independence Day, Thanksgiving, Christmas, MLK Day, Presidents' Day, Good Friday, Labor Day）。

### `GET /v1/datasets/us_daily/rows` — 美股日线（us_daily，不复权）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 美股代码，如 `AAPL` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, open, high, low, close, pre_close, change, pct_change, vol, amount}]`

### `GET /v1/datasets/us_daily_adj/rows` — 美股复权日线（us_daily_adj）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 美股代码，如 `AAPL` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `exchange` | string | ❌ | NAS / NYS / OTC，可单独使用拉交易所数据 |
| `offset` / `page_limit` / `limit` | int | ❌ | 分页与返回条数上限 |
| `_constraint` | - | ✅ | `ts_code` / `trade_date` / `start_date` / `end_date` / `exchange` 至少给一个 |
返回：`items[{ts_code, trade_date, open, close, ..., adj_factor}]`

### `GET /v1/datasets/us_adjfactor/rows` — 美股复权因子（us_adjfactor）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 美股代码，如 `AAPL` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, adj_factor}]`

### `GET /api/v1/composite/us-sentiment` — 美股情绪 + QDII 风险因子
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `window` | int | ❌ | 统计窗口，默认 60 |
返回：美股主要指数、风险偏好、QDII 相关因子与综合提示。用于市场层判断，不用于单股报价。

---

## 美股代码规则（与 A 股 / 港股的关键差异）

| 维度 | 美股 | A 股 | 港股 |
|---|---|---|---|
| 代码 | 字母（`AAPL` / `MSFT` / `BRK.B`） | `600519.SH` / `000001.SZ` | `00700.HK`（5 位数字） |
| 交易所 | NAS（纳斯达克）/ NYS（纽交所）/ OTC | SSE / SZSE / BSE | HKEX |
| 涨跌停 | 无 | ±10% / ±20% | 无 |
| 货币 | USD | CNY | HKD |
| 日 K 时段 | 美东时间 9:30–16:00 | 北京时间 9:30–15:00 | 香港时间 9:30–16:00 |
| 复权因子接口 | `us_adjfactor` | `adj_factor` | `hk_adjfactor` |

---

## 步骤

1. 「股票代码 / 上市日」 → `/basic`。
2. 「交易日历」 → `/trade-cal`。
3. 「日线」 → `/quote/daily`（不复权）或 `/quote/daily-adj`（复权）。
4. 「按交易所拉单日全市场」 → `/quote/daily-adj?exchange=NAS&trade_date=YYYYMMDD`。
5. 「自算复权」 → `/quote/adj-factor` + `/quote/daily` 在客户端合成。
6. 问美股市场情绪 / 风险偏好 → `/api/v1/composite/us-sentiment`。
7. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 苹果信息
curl "http://localhost:8000/v1/datasets/us_basic/rows?ts_code=AAPL"

# 纳斯达克 5 月日历
curl "http://localhost:8000/v1/datasets/us_tradecal/rows?start_date=20260501&end_date=20260531"

# 苹果 4 月日线
curl "http://localhost:8000/v1/datasets/us_daily/rows?ts_code=AAPL&start_date=20260401&end_date=20260430"

# 纳斯达克 20260430 单日全市场复权
curl "http://localhost:8000/v1/datasets/us_daily_adj/rows?trade_date=20260430&exchange=NAS&page_limit=5000"

# 苹果复权因子
curl "http://localhost:8000/v1/datasets/us_adjfactor/rows?ts_code=AAPL"
```
