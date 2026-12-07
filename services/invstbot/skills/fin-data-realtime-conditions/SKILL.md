---
name: fin-data-realtime-conditions
description: 按形态/主题/行业/市值等条件做实时选股（调用实时条件选股服务，不落库）。当用户问箱体突破、老鸭头、MACD 金叉、主题或行业选股时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-realtime-conditions（实时条件选股）

## 何时使用

- 用户提到 **实时选股 / 形态选股 / 主题选股**，例如：
  - 「现在有哪些箱体突破的票？」
  - 「帮我找一下老鸭头形态的股票？」
  - 「**创新高 / 创历史新高**的股票」→ 使用 strategy=new_high
  - 「**创历史新低 / 创历史新低n日内**（n 为任意数字）」→ 使用 strategy=new_low；若带「n日内」会原样传上游，否则默认 5 日内
  - 「**净利润增长率连续n年大于x%**（n、x 为任意数字）」→ 使用 strategy=profit_growth；若未带完整则默认 n=3、x=10（连续3年大于10%）
  - 「**市盈率大于0**」→ 使用 strategy=pe_positive
  - 「**市盈率区间 / 市盈率n-n1**（n、n1 为任意数字）」→ 使用 strategy=pe_range；若未带区间则默认「市盈率10-30」
  - 「**市净率区间 / 市净率n-n1**（n、n1 可为数字/小数）」→ 使用 strategy=pb_range；若未带区间则默认「市净率3-10」
  - 「**量比区间 / 量比n-n1**（n、n1 可为小数）」→ 使用 strategy=volume_ratio_range；若未带区间则默认「量比1.5-3」
  - 「**换手率连续n天x%-x1%**（n、x、x1 可为数字/小数）」→ 使用 strategy=turnover_consecutive；若未写全则默认「换手率连续1天1%-5%」
  - 「**流通市值x-x1亿**（x、x1 可为数字/小数）」→ 使用 strategy=float_cap_range；若未写则默认「流通市值50-200亿」
  - 「**流通股本n-n1亿**（n、n1 可为数字/小数）」→ 使用 strategy=float_share_range；若未写则默认「流通股本5-10亿」
  - 「**筹码盈利比x%-x1%**（x、x1 可为数字/小数）」→ 使用 strategy=chip_profit_range；若未写则默认「筹码盈利比10%-30%」
  - 「**净资产收益率连续n年x%-x1%**（n、x、x1 可为数字/小数）」→ 使用 strategy=roe_consecutive；若未写全则默认「净资产收益率连续3年5%-15%」
  - 「**销售毛利率连续n年x%-x1%**（n、x、x1 可为数字/小数）」→ 使用 strategy=gross_margin_consecutive；若未写全则默认「销售毛利率连续3年5%-15%」
  - 「**营收增长率连续n年大于x%**（n、x 可为数字/小数）」→ 使用 strategy=revenue_growth_consecutive；若未写全则默认「营收增长率连续1年大于10%」
  - 「**资产负债率连续n年小于x%**（n、x 为任意数字）」→ 使用 strategy=asset_liability_consecutive；若未带完整则默认 n=3、x=50（连续3年小于50%）
  - 「**均线多头排列**」→ 使用 strategy=ma_bull_align（如：均线多头、多头排列、均线排列等）
  - 「**均线粘合**」→ 使用 strategy=ma_converge（如：均线粘合形态、均线收敛、粘合形态等）
  - 「**均线5日上穿10日线**」→ 使用 strategy=ma_5_cross_10（如：5日线上穿10日线、5日10日金叉、5穿10等）
  - 「**均线股价超过250日线**」→ 使用 strategy=price_above_250ma（如：站上250日线、突破年线、年线之上等）
  - 「**涨跌幅连续 n 天**」→ 四类：小于-5%（change_consecutive_below_5）、大于5%（change_consecutive_above_5）、-5%-0%（change_consecutive_neg5_0）、0%-5%（change_consecutive_0_5）。n 未写时默认 5 天。
  - 「**BOLL 带周期**」→ 使用 strategy=boll_timed。格式：BOLLn分钟BOLL突破中轨/上轨；BOLL日线/周线/月线BOLL突破中轨/上轨。n 分钟未写时默认 n=60；仅关键词时默认「BOLL60分钟BOLL突破上轨/中轨」。
  - 「**MACD 带周期**」→ 使用 strategy=macd_timed。格式：MACDn分钟MACD金叉/上升/底背离；MACD日线/周线/月线MACD金叉/上升/底背离。未写全时默认「MACD日线MACD金叉」。
  - 「最近有哪些光伏概念 / 储能 / 脑机接口 / AI 智能体相关的标的？」

---

## 预设策略（strategy 参数）

| 用户说法 | strategy 值 |
|----------|-------------|
| 创新高 / 创历史新高 | new_high |
| 创历史新低 / 创历史新低n日内（n 任意数字） | new_low |
| 净利润增长率连续n年大于x%（n、x 未写时默认 3、10） | profit_growth |
| 市盈率大于0 | pe_positive |
| 市盈率区间 / 市盈率n-n1（n、n1 任意数字，默认 10-30） | pe_range |
| 市净率区间 / 市净率n-n1（n、n1 未写时默认 3、10） | pb_range |
| 量比区间 / 量比n-n1（n、n1 可为小数，默认 1.5-3） | volume_ratio_range |
| 换手率连续n天x%-x1%（n、x、x1 未写时默认 1、1、5） | turnover_consecutive |
| 流通市值x-x1亿（x、x1 未写时默认 50、200） | float_cap_range |
| 流通股本n-n1亿（n、n1 未写时默认 5、10） | float_share_range |
| 筹码盈利比x%-x1%（x、x1 未写时默认 10、30） | chip_profit_range |
| 净资产收益率连续n年x%-x1%（n、x、x1 未写时默认 3、5、15） | roe_consecutive |
| 销售毛利率连续n年x%-x1%（n、x、x1 未写时默认 3、5、15） | gross_margin_consecutive |
| 营收增长率连续n年大于x%（n、x 未写时默认 1、10） | revenue_growth_consecutive |
| 资产负债率连续n年小于x%（n、x 未写时默认 3、50） | asset_liability_consecutive |
| 均线多头排列（均线多头、多头排列、均线排列等） | ma_bull_align |
| 均线粘合（均线粘合形态、均线收敛、粘合形态等） | ma_converge |
| 均线5日上穿10日线（5日线上穿10日线、5日10日金叉、5穿10等） | ma_5_cross_10 |
| 均线股价超过250日线（站上250日线、突破年线、年线之上等） | price_above_250ma |
| 涨跌幅连续n天小于-5%（默认 n=5） | change_consecutive_below_5 |
| 涨跌幅连续n天大于5%（默认 n=5） | change_consecutive_above_5 |
| 涨跌幅连续n天-5%-0%（默认 n=5） | change_consecutive_neg5_0 |
| 涨跌幅连续n天0%-5%（默认 n=5） | change_consecutive_0_5 |
| BOLL 带周期：BOLLn分钟/日线/周线/月线 + BOLL突破中轨/上轨（n 分钟默认 60） | boll_timed |
| MACD 带周期：MACDn分钟/日线/周线/月线 + MACD金叉/上升/底背离（默认 MACD日线MACD金叉） | macd_timed |
| 箱体突破 | box_breakout |
| 老鸭头 | laoya_head |
| W 底 | w_bottom |
| 出水芙蓉 | chushui_furong |
| 多方炮 | duofang_pao |
| MACD 金叉量价齐升 | macd_gold_volume |
| 业绩大幅预增 | earnings_jump |
| 低市净率低市盈率 | low_pb_pe |
| 机构密集调研 | inst_research |
| AH 股比价 | ah_premium |
| 光伏概念 | pv |
| 脑机接口 | brain_machine |
| 储能 | storage |
| AI 智能体 | ai_agent |

---

## API（Base URL 以配置为准，默认 http://localhost:8000）

- 预设策略：`GET /api/v1/realtime/conditions?strategy=box_breakout`（替换为表中 strategy 值）
- 自由条件：`GET /api/v1/realtime/conditions?q=用户条件文本&limit=200`  
  **后端会按 `condition_keywords.json` 做最长匹配**：用户说「创新高」「新高」「历史新高」等会优先匹配到 new_high；其他条件同理。只需把用户原话或提炼出的条件作为 `q` 传入即可，无需写死说法。

---

## 步骤

1. 若用户描述可对应上表 → 用 `strategy` 调用；否则用 `q` 传入用户条件（可做轻度规范，并在回答中说明）。
2. 用 HTTP 工具请求。
3. 对返回标的做摘要；**无数据时**如实说「该条件暂未返回数据」或「上游暂不支持该条件」，勿说「中文参数支持有限」等模糊表述。
4. 禁止编造数据。
