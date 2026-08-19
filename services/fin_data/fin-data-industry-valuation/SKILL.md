---
name: fin-data-industry-valuation
description: >-
  查询 A 股申万行业的成分股级估值快照、全行业 PE/PB 估值排序、个股在所属
  行业内的 PE_TTM/PB 分位。当用户问「半导体行业估值」「申万有色估值
  排名」「某只股票在行业里贵不贵」时使用。数据源：本机 fin-data composite
  API + Tushare daily_basic/index_member_all。需本机 fin-data 服务已启动。
  API 根地址默认 http://localhost:8000，可通过 FIN_DATA_BASE_URL 配置。
---

# fin-data-industry-valuation（申万行业成分股级估值）

本地 stub，正文与 `/root/workspace/skills/fin-data-industry-valuation/SKILL.md`
保持一致。接口挂载在 fin-data：

- `GET /api/v1/composite/industry-valuation`
- `GET /api/v1/composite/industry-valuation/rank`
- `GET /api/v1/composite/industry-valuation/summary`

口径：

- `ind` 与 `keyword` 二选一；`level` 支持 `L1` / `L2` / `L3`，默认 `L1`。
- `date` 默认最近有 `daily_basic` 的交易日。
- PE_TTM/PB 只统计正值；最便宜/最贵列表按 PE_TTM 排序。
- `rank` 默认使用申万 L1 行业分位，同时返回 L1/L2/L3 归属。
