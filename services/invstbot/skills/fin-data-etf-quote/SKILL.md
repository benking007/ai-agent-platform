---
name: fin-data-etf-quote
description: >-
  查询 ETF 行情数据：日线、分钟线、实时日 K。当用户问「ETF 今天涨多少」「某 ETF 一段时间的走势」
  「ETF 分钟级 K 线」「ETF 实时报价」时使用。数据源：Tushare。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-etf-quote（ETF 行情）

## 何时使用

用户提到 **ETF 行情 / K 线 / 涨跌 / 分钟 / 实时**，例如：
- 「510330.SH 今年以来的走势」
- 「沪深300ETF 最近一周收盘价」
- 「510300 上周五的成交额」
- 「159919 今天 5 分钟 K 线」
- 「现在沪市所有 ETF 实时报价」

**不适用**：基础信息（用 `fin-data-etf-basic`）；非 ETF 个股行情（用 `fin-data-realtime-quotes` 或 tushare 股票相关 skill）。

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/fund_daily/rows` — ETF 日线（fund_daily）
参数：`ts_code` / `trade_date`(单日) / `start_date` / `end_date` / `fields` / `limit`(≤2000)
返回：`items[{ts_code, trade_date, open, high, low, close, pre_close, change, pct_chg, vol(手), amount(千元)}]`

### `GET /api/v1/findata/etf/min` — ETF 分钟行情（stk_mins）
参数：`ts_code`(必填) / `freq`(1min/5min/15min/30min/60min，默认 5min) / `start_date` / `end_date` / `limit`(≤8000)
日期格式：`YYYY-MM-DD HH:MM:SS`（注意带空格的日期时间，与日线不同）。
返回：`items[{ts_code, trade_time, open, close, high, low, vol, amount}]`

### `GET /v1/realtime/rt_etf_k` — 实时日 K（rt_etf_k）⚠️
参数：`ts_code`(必填，支持通配符如 `5*.SH` / `1*.SZ` / `159101.SZ`) / `topic`(上海 ETF 用 `HQ_FND_TICK`)
返回：`items[{ts_code, name, pre_close, open, high, low, close, vol, amount, num, ask_volume1, bid_volume1, trade_time}]`
**注意**：rt_etf_k 是单独权限项，未开通会返回 503 + "您没有接口访问权限"。看到 503 直接告知用户"Tushare 实时 ETF 权限未开通"，不要重试。

---

## 步骤

1. 用户给的是产品名 → 先用 `fin-data-etf-basic /basic` 拿 ts_code，再链式取行情。
2. 选端点：
   - 历史 / 跨日 → `/daily`
   - 当日盘中 / 短窗口 → `/min`
   - 当下快照 → `/realtime`（注意权限）
3. 时间窗：明确范围用 `start_date` + `end_date`；单日用 `trade_date`；分钟接口用完整时间戳。
4. 摘要：列出关键 K 线（首尾 + 极值 + 涨跌幅）；连接失败或 503 直说"上游不可用"，**禁止编造数据**。
