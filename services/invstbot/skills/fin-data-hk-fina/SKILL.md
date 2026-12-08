---
name: fin-data-hk-fina
description: >-
  查询港股财务数据：财务指标（ROE/ROA/毛利率等）+ 三大表（利润 / 资产负债 / 现金流）。
  当用户问「腾讯营业额」「美团 ROE」「港股某股资产负债表」「按指标名筛选 e.g. 营业额」
  时使用。**注意 report_type 是 Q1/Q2/Q3/Q4**（与 A 股 income 数字含义不同）。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。**API 根地址**：默认
  http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-hk-fina（港股·财务指标 + 三表）

## 何时使用

- 「腾讯 2025 年营业额？」
- 「美团 ROE 走势？」
- 「阿里港股资产负债表 / 现金流量表？」
- 「腾讯利润表里"营业额"指标的历史值？」（用 `ind_name=营业额` 直接定位单项）
- 「港股某股票 Q3（三季报）业绩？」（用 `report_type=Q3`）

**不适用**：
- A 股财务 → `fin-data-fina-statement` / `fin-data-fina-indicator`
- 港股行情 → `fin-data-hk-quote`
- 港股基础（代码 / 上市状态） → `fin-data-hk-basic`

---

## API（Base 默认 http://localhost:8000）

四个端点都**强制 ts_code**（必填）。

### `GET /v1/datasets/hk_fina_indicator/rows` — 港股财务指标（hk_fina_indicator）
参数：`ts_code`(**必填**) / `period` / `report_type`(Q1/Q2/Q3/Q4) / `start_date` / `end_date`
返回：`items[{ts_code, end_date, report_type, roe, roa, grossprofit_margin, netprofit_margin, debt_to_assets, ...}]`

### `GET /v1/datasets/hk_income/rows` — 港股利润表（hk_income）
参数：`ts_code`(**必填**) / `period` / `ind_name`(指标名 e.g. "营业额") / `start_date` / `end_date`
返回：长表格式 `items[{ts_code, name, end_date, ind_name, ind_value}]（**值字段是 `ind_value`** 不是 `value`）`

### `GET /v1/datasets/hk_balancesheet/rows` — 港股资产负债表（hk_balancesheet）
参数：`ts_code`(**必填**) / `period` / `ind_name`(e.g. "应收帐款") / `start_date` / `end_date`

### `GET /v1/datasets/hk_cashflow/rows` — 港股现金流量表（hk_cashflow）
参数：`ts_code`(**必填**) / `period` / `ind_name`(e.g. "新增贷款") / `start_date` / `end_date`

---

## 与 A 股财务的关键差异

| 维度 | A 股（fina-statement） | 港股（hk-fina） |
|---|---|---|
| 报表存储 | 宽表（一行 = 一报告期，~150 字段） | **长表**（一行 = 一指标，含 `ind_name` + `value`） |
| `report_type` | 数字编码（参考 Tushare doc） | Q1 / Q2 / Q3 / Q4 字母 |
| `comp_type` | 1工商业 / 2银行 / 3保险 / 4证券 | 不区分（港股科目按指标名） |
| 按指标筛 | `fields=...` | `ind_name=营业额` 直接精确匹配 |

港股财报是**指标行的集合**，要透视成宽表请客户端 pivot。

---

## 步骤

1. 「整张表」 → 不传 `ind_name`，得到该公司该期所有指标行。
2. 「单一指标」 → `ind_name=营业额`（或"应收帐款"/"经营活动现金流量净额" 等）。
3. 「多期序列」 → 用 `start_date` / `end_date`，得到多个 end_date 的所有指标。
4. 「比 ROE / 毛利」 → 走 `/indicator`（宽表，更适合做横向比较）。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 腾讯 2025 年报指标
curl "http://localhost:8000/v1/datasets/hk_fina_indicator/rows?ts_code=00700.HK&period=20251231&report_type=Q4"

# 腾讯 2025 年报利润表（整张）
curl "http://localhost:8000/v1/datasets/hk_income/rows?ts_code=00700.HK&period=20251231"

# 腾讯过去 3 年的"营业额"序列
curl "http://localhost:8000/v1/datasets/hk_income/rows?ts_code=00700.HK&start_date=20230101&end_date=20260430&ind_name=营业额"

# 阿里港股资产负债表
curl "http://localhost:8000/v1/datasets/hk_balancesheet/rows?ts_code=09988.HK&period=20251231"
```
