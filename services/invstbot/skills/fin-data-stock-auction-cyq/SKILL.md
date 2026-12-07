---
name: fin-data-stock-auction-cyq
description: >-
  查询 A 股集合竞价（开盘 / 收盘）和筹码数据（筹码分布、筹码及胜率）。
  当用户问「茅台开盘竞价多少手」「收盘竞价价格」「筹码集中度」「股民胜率」
  「平均成本」时使用。数据源：Tushare HTTP（集合竞价需股票分钟权限，
  筹码 ts_code 必填）。需本机 fin-data 服务已启动。**API 根地址**：默认
  http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-stock-auction-cyq（A 股·集合竞价 / 筹码）

筹码分布和筹码胜率已改走开放库 `cyq_chips`、`cyq_perf`。`price`、`percent`、成本分位和 `winner_rate` 是小数字符串，必须带代码。开盘和收盘集合竞价的样本没有技能里的 `close_pre`、`q_change`、`q_amount`，这两条仍走 fin-data。

## 何时使用

- 「茅台 20260430 开盘集合竞价的成交量？」
- 「最后 3 分钟收盘竞价的价格？」
- 「平安银行的筹码分布（不同价位的持仓占比）？」
- 「这只股票的筹码胜率 / 平均成本 / 集中度（90%）？」

**不适用**：
- 估值 / 换手 → `fin-data-stock-daily-basic`
- 涨跌停 / 连板 → `fin-data-stock-limit`
- 技术因子（MACD/KDJ） → `fin-data-stock-factor`

---

## API（Base 默认 http://localhost:8000）

### `GET /v1/datasets/stk_auction_o/rows` — 开盘集合竞价（stk_auction_o）
参数（**至少一个**）：`ts_code` / `trade_date` / `start_date` / `end_date`
返回：`items[{ts_code, trade_date, open, vol, amount, close_pre, q_change, q_amount, ...}]`
权限：需股票分钟权限。

### `GET /v1/datasets/stk_auction_c/rows` — 收盘集合竞价（stk_auction_c）
参数同上。最后 3 分钟（14:57–15:00）的集合竞价数据。

### `GET /v1/datasets/cyq_chips/rows` — 每日筹码分布（cyq_chips，**ts_code 必填**）
参数：`ts_code`(必填) / `trade_date` / `start_date` / `end_date`
返回：每个价位的筹码占比，`items[{ts_code, trade_date, price, percent}]`

### `GET /v1/datasets/cyq_perf/rows` — 每日筹码及胜率（cyq_perf，**ts_code 必填**）
参数：`ts_code`(必填) / `trade_date` / `start_date` / `end_date`
返回：`items[{ts_code, trade_date, his_low, his_high, cost_5pct, cost_15pct, cost_50pct, cost_85pct, cost_95pct, weight_avg, winner_rate}]`
- `winner_rate`：股民胜率（持仓盈利占比）
- `weight_avg`：加权平均成本
- `cost_5pct/95pct`：5%/95% 成本分位（集中度参考）

---

## 步骤

1. 「集合竞价」 → 区分开盘 (`/auction/open`) / 收盘 (`/auction/close`)。
2. 「筹码分布详情」（多价位）→ `/cyq/chips`。
3. 「筹码统计 / 胜率 / 平均成本」（汇总）→ `/cyq/perf`。
4. **筹码端点的 ts_code 必填**（缺失返回 422）；集合竞价至少给一个过滤条件（缺失返回 400）。
5. 上游错误（503）按原文反馈，**禁止编造**。

---

## 示例

```bash
# 茅台 20260430 开盘竞价
curl "http://localhost:8000/v1/datasets/stk_auction_o/rows?ts_code=600519.SH&trade_date=20260430"

# 收盘竞价（单日全市场）
curl "http://localhost:8000/v1/datasets/stk_auction_c/rows?trade_date=20260430"

# 茅台某日筹码分布
curl "http://localhost:8000/v1/datasets/cyq_chips/rows?ts_code=600519.SH&trade_date=20260430"

# 茅台过去一个月的胜率走势
curl "http://localhost:8000/v1/datasets/cyq_perf/rows?ts_code=600519.SH&start_date=20260401&end_date=20260430"
```
