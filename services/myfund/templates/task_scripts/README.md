# 任务脚本模板

入口：`python <script>.py --task-id N --date YYYY-MM-DD`

| 约定 | 说明 |
|---|---|
| stdout | **仅一行 JSON** `{"ok":true,"data":{...}}` 或 `{"ok":false,"error":"..."}` |
| stderr | 日志（框架透传） |
| 退出码 | 0 成功；非 0 失败 |
| 依赖 | 仅 **tasksdk + 标准库**。tasksdk 未部署时模板内置 mock，保证离线可跑 |
| 环境变量 | `MYFUND_TASK_DIR` / `MYFUND_TASK_SNAPSHOT` / `MYFUND_TASK_PARAMS` |

## fetch_quote.py

调用 `tasksdk.quote(symbol, market)`，把 `{last,pct,pe,mcap,symbol,market}` 写入 `data`。

标的来自 `task.json` 的 `params.symbol` / `params.market`（默认 `000426.SZ` / `A`）。

## compute_threshold.py

读上一阶段快照 + `params`：

- `field`（默认 `last`）
- `operator`：`above` / `below` / `gte` / `lte` / `eq`（默认 `below`）
- `threshold`（数值）
- 可选 `conditions: [{field, operator, threshold}, ...]` + `combiner=and|or`

输出 `{hit: bool, detail: str}`。框架用 `hit` 决定静默或产出。

## tasksdk 契约（本 lane 不实现，缺失则 mock）

```
tasksdk.quote(symbol, market="A"|"HK"|"US") → {last, pct, pe, mcap, ...}
tasksdk.kline(symbol, market=..., days=250) → [{date, close, vol, ...}]
tasksdk.gold() → {price, ...}
tasksdk.bond(yield_="CN10Y"|"US10Y") → {yield, value, ...}
tasksdk.fund(nav="000001") → {nav, value, ...}
```
