---
name: fin-data-flow-margin
description: >-
  查询 A 股两融数据：融资融券交易汇总（按交易所）/ 明细（按个股）/ 标的列表 +
  转融资交易汇总。当用户问「沪深两融余额」「茅台融资余额」「两融标的」
  「转融资利率 / 余额」时使用。数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-flow-margin（A 股·融资融券 + 转融资）

融资融券汇总、明细和标的已改走开放库 `margin`、`margin_detail`、`margin_secs`。没有 `trade_date` 或 `exchange_id` 查询参数，单日用 `start`/`end`，交易所在读出后按原值过滤。余额是整数字符串。转融资 `slb_len` 在线窗口没有行，技能里的 `rate`/`amount` 也对不上公开字段，仍走 fin-data。

## 何时使用

- 「沪深两市当前融资融券余额？」
- 「茅台 / 平安最近的融资余额变化？」
- 「20260501 哪些股票纳入了两融标的？」
- 「转融资利率 / 余额历史走势？」

**不适用**：
- 大宗 / 龙虎榜 → `fin-data-flow-trade`
- 沪深港通 → `fin-data-flow-hsgt`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/margin/rows` — 融资融券交易汇总（margin）
按**交易所**汇总。
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `exchange_id` | string | ❌ | SSE / SZSE / BSE |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{trade_date, exchange_id, rzye(融资余额), rqye(融券余额), rzrqye(两融总余额), rzmre(融资买入), rqyl(融券余量)}]`

### `GET /v1/datasets/margin_detail/rows` — 融资融券交易明细（margin_detail）
按**个股**明细。
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{trade_date, ts_code, name, rzye, rqye, rzmre, rzche, rqchl, rqmcl, rzrqye}]`

### `GET /v1/datasets/margin_secs/rows` — 融资融券标的（margin_secs，盘前）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `exchange` | string | ❌ | SSE / SZSE / BSE |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{trade_date, ts_code, name, exchange}]`

### `GET /v1/datasets/slb_sec/rows` — 转融资交易汇总（slb_len）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{trade_date, rate(利率), amount(余额), ...}]`

---

## 步骤

1. 「市场总两融」 → `/margin`，可按 `exchange_id` 区分交易所。
2. 「个股两融变化」 → `/margin-detail`。
3. 「是否两融标的」 → `/margin-secs`。
4. 「转融资」 → `/slb`（这是央妈/中证金借给券商的钱，不是给散户的）。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 关键字段

**margin / margin_detail**：
- `rzye`：融资余额（元，看多）
- `rqye`：融券余额（元，看空）
- `rzrqye`：两融总余额
- `rzmre`：融资买入额
- `rqchl`：融券偿还量
- `rqmcl`：融券卖出量

---

## 示例

```bash
# 沪市两融最近 30 天
curl "http://localhost:8000/v1/datasets/margin/rows?start_date=20260401&end_date=20260430&exchange_id=SSE"

# 茅台两融余额
curl "http://localhost:8000/v1/datasets/margin_detail/rows?ts_code=600519.SH&start_date=20260401&end_date=20260430"

# 沪市两融标的
curl "http://localhost:8000/v1/datasets/margin_secs/rows?trade_date=20260430&exchange=SSE"

# 转融资利率走势
curl "http://localhost:8000/v1/datasets/slb_sec/rows?start_date=20260101"
```
