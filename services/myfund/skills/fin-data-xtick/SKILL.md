---
name: fin-data-xtick
description: XTick 补充源：实时五档盘口（不落库）+ 全市场 1 分钟K线（落库 market_minute_kline）。当用户想查某只股票当前买卖五档盘口、逐笔盘口、或全市场/个股 1 分钟K线数据、盘口深度时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---

# fin-data-xtick（XTick 补充源）

## 何时使用

- 用户提到 **实时买卖五档盘口 / 盘口深度 / 买一卖一 / 委比委差**，且需要 XTick 口径（腾讯/aspd 之外的第二数据源）
- 用户提到 **1 分钟 K 线 / 分钟级走势 / 分时细节**（落库数据，全市场 A 股）
- 用户提到 XTick、或者需要高精度盘口/分钟数据交叉验证

**注意**：五档盘口为**实时读穿**（不落库，带 5 秒缓存）；历史五档/分笔/竞价详情在白银档**无权限**。

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

### `GET /api/v1/xtick/deep` — 实时五档盘口（XTick /doc/order/deep）

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `symbol` | string | ✅ | 标的代码，支持 `000001` / `600000.SH` / `sh600000` / `00700.HK` / `hk00700` |

返回 `rows[0]` 为最新快照：
- `lastPrice/open/high/low/amount/volume`：最新价、开高低、成交额、成交量
- `bp1-bp5/bv1-bv5`：买一至买五价/量
- `sp1-sp5/sv1-sv5`：卖一至卖五价/量
- `time`：毫秒时间戳；港股通常仅 1 档有数据

示例：`GET /api/v1/xtick/deep?symbol=600000`

### `GET /api/v1/xtick/quote` — 实时日 K 快照（XTick /doc/order/day）

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `symbol` | string | ✅ | 同上格式 |

返回 `rows[0]`：当日最新 OHLC/涨跌/量额（盯盘场景）。

---

## 落库数据：全市场 1 分钟 K 线（表 `market_minute_kline`）

- 来源：XTick `/doc/kline/minute` per-stock（白银档可用）；
- 频率：交易日 15:40 由 `xtick_minute1m` cron 任务增量写入（该任务当前**停用**，由运营确认后启用）；
- 表字段：`instrument_id`（关联 `core_instruments.id`）、`trade_date`、`ts`（K线时间）、`period`（1m）、`open/high/low/close`、`vol/amount`、`fq`=1（不复权）、`cached_at`；
- 唯一键 `(instrument_id, period, fq, ts)`，幂等 upsert；
- 查询示例（SQL，MySQL）：
  ```sql
  SELECT ts, open, high, low, close, vol, amount
  FROM market_minute_kline
  WHERE instrument_id = (SELECT id FROM core_instruments WHERE symbol='600000.SH')
    AND trade_date = '2026-08-21' ORDER BY ts;
  ```
- 存量：2026-08-21 起增量积累（无历史回填）。

---

## 落库数据：基本面（股东数/十大股东/十大流通股东/股本表）

白银档「行情数据接口」组财务类，季度披露型，周度增量（`xtick_fundamental` cron，周日 09:00，回看近 7 天新披露；首次已全市场回填近 12 个月）。

| 数据 | 接口 | 表 | 关键字段 |
|---|---|---|---|
| 股东户数 | /doc/holdernum | `fundamental_shareholder_count` | report_date/public_date/holder/holder_a/holder_b/holder_h/holder_flow/holder_other |
| 十大股东 | /doc/topholder | `fundamental_top_holder` | report_date/rank/holder_name/hold_num/hold_ratio/nature/reason |
| 十大流通股东 | /doc/topflowholder | `fundamental_top_flow_holder` | 同上 |
| 股本表 | /doc/capital | `fundamental_share_capital` | report_date/total_capital/flow_capital/restrict_capital |

查询示例：
```sql
SELECT ci.symbol, sc.report_date, sc.holder
FROM fundamental_shareholder_count sc JOIN core_instruments ci ON ci.id=sc.instrument_id
WHERE ci.symbol='000001.SZ' ORDER BY sc.report_date DESC;
```

---

## 落库查询端点（只读）

| 端点 | 说明 |
|---|---|
| `GET /api/v1/xtick/kline-1m?symbol=000001&date=2026-08-21` | 查落库 1m K（market_minute_kline），symbol/date 必填，limit 默认 500 |
| `GET /api/v1/xtick/amount?date=2026-08-21` | 全市场成交额统计（market_amount_stat），单日单行 |
| `GET /api/v1/xtick/fundamental?symbol=000001&limit=8` | 股东户数/十大股东/十大流通股东/股本（合并返回，各表近 N 期） |

查询端点只读落库数据，不触发采集；数据时效：1m K 当日 15:40 后、基本面周度 09:00 后。

---

> 实时类（五档盘口/实时分钟/多周期K线/五档历史/服务端指标）用 **fin-data-xtick-live**，本 skill 覆盖落库数据。

## 已知限制（重要）

1. **白银档权限边界**：可用 = 行情数据接口（K线/分钟/股东数/财务指标/十大股东）+ 盯盘数据接口（日K实时/分钟K实时/**五档实时+五档历史**/成交统计）。**无权限** = 短线热点（新闻/涨跌停/情绪/资金流/竞价详情/日内分时/增量更新）+ 核心数据（分笔/竞价实时/核心指标/分价）。
2. **历史接口盘中禁调**：XTick 历史类接口在 9:00-11:30、13:00-15:00 不可用，客户端会拒绝（XTickHistoryWindowError）。
3. 五档实时读取带 5 秒缓存；频繁查询同一标的打上游会被 XTick 限流（客户端默认 0.35s 间隔）。
4. Token 配置在 fin-data 项目 `.env`（`XTICK_TOKEN` / `XTICK_BASE_URL`），不在本 skill 内明文。
