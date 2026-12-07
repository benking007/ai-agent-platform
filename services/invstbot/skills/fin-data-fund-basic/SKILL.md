---
name: fin-data-fund-basic
description: >-
  查询公募基金基础信息：基金列表、管理公司、基金经理、份额变化。当用户问「场内/场外
  公募基金有哪些」「某基金谁在管」「张坤管哪些基金」「某基金份额变化」「基金公司
  在哪个城市」时使用。数据源：Tushare（与 ttfund-* 天天基金互补）。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fund-basic（公募基金基础数据）

基金列表的精确代码和全量游标已改走开放库 `GET /v1/datasets/fund_basic/rows`。没有 `market` 或 `source` 查询参数。`market=E` 表示场内，只能在拉全表后本地过滤。

## 何时使用

用户提到 **公募基金 / 基金列表 / 基金公司 / 基金经理 / 基金份额**，例如：
- 「场内股票型公募基金都有哪些？」
- 「易方达旗下都有哪些基金？」
- 「张坤现在管哪几只基金？」
- 「华夏基金管理有限公司在哪？法人是谁？」
- 「510330.SH 最近一段时间份额怎么变？」

**不适用**：净值（用 `fin-data-fund-nav`）、持仓/因子（用 `fin-data-fund-portfolio`）、销售保有规模（用 `fin-data-fund-sales`）、ETF 相关（用 `fin-data-etf-*`）。

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/fund_basic/rows` — 基金列表（fund_basic）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 基金代码 |
| `market` | string | ❌ | E 场内 / O 场外，默认 E |
| `status` | string | ❌ | D 摘牌 / I 发行 / L 上市 |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限，≤15000 |
返回：`items[{ts_code, name, management, custodian, fund_type, found_date, due_date, list_date, ...}]`

### `GET /v1/datasets/fund_company/rows` — 基金管理公司（fund_company）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{name, shortname, short_enname, province, city, address, phone, office, website, chairman, ...}]`

### `GET /v1/datasets/fund_manager/rows` — 基金经理简历（fund_manager）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 基金代码，可逗号分隔多只 |
| `ann_date` | string | ❌ | 公告日，格式 YYYYMMDD |
| `name` | string | ❌ | 基金经理姓名 |
| `offset` / `page_limit` | int | ❌ | Tushare 端分页 |
| `limit` | int | ❌ | 返回条数上限 |
返回：`items[{ts_code, ann_date, name, gender, birth_year, edu, nationality, begin_date, ...}]`

### `GET /v1/datasets/fund_share/rows` — 基金份额（fund_share）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 基金代码 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `market` | string | ❌ | SH / SZ |
| `limit` | int | ❌ | 返回条数上限，≤2000 |
返回：`items[{ts_code, trade_date, fd_share(万份), fund_type, market}]`

---

## 步骤

1. 解析问的是「列表」「公司信息」「经理」还是「份额」→ 选端点。
2. 用户给名称（如「华夏基金」「张坤」）则先用 `/company` 或 `/manager?name=` 反查。
3. 摘要返回结果；上游 503/限频按原文返回，**禁止编造数据**。
