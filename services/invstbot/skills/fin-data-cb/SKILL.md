---
name: fin-data-cb
description: >-
  查询可转债全套数据：基础信息、发行、赎回、转股价变动、转股结果、票面利率、
  日线行情、技术因子专业版。当用户问「可转债列表」「电建转债基本面」「转债发行公告」
  「赎回信息」「转股价调整」「累进利率」「转债 K 线 / MACD」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-cb（可转债）

基础信息、发行、赎回、转股价变动、日线和技术因子已改走开放库。价格是字符串。样本里 `exchange` 是 `SH`，`call_type` 是「强赎」。因子列名带 `_bfq`，例如 `macd_bfq`、`kdj_k_bfq`、`rsi_bfq_6`、`boll_mid_bfq`。票面利率没有 `rate1` 到 `rate6`，转股结果没有 `ann_date`、`convert_amt`、`convert_qty`，这两条仍走 fin-data。基础信息请求若带 `exchange=SSE` 也对不上行里的 `SH`，这种请求仍走 fin-data。

## 何时使用

- 「目前在交易的可转债有哪些？」
- 「113008.SH 电建转债 / 110030.SH XX 转债的基础信息？」
- 「最近发行的可转债公告？」
- 「哪些转债公告了强赎？赎回价多少？」
- 「转股价变动历史？最新转股价？」
- 「转股结果（已转股股数 / 剩余余额）？」
- 「转债票面利率（累进利率第几年的）？」
- 「转债日 K / MACD 等技术指标？」

**不适用**：
- 国债 / 利率债 → `fin-data-rate-bond`
- 债券回购 / 柜台债券 → `fin-data-bond-otc`
- 股票回购（A 股）→ `fin-data-fina-event` 的 `/repurchase`
- 股权质押（A 股）→ `fin-data-fina-event` 的 `/pledge-detail`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/cb_basic/rows` — 可转债基础信息（cb_basic）
参数（全可选）：`ts_code` / `list_date` / `exchange`(SSE/SZSE) / `fields`
返回：`items[{ts_code, bond_full_name, bond_short_name, cb_code, list_date, delist_date, exchange, value_date, maturity_date, par, issue_price, conv_price, conv_start_date, conv_end_date, ...}]`

### `GET /v1/datasets/cb_issue/rows` — 可转债发行（cb_issue）
参数（**至少一个**）：`ts_code` / `ann_date` / `start_date` / `end_date`
返回：发行规模 / 利率类型 / 资信评级 / 担保 / 中签率等。

### `GET /v1/datasets/cb_call/rows` — 可转债赎回信息（cb_call）
参数（**至少一个**）：`ts_code`(支持多值) / `ann_date` / `start_date` / `end_date`
返回：`items[{ts_code, ann_date, call_type(提前赎回/到期赎回/不赎回), call_price, ...}]`

### `GET /v1/datasets/cb_price_chg/rows` — 转股价变动（cb_price_chg）
参数：`ts_code`(**必填**，支持多值)
返回：`items[{ts_code, bond_short_name, publish_date, change_date, convert_price_initial, convertprice_bef, convertprice_aft}]`

### `GET /v1/datasets/cb_share/rows` — 转股结果（cb_share）
参数：`ts_code`(**必填**) / `ann_date`(**必填**) + 可选 start/end
返回：`items[{ts_code, ann_date, convert_amt, convert_qty, remain_size, ...}]`

### `GET /v1/datasets/cb_rate/rows` — 票面利率（cb_rate）
参数：`ts_code`(**必填**)
返回：`items[{ts_code, rate_type(累进利率/固定利率), rate1...rate6}]`（6 年累进利率最常见）

### `GET /v1/datasets/cb_daily/rows` — 日线（cb_daily）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date`
返回：`items[{ts_code, trade_date, open, high, low, close, vol, amount, change, pct_chg}]`

### `GET /v1/datasets/cb_factor_pro/rows` — 技术因子专业版（cb_factor_pro）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date`
返回：MACD / KDJ / RSI / BOLL / 复权等。

---

## 步骤

1. 「找转债」 → `/basic?exchange=SSE` 或 `/basic?ts_code=113008.SH`。
2. 「发行明细」 → `/issue?ts_code=...`。
3. 「强赎风险」 → `/call?ts_code=...`，看 `call_type=提前赎回`。
4. 「转股价**最新**」 → `/price-chg?ts_code=...`，取最近一行 `convertprice_aft`。
5. 「转股进度」 → `/share?ts_code=...&ann_date=...`，看 `remain_size`。
6. 「票面利率细节」 → `/rate?ts_code=...`，6 年累进利率会展开 rate1-rate6。
7. 「行情 / 技术指标」 → `/daily` 或 `/factor`。
8. 上游错误（503）按原文反馈，**禁止编造**。

---

## 可转债代码规则

- 沪市：`113xxx.SH`（公募）/ `127xxx.SZ` 错（深市）
- 深市：`123xxx.SZ`（创业板）/ `127xxx.SZ`（非创业板）
- 转债短名一般是 "XX 转债"

转债 = 债券 + 看涨期权（转股选择权）。**关键参数**：
- `conv_price`：当前转股价
- `par`：面值（通常 100）
- 平价 = 正股价 / 转股价 × 100
- 转股溢价率 = 转债价格 / 平价 - 1

---

## 示例

```bash
# 找电建转债
curl "http://localhost:8000/v1/datasets/cb_basic/rows?ts_code=113008.SH"

# 沪市当前所有转债（前 100）
curl "http://localhost:8000/v1/datasets/cb_basic/rows?exchange=SSE&limit=100"

# 4 月有强赎公告的转债
curl "http://localhost:8000/v1/datasets/cb_call/rows?start_date=20260401&end_date=20260430"

# 电建转债转股价变动历史
curl "http://localhost:8000/v1/datasets/cb_price_chg/rows?ts_code=113008.SH"

# 电建转债某次转股结果
curl "http://localhost:8000/v1/datasets/cb_share/rows?ts_code=113008.SH&ann_date=20260415"

# 电建转债票面利率
curl "http://localhost:8000/v1/datasets/cb_rate/rows?ts_code=113008.SH"

# 电建转债 4 月日线
curl "http://localhost:8000/v1/datasets/cb_daily/rows?ts_code=113008.SH&start_date=20260401&end_date=20260430"

# 电建转债 4 月技术指标
curl "http://localhost:8000/v1/datasets/cb_factor_pro/rows?ts_code=113008.SH&start_date=20260401&end_date=20260430"
```
