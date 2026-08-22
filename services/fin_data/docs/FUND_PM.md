# 基金市场看板（FUND_PM）

> 更新：2026-08-22。阶段 3：同步聚合走线程池，避免单 worker 堵死事件循环。
> 读链：**进程内 30min 缓存 → 当日 `fund_market_snapshot` → ifund 实时聚合**。快照缺失不伪造，回退实时计算。

## 1. 定位

基金市场看板把 **ifund SQLite**（`/root/workspace/ifund/backend/data.db`）做成市场级只读视图：
总规模、类型结构、业绩/风险榜、指数/ETF、新发与份额流。
主源只读直连（`mode=ro`，禁止写）；tushare 仅补 ETF 名单对照与份额序列。补缺失败**如实 note，不伪造**。

相关页面：dashboard「基金」→「基金市场」（`page_fund_market.js`）。

## 2. 数据源

| 源 | 路径 / 表 | 用途 | 写？ |
|---|---|---|---|
| ifund SQLite | `funds` / `fund_details` / `fund_types` | 总数、规模、类型、业绩、新发 | **只读** |
| tushare | `/api/v1/tushare/etf/basic` | ETF 只数对照 | 否 |
| tushare | `/api/v1/tushare/etf/share-size`、`/fund/share` | 近 10 日份额变动 | 否 |
| tushare | `/api/v1/tushare/fund/basic` | 近 90 天成立对照（E+O） | 否 |
| fin-data MySQL | `fund_market_snapshot` | 5 端点预聚合 JSON | cron / 实时回写 |

打开方式：

```python
sqlite3.connect('file:/root/workspace/ifund/backend/data.db?mode=ro', uri=True)
```

限制：不对 `fund_nav` / `fund_cum_return` / `fund_holdings` 做全表 COUNT；本看板不读大表。

## 3. 读链与快照

```
GET /fund-market-*
  │
  ├─ 进程内 _cache（成功 30min / 失败 5min）命中 → _cached=true
  ├─ 当日 fund_market_snapshot (snap_date, endpoint) 命中
  │     → source=db_snapshot + fetched_at（毫秒级）
  └─ miss → core.fund_market 实时聚合（ifund ± tushare）
        → 成功则幂等 upsert 快照（失败仅日志，不阻塞响应）
```

- 表：`fund_market_snapshot`（`id` PK、`UNIQUE(snap_date, endpoint)`、`payload` JSON、`fetched_at`）
- 5 行/日：`overview` / `types` / `performance`（默认 1y/return/20）/ `etf` / `flows`
- 非默认业绩参数不读、不写快照，仍走实时 + 内存缓存
- 写失败不阻塞；快照缺失回退实时，不伪造

## 3.1 并发模型

uvicorn **单 worker**。快照 / 内存缓存命中走事件循环（毫秒级，不阻塞）。
快照缺失时的 **ifund SQLite 聚合** 与 **tushare HTTP** 是纯同步函数，由路由层
`asyncio.to_thread` 丢进默认线程池再 `await` 结果；线程内异常仍映射为
`{success:false, note}`，不抛 500。

这样冷启动 30s 级聚合期间 `/health` 与其它请求仍能被事件循环处理，
避免 listen backlog 爆满、整端口假死。tushare 回环本机 `:8000` 也必须在线程里发，
否则单 worker 会自己等自己。

## 4. 预热

| 项 | 内容 |
|---|---|
| 脚本 | `crawl/crawl_fund_market.py`（`--force` 重跑） |
| cron | `cron_tasks.source_id=fund_market_snapshot`，`label=fund_market_snapshot` |
| 表达式 | `42 8 * * 0-4`（本仓库 APScheduler 0=周一，即工作日 08:42，在 bond 08:40 之后） |
| 聚合函数 | `core/fund_market.py` 公共 `build_*`，crawl 不 import 路由私有函数 |

## 5. 端点清单（`/api/v1/composite/`）

| 方法 | 路径 | 缓存 | 说明 |
|---|---|---|---|
| GET | `/fund-market-overview` | 内存 30min → 当日快照 → 实时 | 总数、有规模数、总规模（亿）、类型分布 top20、公司 top10、规则摘要 |
| GET | `/fund-market-types` | 同上 | 9 大类 + 其他：数量 / 规模 / 平均 1y·3y 收益 / 平均 sharpe_1y |
| GET | `/fund-market-performance` | 按参数分 key；默认参数可读快照 | `type` / `period=1m\|3m\|6m\|1y\|3y\|ytd` / `sort=return\|drawdown\|sharpe` / `limit≤100` |
| GET | `/fund-market-etf` | 内存 30min → 当日快照 → 实时 | ifund ETF/指数规模 top20 + 可选份额流入/流出 |
| GET | `/fund-market-flows` | 同上 | 近 90 天新发（ifund establish_date）+ tushare 对照 + 可选申赎推算 |

响应形态：`{success, note, source, ...}`。快照命中带 `source=db_snapshot` 与 `fetched_at`。异常不抛 500。

## 6. 9 大类映射（`fund_details.fund_type` 关键词，先后即优先级）

1. **REITs** ← `REIT` / `房地产信托`
2. **QDII** ← `QDII`（排除「非QDII」，避免商品型-非QDII 误入）
3. **FOF** ← `FOF`
4. **商品** ← `商品`
5. **货币** ← `货币`
6. **指数** ← `指数` / `ETF`（含股票型-标准指数、债券指数、同业存单指数）
7. **股票** ← `股票`
8. **债券** ← `债券`
9. **混合** ← `混合`
10. **其他** ← NULL / MOM 等未匹配

权益占比（总览）= **股票 + 混合** 规模 / 总规模（不含指数，避免被动产品稀释主动权益）。

## 7. 口径与限制

- 规模单位：**亿元**，取 `fund_details.scale` 最新披露，**非实时**。
- `funds` 27408 只 vs `fund_details` 约 26038 只：总数用 funds，规模/业绩用 details。
- 收益/回撤为 ifund 百分比口径；1m 无回撤/夏普列，3m/6m/ytd 无夏普。
- ETF 页含「ETF 联接」：名称或类型含 ETF/指数即计入，note 标明。
- 份额变动：tushare 近 10 日同一 `ts_code` 首末差；无序列则空表 + note。
- 新发：ifund `establish_date` ≥ today-90；tushare `found_date` 仅对照。

## 8. 前端

- `apps/dashboard/static/findata/page_fund_market.js`，`FD.registerPage('fund-market', init)`
- tab：总览 / 类型结构 / 业绩风险 / 指数基金 / 资金流
- api `timeoutMs` 统一 45000；失败 `showError`，不空转「加载中」
- 双 HTML 引入：`new_index.html` + `index.html`，`?v=20260822133000`

## 9. 已知限制

- ifund `fetch_time` 当前停在 2026-07-31～08-01，看板展示该披露时点，不假装盘中。
- tushare 积分/权限不足时 ETF 对照与申赎为空，不阻塞 ifund 主数据。
- 冷启动若当日快照未预热（周末 / cron 未跑），仍走实时聚合（types 可能 30s 级），但不再堵死事件循环。
