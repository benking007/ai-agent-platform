# 基金市场看板（FUND_PM）

> 更新：2026-08-22。阶段 3 AI 化 + **AI 选基**（规则+打分 + DeepSeek 约束解析 + 组合解读 + 反馈落库）。
> 13 个看板端点仍是规则引擎 + 快照读链；**AI 选基**为交互式 POST，无快照、无 30min 缓存。反馈表在 fin-data 自有库。
> 并发模型：同步聚合走线程池。读链（除 AI 选基）：**进程内 30min 缓存 → 当日 `fund_market_snapshot` → ifund 实时聚合**。

## 1. 定位

基金市场看板把 **ifund MySQL**（默认库名 `ifund`，与 fin-data 同实例；账号复用 `DB_*`）做成市场级只读视图：
总规模、类型结构、业绩/风险榜、指数/ETF、新发与份额流、公司分析、持仓赛道、风格、基金经理、周报、赛道押注、抱团预警、日报、自然语言选基。
主源只读直连（MySQL `SET SESSION TRANSACTION READ ONLY`；仅当 `IFUND_DB_BACKEND=sqlite` 时才打开遗留 SQLite `mode=ro`）。tushare 仅补 ETF 名单对照、份额序列、重仓股市值/PE。补缺失败**如实 note，不伪造**。
每个端点 payload 带 `data_source`、`data_as_of`、`stale`。`snap_date` / `fetch_time` 是生成时间；数据截至日落后参考交易日超过 `IFUND_STALE_LAG_DAYS`（默认 8，只跳过周末）时 `stale=true` 并写入 `freshness_alert` 和 `note`。MySQL 连接或查询失败时端点 `success=false`、`freshness_status=unavailable`，不打开 SQLite，cron 也不把这次结果写入快照。

相关页面：dashboard「基金」→「基金市场」（`page_fund_market.js`）。

## 2. 数据源

| 源 | 路径 / 表 | 用途 | 写？ |
|---|---|---|---|
| ifund MySQL（默认） | `funds` / `fund_details` / `fund_types` | 总数、规模、类型、业绩、新发、公司 | **只读** |
| ifund MySQL | `fund_nav.trade_date`、`fund_details.trade_date` / `fetch_time` | 数据截至日；取已读到的最早一天，避免新表盖住旧表。`fund_nav` 没有 `nav_date` | **只读** |
| ifund MySQL | `fund_holdings`（必须 `quarter=` 过滤） | 持仓赛道 / 风格重仓股 / AI 赛道与抱团 | **只读** |
| ifund MySQL | `stock_industry` | 申万一/二级映射；未命中归「未分类」 | **只读** |
| ifund MySQL | `fund_manager_tenure`（`is_current=1`） | 在任经理任期 / 任期收益 | **只读** |
| ifund SQLite（仅显式回退） | 同上各表，`IFUND_DB_BACKEND=sqlite` | 遗留文件，生产不要用 | **只读** |
| tushare | `/api/v1/tushare/etf/basic` | ETF 只数对照 | 否 |
| tushare | `/api/v1/tushare/etf/share-size`、`/fund/share` | 近 10 日份额变动 | 否 |
| tushare | `/api/v1/tushare/fund/basic` | 近 90 天成立对照（E+O） | 否 |
| tushare | `/api/v1/tushare/stock/daily-basic` | 重仓股流通市值 / PE_TTM / PB | 否 |
| fin-data MySQL | `fund_market_snapshot` | 13 端点预聚合 JSON | cron / 实时回写 |
| fin-data MySQL | `ai_pick_feedback` | AI 选基 👍/👎/换一批 | 用户点击写入 |

打开方式：

```python
# 默认：mysql://<DB_USER>@<DB_HOST>:<DB_PORT>/ifund   （密码不进 payload）
# 回退：IFUND_DB_BACKEND=sqlite
```

`composite_routes/data_board.py` 的 ifund 健康段仍请求 `http://127.0.0.1:8003/api/stats`。该 HTTP 服务在 ifund 仓库里，若仍读旧 SQLite，数据板这块不会跟着本次切换变新。

限制：不对 `fund_nav` / `fund_cum_return` 做全表 COUNT。`fund_holdings` **必须**带 `quarter=`（最新完整季）才能走 `ix_fund_holdings_quarter`，禁止全表扫。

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
- 13 行/日：阶段 1/2 共 10 键 + `ai_themes` / `ai_herding` / `daily_brief`
- 非默认业绩参数不读、不写快照，仍走实时 + 内存缓存
- 写失败不阻塞；快照缺失回退实时，不伪造

## 3.1 并发模型

uvicorn **单 worker**。快照 / 内存缓存命中走事件循环（毫秒级，不阻塞）。
快照缺失时的 **ifund 聚合** 与 **tushare HTTP** 是纯同步函数，由路由层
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
| GET | `/fund-market-companies` | 同上 | 公司聚合：只数 / 规模 / 平均 1y·3y·sharpe / 产品线 top5 / CR5·CR10 / top20 |
| GET | `/fund-market-holdings` | 同上 | 最新完整季股票持仓：申万一/二行业、重仓 top50、赛道热度、抱团度 |
| GET | `/fund-market-style` | 同上 | 重仓股 top50 经 tushare daily_basic 标大中小盘 × 价值/均衡/成长；风格基金 |
| GET | `/fund-market-managers` | 同上 | `is_current=1` 经理榜 top30（规模 / 只数 / 任期 / 任期收益）+ 画像 |
| GET | `/fund-market-report` | 同上 | 周报 markdown + sections；只读快照/已有聚合，不新采集 |
| GET | `/fund-market-ai-themes` | 同上 | 赛道押注基金 top20 / 拥挤赛道 top20 / 相对市场偏离 top10（规则引擎） |
| GET | `/fund-market-ai-herding` | 同上 | 抱团股 top20 / 赛道抱团 top15 / 预警信号（规则引擎） |
| GET | `/fund-market-daily-brief` | 同上 | 日报 markdown + sections；拼装快照，不新采集 |
| POST | `/fund-market-ai-pick` | **无快照 / 无 30min 缓存**（交互式；同 q 亦不做短缓存） | 自然语言选基：规则 NLU + DeepSeek 增强 → 硬筛选 → 多因子打分 + 组合解读。body `{q, top_n?≤20 默认10}`，`q` 空或 >200 字 → 400 |
| POST | `/fund-market-ai-feedback` | 无缓存 | 反馈落库。body `{q, constraints, candidates_top, action, fund_code?}`；`action∈{like,dislike,reshuffle}` + `q` 非空；成功 `{success,id}`；写库失败 **500 + note**（不吞错） |

响应形态：`{success, note, source, ...}`。快照命中带 `source=db_snapshot` 与 `fetched_at`。看板聚合异常不抛 500。AI 选基空 q → 400；反馈非法 action / 空 q → 400；反馈写库失败 → 500。

### 5.1 阶段 2 口径

**公司（companies）**
- 分组键：`fund_details.fund_company` 原文。
- 规模：最新披露亿元。CR5/CR10 = 规模前 5/10 公司合计 / 有公司名合计规模。
- 产品线：该公司 `fund_type` 按 9 大类映射后的 top5（数量）。

**持仓（holdings）**
- `holding_type` 实测为 `stock` / `bond`（非中文）。股票持仓过滤 `holding_type='stock'`。
- 季：先 `MAX(quarter)`；若该季股票行 < 10000（披露未完成，如 2026Q3 仅数百行），回退最近完整季并 **如实 note**。
- 行业：`asset_code JOIN stock_industry.stock_code`，空/未命中 →「未分类」。
- 重仓 top50 / 抱团度按持有市值或持有基金数；`hold_market_value` 原文未换算。

**风格（style）**
- 市值：tushare `circ_mv`（万元）。>500 亿大盘、50–500 中盘、<50 小盘。
- 估值：`PE_TTM` <15 价值、15–30 均衡、>30 成长；缺失归未知。
- tushare 超时/无权限 → 标注为空 + note，不伪造。
- 风格基金：按该基金重仓股（限 top50 宇宙）市值权重，主导风格每类最多 10 只。

**经理（managers）**
- `fund_manager_tenure.is_current=1`；`managers` 空格拆共管。
- 管理规模：`fund_details.fund_manager` 分词匹配，未命中再 LIKE 子串；短名误伤更长名写进 note。
- 榜：规模 / 在管基金数 / 平均任期天 / 最佳任期收益 / 最新任期收益（最新 `start_date`）。

**周报（report）**
- 拼装 overview / types / performance / etf / flows / companies 的快照或现场聚合。
- 输出 `markdown` + `sections[]`；不另采 tushare。

### 5.2 阶段 3 口径（规则引擎，非 LLM）

响应均带 `rules` 字段，阈值写死可解释。`ai_themes` / `ai_herding` 共享一次「最新完整季股票持仓 + stock_industry + fund_details」内存集，禁止无 `quarter=` 全表扫。

**赛道押注（ai_themes）**
- 每只基金按 `sw_l2` 聚合 `hold_market_value`；top1 赛道占比 = 该赛道市值 / 该基金股票总市值。
- **押注基金**：top1 占比 ≥ **40%** 且 `fund_details.scale` ≥ **5 亿**；输出按规模 top20（代码/名称/公司/规模/押注赛道/占比/持有市值）。
- **拥挤赛道**：某赛道占比 ≥ **30%** 的基金数 top20。
- **市场参照**：全市场 sw_l2 市值占比 top20；偏离 = 押注基金合计该赛道占比 − 市场占比，取 top10（从大到小）。
- 仅股票持仓；未分类不剔除；市值原文未换算。

**抱团预警（ai_herding）**
- 重仓宇宙 = 持有市值 top50；再按持有基金数排序取 top20（含行业）。
- 赛道抱团指数：`重仓基金数（占比≥30%）× 平均占比`，sw_l2 top15。
- 信号（`level=warn|info`）：
  1. 重仓 top50 中持有基金数 ≥ **200** 的股票只数（≥1 → warn）
  2. 市值前 3 个 sw_l2 合计 ≥ **60%** → 高度集中
  3. 抱团 top5 全部来自同一非空 sw_l1 → 行业抱团

**日报（daily_brief）**
- 只拼装当日快照（overview/types/performance/etf/flows/companies/report/ai_themes/ai_herding），缺失当场聚合，不另采。
- 章节：市场总览 / 今日要点（类型变化或当日结构 + 业绩 top5 + 新发资金流）/ AI 洞察（拥挤赛道 top3 + 信号优先 warn 的 top3）/ 风险提示。
- 风险阈值：权益占比 ≥ **30%**；CR10 ≥ **40%**；拥挤赛道（重仓基金 ≥ **10**）数量 ≥ **5**。
- 类型变化：回看近 3 日 `types` 快照比规模；无则如实 note，不伪造涨跌。

限制：规则不是预测；持仓为季报截面；不构成投资建议。

### 5.3 AI 选基（`POST /fund-market-ai-pick`）

交互式，**不写 `fund_market_snapshot`、不进 30min 内存缓存**。路由 `asyncio.to_thread(build_ai_pick)`；DeepSeek 同步 httpx（8s 超时）也在该线程内，失败降级纯规则，不阻塞事件循环。

**参数**
- `q`（必填，≤200 字）：自然语言
- `top_n`（可选，1–20，默认 10）

**约束字段**（`constraints[] = {key, value, source: rule|llm}`）
- `fund_type`：股票型 / 混合型 / 债券型 / 货币 / 指数 / ETF / QDII / FOF / REITs / 商品。显式类型按 `fund_details.fund_type` **前缀**（股票型/混合型/债券型）或关键词匹配；未提类型 → 权益类（股票型+混合型），note 说明
- `scale_min`：亿元下限（「5亿以上」「不要太小」→5）
- `vol_max`：近 1 年年化波动率上限（「稳健/波动小」→15）
- `dd_max`：近 1 年最大回撤上限（绝对值，%）
- `ret_min` + `ret_period`：`1m|3m|6m|1y|3y|5y|ytd`，对照 `return_*`
- `sectors[]`：新能源 / 医药 / 科技 / AI / 半导体 / 消费 / 红利 / 军工 / 通信 / 电子 / 银行 / 券商 …
- `style`：大盘 / 小盘 / 价值 / 成长
- `tenure_min`：在任经理最短任职年（`fund_manager_tenure.is_current=1`）
- `hold_period`：长期 / 短期建议（不硬筛）
- `weights`：`return / stability / sector / scale`

**打分（0–100）**
- 基础分 40
- 收益/稳健分位池 35：候选池内 `ret_period` 收益高分位、波动/回撤低分位，按权重分配
- 赛道分最高 20：2026Q2（或最新完整季）股票持仓中，sectors 关键词匹配 sw_l1/l2/l3 的市值占比 ×20
- 规模分最高 5：>50 亿满分，1–50 亿线性
- 默认权重 收益 0.35 / 稳健 0.35 / 赛道 0.2 / 规模 0.1；出现「波动/稳健」稳健 +0.15 并扣收益；「高收益/成长性」相反
- 赛道映射预构建为内存 dict，**30min 失效**，复用 `ai_themes` 持仓读取，禁止每次全表扫

**硬筛选**：类型、规模、`volatility_1y`、`max_drawdown_1y`（绝对值）、`establish_date`≤today-1y（默认成立满 1 年）、`ret_min`、`tenure_min`。无匹配 → `count=0` + note，不伪造。

**LLM**（一次选基最多 2 次，各自独立 5s 超时降级，封装 `_ai_pick_llm_chat`）
- 规则 NLU 先行，再把原文 + 规则 JSON 交给 DeepSeek chat（thinking 关闭，5s 超时，`FIN_DATA_AI_PICK_LLM_TIMEOUT` 可覆盖；httpx connect/read 同超时、不重试）
- LLM 非空字段覆盖规则，`source=llm`
- 无 key / 超时 / 非 JSON → 纯规则，`note` 含「LLM 解析不可用，降级规则引擎」
- 候选 top5 打分后第二次调用生成 `explain`（输入：q + top3 名/类型/1y 收益/波动/回撤 + 约束摘要；输出 3–5 句、≤150 字：整体特征 / 搭配逻辑 / 风险提示 / 持有期或人群）。超时或失败 → `explain=null` + note「组合解读不可用」，不伪造

### 5.4 AI 选基反馈（`POST /fund-market-ai-feedback`）

写 **fin-data 自有库** 表 `ai_pick_feedback`（migrations/20260822_ai_pick_feedback.sql），**不写 ifund**。路由 `asyncio.to_thread(insert_ai_pick_feedback)`，同步 pymysql 提交。无鉴权（内网 dashboard）。

| 字段 | 说明 |
|---|---|
| `id` | BIGINT AUTO_INCREMENT PK |
| `q` | VARCHAR(200) |
| `constraints` | JSON，当时解析出的约束 |
| `candidates_top` | JSON，当时 top5 的 code+score |
| `action` | `like` / `dislike` / `reshuffle` |
| `fund_code` | VARCHAR(10) NULL，like/dislike 时指定 |
| `picked_at` | 对应选基结果时间 |
| `created_at` | 写入时间，默认 now |
| 索引 | `INDEX(q)`、`INDEX(picked_at)` |

写库失败返回 500 + `{success:false, note}`，不吞错。

**口径**
- 只读 ifund；规模亿元为最新披露；持仓季报截面（页面标注「数据截至 {quarter}」）
- 理由模板引用真实数值（波动/回撤/收益分位/赛道占比/规模/经理任期）
- 页面显著提示：历史业绩不代表未来表现，基金投资有风险
- 最近查询历史仅前端 `localStorage` key `fm_ai_pick_history`（最近 5 条 `{q, ts}`），不落库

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
- tab 分组：市场 5 + 增强 5 + **AI 洞察**（赛道押注 / 抱团预警 / 日报 / **AI 选基**）
- 表格沿用 `simpleTable`；周报/日报把 markdown 转成 h3/h4/table；抱团信号卡片 warn 橙 / info 蓝；AI 选基为约束芯片 + AI 组合解读 + 结果卡片（评分条 / 指标 / 理由 / 👍👎）
- **基金名称可点**：业绩榜 / ETF / 资金流 / 风格基金 / 赛道押注 / AI 选基候选卡（及周报/日报表格里的 `名称(代码)` / 6 位代码格）带 `data-fund-code`，点击走 `FD.showFundDetail` 弹出 ifund 详情弹窗（隐藏 host + `ifund:open-detail:host`），当前页不跳转
- **重仓股名称可点**：持仓赛道 Top50 / 抱团度 / 风格重仓股 / AI 抱团股带 `data-stock-code`，点击确认后跳转「个股报告」(`#onepage`) 并自动填码加载
- ECharts 先 dispose 再动 DOM；赛道集中度柱状 Y 轴为「只」
- api `timeoutMs` 默认 45000，持仓/风格/经理/周报/AI 60000，AI 选基 POST 45000；失败 `showError`
- AI 选基不进 `refreshAll`（交互式：textarea + 开始选基 / 换一批）；换一批 fire-and-forget 记 `reshuffle`，失败静默
- 最近查询 chips：`localStorage.fm_ai_pick_history` 最近 5 条，点击回填输入框
- 双 HTML 引入：`new_index.html` + `index.html`，脚本 `?v=20260824100000`
- **低频自动刷新（2026-08-24）**：工作日 09:00–17:30 每 5 分钟只 reload 当前 tab（复用既有 `load*`）；`document.hidden` / 切走 / hash 非 `#fund-market` 跳过；失败静默。ETF tab 无场内实时价，不单独 60 秒。AI 选基不进自动刷新。徽标 `#fund-market-refresh-badge`：「数据时间 {as_of|fetched_at|fetch_time} · 每 5 分钟自动刷新」。调试：`window.__fdFundRefresh`；`#fund-market?refresh_ms=20000` 可缩短间隔。手动「刷新」仍走 `refreshAll`。

## 9. 已知限制

- ifund `fetch_time` 当前停在 2026-07-31～08-01，看板展示该披露时点，不假装盘中。
- tushare 积分/权限不足时 ETF 对照与申赎为空，不阻塞 ifund 主数据。
- 冷启动若当日快照未预热（周末 / cron 未跑），仍走实时聚合（types 可能 30s 级），但不再堵死事件循环。
