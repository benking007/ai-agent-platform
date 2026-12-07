---
name: fin-data-us-fina
description: >-
  查询美股财务数据：财务指标（ROE / ROA / 毛利率等）+ 三大表（利润 / 资产负债 / 现金流）。
  当用户问「苹果 ROE」「英伟达营收」「特斯拉资产负债表」「按指标名筛选 e.g. Net sales」
  时使用。**注意 report_type=Q1/Q2/Q3/Q4** 与港股一致；财报是**长表 + ind_name** 格式。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-us-fina（美股·财务指标 + 三表）

## 何时使用

- 「苹果 2024 年报营收 / 净利？」
- 「英伟达最近 4 个季度的 ROE 走势？」
- 「特斯拉资产负债表（按报告期）？」
- 「微软 Operating cash flow 历史值？」（用 `ind_name="Operating cash flow"` 直接定位）

**不适用**：
- A 股财务 → `fin-data-fina-statement` / `fin-data-fina-indicator`
- 港股财务 → `fin-data-hk-fina`
- 美股新闻 / 评级 → 全球财经资讯用 `fin-data-aspd-news-global`；美股个股新闻/评级无可用本地通道（**finnhub 通道未配置，不得作为兜底路由**）
- 美股行情 → `fin-data-us-quote`

---

## API（Base 默认 http://localhost:8000）

四个端点都**强制 ts_code**（必填，缺失返 422）。

### `GET /v1/datasets/us_fina_indicator/rows` — 美股财务指标（us_fina_indicator）
参数：`ts_code`(**必填**) / `period` / `report_type`(Q1/Q2/Q3/Q4) / `start_date` / `end_date`
返回：宽表，`items[{ts_code, end_date, report_type, roe, roa, grossprofit_margin, netprofit_margin, debt_to_assets, ...}]`

### `GET /v1/datasets/us_income/rows` — 美股利润表（us_income）
参数：`ts_code`(**必填**) / `period` / `ind_name`(指标名，**中文** e.g. "营业收入") / `report_type` / `start_date` / `end_date`
返回：长表，`items[{ts_code, name, end_date, ind_type, ind_name, ind_value, report_type}]`
**值字段是 `ind_value`**（不是 `value`），`ind_type` 与 `report_type` 都表示报告期类型 Q1/Q2/Q3/Q4。

### `GET /v1/datasets/us_balancesheet/rows` — 美股资产负债表（us_balancesheet）
参数：`ts_code`(**必填**) / `period` / `ind_name`(中文 e.g. "总资产") / `report_type` / `start_date` / `end_date`
返回：`items[{ts_code, name, end_date, ind_name, ind_value, report_type}]`

### `GET /v1/datasets/us_cashflow/rows` — 美股现金流量表（us_cashflow）
参数：`ts_code`(**必填**) / `period` / `ind_name`(中文 e.g. "经营活动现金流") / `report_type` / `start_date` / `end_date`
返回：`items[{ts_code, name, end_date, ind_name, ind_value, report_type}]`

---

## 与 A 股 / 港股财务的对比

| 维度 | A 股（fina-statement） | 港股（hk-fina） | 美股（us-fina） |
|---|---|---|---|
| 表存储 | 宽表（一行 = 一报告期） | **长表**（一行 = 一指标） | **长表**（同港股） |
| `report_type` | 数字编码 | Q1/Q2/Q3/Q4 | Q1/Q2/Q3/Q4 |
| 指标筛选 | `fields=...` | `ind_name=营业额` | `ind_name="Net sales"`（**英文**） |
| 公司类型 | comp_type=1/2/3/4 | 不区分 | 不区分 |

美股 / 港股财务报表都是**指标行的集合**（长表），按 `ind_name` 精确匹配单项；要透视成宽表需客户端 pivot。

---

## 常见美股 ind_name（**中文**，Tushare 已翻译，需精确匹配）

实测样本（苹果 20240928 利润表）：
- 利润表：`营业收入` / `主营成本` / `营业成本` / `摊薄加权平均股数-普通股` / `非控股权益占全面收益总额` / `净利润` / `毛利润`
- 资产负债表：`总资产` / `总负债` / `股东权益` / `现金及现金等价物`
- 现金流量表：`经营活动现金流` / `投资活动现金流` / `筹资活动现金流` / `自由现金流`

不确定确切 ind_name 时，先**不传 ind_name** 取整张表，从 `items[*].ind_name` 看实际取值再做精确匹配。

---

## 步骤

1. 「单一指标」 → `ind_name=...`（注意美股是英文）。
2. 「整张表」 → 不传 `ind_name`，得到该期所有指标。
3. 「比 ROE / 毛利」 → `/indicator`（宽表，更适合横比）。
4. 「单期取数」 → `period=YYYYMMDD`（e.g. 20251231）+ `report_type=Q4`。
5. 「多期序列」 → `start_date` / `end_date`。
6. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 苹果 2024 财年 Q4（注意苹果财年 9 月底结束，period=20240928 才是真年报；20241231 是日历 Q4）
curl "http://localhost:8000/v1/datasets/us_fina_indicator/rows?ts_code=AAPL&period=20251231&report_type=Q4"

# 苹果 2024 净销售额
curl "http://localhost:8000/v1/datasets/us_income/rows?ts_code=AAPL&period=20251231&ind_name=Net%20sales"

# 苹果过去 4 个季度的 Operating cash flow
curl "http://localhost:8000/v1/datasets/us_cashflow/rows?ts_code=AAPL&start_date=20250101&end_date=20251231&ind_name=Operating%20cash%20flow"

# 英伟达资产负债表
curl "http://localhost:8000/v1/datasets/us_balancesheet/rows?ts_code=NVDA&period=20251231"
```

---

## 注意事项

- 美股**财年终止日**因公司而异：苹果是 9 月底（`period=20240928`/29 是 FY2024 年报），微软是 6 月底，谷歌 / 亚马逊 / 特斯拉是 12 月底。用 `period` 取数前最好先确认公司财年。
- 美股财报多用 GAAP，部分指标也提供 Non-GAAP（不在本 Tushare 接口里，需另查）。
