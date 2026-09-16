# 任务脚本模板

入口：`python <script>.py --task-id N --date YYYY-MM-DD`

| 约定 | 说明 |
|---|---|
| stdout | **仅一行 JSON** `{"ok":true,"data":{...}}` 或 `{"ok":false,"error":"..."}` |
| stderr | 日志（框架透传） |
| 退出码 | 0 成功；非 0 失败 |
| 依赖 | 仅 **tasksdk + 标准库**。tasksdk 未部署时模板内置 mock，保证离线可跑 |
| 环境变量 | `MYFUND_TASK_DIR` / `MYFUND_TASK_SNAPSHOT` / `MYFUND_TASK_PARAMS`；snapshot 超过 64 KiB 时环境变量留空、改由 `MYFUND_TASK_SNAPSHOT_FILE` 指向落盘文件（`_common.load_snapshot()` 已兼容） |

可选参数：`--dry-run`（试跑，无副作用）、`--param key=value`（覆盖环境/task.json 参数）。

## fetch_quote.py

调用 `tasksdk.quote(symbol, market)`，把 `{last,pct,pe,mcap,symbol,market}` 写入 `data`。

标的来自 `task.json` 的 `params.symbol` / `params.market`（默认 `000426.SZ` / `A`）。

## fetch_kline.py

`tasksdk.kline(symbol, market, days)`，输出 `{symbol,market,kline,count}`。

## fetch_moneyflow.py

`tasksdk.money_flow(symbol)`，输出资金流记录。

## fetch_news.py

`tasksdk.news(page_size)`，输出 7×24 资讯。

## fetch_industry.py

产业链快照：`quote` + `news` + 可选 `industry` / `fundamentals`，并把 `last` 提到顶层供阈值比较。

## fetch_multi.py

多标的 `quote` + `news`，供定时研报。`params.symbols` 或 `params.symbol`。

## compute_event.py

事件/时间窗：`trigger_words` 词表扫快照，或 `window_start`/`window_end`（HH:MM）。输出 `{hit,detail}`。

## render_report.py

把快照拼成研报草稿，默认 `hit=true`（定时报告总是产出）。

## 基金策略脚本（F1/F2/F3）

依赖：tasksdk + 标准库 + `app.fund_lookthrough`。`params.user_id` 运行时查自选基金。

| 脚本 | 策略 | 输出 |
|---|---|---|
| `fetch_watchlist_funds.py` | 通用 | `funds[{code,name}]` |
| `fetch_fund_profiles.py` | 通用 | 每只 profile（`full_holdings` 时补全持仓） |
| `fetch_market_quotes.py` | F1 | `quotes` / `industry_daily` |
| `compute_exposure.py` | F1 | `industry_exposure` / `stock_exposure` / `port_est_pct` / `hit=true` |
| `fetch_estimates.py` | F2 | 估算档案 |
| `compute_alert.py` | F2 | 阈值 + `.alert_state.json` 防抖 |
| `compute_concentration.py` | F3 | HHI / CR5 / top10 |
| `compute_overlap.py` | F3 | 重叠矩阵 / 共持 |
| `compute_style_drift.py` | F3 | 风格漂移（可 empty） |

任务包模板：`F1_FUND_PREVIEW.task.json` / `F2_EST_ALERT.task.json` / `F3_LOOKTHROUGH.task.json`。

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
