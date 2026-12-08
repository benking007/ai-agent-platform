---
name: fin-data-hk-quote
description: >-
  查询港股行情：日线（不复权）、复权日线、复权因子、分钟线（1/5/15/30/60min）、
  实时日 K。当用户问「腾讯今天港股多少」「腾讯一段时间走势」「分钟级 K 线」
  「港股复权」时使用。数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-hk-quote（港股·日线 / 复权 / 分钟 / 实时）

## 何时使用

- 「腾讯 20260101–20260430 日线？」
- 「港股复权后的 K 线？」
- 「腾讯 5 分钟线？」
- 「最新港股实时报价（盘中）？」

**不适用**：
- 财务三表 → `fin-data-hk-fina`
- 港股通净买 → `fin-data-hk-ggt`
- 港股基础信息 → `fin-data-hk-basic`

---

## API（Base 默认 http://localhost:8000）

### ⚠️ Tushare 限频警告
- `hk_daily` 接口限频 **1 次/小时**，超限返回 403。
- 盘中实时行情请用 `fin-data-realtime-quotes`（腾讯 qt 接口，无频次限制）。
- 历史日线数据请合理控制调用频率。

### `GET /v1/datasets/hk_daily/rows` — 港股日线（hk_daily，不复权）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 港股代码，如 `00700.HK` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, open, high, low, close, pre_close, change, pct_chg, vol, amount}]`

### `GET /v1/datasets/hk_daily_adj/rows` — 港股复权日线（hk_daily_adj）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 港股代码，如 `00700.HK` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：前复权后的 OHLC。

### `GET /v1/datasets/hk_adjfactor/rows` — 港股复权因子（hk_adjfactor）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 港股代码，如 `00700.HK` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`{ts_code, trade_date, adj_factor}`。

### `GET /api/v1/findata/hk/quote/mins` — 港股分钟（hk_mins）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | 港股代码，如 `00700.HK` |
| `freq` | string | ✅ | 1min / 5min / 15min / 30min / 60min |
| `start_date` / `end_date` | string | ❌ | 日期时间区间 |
| `limit` | int | ❌ | 返回条数上限 |
**注意：日期格式带空格 + 冒号**，如 `2026-04-30 09:30:00`（与 A 股的 YYYYMMDD 不同）。
返回：`items[{ts_code, trade_time, open, high, low, close, vol, amount}]`

### `GET /v1/realtime/rt_hk_k` — 港股实时日 K（rt_hk_k）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | 港股代码，支持通配符 `02*.HK` |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, trade_date, open, high, low, close, ...}]`

---

## 步骤

1. 「日线分析」 → `/quote/daily`（不复权）或 `/quote/daily-adj`（前复权）。
2. 「分钟级」 → `/quote/mins`，必给 `ts_code` + `freq`。
3. 「实时盘中」 → `/quote/realtime`。
4. 「自算复权」 → `/quote/adj-factor` + `/quote/daily` 自己合成。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 港股 vs A 股 vs 美股 行情区别

| 维度 | 港股 | A 股 | 美股 |
|---|---|---|---|
| 代码 | `00700.HK`（5 位数字） | `600519.SH`/`000001.SZ` | `AAPL`（字母） |
| 交易单位 | 1 手通常 100 股，但每只不同（看 `hk_basic.trade_unit`） | 100 股 / 手 | 1 股 |
| 复权因子接口 | `hk_adjfactor` | `adj_factor` | `us_adjfactor`（B5） |
| 货币 | HKD | CNY | USD |
| 涨跌停 | 无 | ±10% / ±20% | 无 |

---

## 示例

```bash
# 腾讯 4 月日线
curl "http://localhost:8000/v1/datasets/hk_daily/rows?ts_code=00700.HK&start_date=20260401&end_date=20260430"

# 腾讯前复权 K 线
curl "http://localhost:8000/v1/datasets/hk_daily_adj/rows?ts_code=00700.HK&start_date=20260401"

# 腾讯 5 分钟线（注意日期格式）
curl "http://localhost:8000/api/v1/findata/hk/quote/mins?ts_code=00700.HK&freq=5min&start_date=2026-04-30%2009:30:00&end_date=2026-04-30%2016:00:00"

# 腾讯实时
curl "http://localhost:8000/v1/realtime/rt_hk_k?ts_code=00700.HK"
```
