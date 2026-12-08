---
name: fin-data-fx
description: >-
  查询海外外汇基础信息与日线行情（FXCM 数据源，含货币对、海外指数、金属、商品、债券等）。
  当用户问「美元离岸人民币 USDCNH」「欧元美元 EURUSD」「外汇日线」「FXCM 报价」
  「道指 US30」「现货白银 XAGUSD」时使用。数据源：Tushare（FXCM 转发）。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fx（海外外汇 / FXCM）

外汇基础信息和日线已改走开放库 `fx_obasic`、`fx_daily`。买卖价是小数字符串。价位差列名是 `traget_spread`。`XAU`、`XAG`、`XPT`、`XPD` 以及 `classify=METAL` 仍走 fin-data。

## 何时使用

用户提到 **外汇 / FX / 货币对 / FXCM / USDCNH / EURUSD / GBPUSD / 海外指数 / 现货白银 等**，例如：
- 「USDCNH.FXCM 最近一周走势」
- 「现在 FXCM 都覆盖哪些货币对？」
- 「美国道指 US30 在 FXCM 的日线」

**不适用**：
- 国内人民币汇率中间价（不在本表）
- A 股 / 港股 / 美股个股行情（分别用对应 skill）
- 上海黄金现货（用 `fin-data-spot-gold`）
- 实时贵金属（用 `fin-data-precious-metals`）

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/fx_obasic/rows` — 外汇基础信息（fx_obasic）
参数：`ts_code` / `classify`(FX货币对 / INDEX 指数 / METAL / COMMODITY / BOND) / `exchange`(目前只有 FXCM) / `limit`
返回：`items[{ts_code, name, classify, exchange, min_unit, max_unit, pip, pip_cost, traget_spread, min_stop_distance, ...}]`

### `GET /v1/datasets/fx_daily/rows` — 外汇日线行情（fx_daily）
参数：`ts_code`(可多只逗号) / `trade_date` / `start_date` / `end_date` / `exchange`(FXCM) / `limit`(≤1000)
返回：`items[{ts_code, trade_date, bid_open, bid_close, bid_high, bid_low, ask_open, ask_close, ask_high, ask_low, ...}]`

⚠️ **日期是 GMT 时区**——比北京时间晚一天。例如想查"北京时间 2026-04-30"的行情，传 `trade_date=20260429`。

---

## 步骤

1. 不熟悉代码时先调 `/basic`（按 `classify` 过滤）拿 ts_code。
2. 单只时序：传 `ts_code` + GMT 时间窗。
3. 注意 `bid` / `ask` 双边报价——做摘要时用中间价或单独说明。
4. 上游 503 直说"上游不可用"，**禁止编造数据**。
