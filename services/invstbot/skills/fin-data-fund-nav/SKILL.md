---
name: fin-data-fund-nav
description: >-
  查询公募基金净值与分红：单位净值、累计净值、资产净值、历史分红除息派息日。当用户问
  「某基金净值」「某天净值表现」「某基金分红记录」「除息日」「派息日」时使用。数据源：Tushare。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fund-nav（公募基金净值与分红）

基金净值已改走开放库 `GET /v1/datasets/fund_nav/rows`。日期列是 `nav_date`，不是 `trade_date`。`unit_nav` 和 `accum_nav` 是字符串。没有名为 `nav` 的字段。估算里的基金分红已改走 `fund_div`，`div_cash` 是小数字符串，`div_proc` 为「实施」才计入。技能里其余分红说明若没有对应代码路径，仍走 fin-data。

## 何时使用

用户提到 **基金净值 / 单位净值 / 累计净值 / 分红 / 除息 / 派息**，例如：
- 「易方达蓝筹精选 005827 最近一年净值走势」
- 「510330.SH 4 月以来的累计净值」
- 「2026-04-30 这天哪些基金更新了净值？」
- 「沪深300ETF华夏 历年分红记录」

**不适用**：基金列表/经理（用 `fin-data-fund-basic`）；ETF 行情（用 `fin-data-etf-quote`）。

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/fund_nav/rows` — 基金净值（fund_nav）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 基金代码，如 `005827.OF` / `510330.SH` |
| `nav_date` | string | ❌ | 净值日期，格式 YYYYMMDD |
| `market` | string | ❌ | E 场内 / O 场外 |
| `start_date` / `end_date` | string | ❌ | 净值日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限，≤10000 |
| `_constraint` | - | ✅ | `ts_code` 与 `nav_date` 必须二选一 |
返回：`items[{ts_code, ann_date, nav_date, unit_nav, accum_nav, accum_div, net_asset, total_netasset, ...}]`

### `GET /v1/datasets/fund_div/rows` — 基金分红（fund_div）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 基金代码 |
| `ann_date` | string | ❌ | 公告日，格式 YYYYMMDD |
| `ex_date` | string | ❌ | 除息日，格式 YYYYMMDD |
| `pay_date` | string | ❌ | 派息日，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `ts_code` / `ann_date` / `ex_date` / `pay_date` 至少给一个 |
返回：`items[{ts_code, ann_date, imp_anndate, base_date, div_proc, record_date, ex_date, pay_date, ...}]`

---

## 步骤

1. 单只基金的时序净值：传 `ts_code` + `start_date` + `end_date`。
2. 单日全市场净值快照：只传 `nav_date`。
3. 分红：通常按 `ts_code` 看历次记录；要看某日全市场则按 `ann_date`/`ex_date`/`pay_date`。
4. 缺必填参数会返回 400 + 明确错误，按提示补齐。上游 503 直说"上游不可用"，**禁止编造数据**。
