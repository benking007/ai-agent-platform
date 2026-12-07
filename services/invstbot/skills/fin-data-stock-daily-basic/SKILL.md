---
name: fin-data-stock-daily-basic
description: >-
  查询 A 股每日指标（PE/PB/换手/总市值/流通市值）、大盘指数每日指标、
  每日股本（盘前）、停复牌信息。当用户问「茅台 PE 多少」「上证综指市盈率」
  「这只股票流通股本」「20260430 哪些股停牌」时使用。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-stock-daily-basic（A 股·每日指标 / 股本 / 停复牌）

A 股每日指标已改走开放库 `GET /v1/datasets/daily_basic/rows`。单日用 `start` 和 `end`，没有 `trade_date` 或 `period` 参数。`close`、`pe`、`total_mv` 是字符串，不转 float，也不改单位。股本和停复牌仍走 fin-data。

## 何时使用

- 「贵州茅台当前 PE/PB？最新换手率？」
- 「上证综指今天的市盈率？」
- 「平安银行的总市值 / 流通市值？」
- 「20260501 哪些股票停牌？为什么？」
- 「这家公司盘前最新股本？」

**不适用**：
- 涨跌停 / 炸板 / 连板 → `fin-data-stock-limit`
- 集合竞价 / 筹码分布 → `fin-data-stock-auction-cyq`
- 技术因子（MACD / KDJ / RSI 等） → `fin-data-stock-factor`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/daily_basic/rows` — 个股每日指标（daily_basic）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码，多只逗号分隔 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限，≤6000 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, close, turnover_rate, turnover_rate_f, volume_ratio, pe, pe_ttm, pb, ps, ps_ttm, dv_ratio, dv_ttm, total_share, float_share, free_share, total_mv, circ_mv}]`

### `GET /v1/datasets/index_dailybasic/rows` — 大盘指数每日指标（index_dailybasic）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 指数代码，如 `000001.SH` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, total_mv, float_mv, total_share, float_share, free_share, turnover_rate, turnover_rate_f, pe, pe_ttm, pb}]`
需 400 积分。

### `GET /v1/datasets/stk_premarket/rows` — 每日股本盘前（stk_premarket）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, total_share, float_share, free_share}]`
需单独权限。

### `GET /v1/datasets/suspend_d/rows` — 每日停复牌（suspend_d）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码，多只逗号分隔 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `suspend_type` | string | ❌ | S 停牌 / R 复牌 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, suspend_type, suspend_timing}]`

---

## 步骤

1. 「估值」/「市值」/「换手」 → `/daily-basic`（个股）或 `/index-daily-basic`（指数）。
2. 「股本变化」 → `/premarket`。
3. 「停牌 / 复牌」 → `/suspend`，配合 `suspend_type=S`/`R`。
4. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台最新 PE/PB
curl "http://localhost:8000/v1/datasets/daily_basic/rows?ts_code=600519.SH&trade_date=20260430"

# 全市场单日 PE/换手 排行（取前 6000，自己排序）
curl "http://localhost:8000/v1/datasets/daily_basic/rows?trade_date=20260430&limit=6000"

# 上证综指最近一年 PE 走势
curl "http://localhost:8000/v1/datasets/index_dailybasic/rows?ts_code=000001.SH&start_date=20250501&end_date=20260430"

# 20260430 停牌名单
curl "http://localhost:8000/v1/datasets/suspend_d/rows?trade_date=20260430&suspend_type=S"
```
