# Gold Tracker 项目记忆

## 功能定位
`gold-tracker` 是黄金基本面量化评分 agent，按日落地黄金综合趋势评分框架：
宏观 40% / 货币 30% / 情绪资金 20% / 技术 10%，再叠加流动性危机和股金共振情景系数，
输出黄金多空分与偏多 / 观望 / 偏空判断。

## 数据源清单
fin-data 自动数据源 8 项：
- `/api/v1/composite/gold-context`：金银比、金价分位、实际利率分位、CFTC 净多打包数据
- `us-trycr`：美国 TIPS 实际利率变化
- `fx XAUUSD.FXCM`：伦敦金日线、MA200、周 RSI
- `fx EURUSD.FXCM`：美元强度反向 RSI
- `etf/share-size 518880.SH`：黄金 ETF 份额流
- `rate/libor`：TED 代理利差输入
- `us-tycr`：美国国债收益率输入
- `index global SPX`：美股与黄金相关性输入

外部 JSON 低频输入 2 项，维护在 `data/external_inputs.json`：
- 央行购金：World Gold Council 季度数据
- 政策预期差：CME FedWatch / FOMC 后利率预期数据

## 已知问题
- CFTC 20 周分位尚未实现，目前使用当前净多占比粗判。
- 央行购金、政策预期差两项外部输入需要手动更新 `data/external_inputs.json`。
