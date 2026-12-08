---
name: fin-data-fut
description: >-
  查询国内期货全套数据：合约信息、日线 / 周月线、涨跌停价、主力与连续合约映射、
  仓单日报、每日持仓排名、每日结算参数、品种交易周报。当用户问「沪铜主力今天多少」
  「螺纹钢仓单」「期货持仓 top10」「保证金 / 结算参数」「鸡蛋周报」时使用。
  数据源：Tushare HTTP。需本机 fin-data 服务已启动。**API 根地址**：默认
  http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fut（国内期货）

合约、日线、涨跌停价、主力映射、仓单、持仓排名和结算参数已改走开放库。日线没有名为 `change` 的列，样本是 `change1`、`change2`。持仓的代码参数对得上 `symbol`（如 `IF2612`）。仓单的品种简码不能当 `code`，按行字段 `symbol` 过滤。没有 `fut_type` 列，周月线和品种周报仍走 fin-data。周报的 `YYYYWW` 不是开放库接受的日期。

## 何时使用

- 「沪铜 2606 合约今天收盘多少？」
- 「螺纹钢主力合约最近一个月走势？」
- 「沪铜涨跌停价多少？」
- 「主力合约现在指向哪个具体合约？」（连续合约映射）
- 「上期所沪铜仓单今天变动？」
- 「沪铜 2606 多空持仓 top10？」
- 「期货保证金率 / 结算参数？」
- 「黑色系商品本周交易周报？」

**不适用**：
- 期权 → `fin-data-opt`
- 南华期货指数 → `fin-data-index-quote` 的 `/quote/daily?ts_code=NH0100.NH`
- 黄金 / 白银现货 → `fin-data-spot-gold` 或 `fin-data-precious-metals`

---

## 交易所代码

| 代码 | 全称 | 主营品种 |
|---|---|---|
| `SHFE` | 上海期货交易所 | 沪铜 / 沪铝 / 沪锌 / 黄金 / 白银 / 螺纹钢 / 燃油 / 沥青 / 橡胶 |
| `INE` | 上海国际能源交易中心 | 原油 / 低硫燃油 / 20 号胶 / 国际铜 |
| `DCE` | 大连商品交易所 | 豆粕 / 豆油 / 玉米 / 铁矿 / 焦煤 / 焦炭 / PVC / 鸡蛋 |
| `CZCE` | 郑州商品交易所 | 棉花 / 白糖 / PTA / 苹果 / 红枣 / 甲醇 / 玻璃 |
| `CFFEX` | 中国金融期货交易所 | IF / IH / IC / IM 股指 / TS / TF / T / TL 国债 |
| `GFEX` | 广州期货交易所 | 工业硅 / 碳酸锂 |

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/fut_basic/rows` — 合约信息（fut_basic）
参数：`exchange`(**必填**) / `fut_type`(1 普通 / 2 主力与连续) / `fut_code`(标准品种 e.g. CU) / `list_date` / `fields`
返回：`items[{ts_code, symbol, exchange, name, fut_code, multiplier, trade_unit, list_date, delist_date, ...}]`

### `GET /v1/datasets/fut_daily/rows` — 期货日线（fut_daily）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date` / `exchange`
返回：`items[{ts_code, trade_date, pre_close, open, high, low, close, settle, vol, amount, oi(持仓量), oi_chg, ...}]`

### `GET /v1/datasets/fut_weekly_monthly/rows` — 周/月线（fut_weekly_monthly）
参数：`freq`(**必填** week/month) + ts_code/日期等

### `GET /v1/datasets/ft_limit/rows` — 涨跌停价（**ft_limit**，注意非 fut_limit）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date` / `cont`(品种 e.g. CU) / `exchange`

### `GET /v1/datasets/fut_mapping/rows` — 主力与连续合约映射（fut_mapping）
连续合约（如 `CUL.SHF`）→ 当前指向的具体合约。

### `GET /v1/datasets/fut_wsr/rows` — 仓单日报（fut_wsr）
参数（**至少一个**）：`trade_date` / `symbol`(产品代码) / `start_date` / `end_date` / `exchange`

### `GET /v1/datasets/fut_holding/rows` — 每日持仓排名（fut_holding）
参数（**trade_date / symbol 至少一个**）+ start/end/exchange
返回 top 持仓席位。

### `GET /v1/datasets/fut_settle/rows` — 每日结算参数（fut_settle）
参数（**trade_date / ts_code 至少一个**）+ start/end/exchange
返回结算价、保证金率、手续费率等。

### `GET /v1/datasets/fut_weekly_detail/rows` — 主要品种交易周报（fut_weekly_detail）
**特殊参数：用 `week` / `start_week` / `end_week` 而非 trade_date**，格式 YYYY**WW**（e.g. `202618`）。
参数（**至少一个**）：`week` / `prd`(品种逗号分隔) / `start_week` / `end_week` / `fields`

---

## 步骤

1. 「找合约」 → `/basic?exchange=SHFE&fut_code=CU`。
2. 「主力合约」 → `/mapping?ts_code=CUL.SHF&trade_date=YYYYMMDD`，得到当日指向的具体合约。
3. 「日线 / 周月」 → `/daily` 或 `/weekly-monthly?freq=week`。
4. 「持仓** top**」 → `/holding?trade_date=YYYYMMDD&symbol=CU2606`。
5. 「保证金 / 结算价」 → `/settle?ts_code=...`。
6. 「品种周报」 → `/weekly-detail?week=YYYYWW&prd=CU,AL`（注意周编号格式）。
7. 上游错误（503）按原文反馈，**禁止编造**。

---

## 合约代码格式

- **具体合约**：`CU2606.SHF`（沪铜 2026 年 6 月）/ `IF2606.CFX`（IF 股指 2606）/ `M2609.DCE`（豆粕 2609）
- **主力连续**：`CUL.SHF`（沪铜主力，自动映射到当前主力合约）
- **品种代码**：`CU` / `IF` / `M` / `RB`（螺纹钢）/ `JM`（焦煤）

---

## 示例

```bash
# 上期所沪铜全部合约
curl "http://localhost:8000/v1/datasets/fut_basic/rows?exchange=SHFE&fut_code=CU"

# 沪铜 2606 4 月日线
curl "http://localhost:8000/v1/datasets/fut_daily/rows?ts_code=CU2606.SHF&start_date=20260401&end_date=20260430"

# 沪铜涨跌停价
curl "http://localhost:8000/v1/datasets/ft_limit/rows?ts_code=CU2606.SHF&trade_date=20260430"

# 主力合约映射（沪铜）
curl "http://localhost:8000/v1/datasets/fut_mapping/rows?ts_code=CUL.SHF&trade_date=20260430"

# 沪铜 2606 持仓 top
curl "http://localhost:8000/v1/datasets/fut_holding/rows?trade_date=20260430&symbol=CU2606"

# 沪铜 2606 结算参数
curl "http://localhost:8000/v1/datasets/fut_settle/rows?ts_code=CU2606.SHF&trade_date=20260430"

# 2026 第 18 周 铜+铝 周报
curl "http://localhost:8000/v1/datasets/fut_weekly_detail/rows?week=202618&prd=CU,AL"
```
