---
name: fin-data-opt
description: >-
  查询期权数据：合约信息（行权价 / 到期日 / 看涨看跌）+ 日线 + 分钟线
  （1/5/15/30/60min）。覆盖上交所 / 深交所 ETF 期权 + 中金所 IF/IH/IC 期权 +
  上期所 / 大商所 / 郑商所 / 广期所商品期权。当用户问「50ETF 4 月看涨期权」
  「沪铜期权 IV」「期权日线 / 分钟」时使用。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-opt（期权）

期权合约信息已改走开放库 `opt_basic`。`exchange`、`call_put` 是行字段，不是查询参数。日线和分钟没有拿到带这些字段的样本：无代码的日线查询超时，指定合约返回 0 行，分钟的 `freq` 会 422。这两条仍走 fin-data。

## 何时使用

- 「50ETF 期权 4 月 3.0 行权价的看涨合约代码？」
- 「上证 50 ETF 期权某合约的日线？」
- 「沪铜 2606 看涨期权（OPP2606C75000.SHF）当日成交？」
- 「期权 5 分钟线（IV / Delta 不在内，需另算）」

**不适用**：
- 期货标的 → `fin-data-fut`
- 期权希腊值（Delta/Gamma/Vega）→ Tushare 此组接口不直接提供，需用日线 + 模型自算

---

## 交易所与产品

| 交易所 | 期权类型 | 标的示例 |
|---|---|---|
| `SSE` | 股票 / ETF 期权 | 50ETF / 沪深300ETF / 科创50ETF / 红利低波ETF |
| `SZSE` | ETF 期权 | 创业板 ETF / 沪深300ETF / 中证500ETF / 中证1000ETF |
| `CFFEX` | 股指期权 | 沪深300（IO）/ 上证50（HO）/ 中证1000（MO） |
| `SHFE` | 商品期权 | 沪铜 / 黄金 / 白银 / 螺纹钢 / 燃油 |
| `INE` | 能源期权 | 原油 |
| `DCE` | 商品期权 | 豆粕 / 玉米 / 棕榈油 / 铁矿 / 焦煤 / 鸡蛋 |
| `CZCE` | 商品期权 | 棉花 / 白糖 / PTA / 苹果 / 甲醇 |
| `GFEX` | 商品期权 | 工业硅 / 碳酸锂 |

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/opt_basic/rows` — 期权合约信息（opt_basic）
参数（全可选）：`ts_code` / `list_date` / `opt_code`(标准合约名 e.g. OPP2207.DCE 棕榈油 2207) / `call_put`(C 看涨 / P 看跌) / `exchange`
返回：`items[{ts_code, name, exercise_type, call_put, exercise_price, s_month, maturity_date, list_date, delist_date, list_price, ...}]`

### `GET /v1/datasets/opt_daily/rows` — 期权日线（opt_daily）
参数（**ts_code 与 trade_date 至少一个**）+ start/end/exchange
返回：`items[{ts_code, trade_date, exchange, pre_settle, pre_close, open, high, low, close, settle, vol, amount, oi(持仓量)}]`

### `GET /api/v1/findata/opt/mins` — 期权分钟（opt_mins）
参数：`ts_code`(**必填**) / `freq`(**必填** 1min/5min/15min/30min/60min) + start_date / end_date
**注意：日期格式带空格 + 冒号** `"2026-04-30 09:30:00"`（与 hk_mins 同）。
返回：`items[{ts_code, trade_time, open, high, low, close, vol, amount, oi}]`

---

## 步骤

1. 「找合约」 → `/basic?exchange=SSE&call_put=C&opt_code=OP510050`（50ETF 看涨）。
2. 「按到期日筛」 → `/basic` 后客户端按 `maturity_date` 过滤。
3. 「日线」 → `/daily?ts_code=...`。
4. 「分钟」 → `/mins?ts_code=...&freq=5min`，注意 datetime 格式带空格冒号。
5. **希腊值不在本接口**：需自算（Black-Scholes / Heston），参考 `pre_close` + `exercise_price` + 隐含波动率。
6. 上游错误（503）按原文反馈，**禁止编造**。

---

## 期权代码格式

- **ETF 期权**：`10007976.SH`（数字 + 交易所，无具体含义编码）
- **股指期权**：`IO2606C4000.CFX`（IO 沪深300 / 2606 / C 看涨 / 4000 行权价）
- **商品期权**：`CU2606C75000.SHF`（沪铜 2606 看涨 75000）
- **`opt_code` 是标准合约**：`OPP2207.DCE`（DCE 棕榈油 2207 系列），用于 `opt_basic` 的批量查询

---

## 示例

```bash
# 50ETF 看涨期权全部合约
curl "http://localhost:8000/v1/datasets/opt_basic/rows?exchange=SSE&call_put=C&limit=100"

# 沪深300 股指期权 4 月到期合约
curl "http://localhost:8000/v1/datasets/opt_basic/rows?exchange=CFFEX&list_date=20260101"

# 单合约日线
curl "http://localhost:8000/v1/datasets/opt_daily/rows?ts_code=10007976.SH&start_date=20260401&end_date=20260430"

# 单合约 5 分钟线
curl "http://localhost:8000/api/v1/findata/opt/mins?ts_code=10007976.SH&freq=5min&start_date=2026-04-30%2009:30:00&end_date=2026-04-30%2015:00:00"
```
