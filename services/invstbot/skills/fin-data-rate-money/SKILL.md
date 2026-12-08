---
name: fin-data-rate-money
description: >-
  查询货币市场利率：Shibor 及其报价行明细、Libor（USD/EUR/JPY/GBP/CHF）、Hibor、
  LPR 贷款基础利率、温州 / 广州民间借贷利率。当用户问「Shibor 隔夜多少」
  「美元 Libor 1 个月」「LPR 1 年期」「温州民间利率」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。
  **API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-rate-money（货币市场 + 民间借贷利率）

Shibor 和 LPR 已改走开放库 `shibor`、`shibor_lpr`。没有 `date` 查询参数，窗口用 `start` 和 `end`。利率是字符串。Shibor 报价、Libor、Hibor、温州和广州民间借贷仍走 fin-data。

## 何时使用

- 「今天 Shibor 隔夜 / 1 周 / 1 月 / 1 年期 多少？」
- 「农业银行报的 Shibor on / 1w 报价？」
- 「美元 Libor 1m 利率？日元 Libor？」
- 「Hibor 港元同业拆借？」
- 「LPR 当前 1 年 / 5 年期是多少？」
- 「温州 / 广州民间借贷综合利率？」

**不适用**：
- 国债收益率曲线 → `fin-data-rate-bond`
- 通胀（CPI/PPI）/ 货币供应（M0/M1/M2）→ 待 C4 宏观

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/shibor/rows` — Shibor 利率（shibor）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：`items[{date, on, 1w, 2w, 1m, 3m, 6m, 9m, 1y}]`

### `GET /v1/datasets/shibor_quote/rows` — Shibor 报价（shibor_quote）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `bank` | string | ❌ | 中文银行名，如 `农业银行` |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：18 家报价行的双边报价（_b 买价 / _a 卖价）

### `GET /v1/datasets/libor/rows` — Libor 利率（libor）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `curr_type` | string | ❌ | USD / EUR / JPY / GBP / CHF，默认 USD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：`items[{date, curr_type, on, 1w, 1m, 2m, 3m, 6m, 1y}]`

### `GET /v1/datasets/hibor/rows` — Hibor 利率（hibor）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
香港同业拆借。

### `GET /v1/datasets/shibor_lpr/rows` — LPR 贷款基础利率（**shibor_lpr**，注意非 lpr）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：`items[{date, 1y, 5y}]`

### `GET /v1/datasets/wz_index/rows` — 温州民间借贷利率（wz_index）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：温州指数综合利率 + 各期限分项。

### `GET /v1/datasets/gz_index/rows` — 广州民间借贷利率（gz_index）
| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `date` / `start_date` / `end_date` | string | ❌ | 日期或日期区间，格式 YYYYMMDD |
| `limit` | int | ❌ | 返回条数上限 |
| `_constraint` | - | ✅ | `date` / `start_date` / `end_date` 至少给一个 |
返回：广州民间借贷各期限利率。

---

## 步骤

1. 「Shibor 各期限」 → `/shibor?date=YYYYMMDD`，一次拿全期限。
2. 「报价行明细」 → `/shibor-quote?date=YYYYMMDD&bank=农业银行`。
3. 「Libor 非美元」 → `/libor?curr_type=JPY`。
4. 「LPR 历史走势」 → `/lpr?start_date=20240101&end_date=20260430`（每月调一次）。
5. 「民间利率监测」 → `/wenzhou` 或 `/guangzhou`。
6. 上游错误（503）按原文反馈，**禁止编造**。

---

## 关键概念辨析

| 利率 | 全称 | 用途 |
|---|---|---|
| Shibor | Shanghai Interbank Offered Rate | 上海同业拆借（境内 RMB）|
| Libor | London Interbank Offered Rate | 伦敦同业拆借（多币种），**已逐步淘汰**（2023 终止 USD）|
| Hibor | Hong Kong Interbank Offered Rate | 香港同业拆借（HKD）|
| LPR | Loan Prime Rate（贷款市场报价） | 替代基准贷款利率，每月 20 日发布 |
| 温州指数 | 民间金融综合指数 | 温州民间借贷参考 |

**注**：Libor 已基本停用，新合约用 SOFR（美元）/ €STR（欧元）等替代。Tushare 的 Libor 接口仅供历史回溯。

---

## 示例

```bash
# Shibor 4 月数据
curl "http://localhost:8000/v1/datasets/shibor/rows?start_date=20260401&end_date=20260430"

# 农业银行 Shibor 报价
curl "http://localhost:8000/v1/datasets/shibor_quote/rows?date=20260430&bank=农业银行"

# 美元 Libor 4 月
curl "http://localhost:8000/v1/datasets/libor/rows?start_date=20260401&end_date=20260430&curr_type=USD"

# LPR 最近一年
curl "http://localhost:8000/v1/datasets/shibor_lpr/rows?start_date=20250501&end_date=20260430"

# 温州民间借贷
curl "http://localhost:8000/v1/datasets/wz_index/rows?date=20260430"
```
