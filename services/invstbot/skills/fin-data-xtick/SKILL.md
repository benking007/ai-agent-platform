---
name: fin-data-xtick
description: 查询或解释已停采的 XTick 历史数据兼容面。仅当用户明确问 XTick、market_minute_kline/market_amount_stat/fundamental_* 的旧数据截至日或退役状态时使用；普通实时行情、日线、分钟线请求不要路由到本技能。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-xtick（退役历史数据兼容）

XTick 采集自 **2026-09-04** 起停用：8 个 cron 任务全部 `enabled=0`，采集入口代码硬停，生产 guard 持续校验。禁止启用任务、手工补跑或新增上游调用。

## 可查询内容

兼容路径保留，但只读历史数据：

| 路径 | 数据 | 退役语义 |
|---|---|---|
| `GET /api/v1/xtick/kline-1m?symbol=...&date=...` | `market_minute_kline` | 最晚到 2026-09-04，停采日可能不完整 |
| `GET /api/v1/xtick/amount?date=...` | `market_amount_stat` | 最晚到 2026-09-04 |
| `GET /api/v1/xtick/fundamental?symbol=...&limit=...` | 4 张 `fundamental_*` 表 | 各表最后公开日为 2026-08-21–22 |
| `GET /api/v1/xtick/kline-local` | `market_daily_kline` | 路径仅兼容旧调用方；该表不依赖 XTick、仍持续维护；`period/fq` 不聚合、不复权，实际返回未复权日线 |

停更表响应必须关注：

- `collection_stopped_on: "2026-09-04"`
- `data_as_of`
- `stale: true`
- `partial: true`（若适用）
- `available` / `note`

历史行可用于明确日期的回溯，不得当作当前数据，也不得暗示稍后会自动补齐。

## 替代路由

- A 股/港股/ETF 日线与 52 周高低：本地 `market_daily_kline`；按对应 stock/hk/etf quote skill 查询。
- 实时报价：`fin-data-realtime-quotes`。
- A 股实时五档：优先 `fin-data-aspd-quote-realtime`。
- 分钟 K：当前没有非 XTick 替代源；返回结构化 unavailable，禁止伪造或用旧分钟数据冒充实时。
- 股东/股本：没有同口径替代时，只能返回历史截至日和 stale 标记。

## 输出规则

明确区分“历史数据存在”和“数据源仍可用”。若用户问当前值，先换源；无替代则返回：

```json
{
  "available": false,
  "degraded": true,
  "reason": "replacement_source_unavailable",
  "data_as_of": "2026-09-04",
  "note": "XTick collection stopped 2026-09-04"
}
```
