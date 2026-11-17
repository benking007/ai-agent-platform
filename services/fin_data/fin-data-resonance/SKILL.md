---
name: fin-data-resonance
description: >-
  国家队宽基 ETF 五灯共振 + 一级供给监测。Resonance(8002) 经 fin-data composite 暴露。
  需 resonance.service 与 fin-data.service 均已启动。
---

# fin-data-resonance（国家队 ETF 五灯共振）

本地 stub，正文与 `services/invstbot/skills/fin-data-resonance/SKILL.md` 保持一致。

接口挂载在 fin-data composite 层：

- `GET /api/v1/composite/market-strategy?include=etf_national` — 动态 ETF 池五灯共振全景
- `GET /api/v1/composite/market-strategy?include=primary_supply` — 一级退出/供给监测摘要
- `GET /api/v1/composite/market-strategy?preset=national` — 含 etf_national + primary_supply
- `GET /api/v1/composite/fund-dossier?code=<6位>&include=resonance` — 单 ETF 五灯 + stable 买卖点

口径：同色灯 ≥3 = 共振；监控池来自 `/api/etf/list`（非固定 13 只）。
上游参考：`351f9d58152e10efd2447c997b8ee4db66b5ac6a`。
