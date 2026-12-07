---
name: fin-data-fina-indicator
description: >-
  查询 A 股财务指标（ROE / ROA / 毛利率 / 净利率 / 资产负债率 / 速动比率等）、
  主营业务构成（按产品 / 地区 / 行业拆分）、业绩快报（年报前预披露）、业绩预告
  （预增 / 预减 / 扭亏 / 续亏 / 略增 等）。当用户问「茅台 ROE」「主营产品占比」
  「业绩快报」「业绩预告类型」时使用。数据源：Tushare HTTP。需本机 fin-data
  服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量
  FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fina-indicator（A 股·财务指标 / 主营 / 业绩快报与预告）

财务指标点查已改走开放库 `GET /v1/datasets/fina_indicator/rows`。没有 `period` 查询参数，日期列是 `end_date`。`roe` 等指标是字符串；`roa` 和 `grossprofit_margin` 可以为 null。主营、业绩快报和业绩预告仍走 fin-data。

## 何时使用

- 「茅台 2025 年报 ROE / ROA / 毛利率？」
- 「这家公司主营业务构成（白酒 / 系列酒占比）？」
- 「招行最近三年的资产负债率走势？」
- 「2026 Q1 业绩快报已披露的有哪些？」
- 「20260115 当日所有业绩预告 / 预增名单？」

**不适用**：
- 三大表科目（营收 / 总资产等） → `fin-data-fina-statement`
- 分红 / 限售解禁 / 回购 → `fin-data-fina-event`
- 股价 / 估值（PE/PB） → `fin-data-stock-daily-basic`

**相关 skill（ASPD 补充）**：
- 想要**未来 1-3 年**机构一致预期 EPS（前向 PE / PEG 计算用）→ `fin-data-aspd-eps-forecast`（同花顺，Tushare 无此接口）
- 想要**公司定性面**全文（公司概况 / 财务分析全文 / 股东研究）→ `fin-data-aspd-f10`（通达信 F10 9 大类文本）
- 想看券商研报里的 EPS 预测 + 评级 → `fin-data-aspd-research`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/fina_indicator/rows` — 财务指标（fina_indicator）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码，如 `600519.SH` |
| `period` | string | ❌ | 报告期，格式 YYYYMMDD |
| `ann_date` / `start_date` / `end_date` | string | ❌ | 公告日或公告日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
返回（200+ 字段）：
- 盈利能力：`roe / roe_yoy / roa / roe_dt / netprofit_margin / grossprofit_margin / ebit_of_gr / ebitda`
- 偿债：`debt_to_assets / current_ratio / quick_ratio / debt_to_eqt`
- 营运：`turn_days / inv_turn / ar_turn / ca_turn`
- 增长：`tr_yoy / netprofit_yoy / op_yoy / equity_yoy`
- 现金：`fcff / fcfe / ocfps / cfps`
- 每股：`eps / dt_eps / total_revenue_ps / bps / ocfps`

### `GET /v1/datasets/fina_mainbz/rows` — 主营业务构成（fina_mainbz）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码，如 `600519.SH` |
| `period` | string | ❌ | 报告期，格式 YYYYMMDD |
| `type` | string | ❌ | P 按产品 / D 按地区 / I 按行业 |
| `start_date` / `end_date` | string | ❌ | 日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, end_date, bz_item, bz_sales, bz_profit, bz_cost, curr_type, type}]`
注：`type` 大写字母 P/D/I。

### `GET /v1/datasets/express/rows` — 业绩快报（express）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ✅ | A 股代码，如 `600519.SH` |
| `period` | string | ❌ | 报告期，格式 YYYYMMDD |
| `ann_date` / `start_date` / `end_date` | string | ❌ | 公告日或公告日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, end_date, revenue, n_income, basic_eps, yoy_net_profit, yoy_sales, yoy_op, ...}]`
说明：业绩快报是公司在年报前发布的预披露财务，与正式年报数据可能略有差异。

### `GET /v1/datasets/forecast/rows` — 业绩预告（forecast）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | A 股代码，如 `600519.SH` |
| `ann_date` | string | ❌ | 公告日，格式 YYYYMMDD |
| `start_date` / `end_date` | string | ❌ | 公告日期区间，格式 YYYYMMDD |
| `period` | string | ❌ | 报告期，格式 YYYYMMDD |
| `type` | string | ❌ | 预告类型，中文原样传 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `ts_code` 与 `ann_date` 至少给一个；取全市场单日用 `ann_date` |
type 取值：`预增 / 预减 / 扭亏 / 首亏 / 续亏 / 续盈 / 略增 / 略减`（中文，原样传）
返回：`items[{ts_code, ann_date, end_date, type, p_change_min, p_change_max, net_profit_min, net_profit_max, last_parent_net, summary}]`

> 💡 **需要一致预期 EPS（分析师预测）？** 请使用 `fin-data-aspd-eps-forecast`，获取未来 1-3 年一致预期数据。A股同花顺源，比静态报表 EPS 更具前瞻性。

---

## 步骤

1. 「财务比率 / ROE / 毛利」 → `/indicator`，按 `period` 取单期或 `start_date/end_date` 取序列。
2. 「主营拆分」 → `/mainbz`，先看 `type=P`（按产品最常用），再看 `D` 地区或 `I` 行业。
3. 「业绩快报」（年报前预披露） → `/express`。
4. 「业绩预告」（盈利预警） → `/forecast`，单日全市场预告用 `ann_date=YYYYMMDD`，按类型筛选用 `type=预增`。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台 2025 年报财务指标
curl "http://localhost:8000/v1/datasets/fina_indicator/rows?ts_code=600519.SH&period=20251231"

# 茅台 2025 年报主营产品构成
curl "http://localhost:8000/v1/datasets/fina_mainbz/rows?ts_code=600519.SH&period=20251231&type=P"

# 茅台 2025 业绩快报
curl "http://localhost:8000/v1/datasets/express/rows?ts_code=600519.SH&period=20251231"

# 20260115 当天所有"预增"预告
curl "http://localhost:8000/v1/datasets/forecast/rows?ann_date=20260115&type=预增"

# 茅台过去 5 年所有业绩预告
curl "http://localhost:8000/v1/datasets/forecast/rows?ts_code=600519.SH&start_date=20210101"
```
