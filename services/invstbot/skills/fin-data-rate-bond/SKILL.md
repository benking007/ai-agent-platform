---
name: fin-data-rate-bond
description: >-
  查询国债收益率曲线：中国国债 + 美国国债 5 个系列（普通收益率 / 实际收益率 TIPS /
  长期利率 / 长期利率均值 / 短期国债）。当用户问「中国 10Y 国债收益率」「美国 10Y 国债」
  「中美利差」「TIPS 实际利率」时使用。**美国系列虽中文叫"国债"但实际是 US Treasury 数据**。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-rate-bond（国债收益率·中美）

中债收益率曲线点查已改走开放库 `yc_cb`。`curve_term` 不是查询参数，读出后按原值过滤，`yield` 保持字符串。美国国债曲线和组合看板仍走 fin-data。

## 何时使用

- 「中国 10Y 国债收益率？」
- 「中国国债收益率曲线（各期限）？」
- 「美国 10Y 国债收益率？」
- 「美国 TIPS（通胀保值）实际利率？」
- 「美国短期国债（T-Bill）利率？」
- 「中美 10Y 国债利差？」

**不适用**：
- Shibor / Libor / LPR → `fin-data-rate-money`
- 可转债（CB）行情 → 待 C3b 上线

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/yc_cb/rows` — 中国国债收益率曲线（yc_cb）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `ts_code` | string | ❌ | 曲线代码，默认 `1001.CB` = 中国国债收益率曲线 |
| `curve_type` | string | ❌ | 0 到期 / 1 即期 |
| `trade_date` / `start_date` / `end_date` | string | ❌ | 交易日或日期区间，格式 YYYYMMDD |
| `curve_term` | number | ❌ | 期限年数，如 10.0 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | 上述过滤参数至少给一个 |
返回：`items[{ts_code, trade_date, curve_type, curve_term, yield}]`

### `GET /v1/datasets/us_tycr/rows` — 美国国债收益率曲线（us_tycr）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影，如 `m1,y1,y10` |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：含各期限收益率列 `m1, m2, m3, m6, y1, y2, y3, y5, y7, y10, y20, y30`。

### `GET /v1/datasets/us_trycr/rows` — 美国国债**实际**收益率曲线（us_trycr，TIPS）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
TIPS = Treasury Inflation-Protected Securities（通胀保值债券）。
返回：扣除通胀预期后的实际收益率，主要期限 `y5, y7, y10, y20, y30`。

### `GET /v1/datasets/us_tltr/rows` — 美国国债长期利率（us_tltr）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回 LTC（Long-Term Composite，长期综合利率）。

### `GET /v1/datasets/us_trltr/rows` — 美国国债长期利率平均值（us_trltr）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影 |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回长期利率的滚动平均。

### `GET /v1/datasets/us_tbr/rows` — 美国短期国债利率（us_tbr，T-Bill）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `fields` | string | ❌ | 字段投影，如 `w4_bd,w13_bd,w52_ce` |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：各期限的折扣率（_bd Bid Discount）/ 投资收益率（_ce Coupon Equivalent）。

---

## 中国国债收益率曲线代码

| ts_code | 含义 |
|---|---|
| `1001.CB` | 中国国债收益率曲线（默认） |
| `1002.CB` | 国开债收益率 |
| `1003.CB` | 农发债收益率 |
| `1004.CB` | 进出口债收益率 |
| `1005.CB` | 信用债 AAA 等级（不同评级有不同曲线）|

`curve_type=0` 到期收益率（最常用）/ `curve_type=1` 即期收益率（零息曲线）。

---

## 步骤

1. **中国 10Y** → `/yc-cb?ts_code=1001.CB&trade_date=YYYYMMDD&curve_term=10.0`
2. **美国 10Y** → `/us-tycr?date=YYYYMMDD&fields=y10`
3. **中美利差** → 同日同时查 `/yc-cb`（中国）和 `/us-tycr`（美国），减法。
4. **TIPS 实际利率** → `/us-trycr`，反映扣除通胀后的真实回报。
5. **国债期限结构** → `/yc-cb` 取 `curve_term` 1/3/5/7/10/20/30Y，画 yield curve。
6. 上游错误（503）按原文反馈，**禁止编造**。

---

## 中美国债关键差异

| 维度 | 中国（yc_cb）| 美国（us_*）|
|---|---|---|
| 数据源 | 中债登 | 美国财政部（Treasury）|
| 长表 vs 宽表 | 长表（每行一个期限）| 宽表（每行一天，列含 m1/y1/y10 等）|
| 期限取值 | `curve_term` 浮点（10.0）| `fields` 字段名（`y10`）|
| 涵盖范围 | 国债 / 国开 / 信用债（多曲线）| 仅 US Treasury |
| 实际收益率 | 不直接提供 | `us_trycr`（TIPS）|

---

## 示例

```bash
# 中国 10Y 国债 4 月走势
curl "http://localhost:8000/v1/datasets/yc_cb/rows?ts_code=1001.CB&start_date=20260401&end_date=20260430&curve_term=10.0&curve_type=0"

# 美国 10Y 国债 4 月
curl "http://localhost:8000/v1/datasets/us_tycr/rows?start_date=20260401&end_date=20260430&fields=y10"

# 美国 TIPS 5Y/10Y/30Y
curl "http://localhost:8000/v1/datasets/us_trycr/rows?date=20260430&fields=y5,y10,y30"

# 美国 4 周 / 52 周短期国债
curl "http://localhost:8000/v1/datasets/us_tbr/rows?date=20260430&fields=w4_bd,w52_ce"

# 美国长期综合利率
curl "http://localhost:8000/v1/datasets/us_tltr/rows?date=20260430"
```
