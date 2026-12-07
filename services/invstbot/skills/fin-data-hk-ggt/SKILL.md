---
name: fin-data-hk-ggt
description: >-
  查询港股通（南向）数据：港股通十大成交股、每日 / 每月成交统计。当用户问
  「南向资金净买」「港股通持仓 top10」「港股通月度数据」时使用。数据源：Tushare HTTP。
  需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，
  可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-hk-ggt（港股通·南向资金）

## 何时使用

- 「20260430 南向资金净买入排行（港股通十大）？」
- 「腾讯被南向持有趋势？」
- 「港股通每日总成交量 / 净流入？」
- 「港股通每月成交统计（YYYYMM）？」

**不适用**：
- 北向资金（沪深股通） → `fin-data-flow-hsgt`
- 南向持股**明细** → `fin-data-flow-hsgt` 的 `/hsgt/hold?exchange=HK`
- 港股本身行情 → `fin-data-hk-quote`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/hsgt_top10/rows` — 港股通十大成交股（ggt_top10）
参数（**ts_code 与 trade_date 二选一**）：`ts_code` / `trade_date` / `start_date` / `end_date` / `market_type`(2 港股通沪 / 4 港股通深)
返回：`items[{ts_code, trade_date, name, rank, amount, net_amount, buy, sell, market_type}]`

### `GET /api/v1/findata/hk/ggt/daily` — 港股通每日成交统计（ggt_daily）
参数（**至少一个**）：`trade_date` / `start_date` / `end_date`
返回：`items[{trade_date, buy_amount, sell_amount, net_amount, ...}]`

### `GET /api/v1/findata/hk/ggt/monthly` — 港股通每月成交统计（ggt_monthly）
参数（**至少一个**，**注意是 YYYYMM 格式 + 参数名是 month**）：`month`(单月或多月逗号) / `start_month` / `end_month`
返回：`items[{month, total_amount, buy_amount, sell_amount, ...}]`

---

## 与北向 / 南向相关接口对比

| 用途 | 端点 | skill |
|---|---|---|
| 港股通南向 top10 / 每日 / 每月 | `/hk/ggt/...` | 本 skill |
| 港股通南向**个股持仓**（hk_hold + exchange=HK） | `/flow/hsgt/hold` | `fin-data-flow-hsgt` |
| 沪深股通北向 top10 / 持仓 | `/flow/hsgt/...` | `fin-data-flow-hsgt` |
| 沪深港通**标的列表** | `/flow/hsgt/list` | `fin-data-flow-hsgt` |

**记忆法**：
- ggt_* = 「港股通」（南向）
- hsgt_* = 「沪深股通」（北向）
- hk_hold（含 exchange=HK）= 港股通**持股明细**

---

## 步骤

1. 「南向 top10」 → `/ggt/top10?trade_date=YYYYMMDD&market_type=2`（港股通沪市）。
2. 「港股通日数据」 → `/ggt/daily?start_date=...&end_date=...`。
3. 「港股通月数据」 → `/ggt/monthly?start_month=YYYYMM&end_month=YYYYMM`（**注意 month 不是 trade_date**）。
4. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 20260430 港股通(沪) top10
curl "http://localhost:8000/v1/datasets/hsgt_top10/rows?trade_date=20260430&market_type=2"

# 腾讯港股通成交历史
curl "http://localhost:8000/v1/datasets/hsgt_top10/rows?ts_code=00700.HK&start_date=20260401&end_date=20260430"

# 4 月每日港股通净流入
curl "http://localhost:8000/api/v1/findata/hk/ggt/daily?start_date=20260401&end_date=20260430"

# 2025 全年港股通月度
curl "http://localhost:8000/api/v1/findata/hk/ggt/monthly?start_month=202501&end_month=202512"
```
