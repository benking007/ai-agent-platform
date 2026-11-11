# fin-data 采集任务体系架构复盘（2026-11-10）

状态：复盘结论 + 目标架构提案。本文只读审查代码与配置，未连生产库、未执行任何采集或写库命令。
基线：`main` @ `c0210b55`（2026-11-10）。上一轮同类审查见 [`sync-review-findata.md`](./sync-review-findata.md)（2026-09-02），本文以它为对照。
复现工具：`python scripts/check_task_inventory.py [--details] [--fail-on-overlap]`。它只读代码和配置文件，本文所有「任务定义数 / 重复调度数」都来自它的输出。

---

## 0. 结论摘要

1. **调度平面没有收敛，反而从 4 个变成 7 个。** 9 月审查要求「只保留一个持久化调度平面」。此后 crontab 去重、seed 不再覆盖运维修改等问题确实修好了，但同期又新增了 `fin_data_runtime` 租约执行器（11 个 manifest、151 个 job）、21 条版本化 `ops_sync_definitions`（大多停用）、以及往 APScheduler 里批量灌入的 17 + 38 + 33 条开放平台任务。再加上 fin_data 自带的 4 个 systemd 单元，现在代码和配置里共有 **356 条任务定义**。
2. **同一个采集器被两套调度器同时排程。** 10 个采集器同时出现在 APScheduler 内置任务和 runtime manifest 里，节奏还不一样（例如 A 股实时行情一边每 2 分钟、一边每 60 秒）；另有 10 个采集器只要运维打开对应的 sync definition 就会双跑；73 个 OpenAPI 产品被多于一个平面刷新。生产部署文档把两套写成「任选其一或组合运行」，只提醒了 APScheduler 与 crontab 不要重复，没有提醒它与 manifest 重复。
3. **任务量被 TTL「保鲜」机制人为放大。** 开放平台把「数据是否有效」绑在批次 TTL 上，cron 必须比 TTL 跑得更勤，否则接口返回 50301。结果是：日更、周更、季更的数据每 6–12 小时重采一次；23 个市场快照任务每天按标的（证券、指数或行业）逐个回拉 10 年或全历史窗口，全部挤在同一个 100 次/分钟的 Tushare 限流上。
4. **一个核心数据集有 5 个以上定时写入者。** A 股日线由盘后增量（3 个时段）、21:00 镜像刷新、`mkt_a_daily`（APScheduler）、`market-a_daily`（manifest）四条定时链路写入，还有一条已激活但停用的 `a_eod_bundle`，以及 4 个以上手工回补脚本。它落在 `market_daily_kline`、`mirror_a_daily`、`daily_kline`（旧表）、`rt_a_kline_snapshot`、`open_market_snapshot`/`open_market_record` 五处。
5. **执行模型撑不住现在的任务量。** API 进程内的 APScheduler 用默认 10 线程池，承载 143 条启用任务、每个工作日约 2,600 次子进程启动（盘中约 250 次/小时）；其中 71 条任务的超时是 3,300 秒。
6. **「成功」不等于「数据就绪」的问题依旧普遍。** 缺 Tushare token 时退出码为 0；逐标的扫描只要有一个成功就报 ok，预算耗尽也不报 partial；`python -c ... subprocess.call(...)` 包装的任务超时时只杀外层，内层进程留在系统里。

**根因**是体系以「任务」而不是「数据集」为中心：每接入一个产品就新增一条任务、一张批次表、一种状态存储，而旧链路从不下线。**优化方向**是改成以数据集为一等公民：一个数据集只有一个写入者，触发由交易日历和源发布节奏决定，产品层只读主表、不复制事实，全部任务跑在一个独立的执行服务里。按第 6 节分阶段推进，目标是从 7 个平面、356 条定义收敛到 1 个平面，以数据集计数，重复调度归零，并用 `check_task_inventory.py --fail-on-overlap` 在 CI 里守住。

---

## 1. 现状全景

### 1.1 七个调度平面

| 平面 | 定义在哪 | 谁执行 | 状态 / 日志存哪 | 定义数 |
|---|---|---|---|---:|
| APScheduler 内置任务 | `cron/cron_store.py` 的 `BUILTIN_CRON_TASKS` + `SOURCE_COMMANDS`；开放平台三组由 `supplementary_catalog.py`、`market_snapshot_catalog.py` 在 import 时注入 | API 进程内 `BackgroundScheduler`（默认 10 线程），每次 fork 子进程 | MySQL `cron_tasks` / `cron_logs` | 151（启用 143，XTick 8 条停用） |
| 只有命令、没有内置行的任务 | `SOURCE_COMMANDS` 有命令，代码里没有调度；调度只存在于生产 `cron_tasks` 行或 sync definition | 同上 | 同上 | 15（`cleanup_tables`、`yahoo_cache_preheat`、`reversal_pick_v2`、策略/Agent 任务、`us_basic` 等） |
| 进程内硬编码 | `cron/scheduler.py` 的 incremental 三时段和 quality；`data_mirror/_cron.py` 的 21:00 | APScheduler 线程内直接跑（incremental 入队给 `jobs/job_worker.py` 线程池） | `ops_jobs` / `ops_job_steps` / `ops_job_logs`；mirror 只写日志 | 5 |
| 版本化 sync definition | `jobs/sync_definitions.py` 代码注册，seed 进 `ops_sync_definitions`；启停只在库里 | APScheduler 触发 → `ops_jobs` → job worker | `ops_sync_definitions` / `ops_sync_runs` / `ops_job_leases` / `watermark` | 21（3 条 blocked；seed 默认全部 `registered + enabled=0`） |
| runtime 租约执行器 | 11 个 JSON manifest：`config/*-runtime.json`、`open_products/*_runtime_jobs.json`（另有 ifund 的 `collection-plan.json`） | 独立进程 `python -m runtime run`（systemd `financial-collection.service` 或 compose `findata-collector`），4 worker | 本地 SQLite `job_config` / `scope_work` / `audit` + 快照 JSON | 151（覆盖 252 个产品） |
| 系统 crontab | `cron/fin_data_crontab.txt`（另有主机 live crontab，可能漂移） | vixie cron | 各自日志文件 | 9 |
| fin_data 自带 systemd 单元 | `install/systemd/`、`deploy/` | 2 个常驻循环（`sync.rt_snapshot` 分钟级 A 股、5 秒级港股）+ 2 个 timer（20:15 窗口因子、18:16 贵金属） | 业务表 / 日志文件 | 4 |

几处语义互相冲突，靠注释和人记：

- **星期编号**：APScheduler 的 0 是周一，vixie cron 的 0 是周日。`cron_store.py` 里有十几段「不要写成 1-5」的注释，生产曾因此周六跑、周一不跑。
- **触发模型**：APScheduler 用 cron 表达式，manifest 用 `interval_seconds` + `ttl_seconds` + `depends_on`，sync definition 用 cron + lease + watermark。三者对「依赖」「重试」「过期」的理解都不同。
- **配置真源**：代码 dict、数据库行（`enabled`、运维改过的 `cron_expr`）、JSON manifest、crontab 文件、环境变量（`FIN_DATA_MIRROR_CRON_ENABLED` 等）共同决定生产行为。仅看代码无法复现生产调度。

### 1.2 关键数字

| 指标 | 数值 | 来源 |
|---|---:|---|
| 任务定义总数（7 个平面） | 356 | `check_task_inventory.py` |
| APScheduler 启用任务 | 143 | `BUILTIN_CRON_TASKS` |
| 一个工作日的子进程启动次数（仅 APScheduler） | ≈2,596 | 用 APScheduler `CronTrigger` 模拟 2026-11-09（周一） |
| 盘中每小时启动次数（9–11、13–15 点） | ≈253 | 同上 |
| APScheduler 执行线程 | 10（默认值，代码未配置） | `cron/scheduler.py:get_scheduler` |
| 超时 3,300 秒的任务 | 71 | `_TASK_TIMEOUTS` |
| 跨平面重复调度的采集器 | 10 | 见附录 A.1 |
| 打开 sync definition 就会双跑的采集器 | 10 | 见附录 A.2 |
| 被多于一个平面刷新的 OpenAPI 产品 | 73 | 见附录 A.3 |
| 逐标的、10 年或全历史窗口、每天跑的市场快照任务 | 23（其中 8 个全历史） | `market_snapshot_catalog.py` |
| DDL 中出现的不同表名（不含测试） | ≥215 | `CREATE TABLE` 静态扫描（py + sql + compat） |
| 其中 `open_*` 表 | 38 | 同上 |
| 含 `CREATE TABLE` 的 Python 文件 / SQL 文件 | 50 / 45 | 同上 |

### 1.3 用一个数据集看全貌：A 股日线

| # | 写入者 | 触发 | 写入目标 |
|---|---|---|---|
| 1 | `ops_incremental_daily`（`jobs/handlers.py:390`） | 进程内 15:10 / 16:40 / 22:10，周一至周六 | `market_daily_kline` / `market_daily_basic` / `market_adj_factor` |
| 2 | `data_mirror_daily_refresh` | 进程内 21:00 工作日 | `mirror_a_daily` 等，再经 `canonical_sink` 写 `market_daily_kline` |
| 3 | `a_eod_bundle@1` | sync definition 21:05；生产 `active + enabled=0`，适配器仍是 mirror-first | 同 2 |
| 4 | `mkt_a_daily` / `mkt_a_factor` / `mkt_a_daily_basic` | APScheduler 07:08 / 07:12 / 07:16 每天 | 本地新鲜时只存水位；否则从 Tushare 拉取并 `sync_mirrors` 写 `mirror_*`，再写 `open_market_snapshot` / `open_market_record` |
| 5 | `market-a_daily` 等 | runtime manifest，每 21,600 秒 | 同 4（同一个 `open_market_runtime.py market` 入口） |
| 6 | `a_share_market_snapshot` / preview / evening | APScheduler 09:05 / 16:30 / 20:35 | 读日线，写 `a_share_market_snapshot`、`a_share_breadth_daily` |
| 7 | `rt_snapshot` | systemd `fin-data-rt-snapshot-minute.service` | `rt_a_kline_snapshot` |
| 8 | 手工补数 | `sync/daily_kline_backfill.py`、`scripts/reconcile_a_share_daily_gap.py`、`backfill_a_share_quote_daily_gap.py`、`repair_a_share_audit_gaps.py`、`backfill_a_daily_basic_nulls.py` | `market_*`（经 `canonical_sink`） |
| 9 | 旧链路 | `core/db.py:2720`（`daily_kline`）、`merge_daily_kline_to_market.py`、`migrate_phase1.py` | `daily_kline` / `market_daily_kline` |

ADR 0006 和 `tushare-phase2a-scheduler.md` 早已把「同一数据集只保留一个 writer」列为前提，但 11 月新增的 4、5 两条又加了两个。

其他数据集也有同类问题，以下几处已核实：

- **公告**：`tushare_announcements_daily`（17:30）和 `aspd_announcements_daily`（19:00）两个内置任务都写 `text_announcement`，来源字段和去重口径不同。
- **港股日线**：`mirror_hk_daily` 由 data_mirror 21:00（全量）、`hk_etf_daily` 21:20（ETF 子集，东财/腾讯回退时 `INSERT OR IGNORE`）、开放平台 `mkt_hk_daily` 22:18 共同写；Tushare 的 `REPLACE` 会覆盖回退行的来源标记。
- **K 线统计的日线写入只在手工脚本里**：`crawl_kline_stats.py` 的定时路径（`run_kline_crawl`）只读日线、写统计，不写 `daily_kline`；`fetch_and_store_daily` 只被 `scripts/fix_kline_data.py` 调用。（初稿写成定时任务附带写日线，2026-11-10 核实后更正。）同一 `source_id` 在 15:30 和 22:30 各跑一次，属于校准，不是双写。
- **质量检查两套**：进程内 `ops_quality_daily_check`（23:30，真跑 `run_daily_check`）和 sync definition `quality_gate` 并存，`jobs/handlers.py` 里还留着不做事的 `quality_placeholder`。

### 1.4 存储层

- **同一事实多处存放。** 日线见上表。K 线统计有 `kline_stats` / `market_kline_stats`，快讯有 `ths_flash` / `text_news_flash`，标的主数据有 `core_instruments` 加 `a_stock_basic` / `hk_basic` / `us_basic` / `etf_basic` / `hk_etf_basic` / `us_etf_basic` 六张卫星表。读路径靠 `core/new_read.py` 的「新表优先、空或断崖回退老表」兜底，这让旧表无法下线。
- **产品层复制事实层。** `open_market_record` 以 JSON 存每条记录，与 `market_daily_kline` 等主表重复；`prune` 每天再把 48 小时外的快照删掉。38 张 `open_*` 表里，至少有十种同构的「批次 + 事实 + 有效期」模型：`supplementary_batch/fact`、`cb_batch/row`、`etf_realtime_batch/proof`、`stock_flow_generation/snapshot`、`market_snapshot/meta/record`、`base_snapshot`、`text_news_batch`、`tail_provider_page`、`announcement_catalog_batch/fact/scope`、`tushare_monthly/window`。
- **源客户端分散。** Tushare 至少有 5 条调用路径（`clients/tushare_client_pool.py`、`routes/tushare/routes_util.py`、`clients/tushare_handler.py` 直接 `pro_api`、`clients/tushare_transport.py` 裸 POST、以及 `crawl_kline_stats.py` 等处内联 `pro.daily`），限流也有 4 套以上（全局文件锁、`jobs/rate_limit.py` 按接口间隔、客户端池令牌桶、各 backfill 自带限流器，data_mirror 自己 sleep）。东财同样有 5 套以上 HTTP 封装。这直接削弱了 R6 中「统一源预算」的前提。
- **文档与代码漂移。** `docs/DEVELOPER-GUIDE.md:534` 仍写「启动时按默认值覆盖 `enabled`，PATCH 改的启用状态重启即被重置」，而现行 seed 已不再覆盖 `enabled`；`DATA_DICTIONARY.md` 记录 114 张表，代码里的 DDL 已约 209 张，且仍把已有写入者的 `fundamental_financial_statement`、`flow_hsgt_flow`、`flow_block_trade` 标为「无写入路径」。运维按文档操作会做错判断。
- **DDL 分散。** 50 个 Python 文件含 `CREATE TABLE`，13 处非脚本代码在运行时 `ALTER TABLE`。`cron_store.py` 启动时自己补列、改外键；runtime 执行器在 SQLite 上自己 `ALTER`。`scripts/phase1_schema.sql` 与 `migrations/phase1_schema.sql` 字段不一致的问题，9 月已指出，至今仍在。
- **历史残留。** 7 张 `cz_strategy_*_bak_20260820`、XTick 6 张停更表、`market_calendar`（0 行）仍在业务库里。

### 1.5 运行状态有八种存法

| 存储 | 记录什么 |
|---|---|
| `cron_tasks` / `cron_logs` | APScheduler 任务与每次执行（LONGTEXT 输出，每个工作日约 2,600 行） |
| `ops_jobs` / `ops_job_steps` / `ops_job_logs` | incremental、backfill 队列 |
| `ops_sync_definitions` / `ops_sync_runs` / `ops_job_leases` / `watermark` | 版本化 sync 的 run、租约、水位 |
| runtime SQLite `job_config` / `scope_work` / `audit` | manifest job 的 scope 级租约、覆盖区间、有效期 |
| `open_*_batch.valid_until` 等 | 每个产品自己的有效期（33 个 Python 文件读写 `valid_until`） |
| JSON 状态文件 | ASPD cursor、同花快讯日状态、财务回补 manifest（`fcntl` 锁） |
| Tushare 限流状态文件 | 默认 `/tmp/fin-data-tushare-global-rate.json` |
| `ops_quality_*`、`shadow_*_audit`、`ops_sync_integrity_exceptions` | 质量和对账 |

「这个数据集现在新不新、缺多少、是谁在什么时候写的」至少要查三处，且口径不同。

---

## 2. 与 9 月审查对照：哪些收敛了，哪些扩散了

| 9 月问题 | 现在 | 判断 |
|---|---|---|
| root crontab、APScheduler、crontab 文件三套事实来源 | 2026-11-09 已把重复行从 `fin_data_crontab.txt` 删掉，APScheduler 宣布为唯一调度源 | 部分收敛；主机 live crontab 是否已同步删除，需在生产确认 |
| seed 每次重启覆盖运维修改 | `builtin_seed_hash` 只在未被改过时跟进 | 已修复 |
| scheduler 无 `max_instances` / `coalesce` | APScheduler 默认 `max_instances=1`、`coalesce=True`；sync cron 显式设置 | 已修复 |
| cron 子进程超时不杀进程组 | 现在只杀直接子进程。`eod_daily_screens`、`eod_cb_and_tail_daily`、`macro_economy_curves` 是 `python -c` 再 `subprocess.call`，超时后内层进程成为孤儿；runtime 执行器则会 `killpg` | 未修复；而且两套执行器行为不同 |
| 部分失败、无数据被当成功 | `supplementary_schedule.py` / `market_snapshot_schedule.py` 在缺 token 时 exit 0；`run_dataset` 只要有一只成功就 ok，预算耗尽不报 partial。sync definition 和 runtime 执行器则有严格的质量报告契约 | 新代码一半更好、一半更差 |
| 只保留一个调度/worker 服务，API 不承担 worker | API 进程仍承载 APScheduler、job worker、mirror 刷新；又多了一个 runtime 执行器进程 | 扩散 |
| 统一 run / watermark / source health | 新增了 sync definition 和 runtime SQLite 两套，各自完整、互不相通 | 扩散 |
| Phase 2a 定义上线后退役旧 writer | 21 条定义里只有产品主数据等少数激活，其余停用；旧 writer 都还在 | 停滞在半迁移 |

---

## 3. 根因

**R1. 以任务为中心，而不是以数据集为中心。** 体系里没有「数据集」这个对象。接一个新产品的做法是：加一条 cron、加一个 worker 子命令、加一张批次表。于是同一份 Tushare 数据会被不同产品各拉一次、各存一份、各管一次有效期。

**R2. 有效期与采集耦合（TTL 保鲜）。** 产品是否可读，取决于它的批次是否在 TTL 内，而不是主表的数据是否已覆盖到最近一个应发布日。为了让批次不过期，日更数据要每 6–12 小时重采一次，季报和高管变动也要每天全量扫一次。`supplementary_catalog.py` 的注释写得很直白：月度、季度源因为 TTL 比发布周期短，只能按 TTL 刷新。

**R3. 迁移只加不减。** 主表、镜像、旧表、版本化定义、runtime manifest 都是「先并行跑，验证后切换」，但切换和下线的步骤一直没走完。每一轮都多出一个 writer 和一套状态。

**R4. 调度、执行、API 同进程，且每次触发 fork 一个解释器。** 10 线程池既跑长任务也跑分钟级任务；部署重启会打断在途任务（靠 6 小时后的 sweeper 标 abandoned）；分钟级行情每次都要冷启动 Python、重新 import 依赖。

**R5. 成功语义没有统一契约。** runtime 执行器要求采集器最后一行输出质量报告（`status`、`complete`、`row_count`、`coverage`、`source`、`valid_until`），这是全仓库最严格的契约。APScheduler 任务只看退出码，而好几个 schedule 模块为了「不在每个 tick 记失败」故意 exit 0。

**R6. 源预算是全局的，任务却各自为政。** 23 个逐标的扫描任务与全部日终任务共享 100 次/分钟的 Tushare 预算，任务之间没有优先级。限流状态文件默认在 `/tmp`，而 `financial-collection.service` 开了 `PrivateTmp=true`，如果该进程的环境没有显式设置 `FIN_DATA_TUSHARE_LIMITER_STATE`，两个进程会各用一份限额（部署文档已给出正确配置，需在生产核实）。

---

## 4. 目标架构

### 4.1 原则

1. **一个数据集，一个写入者。** 回补、修复是同一写入者的不同模式（窗口、范围不同），不是另一条链路。
2. **触发由发布节奏决定。** 数据集声明「按哪个交易日历、在什么时刻之后应该有数据」；执行器在应发布未到位时重试，到位后推进水位、停止请求。不再用固定 TTL 逼着重采。
3. **产品只读主表。** OpenAPI 产品是主表上的查询或视图，可用性由「依赖数据集的水位是否覆盖请求窗口」推导，不复制事实、不维护自己的有效期。
4. **增量按日期，不按证券回拉历史。** 能按 `trade_date` / `ann_date` 一次拉全市场的接口一律按日增量；历史只做一次有界回补，带 checkpoint。
5. **一个执行服务，一份运行状态。** API 进程只读状态；调度、租约、重试、水位、质量报告都在一个独立服务和一组 MySQL 表里。
6. **成功只有一种定义。** 每次执行都必须给出结构化质量报告，状态只允许 `ready / partial / empty_verified / not_disclosed / skipped_config / failed`。配置缺失是 `skipped_config`，在看板上不显示为绿色。

### 4.2 分层

```
Source adapter（每个上游一个：tushare / eastmoney / ths / cninfo / sec / yahoo …）
   │  统一会话、分页、限流预算、错误分类
   ▼
Dataset（一等公民）
   │  spec：key、source、universe、分区键、日历触发、依赖、水位规则、写入表、SLA
   │  唯一 writer → canonical 表（core_ / market_ / fundamental_ / flow_ / text_ / macro_）
   │  watermark：dataset × market × partition × source
   ▼
Product（OpenAPI / 看板 / 技能）
      只读 canonical；dataReadiness = 依赖数据集水位 vs 请求窗口 vs 发布日历
```

`mirror_*` 降为只读缓存（读穿用，不回写主表）；旧平铺表改成主表上的视图，读路径不再回退。

### 4.3 统一的数据集声明（示意）

```yaml
key: a_daily
source: tushare.daily
market: A
universe: market            # market = 一次全市场；symbol = 按证券分区（仅限没有按日接口的源）
partition: trade_date
trigger:
  calendar: core_trade_calendar:SSE
  after: "15:30"            # 交易所时区
  retry: {every: 30m, until: "23:00", on: [upstream_empty, rate_limit, timeout]}
depends_on: [a_trade_calendar, a_instruments]
writer: market_daily_kline
watermark: {advance_when: "write_committed && integrity_passed", lookback_correction_days: 3}
backfill: {mode: bounded, checkpoint: ops_sync_watermark}
sla: {ready_by: "17:00", gap_count_max: 0}
budget: {source: tushare, priority: high}
products: [api-025, api-026, api-089, api-141]
```

现有几套定义都能映射进来：`SyncDefinition` 的 `watermark_spec` / `retry_policy` / `concurrency_key` 直接沿用；manifest 的 `depends_on`、`universe_command`、`max_parallel`、`lane`、质量报告契约直接沿用；APScheduler 的 cron 表达式变成 `trigger`。

### 4.4 执行服务：合并现有两套，不再新造

两套已有执行器各有一半是对的：

| 能力 | `fin_data_runtime` Controller | `ops_sync` 引擎（`jobs/sync_runtime.py`） |
|---|---|---|
| 进程组超时 / 停机终止、输出预算 | 有 | 依赖 job worker 线程 |
| scope 级租约、公平轮转、实时 lane | 有 | 只有 `concurrency_key` 级租约 |
| 质量报告契约、依赖门控 | 有（严格） | 有 integrity gate |
| 状态存储 | 本地 SQLite，主库看不到 | MySQL，看板可查 |
| 触发 | 只有 interval + TTL | cron + 交易日历 |
| 水位 | 覆盖区间（不跨 job 共享） | `dataset::MARKET::INSTRUMENT::source` |

建议以 runtime Controller 的执行内核（进程组、租约、scope、质量契约、公平调度）为基础，把状态迁到 MySQL 并复用 `ops_sync_runs`、`ops_job_leases`、`watermark`，再加上日历触发。部署为独立的 `fin-data-sync.service`。完成后：

- API 进程不再启动 APScheduler、job worker 和 mirror 刷新。
- 分钟级实时任务改成常驻 lane 内循环，不再每分钟 fork 一个解释器。
- 策略和 Agent 任务（红K、反转选股、模拟盘、晨报、行业龙头）移出数据服务，回到各自 Agent 的调度里。它们是数据的消费者，不该和采集共用线程池和失败语义。

### 4.5 存储收敛

| 族 | 处置 |
|---|---|
| `core_* / market_* / fundamental_* / flow_* / text_*` | 主表，保留。目前只存在 `open_*_fact` 里的事实，按域新建主表（如 `fundamental_holder_top10`、`flow_margin_detail`） |
| `mirror_*` | 只作读穿缓存，带 `fetched_at`；删除 mirror → canonical 的 sink 路径 |
| 旧平铺表（`daily_kline`、`kline_stats`、`ths_flash`、`yp_topic_*` 等） | 先换成主表上的同名视图，观察无写入后删除；`new_read` 回退逻辑随之删除 |
| `open_*`（38 张） | 批次、有效期一类元数据合并成一张通用的数据集分区表（dataset、partition、coverage、observed_at、source、method_version、quality）；`open_market_record` 对主表已覆盖的数据集停写；产品改为主表查询 |
| 运行状态 | `cron_*`、`ops_jobs*`、`ops_sync_*`、runtime SQLite 合并为 run / attempt / lease / watermark / quality 一组表 |
| `*_bak_*`、XTick 停更表 | 导出归档后移出业务库 |
| DDL | 只允许 `migrations/` 下带版本台账的迁移；采集代码和启动流程禁止 `CREATE` / `ALTER` |

### 4.6 两个立竿见影的改造

**逐标的历史扫描改成按日增量。** 23 个市场快照任务（个股资金流、融资融券明细、龙虎榜、营业部、质押、回购、增发、分红、高管变动、十大股东等）现在每天对每只证券回拉 10 年或全历史。按 Tushare 的接口形态，多数可以按 `trade_date` 或 `ann_date` 一次拉全市场（需逐个接口核实参数和单次行数上限）。改完后，日常调用从「证券数 × 数据集数」降到「数据集数 × 分页数」；历史只回补一次，带 checkpoint。

**用发布日历推导可用性，取消 TTL 保鲜。** 季报、披露类数据在发布窗口外不需要每天重采；行情类数据在交易日收盘后到位一次即可。对开放平台的 38 + 33 条 TTL 驱动任务，这一项预计能去掉一大半执行次数。

---

## 5. 度量与守护

| 指标 | 现在 | 目标 | 怎么量 |
|---|---:|---:|---|
| 调度平面 | 6 | 1 | `check_task_inventory.py` 的 `planes` |
| 跨平面重复调度的采集器 | 10 | 0 | `collector_overlaps` |
| 打开 sync definition 就会双跑的采集器 | 10 | 0 | `gated_collector_overlaps` |
| 多平面刷新的产品 | 73 | 0 | `product_overlaps` |
| 每个数据集的定时写入者 | A 股日线 ≥4 | 1 | 数据集 spec 的 `writer` 唯一约束 |
| 每个工作日 fork 子进程次数 | ≈2,600（仅 APScheduler） | 实时 lane 常驻后显著下降 | run 表计数 |
| 缺配置或部分成功却记为成功的执行 | 多处 | 0 | 质量报告必填 |
| 业务库表数 | ≥215 个表名 | 按 4.5 收敛 | `information_schema` |

阶段 0 完成后，把 `check_task_inventory.py --fail-on-overlap` 接进 CI。之后任何新增任务只要和已有采集器、产品重复，CI 就会失败。

---

## 6. 分阶段路线

每个阶段都有退出条件，前一阶段不达标不进入下一阶段；切换时先停旧 writer、再启新 writer，任何时刻同一数据集只有一个 writer。

### 阶段 0：止血（只改配置和少量代码，风险低）

1. **确定生产拓扑。** 如果生产同时跑 `fin-data.service` 和 `financial-collection.service`，附录 A.1 的 10 个采集器必须二选一。建议保留 manifest 侧（它的质量契约和进程组管理更严格），在 `cron_tasks` 中把对应 10 行 `enabled=0`。反过来，如果不跑 collector，就在部署文档中删掉「组合运行」的说法。
2. **附录 A.3 的 73 个产品同理**：每个产品只保留一个刷新平面。
3. **收紧成功语义。** 缺 token 改为非零退出，或输出 `skipped_config` 状态，由调度方单独计数和告警；`run_dataset` 预算耗尽或失败比例超阈值时报 partial。
4. **修孤儿进程。** cron 子进程用 `start_new_session=True`，超时用 `os.killpg`，与 runtime 执行器一致；`python -c ... subprocess.call` 的任务改成直接调用入口。
5. **只有库里才有的任务回到代码。** 导出生产 `cron_tasks` 中没有 `builtin_key` 的行（附录 A.4），要么补进代码，要么删除。
6. **核实限流状态文件。** 两个进程的 `FIN_DATA_TUSHARE_LIMITER_STATE` 必须指向同一个非 `/tmp` 路径。
7. **把 APScheduler 线程池显式配置**，并把实时任务的 cron 收窄到连续竞价时段（现在 `9-11,13-15` 包含午休和收盘后的整小时）。
8. **修正误导运维的文档。** `DEVELOPER-GUIDE.md` 中关于 seed 覆盖 `enabled` 的描述、`DATA_DICTIONARY.md` 中「无写入路径」的表清单，按现行代码更新。

退出条件：`collector_overlaps = 0`，`product_overlaps = 0`，CI 已接入 `--fail-on-overlap`。

### 阶段 1：统一状态与契约

- 在 MySQL 建一组 run / attempt / lease / watermark / quality 表（以 `ops_sync_runs`、`ops_job_leases`、`watermark` 为基础扩展），runtime 执行器改写 MySQL。
- 所有采集入口输出同一份质量报告；APScheduler 侧的 `run_task_impl` 也解析它，不再只看退出码。
- 看板和 `/ops/readiness` 只读这组表。

退出条件：任意数据集都能在一张表里查到最近一次 run、水位、覆盖区间和质量状态。

### 阶段 2：独立执行服务

- 按 4.4 合并执行内核，部署 `fin-data-sync.service`；API 进程关闭 APScheduler、job worker 和 mirror 刷新。
- 实时任务改为常驻 lane。
- 策略、Agent 任务迁出。

退出条件：API 重启不影响任何在途采集；`cron_tasks` 只剩待迁移的过渡任务。

### 阶段 3：按域数据集化（每个域单独切换、单独验收）

推荐顺序，按收益和风险排：

1. **A 股日终三件套**（日线、每日指标、复权）：收敛为一个 writer，退役 21:00 mirror sink、`a_eod_bundle`、`mkt_a_*` 和 manifest 中的对应任务；验收沿用 ADR 0006 的逐日键集和连续 PASS 要求。
2. **市场快照 23 个逐标的扫描**：按 4.6 改成按日增量，产品改读主表。
3. **标的主数据**：`event_*` 定义与内置任务二选一（附录 A.2），卫星表只作源镜像。
4. **文本、研报、公告**：ASPD、tushare 公告、`text_catalog_worker`、`research_worker` 收敛到 `text_*` 主表。
5. **宏观、利率、商品**：`fred_macro`、`economy_runtime`、`remaining_worker`、`supplementary_*` 收敛到一张宏观指标主表。
6. **港股、美股**：`hk_daily`、`us_daily` 沿用已有 sync definition，退役 Google、Yahoo 脚本型补数。

退出条件（每个域）：一个数据集一个 writer；连续 10 个交易日水位和键集 PASS；旧 writer 已停且有回滚开关。

### 阶段 4：存储收敛与删除

- 旧平铺表换成视图后删除，`new_read` 回退逻辑删除。
- `open_*` 按 4.5 合并；`open_market_record` 停写主表已覆盖的数据集。
- `*_bak_*`、XTick 停更表归档出库。
- 运行时 DDL 全部移到 `migrations/`。

退出条件：每张表都有唯一 owner 数据集或明确的缓存、审计定位。

---

## 7. 风险

- **双跑窗口。** 任何切换都要先停旧再开新，回滚时反过来；附录 A.2 的 10 条 definition 绝不能在内置任务还开着时打开。
- **生产状态不可见。** `cron_tasks.enabled`、运维改过的 `cron_expr`、`ops_sync_definitions` 的激活状态只在生产库里。阶段 0 第 1、5 步之前，要先只读导出这些行，和本文附录比对。
- **主表回补成本。** 逐标的改按日增量后，历史回补要一次性、有界地跑完。要先测清 Tushare 的单次行数上限和积分权限，再定批次。
- **产品契约。** D7 之后 50301 只表示「没有采集过」或「完整性校验失败」，不再表示「过期」。产品改读主表后，`dataReadiness` 按主表水位判断，网关的 50301 判定同步调整，并做契约测试。

---

## 8. 决策记录

| 编号 | 问题 | 决定（2026-11-10） | 落地方式 |
|---|---|---|---|
| D1 | 开放平台产品由谁调度 | 只由独立采集服务（`financial-collection.service`）调度 | 勾选清单中 81 条 APScheduler 内置任务建议「停用」（38 条 `supp_*`、33 条 `mkt_*`、10 条实时 / 日更）；勾选确认后在生产 `cron_tasks` 置 `enabled=0`，再改代码默认值 |
| D2 | 实时任务与长任务隔离 | 实时任务用单独执行器，长任务限并发 | APScheduler 分三个执行器：实时、长任务、普通，线程数可配置 |
| D3 | 只在生产库里的任务 | 导出带中文名称的清单，由负责人逐条勾选 | `scripts/export_task_checklist.py`；本版清单见 `docs/task-checklist-20261110.{md,csv}`，生产执行 `--from-db` 补齐生产状态和「仅生产库」的行 |
| D4 | 主数据用哪套任务定义 | **B：版本化同步定义**（`ops_sync_definitions` 的 `event_*`） | 见 8.3 |
| D5 | A 股日线、公告各留哪个写入者 | A 股日线三件套只留**盘后增量**（`ops_incremental_daily`）；公告只留 **ASPD**（巨潮） | 见 8.4 |
| D6 | 统一后的执行内核 | **A：以独立采集服务的 Controller 为内核**，运行状态改写到 MySQL | 见 8.5 |
| D7 | 开放平台数据按批次过期 | **不再过期**，实时类也一样。始终返回最新一代，不标注是否过时，由调用方自行判断；不通知下游 | 见 8.1 |
| D8 | 开放平台与主表重复存放 | **不再重复存放**。主表是唯一事实存储，产品只读主表 | 见 8.2 |
| D9（2026-11-11） | 数据保留期由谁决定 | **由业务决定，不由存储结构决定**。业务数据和运维流水都不按天数删除；只有登录会话、授权码这类凭证按有效期失效 | 开放平台行情快照清理只删已被新快照覆盖的旧版本，独有日期迁入归档；滚动快讯旧批次按天归档；实时类（全市场行情、资金流、深交所 ETF）被替换的整代压缩进 `open_realtime_archive`；`cleanup_config.json` 清空；`kaipanla_cleanup`、`compat_diagnostics_prune` 停用；采集服务不再删审计 |

### 8.1 去掉批次过期（D7）

现状：过期判断没有集中在一处，而是分散在每个产品族的读函数里，`valid_until <= now` 就抛 `LookupError`，路由转成 50301。

| 产品族 | 读路径上的过期判断 | 类别 |
|---|---|---|
| 补充产品（社融、CFETS、EIA、LME、ESG、两融标的等，含 remaining_worker 发布的产品） | `open_products/supplementary_cache.py` 两处 | 非实时 |
| 公告、研报全文档案 | `announcement_archive.py`、`research_archive.py` 各 6 处 | 非实时 |
| 研报、新闻元数据，产业链 | `research_native.py`、`text_native.py`、`chain_native.py`，及对应 worker | 非实时 |
| 基础快照（交易日历、行业、非 A 股主档） | `core/open_platform_bootstrap.py`、`current_industry.py`、`non_a_source_roles.py` | 非实时 |
| ETF 目录 | `routes/open_etf_directory_routes.py` | 非实时 |
| 行情快照（`open_market_*`） | 不看 `valid_until`，但要求快照窗口 `end_date >= 请求结束日`，请求结束日默认今天，等于每天必须重写 | 非实时 |
| 实时行情、实时资金流、ETF 实时 IOPV | `core/open_market_realtime.py`、`stock_flow_market.py`、`etf_realtime.py` | 实时 |

做法：

1. **读侧去掉所有过期判断，实时类也一样。** `valid_until`、采集时刻年龄、实时 tick 年龄都不再让读取失败，一律返回最新一代，不标注是否过时。只在「没有任何批次」「请求窗口从未采集」「最新一代完整性校验失败」时返回 50301；最新一代损坏时仍不回退旧代。`valid_until` 列保留但不再参与读判断，后续随表结构收敛删除。
2. **行情快照不再要求今天重写。** 优先选完整覆盖请求窗口的快照；没有的话，返回与请求窗口有交集的最新快照。
3. **写入侧的时效校验不变。** 实时采集仍拒收超过 180 秒的 tick，披露事实发布前仍检查公告目录年龄，聚合采集仍检查依赖新鲜度。这些决定的是「这一批能不能写进去」，与读侧无关。
4. **采集服务的触发与过期脱钩。** manifest 的 `ttl_seconds` 不再决定读侧可用性；`interval_seconds` 按源的发布节奏设置（日更每日一次、月更 / 季更按发布日），不再为了赶在过期前重采。这一步单独提交。

第 1–3 项已在 [PR #304](https://github.com/benking007/ai-agent-platform/pull/304) 实现，涉及 24 个读路径文件；21 个断言「过期即拒绝」的用例改为新语义。

### 8.2 去掉重复存放（D8）

主表是唯一事实存储，开放平台产品只读主表；需要保留历史版本的数据（财务报表修订、公告和研报档案），版本放在主表里，不另存一份。主要重复关系：

| 开放平台存储 | 对应主表 | 现状 |
|---|---|---|
| `open_market_record`（`mkt_*` 的 28 个记录模式数据集，以 JSON 存每行） | 个股资金流 `flow_money_flow`、融资融券 `flow_margin`、龙虎榜 `flow_dragon_tiger`、十大股东 `fundamental_top_holder` / `fundamental_top_flow_holder`、分红回购 `fina_dividend` / `fina_repurchase`、日线 `market_daily_kline` 等 | 多数主表为空或已停更（XTick 下线后无写入者），开放平台反而是唯一在更新的副本 |
| `open_market_record`（另外 5 个，主表水位模式） | `market_daily_kline`、`market_daily_basic`、`market_adj_factor` 等 | 已只存水位，不存数据 |
| `open_supplementary_batch/fact` | `flow_macro_indicator`、`us_macro_monthly` / `cn_macro_monthly`、`rate_*` | 宏观主表为空或口径不同 |
| `open_financial_versions` / `open_financial_business` | `fundamental_financial_statement`、`fundamental_fina_indicator` | 两边都在写，来源相同 |
| `open_announcement_*`、`open_report_text_*`、`open_text_news_batch` | `text_announcement`、`text_research_report`、`text_news_flash` | 两边都在写 |
| `open_etf_realtime_*`、实时 `open_market_snapshot` | `rt_*_snapshot` | 两套实时存储 |

做法：按数据集逐个切换，每个数据集三步，与阶段 3 合并执行：

1. 采集改为按日增量写主表（主表为空的先一次性回补），写入者唯一。
2. 产品读路径改读主表，按主表水位判断可用性（即 8.1 的语义）。
3. 停写开放平台副本，观察期后删表。

先从 `mkt_*` 的 28 个记录模式数据集开始：它们既是重复存放最重的，也是每天整窗重写、拖慢写库的那批。

### 8.3 主数据改由同步定义调度（D4）

7 条 APScheduler 内置任务与 7 条 `event_*` 同步定义用同一个命令（附录 A.2）。切换后由同步定义调度，内置任务停用：

| 内置任务（停用） | 同步定义（启用） |
|---|---|
| `a_stock_basic` | `event_a_stock_basic@1` |
| `hk_basic` | `event_hk_basic@1` |
| `etf_daily` | `event_etf@1` |
| `fina_event_daily` | `event_fina@1` |
| `hsgt_daily` | `event_hsgt@2`（v2 改到 08:20，与内置任务同一时刻） |
| `block_trade_daily` | `event_block_trade@1` |
| `rate_daily` | `event_rate@1` |

`event_us_basic@1`、`event_us_etf@1`、`event_hk_etf_index@1` 已在生产启用，不变。

切换顺序：先在生产 `cron_tasks` 把内置任务置 `enabled=0`，确认没有在跑的实例后，再激活对应定义；第二天核对水位和行数。回滚反过来。代码侧这 7 条内置任务已改为空库 seed `enabled=0`；生产行由 `scripts/apply_task_decisions.py` 切换，它在内置行仍开着或仍有实例在跑时拒绝激活。

### 8.4 每个数据集只留一个写入者（D5）

**A 股日线、每日指标、复权因子**只由盘后增量（`ops_incremental_daily`，15:10 / 16:40 / 22:10 三次）写入。其他写入者的处置：

| 写入者 | 处置 |
|---|---|
| `data_mirror_daily_refresh`（21:00 镜像日终刷新） | 去掉 A 股三件套部分，保留港股和申万行业 |
| `a_eod_bundle@1` 及其子项 `a_daily@1`、`a_daily_basic@1`、`adj_factor@1` | 保持不启用 |
| `conditional_repair@1` | 保持不启用，需要时手动跑 |
| `mkt_a_daily`、`mkt_a_factor`、`mkt_a_daily_basic` | 已按 D1 停用；其产品随 D8 改读主表 |

切换按 ADR 0006 的验收标准：盘后增量连续 10 个交易日逐日键集 PASS 后，再去掉镜像刷新里的 A 股部分。代码默认已去掉；验收期内用 `FIN_DATA_MIRROR_CRON_SOURCES` 把 A 股三源留在 21:00 刷新里，验收通过后删掉这个变量（逐日键集要拿 mirror 对比，mirror 不能先停）。

**公告**只保留 ASPD（`aspd_announcements_daily`，19:00）。`tushare_announcements_daily`（17:30）停用，两者不再同时写 `text_announcement`。开放平台公告目录（`text_catalog_worker`）随 D8 改读 `text_announcement`。

港股日线（`mirror_hk_daily` 有 3 个写入者）和美股日线不在 D5 范围内，另行收敛。

### 8.5 执行内核（D6）

以 `fin_data_runtime` Controller 为执行内核：沿用它的进程组超时与终止、scope 级租约、公平轮转、实时 lane、质量报告契约和依赖门控。需要补的部分：

1. **状态迁到 MySQL。** 本地 SQLite 中的 run、scope 租约、覆盖区间改写到 MySQL，复用 `ops_sync_runs`、`ops_job_leases`、`watermark`，看板和 `/ops/readiness` 直接可查。这是 4.4 和阶段 1 的第一步。
2. **加日历触发。** 现在只有 interval + TTL；补 cron 和交易日历触发，承接 APScheduler 和同步定义的调度。
3. **承接同步定义。** D4 切换过去的 `event_*` 定义，在阶段 2 改由该内核执行；`ops_sync` 引擎的水位格式（`dataset::MARKET::INSTRUMENT::source`）沿用。
4. **API 进程退出调度。** 内核以 `fin-data-sync.service` 独立部署后，API 进程不再启动 APScheduler、job worker 和 mirror 刷新。

### 8.6 已关闭的问题

- **实时类产品是否保留时效**：不保留，也不标注是否过时（D7）。
- **是否需要通知下游**：不需要（D7）。

## 9. 实施状态（2026-11-10）

代码在 `cursor/collection-phase0-e705` 分支，部署步骤见 [deploy-collection-task-convergence-20261110.md](./deploy-collection-task-convergence-20261110.md)。

| 项 | 状态 |
|---|---|
| 阶段 0 第 1、2 步（D1 / D4 / D5 每个任务只归一处） | 已完成。归属写在 `cron/task_decisions.py`，91 条内置任务空库 seed 为停用（D1 81 条、D4 7 条、D5 1 条、D9 2 条）；生产行由 `scripts/apply_task_decisions.py` 分阶段切换，带记录和回滚。`check_task_inventory.py` 报 `collector_overlaps=0`、`product_overlaps=0` |
| 阶段 0 第 3 步（成功语义） | 已完成。退出码 75 记 `partial`、78 记 `skipped_config`，健康看板按失败计 |
| 阶段 0 第 4 步（孤儿进程） | 已完成。cron 子进程独立进程组，超时 `killpg` |
| 阶段 0 第 5 步（只在库里的任务） | 已完成。XTick 与已删除命令的行由 `--phase cleanup` 删除；策略 / Agent 任务迁到 `cron/strategy_crontab.txt` |
| 阶段 0 第 6 步（限流状态文件） | 已完成。默认路径移出 `/tmp`，每次 Tushare 调用都过限流；生产两个服务仍需显式指向同一文件 |
| 阶段 0 第 7 步（执行器） | 已完成。实时、长任务、普通三个执行器，线程数可配；实时任务除 `rt_cls_concept_feed` 外已归独立采集服务 |
| 阶段 0 第 8 步（文档） | 已完成。seed 覆盖 `enabled`、「无写入路径」、「任选其一或组合运行」等说法已按代码更正 |
| 阶段 0 退出条件 | 已满足。CI 的「One scheduling plane per collector」一步跑 `--fail-on-overlap` |
| 调度时启用检查 | 已完成。运维在库里停用的行到点即跳过并注销，不必等重启 |
| D7 去掉批次过期 | 已完成（[PR #304](https://github.com/benking007/ai-agent-platform/pull/304)） |
| D8 去掉重复存放 | 第一步已完成：A 股日线、每日指标、复权，港股日线，申万行业日线这 5 个主表有自己写入者的数据集，采集时不再拉上游、不再写主表，只按主表已有行发布水位；主表写入者还没写到最近交易日时报未就绪，等下一轮。ETF 日线和复权仍走原路径（`fund_adj` 没有别的调度写入者）。其余记录模式数据集按 8.2 逐个切换，未做 |
| `mkt_*` 逐行写入堆积 | 已修复（[PR #303](https://github.com/benking007/ai-agent-platform/pull/303)） |
| D9 业务数据永久保留 | 已完成：行情快照非破坏性清理与跨快照读取（[PR #306](https://github.com/benking007/ai-agent-platform/pull/306)）；快讯归档、实时整代归档、表清理清空、`kaipanla_cleanup` / `compat_diagnostics_prune` 停用、采集服务审计不再删除（[PR #307](https://github.com/benking007/ai-agent-platform/pull/307)） |
| 采集间隔按发布节奏（8.1 第 4 项） | 未做。Controller 只有 interval + TTL，没有日历和发布时刻触发；把日更任务的间隔拉长只会增加延迟。随 D6 第 2 步一起做 |
| D6 Controller 状态迁 MySQL、日历触发、承接同步定义 | 未做，阶段 1、2 的内容 |
| 阶段 3 其余域、阶段 4 | 未做 |

清单里标「待定」「待确认」的任务（`fund_nav`、`sw_sector`、财务、`us_daily`、`quality_gate`、`hk_daily`、`ops_quality_daily_check`、`cleanup_tables`、`yahoo_cache_preheat`）这次不动，保持生产现状。

## 附录 A：`check_task_inventory.py` 的重复清单（2026-11-10）

### A.1 已在两个平面同时排程的采集器（10）

| 采集器 | APScheduler 内置任务 | runtime manifest |
|---|---|---|
| `scripts/open_market_runtime.py rt-feed --kind a` | `rt_a_stock_feed`，`*/2 9-11,13-15 * * 0-4` | `market-rt_stock`，每 60 秒 |
| `… rt-feed --kind index` | `rt_index_feed`，`*/2 …` | `market-rt_index`，每 60 秒 |
| `… rt-feed --kind industry` | `rt_industry_feed`，`*/2 …` | `market-rt_industry`，每 60 秒 |
| `… screen` | `eod_daily_screens`，`10 17 * * 0-4` | `market-daily-screen`，每 21,600 秒 |
| `open_products.stock_signals_worker flow-market` | `rt_stock_moneyflow`，`*/2 …` | `native-031-whole-market-flow`，每 60 秒 |
| `open_products.etf_realtime_worker` | `rt_sz_etf_iopv`，`*/1 …` | `native-226-sz-fund-realtime`，每 20 秒 |
| `open_products.text_catalog_worker news` | `text_news_rolling`，`*/5 * * * *` | `native-news-rolling`，每 60 秒 |
| `open_products.hk_margin_worker rates` | `gov_margin_targets_esg`，`35 19 * * 0-4` | `native-103-broker-rates`，每 43,200 秒 |
| `open_products.tail_worker valuation-latest` | `eod_cb_and_tail_daily`，`15 18 * * 0-4` | `cfets-public-valuation`，每 21,600 秒 |
| `open_products.economy_runtime --kind yield-curve` | `macro_economy_curves`，`30 7 * * *` | `base-economy-yield-curve`，每 86,400 秒 |

### A.2 打开对应 sync definition 就会双跑的采集器（10）

`a_stock_basic`、`hk_basic`、`etf_daily`、`fina_event_daily`、`hsgt_daily`、`block_trade_daily`、`rate_daily` 这 7 条内置任务，与 `event_a_stock_basic`、`event_hk_basic`、`event_etf`、`event_fina`、`event_hsgt`、`event_block_trade`、`event_rate` 用同一个命令。`us_basic`、`us_etf`、`hk_etf_index` 三个命令没有内置任务，但生产 `cron_tasks` 若有对应行，就会与已激活的 `event_us_basic`、`event_us_etf`、`event_hk_etf_index` 重复。

### A.3 多平面刷新的产品（73）

运行 `python scripts/check_task_inventory.py` 查看 `overlaps.product`。典型例子：`api-025` 同时被 5 条 APScheduler `mkt_*` 任务和 5 条 manifest 任务刷新；`api-089` 被 3 + 3 条刷新。

### A.4 只有命令、没有内置调度的任务（15）

`cleanup_tables`、`yahoo_cache_preheat`、`hk_etf_index`、`us_basic`、`us_etf`、`industry_leaders_daily`、`industry_leaders_weekly`、`paper_trade_daily_sell`、`paper_trade_weekly_buy`、`paper_trade_weekly_snapshot`、`red_k_pick`、`reversal_pick_v2`、`stock_tracker_leader_pick`、`stock_tracker_morning_brief`、`stock_tracker_portfolio_view`。它们的调度只存在于生产库，代码无法复现。
