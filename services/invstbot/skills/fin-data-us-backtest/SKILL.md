---
name: fin-data-us-backtest
description: 美股牛熊回测——基于200日均线+52周回撤阈值的牛熊判定引擎，支持历史回测与当前周期定位。当用户问「美股牛熊」「AAPL回测」「标普处于什么市」「美股仓位」时使用。
always: false
metadata:
  agim:
    requires:
      bins: []
      env: []
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-us-backtest

美股牛熊三态分类（BULL/BEAR/RANGE）+ 动态仓位回测。基于 200 日均线（SMA200）和 52 周（≈252 交易日）滚动回撤阈值，对任意美股逐日判定市场状态，并用该信号做历史策略回测。

## 何时使用

- "美股现在什么市？"
- "AAPL 过去 5 年牛熊回测"
- "标普 500 牛熊周期"
- "NVDA 处于什么阶段？"
- "用牛熊策略跑一次 AAPL 回测"
- "SPY 最近是牛市还是熊市？"

## 数据来源

**主源**：data_mirror → Tushare `us_daily`（美股票日线，首次查询触发 read-through 缓存）  
**备用源**：当 Tushare 返回 < 200 天数据时（不足以计算 MA200），自动 fallback 到 Yahoo Finance 下载 5 年日线（/tmp/{symbol}_5y_daily.json），无外部 API Key 依赖。

只取 `close` / `trade_date`，不涉及复权。已在 AAPL / SPY 上用 1255 天真实数据验证通过。

## API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/v1/us-backtest/regime` | GET | 牛熊阶段划分（逐日标签 + 周期分段） |
| `/api/v1/us-backtest/run` | GET | 完整回测（动态仓位 vs buy-and-hold） |
| `/api/v1/us-backtest/summary` | GET | 当前周期快览（最近数据分布 + 当前 regime） |

### /regime

```
GET /api/v1/us-backtest/regime?symbol=AAPL&start_date=20200101&end_date=20251231
```

返回 `regime_periods`（连续段合并，含起止日/涨跌幅/天数）、`summary`（BULL/BEAR/RANGE 天数占比、当前 regime）、`_meta`（数据源/行数/区间）。

### /run

```
GET /api/v1/us-backtest/run?symbol=AAPL&start_date=20210726&end_date=20260724&initial_capital=100000&bull_weight=1.0&bear_weight=0.3&range_weight=0.6
```

返回 `total_return`、`annual_return`、`max_drawdown`、`sharpe`，以及 `vs_buyhold`（含 `buyhold_return`、`buyhold_maxdd`、`excess_return`）。

### /summary

```
GET /api/v1/us-backtest/summary?symbol=SPY
```

返回 `current_regime`、`current_period`、`bull_pct`/`bear_pct`/`range_pct`、`periods_total`。

## 判定逻辑

逐日计算 SMA200（不足 200 天用可用数据）和 52 周（252 日）滚动窗口内的最高收盘价 → 回撤 = (当前价 - 滚动峰值) / 滚动峰值。

| 条件 | 标签 |
|------|------|
| 收盘价 ≥ SMA200 **且** 52周回撤 < 20% | **BULL** |
| 收盘价 < SMA200 **且** 52周回撤 > 20% | **BEAR** |
| 其余情况 | **RANGE** |

连续同标签合并为周期段；单日孤立噪音（邻居相同而自身不同）做平滑修正。

**已验证结果（5 年，2021-07 ~ 2026-07）**：

| 标的 | BULL | BEAR | RANGE | 当前 | 策略收益 vs 买入持有 |
|------|------|------|-------|------|---------------------|
| AAPL | 69.1% | 13.2% | 17.7% | BULL | +208.8% vs +123.5% |
| SPY | 77.1% | 5.2% | 17.7% | BULL | +97.5% vs +67.6% |

## 回测策略

- BULL → 权重 `bull_weight`（默认 1.0，满仓）
- BEAR → 权重 `bear_weight`（默认 0.3，三成仓）
- RANGE → 权重 `range_weight`（默认 0.6，六成仓）

每日收益率 = 当日涨跌幅 × 权重；现金部分不计息。基准为 buy-and-hold（始终满仓）。无风险利率默认 2% 用于夏普计算。

## 步骤

1. 解析用户输入 → 提取 symbol（美股代码无后缀，e.g. AAPL / MSFT / SPY / NVDA / QQQ）
2. 需要历史回测 → 调 `/run`
3. 仅需当前判断 / 快速查看 → 调 `/summary`
4. 需要完整周期明细 → 调 `/regime`

## 输出规则

- 直接展示回测核心指标（总收益、年化、最大回撤、夏普、vs 基准差值）
- 如当前处于 BEAR，提示防御；如处于 BULL，提示顺势
- 不编造数据，API 返回 empty 时明确说"数据不足"
- 回测结果不构成投资建议，仅为历史方法论验证
