---
name: fin-data-fund-portfolio
description: >-
  查询公募基金持仓与场内基金技术因子。当用户问「某基金重仓哪些股票」「某只股票被哪些基金持有」
  「基金季度持仓」「场内基金量化因子」「基金技术指标」时使用。数据源：Tushare（持仓季度更新）。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fund-portfolio（基金持仓与因子）

基金持仓已改走开放库 `GET /v1/datasets/fund_portfolio/rows`。日期列是 `end_date`。`amount` 是整数字符串，市值和占比是小数字符串。基金因子仍走 fin-data。

## 何时使用

用户提到 **基金持仓 / 重仓股 / 季报持仓 / 基金技术因子 / 场内基金量化指标**，例如：
- 「易方达蓝筹精选 005827 最新一期重仓哪些股？」
- 「贵州茅台 600519 都被哪些公募基金持有？」
- 「2025 Q4 全市场基金持仓变化」
- 「沪深300ETF华夏 最近的技术面因子（开高低收 + 衍生指标）」

**不适用**：基金净值（用 `fin-data-fund-nav`）；销售保有规模（用 `fin-data-fund-sales`）。

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/fund_portfolio/rows` — 基金持仓（fund_portfolio，季度更新）
参数（`ts_code` / `ann_date` / `period` 至少一个）：
- `ts_code`(基金代码) / `symbol`(股票代码，反查) / `ann_date`(公告日) / `period`(季度末日 e.g. 20251231) / `start_date` / `end_date` / `limit`(≤10000)

返回：`items[{ts_code, ann_date, end_date, symbol, mkv(元), amount(股), stk_mkv_ratio(占股票市值比), stk_float_ratio, ...}]`

### `GET /v1/datasets/fund_factor_pro/rows` — 基金技术因子（fund_factor_pro）
参数：`ts_code`(场内) / `trade_date` / `start_date` / `end_date` / `limit`(≤8000)
返回：`items[{ts_code, trade_date, open, high, low, close, pre_close, ...及多个衍生因子}]`

### `GET /api/v1/composite/fund-overlap` — 多基金持仓穿透 / 重叠度
参数：`codes=001595,001302,014156,011609`（基金代码，逗号分隔）/ `period`（可选季度末日）/ `top_n`
返回：各基金重仓股交集、共同持仓权重、单股穿透暴露，用于回答"这些基金是不是抱团同一批股票"。
说明：以"_bfq"为后缀的字段表示不复权。

---

## 步骤

1. 看基金持仓：传 `ts_code` + `period`（指定季度）或 `start_date/end_date`。
2. 反查"哪些基金持有某股"：传 `symbol` + `period`。
3. 多基金组合查重：传多个 `codes` 调 `/api/v1/composite/fund-overlap`，优先看共同重仓与集中度。
4. 因子查询主要用于场内基金的量化跟踪：传 `ts_code` + 时间窗。
5. 持仓数据按季度更新，**没有日级数据**；用户问近期"今天/这周持仓"应明确告知"持仓季报，最新只有 ann_date 之前那期"。
6. 上游 503 直说"上游不可用"，**禁止编造数据**。
