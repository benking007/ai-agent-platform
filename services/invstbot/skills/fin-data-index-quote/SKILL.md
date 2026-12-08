---
name: fin-data-index-quote
description: >-
  查询指数行情：日线 / 周线 / 月线 / 实时日 K / 技术因子专业版 + 国际主要指数
  （道指 / 纳指 / 标普 / 恒指 / 富时中国等）。当用户问「上证今天多少点」
  「沪深300 月线」「标普500 走势」「上证 MACD」时使用。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-index-quote（指数·行情 / 因子 / 国际指数）

## 何时使用

- 「上证综指 4 月日线？」
- 「沪深300 过去一年的周线 / 月线？」
- 「上证 / 深证 当前实时点位？」
- 「沪深300 当前 MACD / KDJ 指标？」
- 「标普500 / 纳指 / 恒生 / 道指 历史日线？」

**不适用**：
- 指数代码 / 基期 → `fin-data-index-basic`
- 大盘指数估值（PE/PB） → `fin-data-stock-daily-basic` 的 `/index-daily-basic`
- 沪深300 成分股权重 → `fin-data-index-component`
- 申万 / 中信 / 东财 / 同花顺**行业**指数 → `fin-data-index-sector`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/index_daily/rows` — 指数日线（index_daily）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 指数代码，如 `000001.SH` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, close, open, high, low, pre_close, change, pct_chg, vol, amount}]`

### `GET /v1/datasets/index_weekly/rows` — 指数周线（index_weekly）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 指数代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 周最后交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |

### `GET /v1/datasets/index_monthly/rows` — 指数月线（index_monthly）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 指数代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 月最后交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |

### `GET /v1/realtime/rt_idx_k` — 指数实时日 K（rt_idx_k）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | 指数代码，支持通配符 `0*.SH` / `000001.SH` |
| `limit` | int | ❌ | 返回条数上限 |

### `GET /v1/datasets/idx_factor_pro/rows` — 指数技术因子专业版（idx_factor_pro）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 指数代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
覆盖：大盘指数 + 申万指数 + 中信指数。
返回：含 MACD / KDJ / RSI / BOLL / TRIX / DMI 等技术指标。

### `GET /v1/datasets/index_global/rows` — 国际主要指数（index_global）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 国际指数代码，如 `SPX` / `IXIC` |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, open, close, high, low, vol, swing}]`

> 💡 **需要指数估值（PE/PB）？** 请使用 `fin-data-stock-daily-basic`，按指数成分股权重汇总可得到指数 PE/PB。详见 `fin-data-index-component` 获取成分股名单。

---

## 国际指数代码速查

| 代码 | 名称 | 备注 |
|---|---|---|
| `XIN9` | 富时中国 A50 | 跟踪 A 股大盘 |
| `HSI` | 恒生指数 | |
| `HSCEI` | 恒生中国企业（H 股） | |
| `SPX` | 标普 500 | |
| `IXIC` | 纳斯达克综合 | |
| `DJI` | 道琼斯工业 | |
| `N225` | 日经 225 | |
| `KOSPI` | 韩国综合 | |
| `FTSE` | 富时 100（英国） | |
| `GDAXI` | 德国 DAX | |

---

## 步骤

1. 「日 / 周 / 月线」 → `/quote/{daily,weekly,monthly}`，传 `ts_code` + 日期范围。
2. 「盘中实时」 → `/quote/realtime`（必填 ts_code）。
3. 「技术指标」 → `/quote/factor`（含 MACD / KDJ / RSI / BOLL）。
4. 「国际指数」 → `/quote/global`，注意美股 / 港股 / 欧股交易日历不同。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 上证综指 4 月日线
curl "http://localhost:8000/v1/datasets/index_daily/rows?ts_code=000001.SH&start_date=20260401&end_date=20260430"

# 沪深300 过去一年周线
curl "http://localhost:8000/v1/datasets/index_weekly/rows?ts_code=000300.SH&start_date=20250501&end_date=20260430"

# 上证实时
curl "http://localhost:8000/v1/realtime/rt_idx_k?ts_code=000001.SH"

# 沪深300 技术指标
curl "http://localhost:8000/v1/datasets/idx_factor_pro/rows?ts_code=000300.SH&trade_date=20260430"

# 标普500 4 月日线
curl "http://localhost:8000/v1/datasets/index_global/rows?ts_code=SPX&start_date=20260401&end_date=20260430"
```
