# Gold Intraday 当前状态

**最后更新**: 2026-07-27
**最近一次运行**: 2026-07-21 20:30（evening）
**最近一次 actionable 事件**: 2026-06-30 09:00（signal_key: `20260630-afternoon-BUY-S13982`）

## 当前工作状态
按下午 / 晚间 / 盘前三时段监控黄金积存金和黄金 ETF 短线择时信号。

## 关键数据
- 最近产物：`data/gold_intraday_20260721_evening.json`、`reports/gold-intraday-20260721-evening.md`
- 最近门控：可入场(T+D 夜盘偏多)
- 最近 R:R：1.1，低于 1.5，不推荐执行
- 最近 actionable：false

## 待办
- [ ] 复核 R:R 阈值与入场/止损/目标计算，使告警触发率符合策略预期。
- [ ] 处理 ETF 518880 30min 数据 503 时的下午场门控降级。
