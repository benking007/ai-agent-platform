---
name: fin-data-xtick-live
description: >-
  XTick 白银档「实时读穿」数据：实时五档盘口、实时分钟K、实时日K、多周期K线、
  五档历史快照、服务端技术指标（macd/rsi/ema/bbands 等 50+ 指标）。
  当用户问「当前五档盘口」「盘中实时分钟线」「某股 5 分钟 K」「这笔五档买卖盘长什么样」
  「帮我算 macd/rsi（服务端算）」「看某日五档历史」时使用。
  与 fin-data-xtick（落库类：1m K 增量/股东数/股本）互补。数据源：XTick（fin-data 转发），
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000。
---

# fin-data-xtick-live（实时读穿：盘口 / 分钟 / 多周期 / 五档历史 / 技术指标）

## 何时使用

用户要**盘中实时**或**按日五档**数据，例如：

- 「平安银行现在五档盘口什么情况」
- 「茅台今天的分钟K线走势」
- 「000001 最近 5 天 5 分钟 K」
- 「帮我算一下 600519 的 MACD/RSI（服务端计算）」
- 「昨天五档成交分布」

**优先顺序**：本 skill（XTick 实时读穿，秒级）→ `fin-data-xtick`（落库 1m K，盘后全量）。

---

## API（Base 默认 http://localhost:8000）

### `GET /api/v1/xtick/deep` — 实时五档盘口（不落库）
参数：`symbol`（如 000001 / 600000.SH / hk00700；A股5档，港股仅1档）
带 5 秒缓存。返回：`rows[] {bp1-5, bv1-5, sp1-5, sv1-5, lastPrice, ...}`

### `GET /api/v1/xtick/quote` — 实时日K快照（不落库）
参数：`symbol`。返回当日日K（open/high/low/close/volume/amount/preClose）。

### `GET /api/v1/xtick/minute-rt` — 实时分钟K（不落库）
参数：`symbol`、`fq`（1不复权 2前复权，默认 1）。带 5 秒缓存。
返回当日全部分钟：`rows[] {time, open, high, low, close, volume, amount, preClose}`。

### `GET /api/v1/xtick/kline-market` — 多周期K线（读穿）
参数：`symbol`、`period`（1m/5m/15m/30m/1h/1d/1w/1mon/1q/1y）、`fq`、`start_date`、`end_date`。
**限制**：历史窗口 ≤31 天（接口限制），盘中调用可能受限。

### `GET /api/v1/xtick/history` — 五档历史（按日，读穿不落库）
参数：`symbol`、`trade_date`（YYYY-MM-DD）。
返回当日全量五档快照（单股/日可达数千条）。**勿批量落库**（数据量大）。

### `GET /api/v1/xtick/indicator` — 技术指标（服务端计算，不落库）
参数：`symbol`、`name`（macd/rsi/ema/bbands/sma/kdj 等 50+，见文档）+ 通用参数：
- `fq`（建议必带 1/2/3）、`period`（1m~1y）、`startDate`、`endDate`
- `inReal`（1开 2收 3高 4低 5量 6额）、`scale`（小数位）、`round`（舍入）
- 指标专属参数：`optInFastPeriod`/`optInSlowPeriod`/`optInSignalPeriod`（macd）、
  `optInTimePeriod`（rsi/adx/kama）、`optInNbDevUp`/`optInNbDevDn`（bbands）等

**重要**：
- `startDate` 窗口要足够长（≥ 指标周期的 3 倍），否则返回空数组
- macd 示例：`startDate=2026-01-01&endDate=2026-08-21&fq=1&period=1d&inReal=2&scale=3&round=1&optInFastPeriod=26&optInSlowPeriod=12&optInSignalPeriod=9`
- rsi：`...&optInTimePeriod=14`

---

## 白银档权限边界（实测 2026-08-23）

- ✅ 可用：stockinfo / calendar（限 2026-07-23 后）/ kline-minute / kline-market / holdernum / gaap / topholder / topflowholder / capital / order-day / order-minute / order-deep / order-history / order-amount / order-fqkline / **全部技术指标 doc/{macd,rsi,...}**
- ❌ 无权限（需黄金/至尊/量化）：core/*（bidtime/time/chuquan/tingpai/fenbi/fenjia）、hot/*（board/emotion/timemoney/historymoney/bidhistory/biddetail/news/timekline/bk/gainian/dayupdate）、quant/*（量化因子）

---

## 示例

```bash
# 实时五档
curl "http://localhost:8000/api/v1/xtick/deep?symbol=000001"

# 实时分钟K
curl "http://localhost:8000/api/v1/xtick/minute-rt?symbol=000001&fq=1"

# 5 分钟 K
curl "http://localhost:8000/api/v1/xtick/kline-market?symbol=000001&period=5m&start_date=2026-08-17&end_date=2026-08-21"

# 五档历史（当日）
curl "http://localhost:8000/api/v1/xtick/history?symbol=000001&trade_date=2026-08-21"

# MACD（服务端算，需长窗口）
curl "http://localhost:8000/api/v1/xtick/indicator?symbol=000001&name=macd&fq=1&period=1d&startDate=2026-01-01&endDate=2026-08-21&inReal=2&scale=3&round=1&optInFastPeriod=26&optInSlowPeriod=12&optInSignalPeriod=9"
```

## 与其他 skill 的关系

| 需求 | 用哪个 |
|---|---|
| 实时五档/实时分钟/多周期K/五档历史/服务端指标 | 本 skill |
| 1m K 落库增量、成交统计、股东数/股本 | fin-data-xtick |
| 当日日K收盘后、周月线 | fin-data-stock-quote |
| 实时报价（腾讯） | fin-data-realtime-quotes |

## 注意

- 所有端点只读，不触发采集、不落库（实时性优先）
- 盘中调用 kline-market 历史窗口 ≤31 天；order/history 单日单股数据量大，禁止批量
- token 在 fin-data 服务 .env（XTICK_TOKEN），客户端不直连上游
