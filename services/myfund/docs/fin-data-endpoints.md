# fin-data / iFund 端点清单（tasksdk 数据面）

从 `services/fin_data/app/main.py` 的 `include_router` 与各 `routes/*.py` /
`aspd_routes/*.py` / `composite_routes/*.py` 路由函数体整理。返回示例来自源码
`return` 语句，**不是**全量 curl。日期：2026-08-27。

**主依赖以白名单为准，不是本页全量路径。** L5（myfund / Skill / Agent）只把
[l5-main-dependency-whitelist.md](../../fin_data/docs/l5-main-dependency-whitelist.md)
里的 product 级当成功标准。新引用写 `/api/v1/findata/...`；下表仍大量写
`/api/v1/tushare/...`，那是同一 handler 的过渡别名（#98 双挂），不是第二套 SLA。
catalog 运行时默认前缀与 `dependability=product|passthrough|aux` 标签尚未落地，
勿手改 `FIN_DATA_CATALOG.json` / `FIN_DATA_INDEX.md`。

产品主档不在下面的 Tushare `/basic` 里。读 `GET /api/v1/instruments`；任务和开关见 `services/fin_data/docs/runbooks/product-master.md`。

约定：

| 参数族 | 格式 | 示例 |
|---|---|---|
| `symbols` | 腾讯前缀+裸码 | `sh000001,sz000426,hk00700` |
| `ts_code` | Tushare 裸码+后缀 | `000426.SZ` / `00700.HK` / `AAPL` / `001302.OF` |
| `code` | 6 位裸码（ASPD/composite） | `600519` |
| 日期 | Tushare `YYYYMMDD`；ASPD 公告区间 `YYYY-MM-DD~YYYY-MM-DD` | |

Tushare 全家需本机 token（`tushare_client_pool`）；积分不够或限频 → 503
`TushareSkillUnavailable`。港股日线 **1 次/分钟**，优先走 `data_mirror`。
腾讯 realtime / ASPD（东财节流 / mootdx 免 IP 限频）/ 黄金价格网 **免 Tushare key**。
XTick 采集已于 2026-09-04 停用；相关路径仅作历史/第三方兼容，不列为可用数据源。

BaseURL：fin-data `http://127.0.0.1:8000`（tasksdk：`MYFUND_FIN_DATA_BASE`）；
iFund `http://127.0.0.1:8003`（`MYFUND_IFUND_TOKEN`，无 token 仅免鉴权端点）。

通用 Tushare 壳：`{"count": N, "items": [...]}`，命中镜像时多 `_mirror`。

## 数据源优先级约束（公募基金）

**所有公募基金数据一律以 iFund（:8003）为主要数据源**；Tushare（fin-data）仅作补充/兜底。

| 数据 | 主源（iFund） | 补充/兜底（Tushare） |
|---|---|---|
| 权威类型 | `/api/fund/list` 的 `type`（股票型/混合型/债券型/货币型/QDII/指数型-*） | `fund/basic` 的 `fund_type`（仅局部缓存，不可作主源） |
| 详情 | `/api/fund/{code}` | — |
| 持仓 | `/api/fund/{code}/holdings`（前十大+sw_l1） | `fund/portfolio`（季报全持仓，合并补充） |
| 净值 | `/api/fund/{code}/nav` | `fund/nav`（交叉验证） |
| 仓位 | `/api/fund/list` 的 `position_stock/position_bond` | — |

已踩坑（禁止回退）：iFund detail 的 `fund_type` 恒为 `non_stock` 无区分度，权威类型在 list 的 `type`；
`classify_strategy` 用 list.type 优先、名称关键词兜底，QDII 判断只扫名称/类型**禁止扫基准**（基准含「恒生×10%」的 A 股基金会误判）。

---

## A 股

### realtime（免 key，腾讯 qt.gtimg.cn）

| 路径 | 关键参数 | 返回（源码） | 备注 |
|---|---|---|---|
| `GET /api/v1/realtime/quotes` | `symbols` 或别名 `codes`；空=默认大盘指数；上限 100 | `{source, fetched_at, count, items:[{symbol,code,name,last,prev_close,open,high,low,change,change_percent,volume,time,raw_type,amount}]}` | **tasksdk.quote(A)** |
| `GET /api/v1/realtime/conditions` | `strategy` 或 `q`，`limit` | 海通选股结果 | 条件为空 400 |
| `GET /api/v1/realtime/hsgt` `/history` `/intraday` | — | 北向实时 | 免 key |
| `GET /api/v1/realtime/market-breadth` `/market-flow` | — | 涨跌家数 / 资金 | 免 key |

### tushare/stock（B1，需积分）

前缀 `/api/v1/tushare/stock`。

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `/basic` | `ts_code` / `name` / `list_status` | `{count,items}` | 股票列表 |
| `/namechange` | `ts_code` | 同上 | 曾用名 |
| `/st-list` | `ts_code` / 日期 | 同上 | ST |
| `/trade-cal` | `exchange,start_date,end_date` | 同上 | 交易日历 |
| `/company` | `ts_code` | 同上 | 公司资料 |
| `/managers` | `ts_code` | 同上 | 管理层 |
| `/anns` | `ts_code` / `ann_date` / 区间，至少一参 | `{count,items}` 含 PDF URL | 全量公告 |
| `/quote/daily` | `ts_code` / `trade_date` / 区间，至少一参；`limit` | `{count,items:[{ts_code,trade_date,open,high,low,close,vol,...}],_mirror?}` | **不复权**；单码走 `mirror_a_daily`。**tasksdk.kline(A)** |
| `/quote/weekly` `/monthly` | 同上 + `freq` | 同上 | `stk_weekly_monthly` |
| `/quote/weekly-adj` `/monthly-adj` | 同上 | 同上 | 复权周月 |
| `/quote/adj-factor` | 同上 | 同上 | 复权因子 |

### tushare/stock-aux（B1.5，同前缀 `/stock`）

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `/daily-basic` | `ts_code` / 日期四选一，`fields` | `{count,items}` PE/PB/换手/市值 | 需积分 |
| `/index-daily-basic` | 指数 `ts_code` / 日期 | 同上 | 大盘每日指标 |
| `/premarket` | 日期 | 同上 | 盘前股本 |
| `/suspend` | `ts_code` / 日期 | 同上 | 停复牌 |
| `/limit/price` `/list` `/step` `/cpt` `/ths` | `trade_date` 等 | 涨跌停价 / 榜 / 连板 / 最强板块 / 同花顺榜 | 需积分 |
| `/auction/open` `/close` | `ts_code` / 日期 | 集合竞价 | 需积分 |
| `/cyq/chips` `/perf` | `ts_code` / 日期 | 筹码分布 / 胜率 | 需积分 |
| `/quote/factor` `/factor-pro` | `ts_code` / 日期 | 技术因子；pro 含静态前复权 OHLC | 需积分 |

### tushare/fina（B2）

前缀 `/api/v1/tushare/fina`。`ts_code` 多数字段必填。返回 `{count,items}`。

| 路径 | 关键参数 | 备注 |
|---|---|---|
| `/income` `/balancesheet` `/cashflow` | `ts_code,period,start_date,end_date` | 三表 |
| `/audit` | `ts_code` | 审计意见 |
| `/indicator` | `ts_code` 必填；可走 `mirror_a_fina_indicator` | **tasksdk.fundamentals(A)**：ROE/ROA/毛利率等 |
| `/mainbz` | `ts_code,type=P/D/I` | 主营构成 |
| `/express` `/forecast` `/disclosure-date` | `ts_code` / 日期 | 快报 / 预告 / 披露日历 |
| `/dividend` `/share-float` `/repurchase` `/pledge-detail` `/pledge-stat` `/holdernumber` | `ts_code` / 日期 | 分红 / 解禁 / 回购 / 质押 / 股东户数 |

### tushare/flow（B3）

前缀 `/api/v1/tushare/flow`。返回 `{count,items}`。

| 路径 | 关键参数 | 备注 |
|---|---|---|
| `/block-trade` `/top-list` `/top-inst` `/hm-detail` | `ts_code` / `trade_date` | 大宗 / 龙虎榜 / 游资 |
| `/margin` `/margin-detail` `/margin-secs` `/slb` | 日期 / `ts_code` | 两融 / 转融资 |
| `/hsgt/list` `/top10` `/hold` | 日期 / `ts_code` | 沪深港通 |
| `/ccass/detail` `/stat` | 日期 | 中央结算经纪商持股 |

### ASPD（非 Tushare，东财节流 / 巨潮 / mootdx）

前缀 `/api/v1/aspd`。

| 路径 | 关键参数 | 返回（源码） | 备注 |
|---|---|---|---|
| `/moneyflow/daily120` | `code` 或 `symbol`（6 位） | `{code,unit:"元",records:[{time,main_net,small_net,mid_net,large_net,super_net}],fallback_source?}` | 东财失败 → Tushare moneyflow。**tasksdk.money_flow** |
| `/moneyflow/minute` | 同上 | `{code,unit,records}` | 盘中分钟资金 |
| `/announcements` | `code/symbol/orgId`，`page_size` `page_num` `se_date` `search_key` | `{code,page_size,page_num,count,records}` | 巨潮。**tasksdk.announcements** |
| `/news/global` | `page_size` 1–200 | `{count,records:[{title,summary,time}]}` | 东财 7×24。**tasksdk.news** |
| `/research/reports` | `code/symbol`，`max_pages` | `{code,total,records}` | 东财研报。**tasksdk.research** |
| `/research/pdf` | `info_code`，`as=file\|json` | PDF 或 `{info_code,cached,path,bytes}` | |
| `/eps-forecast` | `code/symbol` | 年度一致预期 EPS | 同花顺；空数组合法 |
| `/f10` | `code` | 9 大类 F10 文本 | mootdx |
| `/quote/realtime` | `codes/symbols/ts_code`，1–50 只 | `{count,records}` 五档+servertime | **免 IP 限频**（TCP 7709） |
| `/transaction/recent` | `code` | 最近逐笔 | |
| `/health` `/sources` | — | 健康 / 源清单 | |

### xtick 退役兼容路径

前缀 `/api/v1/xtick`。落库数据返回 `data_as_of/stale`；读穿失败返回结构化 503。`kline-local` 实际读取持续维护的 `market_daily_kline`。

| 路径 | 关键参数 | 备注 |
|---|---|---|
| `/kline-local` | `symbol` + 日期范围 | 本地 `market_daily_kline`，兼容路径；`period/fq` 不执行聚合或复权，实际返回未复权日线 |
| `/kline-1m` | `symbol` + 日期 | 停更分钟历史，9 月 4 日可能部分 |
| `/amount` | — | 停更成交统计历史 |
| `/fundamental` | `symbol` | 停更股东/股本历史 |
| `/deep` `/quote` `/minute-rt` `/kline-market` `/history` `/indicator` | 各自原参数 | 第三方兼容；可能 `available=false`，不得作为自动兜底 |

### web/quote（yfinance / Google / Yahoo，补 Tushare 缺口）

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `GET /api/v1/web/quote` | `symbol`，`market=HK\|US\|auto`，`source=auto\|google\|yahoo\|yfinance` | `{success,price,previous_close/prev_close,change,change_pct,name/longname,trailing_pe,target_mean,...}` | **tasksdk.quote(US/HK)** |
| `GET /api/v1/web/history` | `symbol`，`market`，`days` 1–365 | `{success,points:[{date,close,...}],source}` | 日线收盘；缓存 6h |

---

## 美股

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `GET /api/v1/tushare/us/basic` | `ts_code` / 分类 | `{count,items}` | 需积分 |
| `/trade-cal` | 日期 | 同上 | |
| `/quote/daily` | `ts_code` e.g. `AAPL` + 日期四选一 | `{count,items,_mirror?}` | **tasksdk.kline(US)**；`mirror_us_daily` |
| `/quote/daily-adj` `/adj-factor` | 同上 | 同上 | 复权 |
| `/fina/indicator` `/income` `/balancesheet` `/cashflow` | `ts_code` | 同上 | **tasksdk.fundamentals(US)** |
| `GET /api/v1/web/quote?market=US` | `symbol=AAPL` | 见上 | 免 Tushare；分析师目标价走 `source=yfinance` |
| `/api/v1/composite/us-stock-dossier` | `symbol` | 聚合综述 | |
| `/api/v1/composite/us-market-board/overview` `/ai-summary` | — | 美股看板 | composite |
| `/api/v1/finnhub/quote` `/profile` `/news` `/financials` `/metrics` | `symbol` | Finnhub | 需 Finnhub key |

---

## 港股

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `GET /api/v1/tushare/hk/basic` `/trade-cal` | `ts_code` / 日期 | `{count,items}` | 需积分 |
| `/quote/daily` | `ts_code=00700.HK` + 日期 | `{count,items,_mirror?}` | **1 次/分钟**；优先 `mirror_hk_daily`。**tasksdk.kline(HK)** |
| `/quote/daily-adj` `/adj-factor` `/mins` `/realtime` | `ts_code` / 周期 | 同上 | 分钟 / 实时日 K |
| `/fina/indicator` `/income` `/balancesheet` `/cashflow` | `ts_code` | 同上 | **tasksdk.fundamentals(HK)** |
| `/ggt/top10` `/daily` `/monthly` | 日期 | 港股通成交 | |
| `GET /api/v1/web/quote?market=HK` | `symbol=1357` 或 `00700` | 见 web/quote | 免 Tushare |
| `/api/v1/composite/hk-stock-dossier` | `code` 或 `ts_code` | 聚合综述 | |
| `/api/v1/composite/hk-market-board/overview` | — | 港股看板 | |

---

## 指数

前缀 `/api/v1/tushare/index`。返回 `{count,items}`。需积分。

| 路径 | 关键参数 | 备注 |
|---|---|---|
| `/basic` | `ts_code` / 市场 / 发布商 | 指数列表 |
| `/classify` | `level,src,parent_code` | 申万行业树 SW2014/2021 |
| `/quote/daily` `/weekly` `/monthly` `/realtime` `/factor` | `ts_code` + 日期 | 日/周/月/实时/因子 |
| `/quote/global` | `ts_code`（道指/纳指/标普/恒指等） | 国际指数 |
| `/weight` | `index_code,trade_date` | 成分股权重 |
| `/member/sw` `/member/ci` | 行业代码 | 申万 / 中信成分 |
| `/sector/sw` `/ci` `/dc` `/ths` | 指数代码 + 日期 | 行业/概念日行情 |

实时大盘也可用 `GET /api/v1/realtime/quotes?symbols=sh000001`（免 key）。

---

## 黄金 / 贵金属

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `GET /api/v1/realtime/precious-metals` | `products` e.g. `hf_XAU`；空=默认 6 种 | `{success,source,timestamp,items:[{product_key,name,current_price,change,change_percent,...}],data,total_products}` | 黄金价格网，免 key。**tasksdk.gold** 取 `hf_XAU` |
| `GET /api/v1/realtime/sge` | `products` e.g. `AU9999` | 上金所现货实时 | 东财 push2，免 Tushare |
| `/realtime/sge/products` | — | `{total,items}` 合约清单 | |
| `GET /api/v1/tushare/spot/gold/basic` | `ts_code` | `{count,items}` | sge_basic，**5000 积分** |
| `/spot/gold/daily` | `ts_code` e.g. `Au99.99` + 日期 | 同上 | sge_daily，**2000 积分** |
| `/fx/basic` `/fx/daily` | `ts_code` / `classify` | 外汇/金属 FXCM | GMT -1 日 |
| composite `/gold-spread` `/gold-context` `/gold-vol-index` `/gold-etf-history` `/gold-extra-history` `/gold-cot-history` `/gold-snapshot` `/gold-market-extra` `/gold-cross-ratios` `/gold-miner-spread` `/gold-news-sentiment` `/gold-move-attribution` | 各有 `trade_date` / `window` / `fund_code` 等 | 看板聚合 | 免直接 Tushare 调用（内部已缓存） |
| `/commodity-dossier?type=gold` | `type` **不是** `subject` | 综述 | |

---

## 债券

### 利率 / 国债（`/api/v1/tushare/rate`，需积分）

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `/yc-cb` | `ts_code` e.g. `1001.CB`，`curve_term=10`，日期四选一 | `{count,items}` | 中债曲线。**tasksdk.bond 回退** |
| `/us-tycr` | `date/start_date/end_date` 至少一，`fields=y2,y10` | 同上 | 美债名义。**tasksdk.bond 回退** |
| `/us-trycr` `/us-tltr` `/us-trltr` `/us-tbr` | 日期 | 同上 | TIPS / 长期 / 短期 |
| `/shibor` `/shibor-quote` `/libor` `/hibor` `/lpr` `/wenzhou` `/guangzhou` | 日期 | 同上 | 货币市场 |

### 可转债 + 回购（`/tushare/cb` `/tushare/bond`）

| 路径 | 关键参数 | 备注 |
|---|---|---|
| `/cb/basic` `/issue` `/call` `/price-chg` `/share` `/rate` `/daily` `/factor` | `ts_code` / 日期 | 转债基础/发行/赎回/转股价/转股/票面/日线/因子 |
| `/bond/repo` | 日期 | 回购日行情 |
| `/bond/otc-quote` `/otc-best-quote` | 日期 / 代码 | 柜台双边 / 最优报价 |

### composite 债券看板

`GET /api/v1/composite/bond-overview`（无参）→ `{items:{cn_curve:[{term,value,date}],us_tycr:{y10,y2,...},funding,shibor,lpr,etf,fx,...}}`。
**tasksdk.bond 主路径**。另有 `/bond-summary` `/bond-curve` `/bond-credit-curve` `/bond-spreads` `/bond-macro-ext` 及历史序列、`/bond-news-sentiment`。

---

## 基金

### Tushare（`/api/v1/tushare/fund`，多数字段需 1500–2000 积分）

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `/basic` | `ts_code`，`market=E\|O`（默认 **E 场内**） | `{count,items}` | 场外须显式 `market=O` |
| `/company` `/manager` `/share` | 代码 / 日期 | 同上 | 公司 / 经理 / 份额 |
| `/nav` | `ts_code` 或 `nav_date`；可走 `mirror_fund_nav` | `{count,items:[{ts_code,nav_date,unit_nav,accum_nav,...}]}` | **tasksdk.fund 回退** |
| `/div` `/portfolio` `/factor` `/sales-ratio` `/sales-vol` | `ts_code` / 日期 | 分红 / 持仓 / 因子 / 保有规模 | |

### ETF（`/api/v1/tushare/etf`）

`/basic` `/index` `/share-size` `/daily` `/min` `/adj` `/realtime` — `ts_code` + 日期/周期。返回 `{count,items}`。

### iFund 独立服务 `http://127.0.0.1:8003`

业务端点需 Bearer JWT；`MYFUND_IFUND_TOKEN` 可为 JWT 或 `ifd_` PAT（自动 `POST /api/auth/token/exchange`）。

| 路径 | 鉴权 | 返回（源码） | 备注 |
|---|---|---|---|
| `GET /api/health` | 否 | 健康 JSON | 已确认可用 |
| `GET /api/fund/list` | 是 | 分页列表 | `skip/limit/keyword` |
| `GET /api/fund/{code}` | 是 | 详情扁平 + `holdings` + `ai`；404 `{detail:not found}` | **tasksdk.fund 优先** |
| `GET /api/fund/{code}/nav?limit=` | 是 | `{items:[{date,nav}]}` 升序；**nav 实为累计净值** | |
| `GET /api/fund/{code}/holdings` | 是 | `{quarters,quarter,holdings}` | |
| `GET /api/fund/search` `/types` | 是 | 搜索 / 分类 | |
| `POST /api/auth/login` `/token/exchange` | — | `{access_token}` | |

composite：`/fund-dossier?code=001302`（裸码）、`/fund-overlap?codes=`、`/fund-market-*` 看板。

---

## 期货 / 期权

`/api/v1/tushare/fut` + `/opt`。返回 `{count,items}`。需积分。

| 路径 | 关键参数 | 备注 |
|---|---|---|
| `/fut/basic` | **`exchange` 必填**（CFFEX/DCE/CZCE/SHFE/INE/GFEX），`fut_code` | 合约信息 |
| `/fut/daily` `/weekly-monthly` `/limit` `/mapping` `/wsr` `/holding` `/settle` `/weekly-detail` | `ts_code` / 日期 / 交易所 | 日线 / 涨跌停 / 主力映射 / 仓单 / 持仓排名 / 结算 / 周报 |
| `/opt/basic` | 交易所 / 标的 / 到期 | 合约（行权价/看涨看跌） |
| `/opt/daily` `/mins` | `ts_code` + 日期 / `freq` | 日线 / 1/5/15/30/60min |

---

## 宏观

| 路径 | 关键参数 | 返回 | 备注 |
|---|---|---|---|
| `GET /api/v1/tushare/macro/gdp` | `q/start_q/end_q` 至少一 | `{count,items}` | 季度 GDP |
| `/sf` | `m/start_m/end_m` | 同上 | 社融 **sf_month**（非 cn_sf） |
| `/m` | 月度 | 同上 | M0/M1/M2 |
| `/pmi` | 月度 | 同上 | PMI |
| `POST /api/v1/macro/query` | 自然语言 body | 问财宏观 | |
| composite `/macro-overview` `/macro-diagnostics` `/macro-attribution` `/macro-brief` + 9 模块 `/macro-growth`…`/macro-leading` + `/macro-series` `/macro-indicators` `/macro-freshness` | 各有 `window` / 指标 id | 看板 | |

---

## tasksdk 方法 → 端点

| 方法 | 契约 | 主端点 |
|---|---|---|
| `quote(symbol, market="A")` | `{symbol,name,last,prev_close,change,change_percent,time,source}` | A=`/realtime/quotes`；US/HK=`/web/quote` |
| `kline(symbol, market="A", days=250)` | `[{date,open,high,low,close,volume}]` | `/tushare/{stock\|hk\|us}/quote/daily` |
| `money_flow(symbol)` | `{symbol,unit,records,source}` | `/aspd/moneyflow/daily120` |
| `announcements(symbol)` | `{symbol,count,records,source}` | `/aspd/announcements` |
| `news()` | `{count,records,source}` | `/aspd/news/global` |
| `fundamentals(symbol, market="A")` | `{symbol,end_date,roe,roa,...,source,raw}` | `/tushare/fina/indicator` 等 |
| `research(symbol)` | `{symbol,total,records,source}` | `/aspd/research/reports` |
| `gold()` | `{symbol,name,last,change_percent,source}` | `/realtime/precious-metals?products=hf_XAU` |
| `bond()` | `{yield_cn_10y,yield_us_10y,...}` 缺则为 None | `/composite/bond-overview`，回退 `/tushare/rate/yc-cb` + `/us-tycr` |
| `fund(nav="000001")` | `{code,name,nav,acc_nav,date}` | iFund `/api/fund/{code}`+`/nav`，回退 `/tushare/fund/nav` |
| `calc.ma/pct_change/volume_ratio` | 纯函数 | 无网络 |

错误一律 `tasksdk.DataError`（带 `source`）。超时 8s。
