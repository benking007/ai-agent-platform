---
name: fin-data-flow-hsgt
description: >-
  查询沪深港通通道 + 中央结算（CCASS）持股数据：沪深港通股票名单、沪深股通
  十大成交股、沪深股通持股明细 / 港股通持股、CCASS 系统按经纪商持股明细 + 统计。
  也覆盖北向/南向盘中实时资金。当用户问「北向资金净买」「南向持股」「外资重仓」
  「茅台 CCASS 持仓机构」「现在北向流入多少」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-flow-hsgt（沪深港通 + CCASS 持股）

## 何时使用

- 「20260430 北向资金净买入排行（沪深股通十大）？」
- 「茅台被北向持有多少股 / 占比？」
- 「腾讯被南向（港股通）持仓多少？」
- 「茅台在中央结算系统里被哪些经纪商持有最多？」
- 「20260501 起新纳入沪股通的标的有哪些？」
- 「现在北向 / 南向盘中流入多少？」

**不适用**：
- 大宗 / 龙虎榜 / 游资 → `fin-data-flow-trade`
- 两融 → `fin-data-flow-margin`
- 港股本身行情 / 财务 → 待 B4 上线

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/stock_hsgt/rows` — 沪深港通股票名单（stock_hsgt）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `type` | string | ✅ | 1 沪股通 / 2 深股通 / 3 港股通 |
| `ts_code` | string | ❌ | 股票代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, type, name, in_date(纳入日), out_date(剔除日)}]`

### `GET /v1/datasets/hsgt_top10/rows` — 沪深股通十大成交股（hsgt_top10）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` | string | ❌ | 交易日，格式 YYYYMMDD |
| `start_date` / `end_date` | string | ❌ | 日期区间，格式 YYYYMMDD |
| `market_type` | string | ❌ | 1 沪市 / 3 深市 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `ts_code` 与 `trade_date` 至少给一个 |
返回：`items[{ts_code, trade_date, name, rank, amount, net_amount, buy, sell, market_type}]`

### `GET /api/v1/findata/flow/hsgt/hold` — 沪深股通 / 港股通持股（hk_hold）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 股票代码，如 `600519.SH` / `00700.HK` |
| `code` | string | ❌ | 港股通原始代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `exchange` | string | ❌ | SH 沪股通北向 / SZ 深股通北向 / HK 港股通南向 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, exchange, vol(持股数), ratio(占总股本%), name}]`

### `GET /api/v1/findata/flow/ccass/detail` — 中央结算持股明细（ccass_hold_detail）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 港股代码，如 `00700.HK` |
| `hk_code` | string | ❌ | 港股裸码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, col_participant_id, col_participant_name(经纪商名), col_shareholding(持股), ...}]`

### `GET /api/v1/findata/flow/ccass/stat` — 中央结算持股统计（ccass_hold）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 港股代码，如 `00700.HK` |
| `hk_code` | string | ❌ | 港股裸码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, shareholding, hold_nums(参与者数), hold_ratio(占比)}]`

### `GET /api/v1/realtime/hsgt/intraday` — 北向 / 南向盘中实时资金
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `_none` | - | ❌ | 无参数 |
返回：`{north_money_yi, south_money_yi, hgt_yi, sgt_yi, ggt_sh_yi, ggt_sz_yi, trade_date, timestamp, _status}`，单位为亿元。
注意：`_status` 为 3 通常表示盘后归零状态，盘后定型数据请用 `/api/v1/realtime/hsgt` 或 Tushare 历史端点。

---

## 步骤

1. 「现在北向 / 南向资金」 → `/api/v1/realtime/hsgt/intraday`（盘中实时）。
2. 「北向资金净买排行」 → `/hsgt/top10?trade_date=YYYYMMDD&market_type=1`（沪市 top10）。
3. 「单只股票北向持仓」 → `/hsgt/hold?ts_code=...&exchange=SH`（沪股通持股）或 `=SZ`（深股通）。
4. 「南向资金（港股通）持港股」 → `/hsgt/hold?ts_code=00700.HK&exchange=HK`。
5. 「CCASS 经纪商分布」 → `/ccass/detail`，按 `col_shareholding` 排序看 top 持股经纪商。
6. 上游错误（503）按原文反馈，**禁止编造**。

---

## 关键概念区分

| 名称 | 含义 | 端点 |
|---|---|---|
| 沪深股通 | 北向：境外资金买 A 股 | hsgt_top10、hk_hold(SH/SZ) |
| 港股通 | 南向：境内资金买港股 | hk_hold(HK) |
| 盘中资金 | 北向/南向实时净买额 | realtime/hsgt/intraday |
| CCASS | 港交所中央结算系统，按经纪商记录持仓 | ccass/detail、ccass/stat |
| stock_hsgt | 沪深港通**标的名单**（哪些股票在通道里） | hsgt/list |

---

## 示例

```bash
# 当前北向 / 南向盘中资金
curl "http://localhost:8000/api/v1/realtime/hsgt/intraday"

# 20260430 沪市北向 top10
curl "http://localhost:8000/v1/datasets/hsgt_top10/rows?trade_date=20260430&market_type=1"

# 茅台北向持股最近一周
curl "http://localhost:8000/api/v1/findata/flow/hsgt/hold?ts_code=600519.SH&start_date=20260424&end_date=20260430&exchange=SH"

# 茅台 CCASS 持仓 TopN 经纪商
curl "http://localhost:8000/api/v1/findata/flow/ccass/detail?ts_code=600519.SH&trade_date=20260430"

# 茅台 CCASS 持仓汇总
curl "http://localhost:8000/api/v1/findata/flow/ccass/stat?ts_code=600519.SH&trade_date=20260430"

# 当前沪股通标的列表
curl "http://localhost:8000/v1/datasets/stock_hsgt/rows?type=1&trade_date=20260430"
```
