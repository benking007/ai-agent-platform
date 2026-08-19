---
name: fin-data-resonance
description: >-
  国家队（中央汇金等）宽基 ETF 资金动向监控——五灯共振判定、综合吸筹出货概率、
  历史买卖点、V2 贝叶斯信号。当用户问「国家队在买还是卖」「510300 资金信号」
  「ETF 机会共振」时使用。数据源：本机 Resonance 服务(8002) 经 fin-data 聚合层暴露。
  需 resonance.service 与 fin-data.service 均已启动。
---

# fin-data-resonance（国家队 ETF 五灯共振）

本地 stub，正文与 `/root/workspace/skills/fin-data-resonance/SKILL.md` 保持一致。

接口挂载在 fin-data composite 层：

- `GET /api/v1/composite/market-strategy?include=etf_national` — 全市场 13 只宽基五灯共振全景
- `GET /api/v1/composite/fund-dossier?code=<6位>&include=resonance` — 单 ETF 五灯+买卖点+V2 信号

口径：同色灯 ≥3 = 共振；红=风险/出货、绿=机会/吸筹；看分布不看单只。
