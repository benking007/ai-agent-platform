---
name: fin-data-macro
description: >-
  查询中国宏观经济数据：GDP（季度）、社融增量（月度）、货币供应量 M0/M1/M2（月度）、
  PMI 采购经理指数（月度）。当用户问「最新 GDP 同比」「社融数据」「M2 增速」
  「PMI 是否在荣枯线」「月度宏观数据」时使用。**注意：CPI / PPI Tushare 此组接口
  暂未单独提供**。数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-macro（中国宏观经济）

采购经理指数、GDP、货币供应量和社融增量已改走开放库 `cn_pmi`、`cn_gdp`、`cn_m`、`sf_month`。CPI、PPI 的原始路径 `raw/cn_cpi`、`raw/cn_ppi` 也已改走开放库。没有 `month`、`quarter` 查询参数，窗口用 `start` 和 `end`。金额是字符串。`sf_month` 只有 `month`、`inc_month`、`inc_cumval`、`stk_endval`，没有贷款和债券分项。

## 何时使用

- 「最新一季 GDP 总量 / 同比？」
- 「2026 年 4 月社融增量？社融存量同比？」
- 「最新 M0 / M1 / M2 余额 + 同比？」
- 「PMI 制造业 / 非制造业最新值？是否在 50 荣枯线之上？」
- 「过去一年 PMI 走势？」

**不适用**：
- 利率数据 → `fin-data-rate-money` 或 `fin-data-rate-bond`
- 行业景气度 → `fin-data-index-sector`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/cn_gdp/rows` — 国内生产总值（cn_gdp，**季度**）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `q` | string | ❌ | 季度，如 `2025Q4` |
| `start_q` / `end_q` | string | ❌ | 季度区间，如 `2024Q1` |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `q` / `start_q` / `end_q` 至少给一个 |
返回：`items[{quarter, gdp(亿元), gdp_yoy(同比%), pi(第一产业), pi_yoy, si(第二产业), si_yoy, ti(第三产业), ti_yoy}]`
**注意**：用季度参数 `q`（YYYYQ_）而非月度 `m`。

### `GET /v1/datasets/sf_month/rows` — 社融增量（**sf_month**，月度）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `m` | string | ❌ | 月份 YYYYMM，多个用逗号分隔 |
| `start_m` / `end_m` | string | ❌ | 月份区间，格式 YYYYMM |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `m` / `start_m` / `end_m` 至少给一个 |
返回：`items[{month, inc_month(当月新增), inc_cumval(累计), ...}]`
社融分项含：人民币贷款、外币贷款、委托贷款、信托贷款、未贴现承兑汇票、企业债券、政府债券、股票融资 等。
**注意**：接口名是 `sf_month`，**不是 cn_sf**。

### `GET /v1/datasets/cn_m/rows` — 货币供应量（cn_m，月度）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `m` | string | ❌ | 月份 YYYYMM，多个用逗号分隔 |
| `start_m` / `end_m` | string | ❌ | 月份区间，格式 YYYYMM |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `m` / `start_m` / `end_m` 至少给一个 |
返回：`items[{month, m0(亿元), m0_yoy, m0_mom, m1, m1_yoy, m1_mom, m2, m2_yoy, m2_mom}]`

### `GET /v1/datasets/cn_pmi/rows` — PMI 采购经理指数（cn_pmi，月度）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `m` | string | ❌ | 月份 YYYYMM，多个用逗号分隔 |
| `start_m` / `end_m` | string | ❌ | 月份区间，格式 YYYYMM |
| `fields` | string | ❌ | 字段投影，逗号分隔 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `m` / `start_m` / `end_m` 至少给一个 |
返回：请求 `fields` 用小写列名。默认投影 `month,pmi020101,pmi020301,pmi020202`。
响应里可能同时带大写别名（`MONTH` / `PMI020101` 等），读数时两种都认；发给上游的 fields 必须是小写。

主要 PMI 字段（上游字段名，不是旧文档里的 `pmi010000`）：
- `pmi020101`：制造业 PMI 综合指数（旧名 `pmi010000` 会改写成这一列）
- `pmi020301`：制造业生产指数（旧名 `pmi010400` 会改写成这一列）
- `pmi020202`：制造业新订单
- `month`：月份 YYYYMM

PMI > 50 表示**扩张**，< 50 表示**收缩**。

---

## 步骤

1. 「GDP 最新」 → `/gdp?q=2025Q4`，看 `gdp_yoy`。
2. 「GDP 走势」 → `/gdp?start_q=2024Q1&end_q=2025Q4`。
3. 「社融」 → `/sf?m=202604`，看 `inc_month` 当月新增。
4. 「M2」 → `/m?m=202604&fields=month,m0,m1,m2,m2_yoy`。
5. 「PMI 综合」 → `/pmi?m=202604&fields=month,pmi020101,pmi020301,pmi020202`。
6. 「年度走势」 → `/pmi?start_m=202601&end_m=202612`。
7. 上游错误（503）按原文反馈，**禁止编造**。

---

## 时间粒度速查

| 端点 | 粒度 | 参数名 | 示例 |
|---|---|---|---|
| `/gdp` | **季度** | `q` / `start_q` / `end_q` | `2025Q4` |
| `/sf` | 月度 | `m` / `start_m` / `end_m` | `202604` |
| `/m` | 月度 | 同上 | `202604` |
| `/pmi` | 月度 | 同上 | `202604` |

---

## 示例

```bash
# 2025 全年 GDP（4 季）
curl "http://localhost:8000/v1/datasets/cn_gdp/rows?start_q=2025Q1&end_q=2025Q4"

# 4 月社融
curl "http://localhost:8000/v1/datasets/sf_month/rows?m=202604"

# 4 月 M2
curl "http://localhost:8000/v1/datasets/cn_m/rows?m=202604&fields=month,m0,m1,m2,m2_yoy"

# 4 月 PMI 主项
curl "http://localhost:8000/v1/datasets/cn_pmi/rows?m=202604&fields=month,pmi020101,pmi020301,pmi020202"

# 2026 全年 PMI 走势（按月）
curl "http://localhost:8000/v1/datasets/cn_pmi/rows?start_m=202601&end_m=202612"
```

---

## 关于 CPI / PPI

CPI 走 `GET /v1/datasets/cn_cpi/rows`，PPI 走 `GET /v1/datasets/cn_ppi/rows`。月份窗口用 `start_m` / `end_m`。CPI 列是 `month`、`nt_val`、`nt_yoy`、`nt_mom`、`town_*`、`cnt_*`。PPI 列是 `month`、`ppi_yoy`、`ppi_mom`、`ppi_accu` 以及生产资料和生活资料分项。这些数是字符串。
