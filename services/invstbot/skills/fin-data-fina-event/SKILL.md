---
name: fin-data-fina-event
description: >-
  查询 A 股财务/股权事件：分红送股（含除权除息日 / 股权登记日）、限售股解禁、
  股票回购、股权质押（明细 + 统计）、财报预约/实际披露日历。当用户问「茅台分红多少」
  「某天哪些股票除权除息」「限售解禁日历」「最近回购的公司」「股权质押明细」「质押率」
  「哪些公司下周披露财报」时使用。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fina-event（A 股·分红 / 限售解禁 / 回购 / 股权质押）

分红、限售解禁、回购已改走开放库 `dividend`、`share_float`、`repurchase`。日期列是 `ann_date`。某个代码没有行只表示没有记录。股权质押仍走 fin-data。

## 何时使用

- 「茅台 2025 年分红派息多少？除权除息日？」
- 「20260620 当天哪些股票除息？」
- 「下个月哪些股票限售解禁？解禁市值多少？」
- 「最近一个月哪些公司公告了股票回购？」
- 「下周哪些公司要披露年报 / 季报？」
- 「某公司财报预约披露日和实际披露日？」

**不适用**：
- 三大表 / 财务指标 → `fin-data-fina-statement` / `-fina-indicator`
- 业绩快报与预告 → `fin-data-fina-indicator`
- 股票回购的存量持仓变化（如机构持股） → 待 B3 资金/通道阶段

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/dividend/rows` — 分红送股（dividend）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `ann_date` | string | ❌ | 公告日，格式 YYYYMMDD |
| `record_date` | string | ❌ | 股权登记日，格式 YYYYMMDD |
| `ex_date` | string | ❌ | 除权除息日，格式 YYYYMMDD |
| `imp_ann_date` | string | ❌ | 实施公告日，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, end_date, ann_date, record_date, ex_date, pay_date, div_proc, stk_div(送股), stk_bo_rate, stk_co_rate, cash_div(每股派息), cash_div_tax(税后), ...}]`

### `GET /v1/datasets/share_float/rows` — 限售股解禁（share_float）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `ann_date` | string | ❌ | 公告日，格式 YYYYMMDD |
| `float_date` | string | ❌ | 解禁日，格式 YYYYMMDD |
| `start_date` / `end_date` | string | ❌ | 解禁日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, ann_date, float_date, float_share(解禁股数), float_ratio(解禁比例), holder_name, share_type}]`

### `GET /v1/datasets/repurchase/rows` — 股票回购（repurchase）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ann_date` | string | ❌ | 公告日，格式 YYYYMMDD |
| `start_date` / `end_date` | string | ❌ | 公告日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限；空查询返回当前最新 2000 条 |
返回：`items[{ts_code, ann_date, end_date, proc, exp_date, vol(回购股数), amount(回购金额), high_limit, low_limit}]`
**注**：Tushare 默认单次返 2000 条；空查询会返当前最新 2000 条。

### `GET /v1/datasets/disclosure_date/rows` — 财报披露日历（disclosure_date）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `end_date` | string | ❌ | 报告期，如 `20251231` |
| `pre_date` | string | ❌ | 预约披露日，格式 YYYYMMDD |
| `actual_date` | string | ❌ | 实际披露日，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `ts_code` 与 `end_date` 至少给一个 |
返回：`items[{ts_code, ann_date, end_date, pre_date, actual_date, modify_date}]`

### `GET /v1/datasets/pledge_detail/rows` — 股权质押明细（pledge_detail）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, ann_date, holder_name(质押方), pledge_amount(质押股数), start_date, end_date, is_release(N 未解押 / Y 已解押), holding_amount(持股数), pledge_ratio}]`

### `GET /v1/datasets/pledge_stat/rows` — 股权质押统计（pledge_stat）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码 |
| `end_date` | string | ❌ | 截止日，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, end_date, pledge_count(质押笔数), unrest_pledge(无限售质押万股), rest_pledge(限售质押万股), total_share(总股本万股), pledge_ratio(质押比例%)}]`

---

## 步骤

1. 「某股票分红」 → `/dividend?ts_code=...`。
2. 「某天除权除息名单」 → `/dividend?ex_date=YYYYMMDD`。
3. 「某月限售解禁日历」 → `/share-float?start_date=YYYYMM01&end_date=YYYYMM31`（这里的 start/end 对应解禁日）。
4. 「最近回购公告」 → `/repurchase?start_date=YYYYMMDD`。
5. 「财报披露日历」 → `/disclosure-date?end_date=YYYYMMDD`，需要单日可加 `pre_date=YYYYMMDD` 或 `actual_date=YYYYMMDD`。
6. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台分红历史
curl "http://localhost:8000/v1/datasets/dividend/rows?ts_code=600519.SH"

# 20260620 除权除息名单
curl "http://localhost:8000/v1/datasets/dividend/rows?ex_date=20260620"

# 2026 年 5 月限售解禁日历
curl "http://localhost:8000/v1/datasets/share_float/rows?start_date=20260501&end_date=20260531"

# 2026 年 4 月以来的股票回购公告
curl "http://localhost:8000/v1/datasets/repurchase/rows?start_date=20260401&end_date=20260430"

# 2025 年年报披露日历
curl "http://localhost:8000/v1/datasets/disclosure_date/rows?end_date=20251231&limit=100"
```

---

## 字段速览

**dividend**：
- `cash_div`：每股派息（**税前**）
- `cash_div_tax`：每股派息（**税后**）
- `stk_div` / `stk_bo_rate` / `stk_co_rate`：送股 / 送股比 / 转增比
- `record_date` / `ex_date` / `pay_date`：登记 / 除权除息 / 派息

**share_float**：
- `float_share`：解禁股数（万股）
- `float_ratio`：占总股本比例
- `holder_name`：限售股东
- `share_type`：限售类型（首发原股东、增发、IPO 锁定等）

**repurchase**：
- `proc`：进度（预案 / 通过 / 实施 / 完成）
- `vol` / `amount`：回购股数 / 金额（元）
- `high_limit` / `low_limit`：回购价格上下限

**disclosure-date**：
- `pre_date`：预约披露日
- `actual_date`：实际披露日
- `modify_date`：披露计划修订日期
