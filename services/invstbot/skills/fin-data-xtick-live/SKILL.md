---
name: fin-data-xtick-live
description: 解释 XTick 第三方实时读穿兼容端点的退役与失败语义。仅当用户明确要求排查 /api/v1/xtick/deep、quote、minute-rt、kline-market、history、indicator 时使用；普通实时行情或技术指标查询不要优先选择本技能。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-xtick-live（第三方读穿兼容）

XTick 不再是推荐数据源或内部兜底。采集已于 **2026-09-04** 停用；这里列出的路由仅为兼容保留，不代表第三方权限仍有效。

## 兼容端点

`/api/v1/xtick/deep`、`quote`、`minute-rt`、`kline-market`、`history`、`indicator` 仍可能直连第三方。调用纪律：

1. 只在用户明确点名 XTick 或排查兼容端点时调用。
2. 只尝试一次；不得轮询、批量调用或因无权限持续重试。
3. HTTP 503 及 `available=false` 是预期降级，不要把 `rows=[]` 解释成真实“零值”。
4. 返回时保留 `reason`、`trace_id`、`collection_stopped_on`、`data_as_of` 和 `note`。

典型失败载荷：

```json
{
  "available": false,
  "degraded": true,
  "reason": "xtick_upstream_unavailable_or_unauthorized",
  "data_as_of": null,
  "collection_stopped_on": "2026-09-04",
  "rows": []
}
```

## 替代与降级

| 原需求 | 处理 |
|---|---|
| 实时报价 | `fin-data-realtime-quotes`（腾讯） |
| A 股实时五档 | `fin-data-aspd-quote-realtime` |
| A 股/港股/ETF 日线、52 周高低 | 本地 `market_daily_kline` |
| 技术指标 | 基于可用日线在调用侧计算，或使用现有 stock-factor 技能 |
| 实时分钟/多周期分钟 K、五档历史 | 无非 XTick 替代时返回 structured unavailable |

禁止将示例序列、旧分钟数据或空数组伪装成当前行情。
