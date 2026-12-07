---
name: fin-data-stock-quote
description: >-
  查询 A 股行情数据：日线（不复权）、周线 / 月线（不复权 + 复权）、复权因子。
  当用户问「茅台 2026 年 4 月走势」「上证指数最近一年的周线」「000001 月线复权后」
  「某股票的复权因子」时使用。**日复权行情**请用 `daily` + `adj-factor` 自行计算
  （Tushare 的 pro_bar 不支持 HTTP）。数据源：Tushare HTTP（fin-data 转发）。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---

# fin-data-stock-quote（A 股·日 / 周 / 月行情 + 复权因子）

## 何时使用

用户问 **A 股的日 / 周 / 月线 K 线 / 复权因子**，例如：

- 「贵州茅台 20260101–20260430 的日线」
- 「上证 50 成分股最近 6 周的周线」
- 「000001.SZ 过去 12 个月的月线（复权）」
- 「茅台 20100101 以来的复权因子」
- 「我要算前复权后股价，因子在哪取？」

**不适用**：
- 实时盘中报价 → `fin-data-realtime-quotes`
- 分钟线 → 当前无非 XTick 替代源；旧 `kline-1m` 仅供查询 2026-09-04 前历史且带 stale/as-of，不得当作实时
- 大盘指数日线 → 用 tushare-finance 的 `index_daily`
- 涨跌停 / 集合竞价 / 筹码 / 技术因子 → 待 B1.5
- ETF 日线 → `fin-data-etf-quote`

---

## A 股日线已切到开放库

A 股个股日线走 `GET /v1/datasets/daily/rows`。基址是 `FINANCEDB_BASE_URL`（默认 `https://api.open.invstbot.com`）。参数名是 `code`、`start`、`end`、`limit`，不是 `ts_code`、`start_date`、`end_date`。

在线样本里 `open`、`high`、`low`、`close`、`pre_close`、`change`、`pct_chg`、`vol`、`amount` 都是 JSON 字符串。读取结果保持字符串，不要转成 float。`trade_date` 是 `YYYYMMDD` 字符串。第一页按交易日倒序。

周线、月线、复权因子仍走下面的 fin-data 路径，这一批没有切。

## API（周线 / 月线 / 复权因子仍走 fin-data，默认 http://localhost:8000）

### `GET /v1/datasets/daily/rows` — A 股日线（不复权）

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `code` | string | ✅ | `600519.SH`。不要传 `ts_code` 或 `sh600519` |
| `start` / `end` | string | ❌ | `YYYYMMDD` 或 `YYYY-MM-DD` |
| `limit` | int | ❌ | 1–1000 |

返回的价格和成交量是字符串。没有复权因子。

### `GET /api/v1/findata/stock/quote/daily` — 仅周线/月线工具仍借这条日线，个股日线不要再打这里
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 股票代码，多只用逗号分隔 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限，≤6000 |
| `_constraint` | - | ✅ | `ts_code` / `trade_date` / `start_date` / `end_date` / `limit` 至少给一个 |
返回：`items[{ts_code, trade_date, open, high, low, close, pre_close, change, pct_chg, vol(手), amount(千元)}]`

### `GET /api/v1/findata/stock/quote/weekly` — 周线（不复权）
基于 `stk_weekly_monthly` + `freq=week`。
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 股票代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 周最后交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |

### `GET /api/v1/findata/stock/quote/monthly` — 月线（不复权）
基于 `stk_weekly_monthly` + `freq=month`。
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 股票代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 月最后交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |

### `GET /api/v1/findata/stock/quote/weekly-adj` — 复权周线
基于 `stk_week_month_adj` + `freq=week`，含 `adj_factor` 字段。
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 股票代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 周最后交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |

### `GET /api/v1/findata/stock/quote/monthly-adj` — 复权月线
基于 `stk_week_month_adj` + `freq=month`。
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 股票代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 月最后交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |

### `GET /api/v1/findata/stock/quote/adj-factor` — 复权因子（adj_factor）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 股票代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, adj_factor}]`
- 后复权 = 当日价 × 当日 adj_factor
- 前复权 = 当日价 ÷ 最新 adj_factor

---

## 关于「日复权行情」

Tushare 的 A 股日复权（`pro_bar`）**只能通过 Python SDK 动态计算，不开放 HTTP**（官方 doc_id=146 明确说明）。本 skill 不直接提供 `daily-adj` 端点，要日复权请：

**方案 A**：取 `daily` + `adj-factor` 自己算：
```
adj_close[t] = close[t] × adj_factor[t]                      # 后复权
qfq_close[t] = close[t] × adj_factor[t] / adj_factor[最新]   # 前复权
```

**方案 B**（B1.5 上线后推荐）：直接用 `fin-data-stock-factor` 的 `/quote/factor` 端点（`stk_factor`），返回的 `close_qfq / open_qfq / high_qfq / low_qfq / pre_close_qfq` 即为静态前复权 OHLC，HTTP 可调。

---

## 步骤

1. 解析时间粒度（日 / 周 / 月）+ 是否需要复权 → 选端点。
2. **必给约束**：所有行情端点必须给 `ts_code` 或日期范围其一，否则 400。
3. 跨日范围请求时，单次 ≤ 6000 行；超量需按 `start_date/end_date` 分批。
4. 复权使用：通常分析展示用前复权（`weekly-adj` / `monthly-adj`）；做 alpha 因子用后复权（自己用 `adj-factor` 反算）。
5. 上游错误（503）按原文反馈，**禁止编造数据**。

---

## 示例

```bash
# 茅台 4 月日线
curl "http://localhost:8000/api/v1/findata/stock/quote/daily?ts_code=600519.SH&start_date=20260401&end_date=20260430"

# 单日全市场日线
curl "http://localhost:8000/api/v1/findata/stock/quote/daily?trade_date=20260430&limit=6000"

# 茅台过去一年的复权周线
curl "http://localhost:8000/api/v1/findata/stock/quote/weekly-adj?ts_code=600519.SH&start_date=20250501&end_date=20260430"

# 茅台 2010 以来的复权因子
curl "http://localhost:8000/api/v1/findata/stock/quote/adj-factor?ts_code=600519.SH&start_date=20100101"
```

---

## 与其他 skill 的关系

| 维度 | 本 skill | fin-data-realtime-quotes | tushare-finance |
|---|---|---|---|
| 时效 | 收盘后落库 | 实时（5 秒缓存） | 含日线 + 各类历史 |
| 复权 | 周/月线已含；日复权请自算 | 不复权 | pro_bar 走 SDK |
| 端点数 | 6 | 1 | 220+ 文档 |
| 何时优先用 | 历史 K 线分析、量化回测 | 当日盯盘 | 跨市场综合 / SDK 不便时 |
