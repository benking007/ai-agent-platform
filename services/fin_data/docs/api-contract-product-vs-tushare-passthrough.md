# 契约分列：产品面 vs Tushare 透传额度缓存

定调 2026-10-24。本文只写契约与调度归属，**不改生产开关、不删表、不改调度代码**。

对外公共 HTTP 前缀是 **`/api/v1/findata`**；`/api/v1/tushare` 是过渡期双挂别名，同一组 handler（#98 `fa79729`）。品牌与读源正交：改出口名不改 `market_*` / `mirror_*`。品牌说明见 [findata-http-brand.md](./findata-http-brand.md)。L5 哪些路径允许当主依赖，见 [l5-main-dependency-whitelist.md](./l5-main-dependency-whitelist.md)。

| 层 | 角色 | 服务对象 |
|---|---|---|
| `market_*` | **产品权威**事实源 | 已产品化的 API（当前即 A 股日频三件套） |
| `mirror_*` | **不退役**。专供 findata/tushare 透传挡 Tushare 额度 | `get_or_fetch` 命中率；不是产品水位 |

二者不冲突，也不互相取代。产品成功看 `market_*`；mirror 水位 / `mirror_written` / `cached_at` 只描述透传缓存热度。

读开关细节见 [a-share-daily-triad-authority.md](./a-share-daily-triad-authority.md)。写路径与 dual-write 口径见 [ADR 0006](./adr/0006-a-share-daily-dual-write.md)。接口级切换步骤见 [runbooks/a-share-quote-daily-read-cutover.md](./runbooks/a-share-quote-daily-read-cutover.md)。

## 消费偏好

L5（myfund / Skill / Agent / dashboard）和新产品代码应调用 **`/api/v1/findata/...`**。`/api/v1/tushare/...` 只是同一 handler 的过渡别名，不要当第二套 SLA。

透传 `get_or_fetch`、`/raw/...`、live wrap **不是**产品 SLA：可以作内部兼容或探查，但不能定义产品成功。产品主依赖白名单见 [l5-main-dependency-whitelist.md](./l5-main-dependency-whitelist.md)。

---

## 1. 两类表面

| 类 | 定义 | 当前范围 |
|---|---|---|
| **产品面** `product` | 读 `market_*` 投影；契约稳定；成功响应带 `_read_source=market`；最新交易日缺口或可比列不一致 **503**，不回退上游、不写库 | 仅 A 股三件套（公共路径写 `findata`，语义是产品；旧 `tushare` 前缀是别名） |
| **透传面** `passthrough` | 读/写 `mirror_*`，缺口时 `get_or_fetch` 打 Tushare 补缓存；**非权威**；只服务额度缓存命中率 | 其余走 `get_or_fetch` 的 `/api/v1/findata/...`（及 `/api/v1/tushare/...` 别名） |

同一路径前缀下还有大量 **live wrap**（`routes.tushare.routes_util.call` / `_wrap` 直打上游，不经 mirror）。它们也不是产品面，但也不是额度缓存。升格产品面必须单条走 P0 同款门禁，见第 5 节。

产品面只覆盖**合格窗口**：单个 `ts_code`、不含逗号、不传 `trade_date`（`daily-basic` 还要求不传 `fields`）。逗号多代码、只传 `trade_date`、或 `daily-basic` 带 `fields`，仍落到 live wrap，不带 `_read_source=market`。

---

## 2. 契约清单

列含义：`authoritative?` 指对外产品事实是否以该读源为准。透传一律否。

下表 **path 列写公共品牌 `/api/v1/findata/...`**。同一 handler 仍挂在 `/api/v1/tushare/...`（#98），过渡期别名，不要当第二套语义。

### 2.1 产品面（公共路径 findata，语义是产品）

实现：`data_mirror/_route_read.py` 的 `WIRED_ROUTE_SPECS`。三件套都不读进程级 `FIN_DATA_READ_SOURCE`。`canonical` 不是这些单接口开关的合法值。

| path | class | read source | authoritative? | notes |
|---|---|---|---|---|
| `GET /api/v1/findata/stock/quote/daily` | product | `market_daily_kline`（`a_daily` 投影） | 是 | `tushare_stock_routes.py`。开关 `FIN_DATA_A_SHARE_QUOTE_DAILY_READ`：代码未设置时默认 `mirror`；生产 2026-10-23 起环境变量为 `market`。`market` 成功带 `_read_source=market`，不调用 `get_or_fetch`。最新交易日 mirror 有键而主表没有、或当日可比列不一致 → 503 `a_share_quote_daily_market_incomplete`。两边都空 → 200 + 空 `items`。显式 `mirror` / `shadow` / `off` 才是遗留透传。别名 `GET /api/v1/tushare/stock/quote/daily`。 |
| `GET /api/v1/findata/stock/daily-basic` | product | `market_daily_basic`（`a_daily_basic` 投影） | 是 | `tushare_stock_aux_routes.py`。开关 `FIN_DATA_A_SHARE_DAILY_BASIC_READ`：未设置即 `market`。503 slug 为 `a_share_daily_basic_market_incomplete`。`fields` 非空则不进产品读。别名 `GET /api/v1/tushare/stock/daily-basic`。 |
| `GET /api/v1/findata/stock/quote/adj-factor` | product | `market_adj_factor`（`adj_factor` 投影） | 是 | `tushare_stock_routes.py`，**仅 A 股这条**。开关 `FIN_DATA_A_SHARE_ADJ_FACTOR_READ`：未设置即 `market`。港股 / 美股同名复权路由不看此开关，仍是透传或 live wrap。503 slug 为 `a_share_adj_factor_market_incomplete`。别名 `GET /api/v1/tushare/stock/quote/adj-factor`。 |

### 2.2 透传面（`get_or_fetch` → `mirror_*`，非权威）

下列是仓库里**明确调用** `get_or_fetch(...)` 的 findata/tushare 路由。读源是对应 `mirror_*`；缺口补 Tushare 并写 mirror。A 股三源在遗留 `mirror` 模式下默认**只写 mirror**（`FIN_DATA_A_SHARE_API_CANONICAL_SINK` 保持关）。港股日线等其它 source 的 `get_or_fetch` 仍可能 sink，那是透传实现细节，不是产品权威。

| path | class | read source | authoritative? | notes |
|---|---|---|---|---|
| `GET /api/v1/findata/fina/indicator` | passthrough | `mirror_a_fina_indicator`（`a_fina_indicator`） | 否 | `tushare_fina_routes.py` |
| `GET /api/v1/findata/fund/nav` | passthrough | `mirror_fund_nav`（`fund_nav`，日期列 `nav_date`） | 否 | `tushare_fund_routes.py`。未进 21:00 cron。**不是**公募净值权威；公募走 ifund |
| `GET /api/v1/findata/hk/quote/daily` | passthrough | `mirror_hk_daily`（`hk_daily`） | 否 | `tushare_hk_routes.py`。21:00 混跑会刷这一源 |
| `GET /api/v1/findata/hk/fina/indicator` | passthrough | `mirror_hk_fina_indicator`（`hk_fina_indicator`） | 否 | `tushare_hk_routes.py` |
| `GET /api/v1/findata/us/quote/daily` | passthrough | `mirror_us_daily`（`us_daily`） | 否 | `tushare_us_routes.py`。**排除** 21:00 旧 cron；美股增量走 versioned `us_daily_incremental` |
| `GET /api/v1/findata/us/fina/indicator` | passthrough | `mirror_us_fina_indicator`（`us_fina_indicator`） | 否 | `tushare_us_routes.py` |
| `GET /api/v1/findata/index/sector/sw` | passthrough | `mirror_sw_sector_daily`（`sw_sector_daily`） | 否 | `tushare_index_routes.py`。21:00 混跑会刷；canonical sink 按既有策略 SKIP |

三件套在显式 `mirror` / `shadow` / `off`（以及 `quote/daily` 未设生产变量）时也会走 `get_or_fetch`。那是**遗留读**，不是产品默认，不要用它定义产品成功。

`data_mirror/_schema.py` 的 `TABLE_COLS` 即全部 mirror source：`a_daily`、`a_daily_basic`、`adj_factor`、`hk_daily`、`us_daily`、`fund_nav`、`a_fina_indicator`、`sw_sector_daily`、`hk_fina_indicator`、`us_fina_indicator`。

### 2.3 其余 findata 模块（按模块归组，默认非产品）

未在 2.1 / 2.2 点名的端点，默认 **live wrap**（或 ETF 的本地表 + wrap 回退）。**非权威**。不要把「路径带 findata / tushare」理解成产品面。

| 模块 | prefix | 典型读路径 | class | authoritative? | notes |
|---|---|---|---|---|---|
| `tushare_stock_routes.py` 其余 | `/api/v1/findata/stock` | `_wrap`（`stock_basic` / 周月线 / 公告等） | live wrap | 否 | 只有 `quote/daily`、`quote/adj-factor` 是产品面 |
| `tushare_stock_aux_routes.py` 其余 | `/api/v1/findata/stock` | `_wrap`（涨跌停、集合竞价、筹码等） | live wrap | 否 | 只有 `daily-basic` 是产品面 |
| `tushare_etf_routes.py` | `/api/v1/findata/etf` | 本地 `etf_*` / `read_local_rows("etf_daily")`，未命中再 `_wrap` | local-or-wrap | 否 | **不**走 `get_or_fetch`。命中时响应 `source=local`，不是 `_read_source=market` |
| `tushare_fina_routes.py` 其余 | `/api/v1/findata/fina` | `_wrap` | live wrap | 否 | 三表 / 分红等直打上游 |
| `tushare_fund_routes.py` 其余 | `/api/v1/findata/fund` | `_wrap` | live wrap | 否 | 除 `/nav` |
| `tushare_hk_routes.py` 其余 | `/api/v1/findata/hk` | `_wrap` | live wrap | 否 | 含 HK adj-factor、港股通等 |
| `tushare_us_routes.py` 其余 | `/api/v1/findata/us` | `_wrap` | live wrap | 否 | 含 US adj-factor |
| `tushare_index_routes.py` 其余 | `/api/v1/findata/index` | `_wrap` | live wrap | 否 | 除 `/sector/sw` |
| `tushare_flow_routes.py` | `/api/v1/findata/flow` | `_wrap` | live wrap | 否 | 大宗 / 融资融券 / 沪深港通等 |
| `tushare_macro_routes.py` | `/api/v1/findata/macro` | `_wrap` | live wrap | 否 | |
| `tushare_rate_routes.py` | `/api/v1/findata/rate` | `_wrap` | live wrap | 否 | |
| `tushare_spot_fx_routes.py` | `/api/v1/findata/{spot,fx}` | `_wrap` | live wrap | 否 | |
| `tushare_cbbond_routes.py` | `/api/v1/findata/{cb,bond}` | `_wrap` | live wrap | 否 | |
| `tushare_futopt_routes.py` | `/api/v1/findata/{fut,opt}` | `_wrap` | live wrap | 否 | |
| `tushare_factor_routes.py` | `/api/v1/findata/factor` | `_wrap` / 本地计算 | live wrap | 否 | **计算面**，不是行情底表权威；L5 可作次级，见白名单 |
| `tushare_extended_routes.py` | `/api/v1/findata/raw/<api_name>` | client pool 全量透传 | live wrap | 否 | OpenAPI 动态注册；明确「全量透传」 |

`/api/v1/tushare_finance/*`（`api_routes.py`）是旧信封，部分已 deprecated 并转调 B 组路由。不要把它当成第三套权威面。

### 2.4 如何核对（清单随代码漂移时）

在 `services/fin_data` 下：

```bash
# 产品面接线（应只有三件套）
rg -n "WIRED_ROUTE_SPECS|FIN_DATA_A_SHARE_(QUOTE_DAILY|DAILY_BASIC|ADJ_FACTOR)_READ" \
  data_mirror/_route_read.py routes/tushare_stock_routes.py routes/tushare_stock_aux_routes.py

# 透传面：哪些路由调用 get_or_fetch
rg -n "get_or_fetch\\(" routes/tushare_*.py

# live wrap：直打上游
rg -n "from routes.tushare.routes_util import call|_wrap\\(" routes/tushare_*.py

# 双挂：findata 与 tushare 是否同一 handler
rg -n "include_tushare_router|/api/v1/findata" app/main.py routes/tushare*.py

# mirror source ↔ 物理表
rg -n "TABLE_COLS" -A 20 data_mirror/_schema.py
```

新增 `get_or_fetch` 路由默认归 **passthrough**。要变成产品面，必须：单接口读开关、`market_*` 投影、`_read_source`、缺口 503、独立 PR 走 P0 同款门禁。不要批量改读源。

---

## 3. A 股三源调度归属（sole-writer）

对象：`a_daily` / `a_daily_basic` / `adj_factor`。

**产品成功不得用 mirror 水位定义。** 21:00 摘要里的 `rows` 是 `mirror_written`；`a_share.ok` 看的是 `canonical_status`。两边不要抢同一条 `ALL` 水位，也不要把对方的成功当成自己的成功。本表只定归属与告警口径，**不改调度代码**。

| source | mirror 表（透传命中率） | 谁写 mirror | market 表（产品水位） | 谁写 market（产品 sole-writer） | 现状重叠（P2 不改） |
|---|---|---|---|---|---|
| `a_daily` | `mirror_a_daily` | 进程内 `data_mirror_daily_refresh`（`data_mirror/_cron.py`，工作日 21:00，默认近 2 个工作日）。遗留 `get_or_fetch` 缺口也会补 mirror。手工 `POST /api/v1/mirror/refresh`、`scripts/backfill_mirror.py` | `market_daily_kline` | `ops_incremental_daily` 15:10 / 16:40 / 22:10（`cron/scheduler.py`，周一至周六 `0-5`；`jobs/handlers.py` `incremental_daily`，`markets=["A"]`）。产品水位 / 游标 / `ALL` 只认这条 | 21:00 `_upsert_mirror_result` **同时** sink 主表（dual-write）。canonical 失败则本批 mirror 回滚，状态 `fail:`，不推进 `ALL`。`a_eod_bundle`（21:05，`legacy_mirror_refresh`）生产 `enabled=0`，不要打开 |
| `a_daily_basic` | `mirror_a_daily_basic` | 同上 | `market_daily_basic` | 同上（incremental 默认 `include_basic=true`） | 同上。P1 列完整性（`close` / `turnover_rate_f` / `source` 非空率）挂在 **market 写入成功** 上，见 triad 文档 |
| `adj_factor` | `mirror_adj_factor` | 同上 | `market_adj_factor` | 同上（incremental 默认 `include_adj=true`） | 同上 |

21:00 与港股 `hk_daily`、申万 `sw_sector_daily` **混跑**。A 股 `canonical_status != ok` 时只打 `alert=a_share_canonical`、`a_share.ok=false`，不把整轮打成失败，也不推进 A 股 `ALL`。港股 / 申万照常记自己的状态。

`FIN_DATA_MIRROR_CRON_ENABLED` 默认 `1`。关掉它会停 21:00 的 **mirror 预热**（透传命中率），不是关产品增量。不要为了产品告警去停 15:10 / 16:40 / 22:10。

### 3.1 告警文案建议（只改监控文案，不改调度）

**产品（market 水位）—— 用这一条定义产品红/绿：**

> `[fin-data][product] A 股 {source} 主表未齐：{market_table} 交易日 {yyyymmdd} canonical_status!='ok' 或覆盖/列完整性未过门。产品 API 以 market_* 为准。禁止用 mirror_* 行数、mirror cached_at 或 mirror ALL 水位判定恢复。`

可挂：incremental 任务 FAILED / 未推进游标；`alert=a_share_canonical`；P1 `daily_basic_columns`；产品 503 `a_share_*_market_incomplete`。

**透传（mirror 额度缓存）—— 单独一条，不抵消产品红：**

> `[fin-data][passthrough] Tushare 额度缓存偏冷：{source} → {mirror_table} 的 21:00 data_mirror_daily_refresh 未写入或失败。这只影响 /api/v1/findata/...（及 /api/v1/tushare/... 别名）get_or_fetch 命中率，不是产品权威。产品成功仍只看 market_*。`

可挂：21:00 `status` 以 `fail:` 开头；mirror 预热行数异常（全日源远低于预期）。**稀疏 mirror 当日只有几十行不是产品失败**（P1 `a_share_mirror_only`：mirror 不像全日时 `mirror_only>0` 不当硬失败）。

**禁止的判定：**

- 用 `mirror_written` / mirror watermark 把产品任务标成功。
- 用产品 503 去停 21:00 mirror cron，或用 mirror 未刷新去停 incremental。
- 打开 `a_eod_bundle` 当「第三个写入器」来消告警。

---

## 4. 明确不做（本轮与后续默认）

| 不做 | 原因 |
|---|---|
| 退役 `mirror_*` 表或停 21:00 `data_mirror_daily_refresh` | mirror 专供透传挡额度；与产品读切不冲突 |
| 设置全局 `FIN_DATA_READ_SOURCE=canonical` | 进程级开关，会连带 HK/US 日线、财务、申万、ETF 等未产品化路径 |
| 打开 `a_eod_bundle.enabled` | 适配器仍是 `legacy_mirror_refresh`；曾与 21:00、incremental 叠成第三个 A 股写入器；生产 2026-10-01 19:35 起 `enabled=0` |
| 设置 `FIN_DATA_A_SHARE_API_CANONICAL_SINK` | 请求路径默认不写主表。打开会让遗留 `get_or_fetch` 再写 `market_*`，破坏 sole-writer |
| 把透传 / live wrap **批量**改读 `market_*` | 升格 = 单条 P0 风格 PR（独立开关、投影、`_read_source`、缺口 503、对账门禁）。本文件只登记契约 |

也不要为了「看起来一致」把三件套读开关改回 `mirror`，或把 `quote/daily` 的代码默认改成依赖进程级 `FIN_DATA_READ_SOURCE`。

---

## 5. 升格一条透传为产品面（另开 PR）

最低清单，与三件套同一标准：

1. 该数据集已有稳定 `market_*` 投影与 sole-writer。
2. 单接口环境变量（不要复用 `FIN_DATA_READ_SOURCE`）。
3. 合格窗口读 market；`_read_source=market`；缺口 503；不打上游、不写库。
4. 连续开市日对账（键差 / 可比列）；产品成功只看 market。
5. 文档把该行从 §2.2 / §2.3 移到 §2.1，并同步 [L5 白名单](./l5-main-dependency-whitelist.md)。

在此之前，调用方应把 `/api/v1/findata/...` 的非 §2.1 路径当作兼容透传或 live wrap，而不是产品 SLA。旧 `/api/v1/tushare/...` 只是同一 handler 的过渡别名。
