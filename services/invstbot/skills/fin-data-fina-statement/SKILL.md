---
name: fin-data-fina-statement
description: >-
  查询 A 股三大财务报表（利润表 / 资产负债表 / 现金流量表）+ 财务审计意见。
  当用户问「茅台 2025 年报营收净利」「平安银行总资产」「现金流量表」「审计意见
  是否标准无保留」时使用。数据源：Tushare HTTP（ts_code 必填，按报告期透传）。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fina-statement（A 股·三大表 + 审计）

利润表、资产负债表、现金流量表已改走开放库 `income`、`balancesheet`、`cashflow`。没有 `period` 查询参数，日期列是 `end_date`。金额保持整数字符串或 null。审计意见仍走 fin-data。

## 何时使用

- 「贵州茅台 2025 年报营收 / 净利润是多少？」
- 「平安银行 Q3 利润总额？」
- 「招商银行总资产 / 总负债 / 净资产？」
- 「茅台 2025 年经营 / 投资 / 筹资三类现金流？」
- 「这家公司近 5 年的审计意见是否一直是无保留？」

**不适用**：
- 财务比率（ROE / 毛利 / 净利率） → `fin-data-fina-indicator`
- 主营构成 / 业绩快报 / 业绩预告 → `fin-data-fina-indicator`
- 分红 / 限售解禁 / 回购 → `fin-data-fina-event`

---

## API（Base 默认 http://localhost:8000）

四个端点都**强制 `ts_code`**（缺失返 422）；常用可选项为 `period`（报告期 YYYYMMDD）/ `ann_date` / `start_date` / `end_date`。

### `GET /v1/datasets/income/rows` — 利润表（income）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码，如 `600519.SH` |
| `period` | string | ❌ | 报告期，如 `20251231` |
| `ann_date` / `f_ann_date` | string | ❌ | 公告日 / 实际公告日，格式 YYYYMMDD |
| `start_date` / `end_date` | string | ❌ | 公告日期区间，格式 YYYYMMDD |
| `report_type` | string | ❌ | 报告类型 |
| `comp_type` | string | ❌ | 1 工商业 / 2 银行 / 3 保险 / 4 证券 |
| `fields` / `limit` | string/int | ❌ | 字段投影 / 返回条数上限 |
返回：`items[{ts_code, end_date, revenue, oper_cost, total_revenue, n_income, n_income_attr_p, ebit, ebitda, basic_eps, diluted_eps, ...}]`

### `GET /v1/datasets/balancesheet/rows` — 资产负债表（balancesheet）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码，如 `600519.SH` |
| `period` | string | ❌ | 报告期，格式 YYYYMMDD |
| `ann_date` / `start_date` / `end_date` | string | ❌ | 公告日或公告日期区间，格式 YYYYMMDD |
| `report_type` | string | ❌ | 报告类型 |
| `comp_type` | string | ❌ | 1 工商业 / 2 银行 / 3 保险 / 4 证券 |
| `fields` / `limit` | string/int | ❌ | 字段投影 / 返回条数上限 |
返回：`items[{ts_code, end_date, total_assets, total_liab, total_hldr_eqy_inc_min_int, total_share, money_cap, accounts_receiv, inventories, ...}]`

### `GET /v1/datasets/cashflow/rows` — 现金流量表（cashflow）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码，如 `600519.SH` |
| `period` | string | ❌ | 报告期，格式 YYYYMMDD |
| `ann_date` / `f_ann_date` | string | ❌ | 公告日 / 实际公告日，格式 YYYYMMDD |
| `start_date` / `end_date` | string | ❌ | 公告日期区间，格式 YYYYMMDD |
| `report_type` / `comp_type` | string | ❌ | 报告类型 / 公司类型 |
| `is_calc` | int | ❌ | 是否计算报表 |
| `fields` / `limit` | string/int | ❌ | 字段投影 / 返回条数上限 |
返回：`items[{ts_code, end_date, n_cashflow_act(经营), n_cashflow_inv_act(投资), n_cash_flows_fnc_act(筹资), free_cashflow, ...}]`

### `GET /v1/datasets/fina_audit/rows` — 审计意见（fina_audit）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码，如 `600519.SH` |
| `period` | string | ❌ | 报告期，格式 YYYYMMDD |
| `ann_date` / `start_date` / `end_date` | string | ❌ | 公告日或公告日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, ann_date, end_date, audit_result, audit_fees, auditor, auditor_sign}]`

---

## 步骤

1. **公司类型**很重要：银行 → `comp_type=2`，保险 → `3`，证券 → `4`，其他 → 不传或 `1`。三类金融业的报表科目和工商业差异大。
2. 取**单期**：传 `period=20251231`（年报）/ `20250930`（三季报）/ `20250630`（半年报）/ `20250331`（一季报）。
3. 取**多期序列**（同公司 N 年）：用 `start_date` / `end_date` 限定公告日范围，得到该窗口内的所有期次。
4. 跨公司大批量取数：循环 ts_code，单次请求最多 5000 行。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台 2025 年报利润表
curl "http://localhost:8000/v1/datasets/income/rows?ts_code=600519.SH&period=20251231"

# 招行（银行）资产负债表
curl "http://localhost:8000/v1/datasets/balancesheet/rows?ts_code=600036.SH&period=20251231&comp_type=2"

# 茅台过去 3 年的现金流量表
curl "http://localhost:8000/v1/datasets/cashflow/rows?ts_code=600519.SH&start_date=20230101&end_date=20260430"

# 审计意见历史
curl "http://localhost:8000/v1/datasets/fina_audit/rows?ts_code=600519.SH"
```

---

## 字段速览（最常用）

**利润表**：`revenue`(营收) / `oper_cost`(营业成本) / `n_income`(净利润) / `n_income_attr_p`(归母净利) / `basic_eps`(基本 EPS)

**资产负债表**：`total_assets`(总资产) / `total_liab`(总负债) / `total_hldr_eqy_inc_min_int`(归母净资产) / `money_cap`(货币资金) / `inventories`(存货)

**现金流量表**：`n_cashflow_act`(经营性现金流净额) / `n_cashflow_inv_act`(投资性) / `n_cash_flows_fnc_act`(筹资性) / `free_cashflow`(自由现金流，部分公司缺)
