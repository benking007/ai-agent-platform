# fin-data 多库 → 单库 代码引用地图

> **现行单库架构（97 表、前缀读路径已上线）见 [`ARCHITECTURE.md`](./ARCHITECTURE.md) / [`DATA_DICTIONARY.md`](./DATA_DICTIONARY.md)。本文为合并前引用地图，保留原样——它不是数据字典，**全库唯一数据字典为 `DATA_DICTIONARY.md`**（含本文提及的新 6 schema 41 表 + 老表 + gold/bond/缓存表）；`DATABASE.md` 为旧版平铺表说明书（历史参考）。
>
> 生成：2026-08-21（只读扫描，未改业务代码、未写库）
> 目标：把 RDS 上独立 schema（MySQL 的 `CREATE DATABASE`）`core` / `market` / `fundamental` / `flow` / `text` / `ops` 合并进默认库 `fin-data`，表名加前缀，例如 `core.instruments` → `fin-data.core_instruments`。
> 扫描范围：`/root/workspace/ai-agent-platform/services/fin_data`（328 个 `.py/.sql/.md/.js/.txt`，排除 `.venv` / `data/` / `logs/` / `__pycache__`）+ 同机 systemd / 外部直连脚本。

---

## 0. 项目定位与搜索过程

| 步骤 | 命令 / 路径 | 结果 |
|---|---|---|
| 工作区常见位置 | `Glob **/fin_data*` under `/root/workspace` | **主项目** `/root/workspace/ai-agent-platform/services/fin_data` |
| 目录名搜索 | `find /root/workspace /root/.agim /root/.claude /opt /home /var /etc /usr/local -maxdepth 5 -type d \( -name 'fin_data*' -o -name 'fin-data*' \)` | 主项目 1 处；其余为 skill 目录（`/root/workspace/skills/fin-data-*`）与 git worktree `.../.git/worktrees/fin-data-verify` |
| skill 文档 | `fin-data-query` 写 `extensions/fin-data` | **本机无此路径**（历史/兼容描述，以 `services/fin_data` 为准） |
| systemd | `/etc/systemd/system/fin-data.service` | `WorkingDirectory` 指向主项目；`EnvironmentFile` 指向主项目 `.env` |

**项目路径（权威）：** `/root/workspace/ai-agent-platform/services/fin_data`

---

## 1. 数据字典与相关文档

| 文件（绝对路径） | 角色 |
|---|---|
| `/root/workspace/ai-agent-platform/services/fin_data/docs/DATA_DICTIONARY.md` | **主数据字典**（2026-08-20 从 information_schema 抽取）：新 6 schema 41 表 + 旧库 `fin-data` 86 表索引 |
| `/root/workspace/ai-agent-platform/services/fin_data/docs/DATABASE.md` | 旧平铺表说明书（`ths_flash` / `yp_topic_*` / `paper_*` / `cz_strategy_*` / `cron_*`） |
| `/root/workspace/ai-agent-platform/services/fin_data/docs/old_db_readpath_20260819.md` | 老表读路径与切读状态 |
| `/root/workspace/ai-agent-platform/services/fin_data/docs/old_db_api_residual_20260819.md` | API 残留老表 |
| `/root/workspace/ai-agent-platform/services/fin_data/reports/old_db_retire_plan_20260820.md` | 双写收口 / 空表根因 / 归档顺序 |
| `/root/workspace/ai-agent-platform/services/fin_data/docs/DB-API.md` | API 与表对应（偏旧库） |
| `/root/.agim-workspaces/agim/PROJECTS/fin-data-data-model-design.md` | 设计稿：MySQL 分 schema；SQLite 退化为「表名自带 schema 前缀」（与本次单库合并方向一致） |
| `/root/workspace/ai-agent-platform/services/fin_data/migrations/phase1_schema.sql` | `CREATE DATABASE core/market` + `core.*` / `market.*` DDL |
| `/root/workspace/ai-agent-platform/services/fin_data/migrations/phase2_schema.sql` | `CREATE DATABASE fundamental/flow` + 表 DDL |
| `/root/workspace/ai-agent-platform/services/fin_data/migrations/phase3_schema.sql` | `CREATE DATABASE text/ops` + 表 DDL |
| `/root/workspace/ai-agent-platform/services/fin_data/migrations/phase3_kline_schema.sql` | `market.kline_stats` / `hk_kline_stats` |

未发现 Excel 数据字典。`docs/` 下无其它 `*dict*` / `*字典*` 文件名。

---

## 2. 数据库连接配置清单（密码已脱敏）

生产只有 **一条 MySQL 连接**。`database=` 默认库是 `fin-data`，但 SQL 用 `` `schema`.`table` `` 跨库访问另外 6 个独立 database（MySQL 中 schema ≡ database）。

### 2.1 主连接（业务 / API / crawl / jobs / quality）

| 项 | 值 | 来源 |
|---|---|---|
| 类型 | mysql | `.env` `DB_TYPE=mysql` |
| host | `rm-bp1456x13rgh9413dio.mysql.rds.aliyuncs.com` | `/root/workspace/ai-agent-platform/services/fin_data/.env:8` |
| port | `3306` | `.env` `DB_PORT` |
| user | `root` | `.env:11` |
| password | `***` | `.env:12` `DB_PASSWORD`（已脱敏） |
| charset | `utf8mb4` | `.env` |
| **默认 dbname** | **`fin-data`**（旧平铺表所在库） | `.env:10` `DB_NAME` |
| 连接实现 | `pymysql.connect(..., database=DB_NAME)` | `core/db_connection.py:370-385` |
| 配置读取 | env > `.env` > 代码默认 | `core/db_config.py:5-8,32-46,53-67` |
| systemd 注入 | `EnvironmentFile=-.../fin_data/.env` | `/etc/systemd/system/fin-data.service:19` |
| 诊断 URL（已脱敏） | `mysql+pymysql://root:***@rm-bp1456x13rgh9413dio.mysql.rds.aliyuncs.com:3306/fin-data?charset=utf8mb4` | `core/db_config.py:79-81` |

同一连接上实际访问的 **7 个 MySQL database**：

| database（将被合并的一方标 ★） | 用途 | 合并后表名规则 |
|---|---|---|
| `fin-data` | 默认库；旧平铺 86 表（crawl 老表、mirror_*、paper_*、cron_*、industry_*、us_*） | **保持原表名**（已在目标库） |
| `core` ★ | 标的 / 日历 / 行业 | `core_<table>` |
| `market` ★ | 日线 / 估值 / 红K | `market_<table>` |
| `fundamental` ★ | 财务 / 一致预期 / F10 | `fundamental_<table>` |
| `flow` ★ | 题材 / 资金 / 情绪 | `flow_<table>` |
| `text` ★ | 快讯 / 研报 / 公告 / 异动 | `text_<table>` |
| `ops` ★ | 任务引擎 / 质量巡检 | `ops_<table>` |

### 2.2 其它连接（非 RDS 多库，合并范围外）

| 配置 | 路径 | 库 | 说明 |
|---|---|---|---|
| SQLite 回退 | `core/db_config.py:64-67` | `data/fin_data.db`（`DB_SQLITE_PATH`） | `DB_TYPE=sqlite` 时用；生产未启用 |
| Yahoo 行情缓存 | `core/db_connection.py:33` `YAHOO_CACHE_SQLITE_PATH` | `/root/.fin-data/yahoo_cache.db` | 本地 SQLite |
| Yahoo preheat cron 回退 | `cron/cron_store.py:136-138` | `/root/.fin-data/yahoo_preheat_cron.db` | MySQL 不可用时的 cron 元数据 |
| Dashboard sessions | `apps/dashboard/api/agent_sessions.py` | `agent-sessions.db` | **不连 fin-data RDS** |
| Dashboard 白猪 | `apps/dashboard/api/white_pig.py` | 独立连接 | **不连 fin-data RDS** |
| 外部 HTTP 消费 | agents `query_fin_data()` | 无直连 | 只打 `localhost:8000`，单库合并 **不必改 SQL** |

未发现第二套 MySQL host/user。迁移脚本 `scripts/migrate_phase*.py` / `apply_phase2.py` / `fill_hk_us_basic.py` 均复用 `core.db_config` 同一 RDS。

---

## 3. 模块 → 库 → 表 引用地图

约定：

- **RW** = 读+写；**R** = 只读；**W** = 只写；**DDL** = 建库/建表
- 路径均为项目内相对路径，行号为扫描时文件行
- 「新库」= `core/market/fundamental/flow/text/ops`（★ 合并对象）
- 「旧库」= 默认 `fin-data` 平铺表（已在目标库，合并后 SQL 可不加库前缀，但不必改名）

### 3.1 连接与适配层

| 模块 | 库 | 表 | 证据 |
|---|---|---|---|
| `core/db_config.py` | `fin-data`（默认名） | — | L56-67 读 `DB_*`；L71-76 `FIN_DATA_DUAL_WRITE` / `FIN_DATA_LEGACY_WRITE` |
| `core/db_connection.py` | 同上 7 库（一条连接） | — | L370-385 `pymysql.connect(database=DB_NAME)`；跨库靠 SQL 限定名 |
| `core/db.py` | 旧 `fin-data` + 新库读回退 | 见 3.3 | L457-460 `get_connection`；L463-470 `_dual`；L473-489 `_try_new` / `_take_new_unless_cliff` |
| `core/dual_write.py` | ★ `core`/`flow`/`text`/`market` | 见 3.4 | 全文件 `` `schema`.`table` `` |
| `core/new_read.py` | ★ `text`/`flow`/`market`/`core` | 见 3.3 | 新表优先读 |

### 3.2 API 端点（HTTP → 表）

Dashboard **不直连 RDS**，经 HTTP 打本服务（`/api/v1/...`）。

| 端点 / 路由模块 | 库 | 表 | RW | 证据 |
|---|---|---|---|---|
| `/api/v1/sources/ths_flash/*` ← `clients/sources.py:94-114` → `core/db.py` | 新 `text` 优先 + 旧 `fin-data` 回退 | `text.news_flash` / `ths_flash` | R | `new_read.py:206-350`；`db.py` 约 613-801 |
| `/api/v1/sources/yp_topic/*` | 新 `flow`+`core` 优先 + 旧回退 | `flow.concept_topic` / `flow.topic_stocks` / `core.instruments` / `yp_topic_daily` / `yp_topic_stocks` | R | `new_read.py:449-585`；`db.py:879-1388` |
| `/api/v1/sources/xuangubao_pool/*` | 新 `flow`+`core` + 旧 | `flow.stock_pool` / `core.instruments` / `xuangubao_pool` | R | `new_read.py:620-703`；`db.py:1492+` |
| `/api/v1/sources/eastmoney_org_trade/*` | 新 `flow`+`core` + 旧 | `flow.dragon_tiger` / `core.instruments` / `eastmoney_org_trade` | R | `new_read.py:750-806`；`db.py:1718+` |
| `/api/v1/sources/emo_mover_interpret/*` | 新 `text`+`core` + 旧（断崖回退） | `text.opinion` / `core.instruments` / `emo_mover_interpret` | R | `new_read.py:840-942`；`db.py:482-489,2011+` |
| `/api/v1/sources/sentiment_popular/*` | 新 `flow`+`core` + 旧 | `flow.popularity` / `core.instruments` / `sentiment_popular` | R | `new_read.py:978-1029`；`db.py:2255+` |
| `/api/v1/sentiment/*` `routes/sentiment_routes.py` | 新 `flow` + 旧 | `flow.sentiment` / `sentiment_cache` | R | `new_read.py:1074-1141`；`db.py:2428+` |
| `/api/v1/kline/*` `routes/kline_routes.py` | 新 `market`+`core` 优先 | `market.kline_stats` / 旧 `kline_stats` | R | `new_read.py:1250-1435`；`kline_routes.py:75,95,243,276` |
| `/api/v1/industry-leaders/*` | 旧 `fin-data` | `industry_categories` / `industry_leaders` / `industry_leader_history` | RW | `industry_leaders/store.py`；`schema.py:112+` |
| `/api/v1/paper-trade/*` | 旧 `fin-data` | `paper_positions` / `paper_trades` / `paper_strategy_runs` / `paper_position_signals` / `paper_position_snapshots` / `market_calendar` | RW | `services/paper_trade.py`；`routes/paper_trade_routes.py:65-168,300` |
| `/api/v1/jobs/*` `routes/jobs_routes.py` | ★ `ops` | `ops.jobs` / `ops.job_steps` / `ops.job_logs` | RW | `jobs/job_manager.py:134-599` |
| `/api/v1/quality/*` `routes/quality_routes.py` | ★ `ops` + 读 `core`/`market` | `ops.quality_*`；巡检读 `core.instruments` / `core.trade_calendar` / `market.daily_kline` | RW | `quality/quality_store.py`；`quality_runner.py:114-364` |
| `/health` `/health/dashboard` | 新+旧 | 见 `DATA_SOURCES` | R | `routes/health_routes.py:27-37`（`text.news_flash` 等 + fallback 旧表）；L209-211 `cron_tasks`/`cron_logs` |
| `/api/v1/cron/*` | 旧 `fin-data` | `cron_tasks` / `cron_logs` | RW | `cron/cron_store.py:257-503` |
| `/flash*` `routes/flash_routes.py` | 同 ths_flash | `text.news_flash` / `ths_flash` | R | `flash_routes.py:16` → `core.db` |
| Tushare `/api/v1/tushare/quote/daily` | 旧 `fin-data` | `mirror_a_daily`（读穿补写） | RW | `routes/tushare_stock_routes.py:223` |
| Tushare adj-factor | 旧 | `mirror_adj_factor` | RW | `tushare_stock_routes.py:360` |
| Tushare daily_basic | 旧 | `mirror_a_daily_basic` | RW | `tushare_stock_aux_routes.py:75` |
| Tushare hk daily / fina | 旧 | `mirror_hk_daily` / `mirror_hk_fina_indicator` | RW | `tushare_hk_routes.py:103,254` |
| Tushare us daily / fina | 旧 | `mirror_us_daily` / `mirror_us_fina_indicator` | RW | `tushare_us_routes.py:98,220` |
| Tushare fina_indicator | 旧 | `mirror_a_fina_indicator` | RW | `tushare_fina_routes.py:168` |
| Tushare fund nav | 旧 | `mirror_fund_nav` | RW | `tushare_fund_routes.py:138` |
| Tushare sw daily | 旧 | `mirror_sw_sector_daily` | RW | `tushare_index_routes.py:362` |
| `/api/v1/mirror/*` | 旧 | 上列 10 张 `mirror_*` | RW | `data_mirror/api.py`；`_schema.py:331-341` |
| `/api/v1/composite/us-temperature*` | 旧 | `us_temperature_snapshots` / `us_breadth_snapshots` / `us_pe_percentile` / `us_vix_percentile` / `index_valuation_danjuan` | RW | `composite_routes/us_temperature.py:549-1215,1020-1043` |
| `/api/v1/redk/monitor*` | 新 `market` + 旧 paper/cron | `market.kline_stats`；`paper_*`；`cron_tasks`/`cron_logs` | R | `redk_monitor_routes.py:118-301,413-451` |
| realtime / aspd / finnhub / qieman / iwencai / web-quote | 多数不落库 | — | — | 上游 HTTP；health_probe 只 GET |

`app/main.py:344-650` 注册上述 router。

### 3.3 读路径（新表优先 + 旧表回退）— 合并后必须改限定名

| 函数 / 模块 | 库.表 | 行号 |
|---|---|---|
| `new_read.list_news_flash_*` | `text.news_flash` | `core/new_read.py:213-350` |
| `new_read.list_concept_topic_*` + stocks | `flow.concept_topic` / `flow.topic_stocks` / `core.instruments` | `420-574` |
| `new_read.list_stock_pool_*` | `flow.stock_pool` / `core.instruments` | `626-709` |
| `new_read.list_dragon_tiger_*` | `flow.dragon_tiger` / `core.instruments` | `754-810` |
| `new_read.list_opinion_*` | `text.opinion` / `core.instruments` | `846-948` |
| `new_read.list_popularity_*` | `flow.popularity` / `core.instruments` | `982-1033` |
| `new_read.*sentiment*` | `flow.sentiment` | `1081-1145` |
| `new_read.*kline_stats*` | `market.kline_stats` / `core.instruments` | `1242-1435` |
| `new_read.get_hk_kline_stats_latest_date` | `market.hk_kline_stats` | `1475` |
| `db.list_daily_kline_dates` / `get_daily_kline_by_code` / `count_daily_kline_by_date` | `market.daily_kline` JOIN `core.instruments`；失败回退旧 `daily_kline` | `core/db.py:2939-3014`；旧表 `2896-3026` |
| `services/topic_ranking.py` 日线 | `market.daily_kline` JOIN `core.instruments` | `316-317`；题材仍读旧 `yp_topic_*` `246,369,400` |
| `topic_ranking` 写分 | `UPDATE flow.concept_topic` | `637` |
| `health_routes.DATA_SOURCES` | 上表新名 + fallback 旧表 | `27-37` |
| `redk_monitor` 最新日 | `market.kline_stats` | `295` |

### 3.4 写入 / 采集

| 模块 | 调度 | 旧库表（`fin-data`） | 新库表（★） | 证据 |
|---|---|---|---|---|
| `crawl/crawl_ths_flash.py` → `db.upsert_items` | APScheduler id≈1 `*/10` | `ths_flash` W（`FIN_DATA_LEGACY_WRITE`） | `text.news_flash` W | `db.py:607-624`；`dual_write.py:209` |
| `crawl/crawl_yp_topic.py` | id≈2 `*/15` | `yp_topic_daily` / `yp_topic_stocks` | `flow.concept_topic` / `flow.topic_stocks` | `db.py:897-1046`；`dual_write.py:257,368` |
| `crawl/crawl_xuangubao_pool.py` | id≈3 | `xuangubao_pool` | `flow.stock_pool` | `db.py:1487-1537`；`dual_write.py:429` |
| `crawl/crawl_eastmoney_org_trade.py` | id≈4 | `eastmoney_org_trade` | `flow.dragon_tiger` | `db.py:1713-1741`；`dual_write.py:490` |
| `crawl/crawl_emo_mover_interpret.py` | id≈5 | `emo_mover_interpret` | `text.opinion` | `db.py:1986`；`dual_write.py:537` |
| `crawl/crawl_sentiment_popular.py` | id≈6 | `sentiment_popular` | `flow.popularity` | `db.py:2213-2230`；`dual_write.py:579` |
| `crawl/crawl_sentiment.py` | id≈8 | `sentiment_cache` | `flow.sentiment` | `db.py:2421-2419`；`dual_write.py:621` |
| `crawl/crawl_kline_stats.py` | id=9 + crontab 22:30 | `kline_stats`；读 `mirror_a_daily` / `tushare_trade_cal` / `tushare_a_stock_basic` | 读 `core.trade_calendar` `244`、`core.instruments` `366`、`market.daily_kline` `270-555`；写 `market.kline_stats` | `dual_write.py:683`；旧写 `crawl_kline_stats.py:953` |
| `crawl/crawl_hk_kline_stats.py` | id=19 + crontab 22:40 | `hk_kline_stats`；读 `mirror_hk_daily` | `market.hk_kline_stats` | `dual_write.py:742`；旧写 `183-194` |
| `crawl/crawl_aspd_consensus.py` | cron `aspd_consensus_daily` | — | `fundamental.consensus_estimate` / `consensus_estimate_history`；读 `core.instruments` via `_aspd_persist.py:136` | `crawl_aspd_consensus.py:63-79` |
| `crawl/crawl_aspd_research.py` | `aspd_research_daily` | — | `text.research_report` | `:64` |
| `crawl/crawl_aspd_announcements.py` | `aspd_announcements_daily` | — | `text.announcement` | `:64` |
| `crawl/crawl_aspd_f10.py` | `aspd_f10_daily` | — | `fundamental.f10_profile` | `:75` |
| `jobs/handlers.py` incremental | scheduler 15:10/16:40/22:10 | 日历兜底 `tushare_trade_cal` `:171` | 读 `core.trade_calendar` `:162`、`core.instruments` `:284-304`；写 `market.daily_kline` `:330`、`daily_basic` `:346`、`adj_factor` `:361` | |
| `data_mirror/_cache.py` + `_cron.py` | in-process 21:00 `data_mirror_daily_refresh` | 10 张 `mirror_*` | 无（并行管线，不是 dual_write） | `_schema.py:331-341`；`_cache.py:141-158` 一带 |
| `industry_leaders/*` | cron daily/weekly | `industry_*` | 无对应新表 | `store.py` / `importer.py` |
| `services/paper_trade.py` | paper_trade_* cron | `paper_*` | 无 | 全文件 |
| `composite_routes/us_temperature.py` | cron 27 `danjuan_pe_refresh` 等 | `us_*` / `index_valuation_danjuan` | 无 | `:1020-1043` |
| `clients/yahoo_finance_client.py` | 读穿缓存 | `yahoo_cdn` | 无 | `:439,514` |
| `cron/cron_store.py` | 每次任务 | `cron_tasks` / `cron_logs` | 不写 `ops.*`（两套引擎） | `:257-503` |
| `jobs/job_manager.py` | incremental/quality | — | `ops.jobs` / `job_steps` / `job_logs` | `:134,490,575` |
| `quality/quality_store.py` | quality cron 23:30 | — | `ops.quality_checks/results/alerts` | `:124-316` |
| `dual_write.load_symbol_ids` | 每次双写 | — | `core.instruments` R | `dual_write.py:125` |

`FIN_DATA_DUAL_WRITE` 默认 1；`FIN_DATA_LEGACY_WRITE` 默认 0（停旧写新）。开关在 `core/db_config.py:69-76`。把 dual 设 0 会停新表留旧表，**禁止当收口手段**（见 retire plan）。

### 3.5 定时任务（谁写哪）

| 入口 | 路径 | 库/表 |
|---|---|---|
| APScheduler 业务 cron | `cron/scheduler.py:31-55` ← `app/main.py:517-523`；命令 `cron/cron_store.py:25-129` | 见 3.4；元数据在旧 `cron_tasks`/`cron_logs` |
| ops incremental / quality | `cron/scheduler.py:64-136` | ★ `market.*` / `ops.*` |
| data_mirror | `data_mirror/_cron.py:127-144`；`app/main.py:526-529` `register_cron` | 旧 `mirror_*` |
| live crontab（2026-08-20 备份） | `cron/live_crontab_backup_20260820.txt` | 7 条 crawl 已 disable；仍启用 kline 22:30/22:40、health_probe、yahoo fallback（碰 `cron_tasks`） |
| repo crontab 文件（**与 live 漂移**） | `cron/fin_data_crontab.txt` | 仍含已 disable 的 crawl 行，收口时以 `crontab -l` 为准 |

### 3.6 迁移 / DDL 脚本（合并时必改）

| 文件 | 作用 | 涉及 ★ 库 |
|---|---|---|
| `migrations/phase1_schema.sql:5-6` + `scripts/phase1_schema.sql:4-5` | `CREATE DATABASE core, market` | DDL |
| `migrations/phase2_schema.sql:6-7` | `CREATE DATABASE fundamental, flow` | DDL |
| `migrations/phase3_schema.sql:6-7` | `CREATE DATABASE text, ops` | DDL |
| `migrations/phase3_kline_schema.sql:4` | `CREATE DATABASE market` | DDL |
| `scripts/migrate_phase1.py` | 灌 `core.*` / `market.*` | 多处 `` `core`.`instruments` `` 等 |
| `scripts/migrate_phase2.py` | 旧平铺 → `flow.*` / `fundamental.fina_indicator` | L326+ |
| `scripts/migrate_phase3.py` | → `text.news_flash` / `text.opinion` | L256,385,442 |
| `scripts/migrate_phase3_kline.py` | → `market.kline_stats` / `hk_kline_stats` | L191,268,329 |
| `scripts/apply_phase2.py` | 行业分类灌 `core.industry_*` | L290-665 |
| `scripts/fill_hk_us_basic.py` | 写 `core.instruments` | L259-335 |
| `migrations/20260819_idx_flow_date.sql` | `flow.dragon_tiger` / `flow.popularity` 索引 | L5-6 |

### 3.7 外部直连（非 HTTP）

| 调用方 | 库.表 | 证据 |
|---|---|---|
| `agents/portfolio-tracker/scripts/cz_strategy_lookup.py` | 旧 `fin-data` 已 RENAME 的 `cz_strategy_*_retired_20260820` | L56-59（subprocess + fin-data venv `get_connection`） |
| `~/.claude/bgjobs/scripts/tushare_sync/sync_lib.py`（retire plan 记载） | 旧 `tushare_sync_progress` | 本仓库无此文件；属仓外写路径 |
| fin-data-* skills | HTTP `localhost:8000` | 合并 SQL **不改 skill** |

---

## 4. 新库全表清单与合并后目标名

规则：`` `schema`.`table` `` → `` `fin-data`.`schema_table` ``（SQL 也可写成 `` `schema_table` ``，因默认库已是 `fin-data`）。

### 4.1 `core` → `core_*`（5）

| 现名 | 合并后 | 代码引用（业务/脚本，不含纯文档） |
|---|---|---|
| `core.instruments` | `core_instruments` | `dual_write.py:125`；`new_read.py:421,523,648,685,770,791,877,907+`；`db.py:2970,3014`；`crawl/_aspd_persist.py:136`；`crawl_kline_stats.py:366,432,555`；`jobs/handlers.py:215,284-304`；`quality_runner.py:160-364`；`topic_ranking.py:317`；migrate/apply/fill 脚本 |
| `core.trade_calendar` | `core_trade_calendar` | `crawl_kline_stats.py:244`；`jobs/handlers.py:162`；`quality_runner.py:114`；`migrate_phase1.py` |
| `core.exchanges` | `core_exchanges` | 几乎仅 migrate/DDL：`migrate_phase1.py:246,273`；`phase1_schema.sql` |
| `core.industry_classification` | `core_industry_classification` | `apply_phase2.py:290+`；`migrate_phase1.py` |
| `core.instrument_industry_map` | `core_instrument_industry_map` | `apply_phase2.py:484+` |

### 4.2 `market` → `market_*`（5 张已落地；字典另列 fund_nav/index_daily 为迁移去向，代码无独立新表写入）

| 现名 | 合并后 | 引用 |
|---|---|---|
| `market.daily_kline` | `market_daily_kline` | `db.py:2939-3014`；`handlers.py:214-330`；`crawl_kline_stats.py:270-555`；`quality_runner.py:167-358`；`topic_ranking.py:316`；`health_routes.py:34` |
| `market.daily_basic` | `market_daily_basic` | `handlers.py:346`；migrate_phase1 |
| `market.adj_factor` | `market_adj_factor` | `handlers.py:361`；migrate_phase1 |
| `market.kline_stats` | `market_kline_stats` | `dual_write.py:683`；`new_read.py:1242+`；`health_routes.py:35`；`redk_monitor_routes.py:295` |
| `market.hk_kline_stats` | `market_hk_kline_stats` | `dual_write.py:742`；`new_read.py:1475`；`health_routes.py:36` |

### 4.3 `fundamental` → `fundamental_*`

| 现名 | 合并后 | 引用 |
|---|---|---|
| `fundamental.consensus_estimate` | `fundamental_consensus_estimate` | `crawl_aspd_consensus.py:63,79` |
| `fundamental.consensus_estimate_history` | `fundamental_consensus_estimate_history` | `crawl_aspd_consensus.py:74` |
| `fundamental.f10_profile` | `fundamental_f10_profile` | `crawl_aspd_f10.py:75` |
| `fundamental.fina_indicator` | `fundamental_fina_indicator` | `migrate_phase2.py:495,928`（无日常增量 INSERT） |
| `fundamental.financial_statement` | `fundamental_financial_statement` | `crawl_financial_statement.py:283`（内置任务 `financial_statement_daily`）；回补 `sync/tushare_financial_backfill.py` |
| `fundamental.earnings_forecast` | `fundamental_earnings_forecast` | 仅 DDL；空表 |
| `fundamental.corporate_governance` | `fundamental_corporate_governance` | 仅 DDL；空表 |

### 4.4 `flow` → `flow_*`

| 现名 | 合并后 | 引用 |
|---|---|---|
| `flow.concept_topic` | `flow_concept_topic` | `dual_write.py:257,284`；`new_read.py:455+`；`db.py:989`；`topic_ranking.py:356,637` |
| `flow.topic_stocks` | `flow_topic_stocks` | `dual_write.py:368`；`new_read.py:420,522` |
| `flow.stock_pool` | `flow_stock_pool` | `dual_write.py:429`；`new_read.py:626+`；`health_routes.py:30` |
| `flow.dragon_tiger` | `flow_dragon_tiger` | `dual_write.py:490`；`new_read.py:754+` |
| `flow.popularity` | `flow_popularity` | `dual_write.py:579`；`new_read.py:982+` |
| `flow.sentiment` | `flow_sentiment` | `dual_write.py:621`；`new_read.py:1081+` |
| `flow.hsgt_flow` / `block_trade` | `flow_hsgt_flow` / `flow_block_trade` | `crawl_hsgt.py:262`（同步定义 `event_hsgt`）、`crawl_block_trade.py:154`（同步定义 `event_block_trade`） |
| `flow.money_flow` / `margin` / `sector_daily` / `institutional_holdings` / `macro_indicator` | `flow_*` | **仅 DDL**（phase2）；运行时代码无 INSERT |

### 4.5 `text` → `text_*`

| 现名 | 合并后 | 引用 |
|---|---|---|
| `text.news_flash` | `text_news_flash` | `dual_write.py:209`；`new_read.py:213+`；`health_routes.py:28` |
| `text.opinion` | `text_opinion` | `dual_write.py:537`；`new_read.py:846+` |
| `text.research_report` | `text_research_report` | `crawl_aspd_research.py:64` |
| `text.announcement` | `text_announcement` | `crawl_aspd_announcements.py:64` |
| `text.onepage_cache` | `text_onepage_cache` | 仅 DDL；运行时走文件 `onepage/page_cache.py` |
| `text.strategy_signal` | `text_strategy_signal` | 仅 DDL；dossier 实时拼装不落库 |

### 4.6 `ops` → `ops_*`

| 现名 | 合并后 | 引用 |
|---|---|---|
| `ops.jobs` | `ops_jobs` | `job_manager.py:134-462`；`quality_runner.py:401,441`；`scheduler.py:87` |
| `ops.job_steps` | `ops_job_steps` | `job_manager.py:544-599` |
| `ops.job_logs` | `ops_job_logs` | `job_manager.py:490,512` |
| `ops.quality_checks` | `ops_quality_checks` | `quality_store.py:124,150` |
| `ops.quality_results` | `ops_quality_results` | `quality_store.py:171-238` |
| `ops.quality_alerts` | `ops_quality_alerts` | `quality_store.py:262-316` |

---

## 5. 旧库 `fin-data` 平铺表（已在目标库，合并后一般只去掉跨库前缀需求）

这些表 **已经在** `DB_NAME=fin-data`，单库合并 **不需要** 改成 `core_*`。仍列出以免漏改「跨库 JOIN」或误归档。

| 分组 | 表 | 主要模块 |
|---|---|---|
| 双写旧源 | `ths_flash` `yp_topic_daily` `yp_topic_stocks` `xuangubao_pool` `eastmoney_org_trade` `emo_mover_interpret` `sentiment_popular` `sentiment_cache` `kline_stats` `hk_kline_stats` `daily_kline` | `core/db.py` + 对应 crawl |
| Tushare 镜像 | `mirror_a_daily` `mirror_a_daily_basic` `mirror_hk_daily` `mirror_us_daily` `mirror_adj_factor` `mirror_fund_nav` `mirror_a_fina_indicator` `mirror_hk_fina_indicator` `mirror_us_fina_indicator` `mirror_sw_sector_daily` | `data_mirror/` + tushare routes |
| 运营 | `industry_categories` `industry_leaders` `industry_leader_history` | `industry_leaders/` |
| 模拟盘 | `paper_*` `market_calendar` | `services/paper_trade.py` |
| 调度 | `cron_tasks` `cron_logs` | `cron/cron_store.py` |
| 美股温度 | `us_*` `index_valuation_danjuan` | `composite_routes/us_temperature.py` |
| 其它 | `yahoo_cdn` `tushare_trade_cal` `tushare_a_stock_basic` `tushare_sync_progress` `cz_strategy_*`（部分已 `_retired_20260820`） | yahoo client / crawl 兜底 / 仓外 sync / cz lookup |

---

## 6. 改造点列表（单库合并 `schema.table` → `schema_table`）

优先级：凡出现 `` `core`.` `` / `` `market`.` `` / `` `fundamental`.` `` / `` `flow`.` `` / `` `text`.` `` / `` `ops`.` `` 或 `CREATE DATABASE` 这些 schema 名的文件，合并后 **必须改 SQL**；`DB_NAME` 保持 `fin-data`，**连接串不用换 host**。

### 6.1 P0 — 运行时读写（服务启动即用）

| # | 文件 | 改什么 | 目标表名示例 |
|---|---|---|---|
| 1 | `core/dual_write.py` | 全部 `` `schema`.`table` ``（L125,209,257,284,368,429,490,537,579,621,683,742） | `core_instruments`、`text_news_flash`、`flow_*`、`market_*` |
| 2 | `core/new_read.py` | 约 55 处限定名（L213–1475） | 同上 |
| 3 | `core/db.py` | L989 `flow.concept_topic`；L2939-3014 `market.daily_kline` JOIN `core.instruments` | `flow_concept_topic`、`market_daily_kline`、`core_instruments` |
| 4 | `jobs/handlers.py` | L162,214-220,284-304,328-361 | `core_*` / `market_*` |
| 5 | `jobs/job_manager.py` | L134-599 全部 `ops.*` | `ops_jobs` 等 |
| 6 | `quality/quality_runner.py` | L114-441 `core`/`market`/`ops` | `core_*` / `market_*` / `ops_*` |
| 7 | `quality/quality_store.py` | L124-316 `ops.quality_*` | `ops_quality_*` |
| 8 | `crawl/crawl_kline_stats.py` | L244,270,366,432,516-555 | `core_trade_calendar` / `core_instruments` / `market_daily_kline` |
| 9 | `crawl/_aspd_persist.py` | L136 `core.instruments` | `core_instruments` |
| 10 | `crawl/crawl_aspd_consensus.py` | L63-79 `fundamental.*` | `fundamental_consensus_estimate(_history)` |
| 11 | `crawl/crawl_aspd_f10.py` | L75 | `fundamental_f10_profile` |
| 12 | `crawl/crawl_aspd_research.py` | L64 | `text_research_report` |
| 13 | `crawl/crawl_aspd_announcements.py` | L64 | `text_announcement` |
| 14 | `services/topic_ranking.py` | L316-317,356,390,637 | `market_daily_kline` / `core_instruments` / `flow_concept_topic` |
| 15 | `routes/health_routes.py` | L28-36 `"text.news_flash"` 等字符串；`_quote_ident` 会拆成 `` `text`.`news_flash` `` | 改成 `text_news_flash`（单段标识） |
| 16 | `routes/redk_monitor_routes.py` | L295 `market.kline_stats` | `market_kline_stats` |
| 17 | `cron/scheduler.py` | L87 若引用 `ops.jobs` | `ops_jobs` |

### 6.2 P1 — DDL / 迁移脚本（下次建库或重跑迁移会炸）

| # | 文件 | 改什么 |
|---|---|---|
| 18 | `migrations/phase1_schema.sql` L5-6 及全部 `` `core`.` `` / `` `market`.` `` | 删 `CREATE DATABASE`；表改 `core_instruments` 等 |
| 19 | `scripts/phase1_schema.sql` | 同上 |
| 20 | `migrations/phase2_schema.sql` L6-7 + 各 `CREATE TABLE` | `fundamental_*` / `flow_*` |
| 21 | `migrations/phase3_schema.sql` L6-7 | `text_*` / `ops_*` |
| 22 | `migrations/phase3_kline_schema.sql` | `market_kline_stats` / `market_hk_kline_stats` |
| 23 | `migrations/20260819_idx_flow_date.sql` | `flow_dragon_tiger` 等 |
| 24 | `scripts/migrate_phase1.py` / `migrate_phase2.py` / `migrate_phase3.py` / `migrate_phase3_kline.py` / `apply_phase2.py` / `fill_hk_us_basic.py` | 所有 `` `schema`.`table` `` 与 `table_exists(cur, schema, table)` 逻辑（phase 脚本用 schema≠DB_NAME 分支，`migrate_phase2.py:267`） |

### 6.3 P2 — 测试

| # | 文件 | 说明 |
|---|---|---|
| 25 | `tests/test_new_read.py` `tests/test_dual_write.py` `tests/test_jobs_handlers.py` `tests/test_health_resolve_latest.py` `tests/test_aspd_persist_crawl.py` `tests/test_kline_stats_source.py` | fixture SQL / mock 表名随 P0 改 |

### 6.4 不改连接、但需知情

| 项 | 说明 |
|---|---|
| `.env` `DB_NAME=fin-data` | **保持**；合并后默认库就是目标库 |
| `core/db_connection.py` `database=DB_NAME` | **保持**；不再依赖跨 database 限定名 |
| 旧平铺表 SQL（无 schema 前缀） | 已在 `fin-data`，**不是** `core_*` 改造点 |
| Dashboard / agents HTTP | 不改 |
| `health_routes._quote_ident` | 今日按 `.` 拆两段；合并后表名无点，逻辑仍可用但 DATA_SOURCES 字符串必须改 |
| SQLite 回退 | 设计稿本就用前缀表名；合并后 MySQL 与 SQLite 可对齐 |
| 空表 10 张（retire plan A 类） | 无运行时引用，只改 DDL 即可 |
| `cz_strategy_lookup.py` | 已指向 `_retired_*` 平铺表，**不在** core_* 改造集 |

### 6.5 建议改法（实施时，本次不改代码）

1. 集中常量，例如 `T_INSTRUMENTS = "core_instruments"`，禁止再写 `` `core`.`instruments` ``。
2. 全局替换模式：`` `core`.`(\w+)` `` → `` `core_\1` ``（market/fundamental/flow/text/ops 同理）。
3. 删除全部 `CREATE DATABASE IF NOT EXISTS \`core\`` 等 6 条；改为只保证 `fin-data` 存在（`docs/DEPLOY.md:227` 已有）。
4. 数据搬运：`RENAME` 或 `CREATE TABLE fin-data.core_instruments LIKE core.instruments; INSERT ... SELECT`，再切代码，最后 `DROP DATABASE core`（须单独变更窗口，本地图不执行）。
5. 切读/停双写仍按 `reports/old_db_retire_plan_20260820.md`，与「单库表名」正交：先统一限定名，再收口旧表。

---

## 7. 扫描边界与未编造项

- 未连 RDS 做 `SHOW DATABASES`（任务要求只读代码/配置；库清单以字典 + `CREATE DATABASE` + SQL 限定名为准）。
- skill 所说 `extensions/fin-data` 本机不存在。
- 未把 Python 模块名 `core.db` / `text.get` 误当成表（扫描时已剔除）。
- 密码、Token、第三方 API Key **未写入**本文件。

**本文件绝对路径：** `/root/workspace/ai-agent-platform/services/fin_data/docs/db_ref_map.md`
