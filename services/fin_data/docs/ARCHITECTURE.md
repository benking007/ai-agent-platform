# fin-data 架构说明

> 更新：2026-08-23。权威口径为 **多库合并后单库**：RDS 上唯一业务库 `fin-data`，88 张基线表 → **90+ 张**（2026-08-23 XTick 补充源新增 5 张，见 §2.5；另 1m 分钟K 表 `market_minute_kline` 此前已在）。
> 表级字段见 [`DATA_DICTIONARY.md`](./DATA_DICTIONARY.md)。
> 合并前盘点 / 引用地图 / 迁移过程文档保留原样，见文末「历史文档」。

---

## 1. 系统定位

fin-data 是 OpenClaw 生态中的 **A 股金融数据聚合与智能分析服务**：从外部数据源采集、落库、查询，提供五因子情绪与策略观察，经 REST API 向 Agent 技能和 Web UI 提供统一访问。

**技术栈**：Python 3.11+ / FastAPI / 阿里云 RDS MySQL 8.0 / APScheduler / SnowNLP / jieba / AKShare。本地 SQLite（`data/fin_data.db`）仅为 `DB_TYPE=sqlite` 回退，**生产未使用**。

---

## 2. 单库模型（权威）

### 2.1 唯一业务库

| 项 | 值 |
|---|---|
| 业务库 | **`fin-data` 唯一**（不再跨库访问独立 `core` / `market` / `fundamental` / `flow` / `text` / `ops` database） |
| 表总数 | **90+** = 40 张在用老表 + 41 张前缀新表 + 7 张 `cz_strategy_*_bak`（88 基线）+ 2026-08-23 XTick 新增 5 张（见 §2.5） |
| 同 RDS 其它库 | `aoth` / `bzsites` / `gow64_lease` **不在** fin-data 合并范围，勿动 |
| 源 6 库 | **已于 2026-08-21 01:30:41–01:30:48 CST 删除**（`core` / `market` / `fundamental` / `flow` / `text` / `ops`）；全库备份见 `/root/fin_data_archive_20260820/6dbs_full_backup_20260821.sql` |

运行时 SQL 使用 `` `schema_table` ``（如 `` `core_instruments` ``），默认库已是 `fin-data`，不再写 `` `core`.`instruments` ``。

### 2.1.x 时区与交易日期规范（2026-08-24）

- **全局时区=UTC+8（北京）**：所有对外时间字段（`as_of`/`fetched_at`/`now_iso`/`timestamp`）统一带 `+08:00` 偏移；禁止输出 UTC `Z`（贵金属看板曾实测 UTC Z，差 8h，已修复）；美股源（cboe/spy）保留 UTC 并标注。
- **当前时刻工具**：`core/_timeutil.py`（`BJ_TZ` 常量 + `beijing_now_iso()`）；禁止裸 `datetime.now()` / `date.today()`（绑宿主时区，宿主改 TZ 即错）。
- **A股交易日期**：`core/trade_date.py`（2026-08-24 集中）——`today_bj`/`now_naive`/`now_iso`/`is_intraday_session`(09:15-16:15)/`session_trade_date`/`last_completed_trade_date(cutoff="15:00"|"17:30")`/`resolve_trade_date`（数据就绪口径）；`core/a_share_market.py` 顶部 re-export 兼容旧调用。
- **快照**：`a_share_market_snapshot` 去重键 `(snap_date, endpoint)`；upsert 仅 15 收盘 key，读 `SNAPSHOT_READ_KEYS` 放行 `ai_daily_brief_preview`/`_evening`（读写分离）；LLM 降级 payload `degraded=true` → `snapshot_usable` 拒绝；探针请求带 `?probe=1` 防盘后回写占位。

### 2.2 88 张表构成| 分组 | 张数 | 说明 |
|---|---:|---|
| 前缀新表 `core_*` | 5 | 来源库 `core`：标的 / 交易所 / 日历 / 行业 |
| 前缀新表 `market_*` | 5 | 来源库 `market`：日线 / 每日指标 / 复权 / 红 K（**不含** 老表 `market_calendar`） |
| 前缀新表 `fundamental_*` | 6 | 来源库 `fundamental`：财务 / 一致预期 / F10 / 治理 |
| 前缀新表 `flow_*` | 13 | 来源库 `flow`：题材 / 资金 / 龙虎 / 人气 / 情绪 |
| 前缀新表 `text_*` | 6 | 来源库 `text`：快讯 / 研报 / 公告 / 观点 |
| 前缀新表 `ops_*` | 6 | 来源库 `ops`：任务引擎 / 质量巡检 |
| **前缀小计** | **41** | 2026-08-21 00:20 从 6 库 `CREATE TABLE … LIKE` + `INSERT … SELECT` 迁入 |
| 在用老表 | 40 | 平铺名未改；crawl / mirror / 龙头 / 模拟盘 / cron / 美股温度等仍用 |
| `cz_strategy_*_bak_20260820` | 7 | cz100 回测备份；误 DROP 后从归档恢复，**无原名表** |
| **合计** | **88** | 2026-08-21 只读 `information_schema` 复核（基线，不含后续新增） |

**2026-08-23 新增（XTick 补充源，+5）**：`market_amount_stat`（全市场成交统计，单日单行）+ `fundamental_shareholder_count` / `fundamental_top_holder` / `fundamental_top_flow_holder` / `fundamental_share_capital`（股东面 4 表，低频披露型、周度增量）。DDL 见 `migrations/20260823_xtick_*.sql`（幂等）。全库合计 **90+**；全量表级字段以 [`DATA_DICTIONARY.md`](./DATA_DICTIONARY.md) 为准。

**易混名**：`market_calendar` 是模拟盘用的 **老表**（0 行），不是 `market` 库迁入的前缀表。`market` 库迁入的是 `market_daily_kline` / `market_daily_basic` / `market_adj_factor` / `market_kline_stats` / `market_hk_kline_stats`。

### 2.3 前缀命名规范

规则：原独立 schema（MySQL 中 schema ≡ database）的 `` `schema`.`table` `` → `` `fin-data`.`schema_table` ``。

| 来源库 | 前缀 | 迁入后表名 |
|---|---|---|
| `core` | `core_` | `core_exchanges` `core_industry_classification` `core_instrument_industry_map` `core_instruments` `core_trade_calendar` |
| `market` | `market_` | `market_adj_factor` `market_daily_basic` `market_daily_kline` `market_hk_kline_stats` `market_kline_stats` |
| `fundamental` | `fundamental_` | `fundamental_consensus_estimate` `fundamental_corporate_governance` `fundamental_earnings_forecast` `fundamental_f10_profile` `fundamental_fina_indicator` `fundamental_financial_statement` |
| `flow` | `flow_` | `flow_block_trade` `flow_concept_topic` `flow_dragon_tiger` `flow_hsgt_flow` `flow_institutional_holdings` `flow_macro_indicator` `flow_margin` `flow_money_flow` `flow_popularity` `flow_sector_daily` `flow_sentiment` `flow_stock_pool` `flow_topic_stocks` |
| `text` | `text_` | `text_announcement` `text_news_flash` `text_onepage_cache` `text_opinion` `text_research_report` `text_strategy_signal` |
| `ops` | `ops_` | `ops_job_logs` `ops_job_steps` `ops_jobs` `ops_quality_alerts` `ops_quality_checks` `ops_quality_results` |

同名冲突 3 张（禁止覆盖在用老表）：

| 源表 | 在用老表（保留） | 迁入目标 |
|---|---|---|
| `market.daily_kline` | `daily_kline` | `market_daily_kline` |
| `market.kline_stats` | `kline_stats` | `market_kline_stats` |
| `market.hk_kline_stats` | `hk_kline_stats` | `market_hk_kline_stats` |

### 2.4 连接配置（密码脱敏）

生产只有 **一条 MySQL 连接**。配置优先级：环境变量 > 项目 `.env` > 代码默认。
systemd：`EnvironmentFile=-…/fin_data/.env` **后**再 `EnvironmentFile=-/etc/fin-data-prod.env`
（后者覆盖同名 DB 键；`/etc/fin-data-prod.env` 为 root-only，chmod 600）。

> **2026-09-01 隔离**：生产 DB 凭据已从 `.env` 移入 `/etc/fin-data-prod.env`；服务账号
> `root@%` → `findata@%`（最小权限，无 DROP/ALTER/TRUNCATE）。`.env` 只留非 DB 键。
> 旧公网 RDS 域名 `rm-bp1456x13rgh9413dio…` 已废弃（root 登录被拒），勿再引用。

| 项 | 值 | 来源 |
|---|---|---|
| DB_TYPE | `mysql` | `/etc/fin-data-prod.env` |
| host | `192.168.0.9`（RDS 内网地址） | `/etc/fin-data-prod.env` |
| port | `3306` | 同上 |
| user | `findata`（最小权限） | `/etc/fin-data-prod.env` |
| password | `***` | `/etc/fin-data-prod.env`（root-only） |
| charset | `utf8mb4` | 同上 |
| **DB_NAME** | **`fin-data`** | `core/db_config.py` 默认（prod.env 未显式设 DB_NAME 时） |
| 实现 | `pymysql.connect(..., database=DB_NAME)` | `core/db_connection.py` |
| 诊断 URL | `mysql+pymysql://findata:***@192.168.0.9:3306/fin-data?charset=utf8mb4` | `get_mysql_url()` |

**import 期硬闸**（`core/db_config.py`）：`DB_TYPE=mysql` 且远程主机 + 生产库名
（fin-data/myfund）未显式放行 → `RuntimeError` 拒绝启动。生产由
`FIN_DATA_ALLOW_PROD_DB_NAME=1`（仅存于 prod.env）放行；测试走内存 SQLite 或
`*_test` 库名，不受影响。**禁止裸跑脚本直连生产库**——所有连库进程必须注入
prod.env（systemd / cron `set -a; . /etc/fin-data-prod.env; set +a;`）。

开关（`core/db_config.py`）：

- `FIN_DATA_DUAL_WRITE` 默认 **开**：crawl 同时写前缀新表。
- `FIN_DATA_LEGACY_WRITE` 默认 **关**：停旧表写入、只写新表。把 dual 设 0 会停新留旧，**禁止当收口手段**。

合并范围外：

| 配置 | 库 | 说明 |
|---|---|---|
| `DB_SQLITE_PATH` | `data/fin_data.db` | 生产 `DB_TYPE=mysql`，空占位 |
| Yahoo 短 TTL | `/root/.fin-data/yahoo_cache.db` 或表 `yahoo_cdn` | 独立缓存 |
| Dashboard 白猪 / agent-sessions | 不连 fin-data RDS | 见 `docs/db_ref_map.md` §2.2 |

---

## 2.5 XTick 退役兼容面（2026-08-23 接入，2026-09-04 停采）

XTick 曾作为补充源接入；2026-09-04 起全部采集停用，代码硬停且生产有 guard。以下组件和表为兼容/历史资产，不代表当前可用源。

| 层 | 组件 |
|---|---|
| 客户端 | `clients/xtick_client.py`：兼容保留；实时读穿只单次尝试，失败由路由返回结构化 503 |
| 采集 | `crawl/crawl_xtick.py`：`XTICK_COLLECTION_ENABLED=False`，并在任何 DB/客户端初始化前退出；不可作为采集入口 |
| 新表（5） | `market_amount_stat`、`fundamental_shareholder_count`、`fundamental_top_holder`、`fundamental_top_flow_holder`、`fundamental_share_capital`（DDL：`migrations/20260823_xtick_*.sql`，幂等；另 1m 分钟K 表 `market_minute_kline` 此前已在） |
| API | `/api/v1/xtick/kline-1m|amount|fundamental` 只读停更数据；`kline-local` 读持续维护的 `market_daily_kline`；六个第三方读穿路由失败时显式降级 |
| cron | id 43–50 全部 `enabled=0`；代码默认、生产库与 guard 三层停用，不得恢复 |
| 历史权限记录（2026-08-23 实测） | 当时部分行情/财务接口可访问，`core/*` / `hot/*` / `quant/*` 无权限；当前不据此宣称可用，读穿失败按结构化 503 处理 |

聚合层善后：`stock-dossier.shareholders` 与 `market-dossier.breadth` 保留历史快照但带 `data_as_of` / `stale`；`hk-stock-dossier.quote_5d` 改读本地 `market_daily_kline`。

---

## 2.6 产品档案（2026-10-01）

`core_instruments` 是 A/HK/US 股票、ETF、指数的唯一主数据。唯一键仍是 `symbol` 和 `(code, market)`。

| 字段 | 角色 |
|---|---|
| `instrument_type` | 粗类 `equity` / `etf` / `index` / `other`。NULL 表示还没分类。默认不能写成 `other`，否则 `COALESCE(instrument_type, asset_type)` 会盖住细类 |
| `asset_type` | 细类（EQUITY / ETF / LOF / REIT / SW_INDEX）。REIT 的粗类是 `other` |
| `is_index` | 旧布尔。日线回填仍用它排除指数。申万（`market=SI`）以及后写入的港股/美股指数都要同时写 `is_index=1` 和 `instrument_type=index` |
| `governance_flag` | `active` / `unclassified` / `quarantine`。隔离不删行。缺 venue 的合格美股保持 `unclassified`，任务启用之后也一样 |
| `list_board` | 可空。板块以 `hk_basic.list_board` 为准回填；主表不从代码前缀猜板块 |
| `exchange` | 规范码 SSE / SZSE / BSE / HKEX / NYSE / NASDAQ / AMEX / NYSEARCA / BATS / IEX。`exchange_for_market('US')` 仍返回 NASDAQ，只是旧写入兜底。美股重建不再把这个默认值写进主表。输出列 `ARC` 收成 NYSEARCA |

`etf_basic` 留作 A 股 ETF 属性卫星（跟踪指数、基金类型、份额），不承载港股/美股 ETF。港股 ETF 镜像是 `hk_etf_basic`（港交所列表），美股 ETF 镜像是 `us_etf_basic`（Nasdaq `ETF=Y`）。`us_basic.classify` 的官方枚举没有 ETF；目录说是 ETF 时类型听目录。`index_basic` 仍是 Tushare 在线接口。港股指数全量仍只有手工探测，文档种子是 HSI / HKTECH / HKAH。

写入：`fill_hk_us_basic.py`、`migrate_phase1.py`、申万 instrument INSERT 带上粗类型。美股全量走 `crawl/crawl_us_basic.py`：先落 `us_basic`，再按计划回写 `core_instruments`。`fill_hk_us_basic.py` 只补本轮拉到的美股，不对账过期行。港股股票对齐走 `crawl/crawl_hk_basic.py` 的 `plan_hk_equity_master`：镜像写入 `hk_basic` 后回写 `market=HK` 的股票。增量只拉上市（L），插入缺失代码并覆盖名称、英文名、上市状态和上市日期；不删除，也不因为缺席就降级。`HSI` / `HKTECH` / `HKAH` 与 ETF 行不参与这轮对账。`--backfill` 才分别请求 L、D、P，上市行数达到门槛后才把仍然缺席的股票降为 `unclassified`。港股 ETF / 指数仍走 `plan_hk_master`，不在这条股票对账里改写。行业三列继续留空，仓库里没有全量港股行业源。`dual_write.lookup_iid` 默认跳过 quarantine；传入 `instrument_type` 时按家族过滤。canonical sink 同时看粗类和细类，quarantine 不入事实表。日线、复权、美股财务的标的加载在 `governance_flag` 列存在时排除 quarantine；列不存在则保持原 SQL。`unclassified` 仍留在日线宇宙里。

DDL 与分类：`migrations/20261001_instrument_type_governance.sql`、`migrations/20261001_us_basic.sql`、`migrations/20261001_us_etf_basic.sql`、`migrations/20261001_hk_etf_index.sql`。本机复现：`scripts/classify_instrument_types.py --sqlite PATH`。决策见 `docs/adr/0001` 至 `0005`。现行任务、cron 和生产开关见 [`runbooks/product-master.md`](./runbooks/product-master.md)。`event_us_basic`、`event_us_etf`、`event_hk_etf_index` 不在 `BUILTIN_CRON_TASKS`；2026-10-01 起生产当前行是 `active + enabled=1`。seed 对新行仍写 `registered + enabled=0`，不覆盖已打开的行。港股股票不另开 cron，沿用每日 16:20 的 `hk_basic`。

---

## 3. 读写路径（合并后，前缀表已上线）

约定：**R** 只读、**W** 只写、**RW** 读写。新表优先读失败/空则回退对应老表（`core/new_read.py` + `db.py` `_take_new_unless_cliff`）。`text_opinion` vs `emo_mover_interpret` 存在数量断崖，读路径可能回退老表。

### 3.1 HTTP API

Dashboard **不直连 RDS**，经 HTTP 打本服务。

| 端点族 | 表族 | RW |
|---|---|---|
| `/api/v1/sources/ths_flash/*`、`/flash*` | 优先 `text_news_flash`，回退 `ths_flash` | R |
| `/api/v1/sources/yp_topic/*` | 优先 `flow_concept_topic` / `flow_topic_stocks` + `core_instruments`，回退 `yp_topic_*` | R |
| `/api/v1/sources/xuangubao_pool/*` | 优先 `flow_stock_pool` + `core_instruments`，回退 `xuangubao_pool` | R |
| `/api/v1/sources/eastmoney_org_trade/*` | 优先 `flow_dragon_tiger` + `core_instruments`，回退 `eastmoney_org_trade` | R |
| `/api/v1/sources/emo_mover_interpret/*` | 优先 `text_opinion`（断崖可回退 `emo_mover_interpret`） | R |
| `/api/v1/sources/sentiment_popular/*` | 优先 `flow_popularity`，回退 `sentiment_popular` | R |
| `/api/v1/sentiment/*` | 优先 `flow_sentiment`，回退 `sentiment_cache` | R |
| `/api/v1/kline/*` | 优先 `market_kline_stats`，回退 `kline_stats` | R |
| 日线查询（`db.py` / 题材评分） | 优先 `market_daily_kline` JOIN `core_instruments`，回退 `daily_kline` | R |
| `/api/v1/industry-leaders/*` | 老表 `industry_categories` / `industry_leaders` / `industry_leader_history` | RW |
| `/api/v1/paper-trade/*` | 老表 `paper_*` / `market_calendar` | RW |
| `/api/v1/jobs/*` | `ops_jobs` / `ops_job_steps` / `ops_job_logs` | RW |
| `/api/v1/quality/*` | `ops_quality_*`；巡检读 `core_instruments` / `core_trade_calendar` / `market_daily_kline` | RW |
| `/api/v1/cron/*` | 老表 `cron_tasks` / `cron_logs` | RW |
| Tushare `/quote/daily` 等 + `/api/v1/mirror/*` | 老表 `mirror_*`（读穿可补写） | RW |
| `/api/v1/composite/us-temperature*` | 老表 `us_*` / `index_valuation_danjuan` | RW |
| `/api/v1/redk/monitor*` | `market_kline_stats` + `paper_*` + `cron_*` | R |
| `/api/v1/xtick/*`（兼容保留） | 历史表只读并标 stale；第三方读穿不落库且可能 unavailable；`kline-local` 实际读持续维护的 `market_daily_kline` | R |
| realtime / aspd HTTP / finnhub / qieman / iwencai / web-quote | 多数 **不落库** | — |

### 3.2 dashboard / health

| 入口 | 表族 | RW |
|---|---|---|
| `/health` | 探活：API + 默认库连接 | R |
| `/health/dashboard` | 新鲜度优先前缀表（见下），cron 读 `cron_tasks` / `cron_logs` | R |
| 前端总览 / 搜索 / 策略 | 经上述 HTTP，不直连 | — |
| 任务页 `page_jobs.js` | `/api/v1/jobs`、quality → `ops_*` | R |

`routes/health_routes.py` `DATA_SOURCES`（前缀优先 + fallback 老表）：

| name | 优先表 | fallback |
|---|---|---|
| ths_flash | `text_news_flash` | `ths_flash` |
| yp_topic | `flow_concept_topic` | `yp_topic_daily` |
| xuangubao_pool | `flow_stock_pool` | `xuangubao_pool` |
| eastmoney_org_trade | `flow_dragon_tiger` | `eastmoney_org_trade` |
| emo_mover_interpret | `text_opinion` | `emo_mover_interpret` |
| sentiment_popular | `flow_popularity` | `sentiment_popular` |
| daily_kline | `market_daily_kline` | （无 fallback） |
| kline_stats | `market_kline_stats` | `kline_stats` |
| hk_kline_stats | `market_hk_kline_stats` | `hk_kline_stats` |

### 3.3 cron

两套引擎，**不是**同一张表的双写：

| 引擎 | 元数据 / 日志表 | 谁调度 |
|---|---|---|
| APScheduler 业务 cron | 老表 `cron_tasks` / `cron_logs` | `cron/scheduler.py` ← `app/main.py` |
| ops incremental / quality | `ops_jobs` / `ops_job_steps` / `ops_job_logs`；quality 写 `ops_quality_*` | `_register_ops_cron` 15:10 / 16:40 / 22:10 / 23:30 |

**XTick cron（id 43–50）**：2026-09-04 起全部停用；`BUILTIN_CRON_TASKS` 默认、生产 `cron_tasks` 和 `fin-data-xtick-stop-guard` 保持一致。禁止通过 PATCH 或脚本恢复。

系统 crontab 只放 fin-data 调度器之外的任务：黄金 Agent 和 Yahoo SQLite fallback 见 `cron/fin_data_crontab.txt`，策略 / Agent 任务见 `cron/strategy_crontab.txt`，iFund 的交接副本见 `cron/external/ifund_crontab.txt`。与 `BUILTIN_CRON_TASKS` 重复的行已于 2026-11-09 删除（kline 22:30 改为内置任务 `kline_stats_recalibrate`）；主机 live crontab 若还有这些行要一并删掉，否则双跑。

内置任务只在进程启动时补缺：已有行的 `enabled` 永不改，`label`/`cron_expr` 只在运维没改过时随代码更新（`builtin_seed_hash`）。管理接口改动只重排该任务的 job，不再全量 reload。

### 3.4 crawl

`FIN_DATA_DUAL_WRITE=1` 时，下列脚本写 **前缀新表**；`FIN_DATA_LEGACY_WRITE=0` 时默认不写对应老表。

| 脚本 | 调度（约） | 写前缀表 | 对应老表（开关控制） |
|---|---|---|---|
| `crawl_ths_flash.py` | id≈1 `*/10` | `text_news_flash` | `ths_flash` |
| `crawl_yp_topic.py` | id≈2 `*/15` | `flow_concept_topic` / `flow_topic_stocks` | `yp_topic_*` |
| `crawl_xuangubao_pool.py` | id≈3 `*/19` | `flow_stock_pool` | `xuangubao_pool` |
| `crawl_eastmoney_org_trade.py` | id≈4 `*/25` | `flow_dragon_tiger` | `eastmoney_org_trade` |
| `crawl_emo_mover_interpret.py` | id≈5 `*/8` | `text_opinion` | `emo_mover_interpret` |
| `crawl_sentiment_popular.py` | id≈6 `*/30` | `flow_popularity` | `sentiment_popular` |
| `crawl_sentiment.py` | id≈8 盘中 | `flow_sentiment` | `sentiment_cache` |
| `crawl_kline_stats.py` | id=9 + crontab 22:30 | 读 `core_trade_calendar` / `core_instruments` / `market_daily_kline`；写 `market_kline_stats` | `kline_stats`；计算仍可能读 `mirror_a_daily` |
| `crawl_hk_kline_stats.py` | id=19 + crontab 22:40 | `market_hk_kline_stats` | `hk_kline_stats` |
| `crawl_us_basic.py` | `event_us_basic`，生产已启用；北京时间周二至周六 06:00 | `us_basic`，并回写 `core_instruments` 的美股行 | — |
| `crawl_us_etf.py` | `event_us_etf`，生产已启用；周二至周六 06:20 | `us_etf_basic`，并回写美股 ETF 行 | — |
| `crawl_hk_etf_index.py` | `event_hk_etf_index` 跑 `--hkex-list`，生产已启用；工作日 16:45。指数 `--backfill` 无调度 | `hk_etf_basic`（调度）/ `hk_index_basic`（手工） | — |
| `crawl_aspd_consensus.py` | `aspd_consensus_daily` | `fundamental_consensus_estimate`；读 `core_instruments`。`fundamental_consensus_estimate_history` **不存在则跳过快照**（见 §3.8） | — |
| `crawl_aspd_research.py` | `aspd_research_daily` | `text_research_report` | — |
| `crawl_aspd_announcements.py` | `aspd_announcements_daily` | `text_announcement` | — |
| `crawl_aspd_f10.py` | `aspd_f10_daily` | `fundamental_f10_profile` | — |
| `crawl_xtick.py`（XTick，2026-08-23） | `xtick_minute1m` / `xtick_amount` / `xtick_fundamental` 等 8 任务 | `market_minute_kline` / `market_amount_stat` / `fundamental_shareholder_count` / `fundamental_top_holder` / `fundamental_top_flow_holder` / `fundamental_share_capital`（MySQL 直写，**不走** dual_write） | — |

实现：`core/dual_write.py`（前缀表名）；ASPD 直接 INSERT 前缀表。

### 3.5 jobs

| 作业 | 调度 | 读 | 写 |
|---|---|---|---|
| incremental（日线/估值/复权） | 15:10 / 16:40 / 22:10 | `core_trade_calendar`（兜底 `tushare_trade_cal`）、`core_instruments` | `market_daily_kline` / `market_daily_basic` / `market_adj_factor` |
| 任务状态 | 同上 | — | `ops_jobs` / `ops_job_steps` / `ops_job_logs` |
| `data_mirror_daily_refresh` | 进程内 21:00 | Tushare 上游 | 老表 10 张 `mirror_*`（并行管线，**不是** dual_write） |

`mirror_*` 与 `market_*` 并行：Tushare quote API 仍走镜像读穿，见 retire plan §3.10–3.13。

### 3.6 quality

| 模块 | 读 | 写 |
|---|---|---|
| `quality/quality_runner.py` | `core_instruments` / `core_trade_calendar`（兜底 `tushare_trade_cal`）/ `market_daily_kline` | 经 store 写结果 |
| `quality/quality_store.py` | `ops_quality_checks` | `ops_quality_results` / `ops_quality_alerts` |
| 调度 | `ops_quality_daily_check` 23:30 | 任务行进 `ops_jobs` |

### 3.7 其它写入（仅老表 / 无前缀对应）

| 模块 | 表 |
|---|---|
| `industry_leaders/*` | `industry_*` |
| `services/paper_trade.py` | `paper_*` / `market_calendar` |
| `composite_routes/us_temperature.py` | `us_*` / `index_valuation_danjuan` |
| `clients/yahoo_finance_client.py` | `yahoo_cdn` |

**当前无写入路径**的前缀表（retire plan A/C 类，勿当「迁移失败」）：`fundamental_corporate_governance` / `fundamental_earnings_forecast` / `fundamental_financial_statement`；`flow_block_trade` / `flow_hsgt_flow` / `flow_institutional_holdings` / `flow_macro_indicator` / `flow_margin` / `flow_money_flow` / `flow_sector_daily`；`text_onepage_cache`（运行时走文件 `data/onepage_cache/`）；`text_strategy_signal`（dossier 实时拼装）。`fundamental_fina_indicator` 仅 Phase2 一次迁入，**无日常增量 INSERT**。

### 3.8 决策：`fundamental_consensus_estimate_history`（2026-08-21）

- 该表在 **fin-data 与已删除的源 `fundamental` 库均不存在**（未迁入，88 表不含）。
- `crawl/crawl_aspd_consensus.py` 逻辑：`table_exists` 为假则 **跳过历史快照**，只保证当前值写入 `fundamental_consensus_estimate`。
- **默认维持现状、不补建**。若业务需要历史快照，须由业务方提供 DDL 后再建。

---

## 4. 多库合并迁移与清理历史

### 4.1 时间线（CST）

| 时刻 | 事件 | 证据 |
|---|---|---|
| 2026-08-19 | Phase1–3 新 schema 落地；部分老表 RENAME 为 `*_bak_20260819_archived` | `docs/old_db_readpath_20260819.md` |
| 2026-08-20 19:22:41 | `fin-data` 启动（ASPD 任务窗口；retire plan 调查基线） | `systemctl` / retire plan |
| 2026-08-20 22:50 左右 | `cz_strategy_*` 与 `tushare_sync_progress` 备份并 RENAME `_retired_20260820` / `_bak_20260820` | `db_inventory.md` |
| 2026-08-20 22:52 / 23:16 / 23:44 | 数次服务启停 | `journalctl -u fin-data` |
| 2026-08-21 00:14 | 合并前盘点：`fin-data` 94 表；6 领域库仍独立（41 表待迁） | `db_inventory.md` |
| **2026-08-21 00:20:07–00:20:59** | **41 表迁入** `fin-data` 前缀表（52.8s，41/41 pass） | `reports/migration_20260820.md` |
| **2026-08-21 00:21:01–00:28:00** | **54 张退役表** dump 到 `/root/fin_data_archive_20260820/` 后 DROP | `reports/cleanup_20260820.md` |
| 2026-08-21 00:27:54 起 | 7 张 `cz_strategy_*_bak_20260820` 随 54 张清单被 DROP（dump 已校验） | cleanup 日志 |
| 此后、重启前 | **7 张 bak 从归档恢复**（恢复时间 **2026-08-21**；见 §4.4） | 归档 dump + 只读 `information_schema` |
| **2026-08-21 00:36:00–00:36:16** | **服务重启**，上线前缀表读路径（`new_read` / `dual_write` / health `DATA_SOURCES`） | `ActiveEnterTimestamp=2026-08-21 00:36:16`；PID 43086 |
| **2026-08-21 01:29:23–01:30:33** | 源 6 库全库 `mysqldump`（`--single-transaction --set-gtid-purged=OFF`） | `/root/fin_data_archive_20260820/6dbs_full_backup_20260821.sql`（177,523,942 B / 170 MiB；SHA256 `215acd3c7b93fc186294fad0333f1aef6931b14bf15703fdbb5fb6dba2e000bf`；6 `CREATE DATABASE` + 41 `CREATE TABLE`；`Dump completed`） |
| **2026-08-21 01:30:41–01:30:48** | **逐库 DROP** `core` → `market` → `fundamental` → `flow` → `text` → `ops`（6/6 OK） | `information_schema.SCHEMATA` 仅余 `fin-data`（业务）+ `aoth`/`bzsites`/`gow64_lease`（范围外） |
| **2026-08-21 01:30:48 之后** | 复核：`fin-data` **仍 88 表**；抽查 COUNT 与删除前一致；服务 6 端点 200；`cron_logs` id=94826（task 5）01:32:02–01:32:11 **success** | 见 §4.6 |

### 4.2 41 表迁入

- 方式：同实例 `CREATE TABLE … LIKE` + `INSERT INTO … SELECT *`；源库只读；在用老表未覆盖。
- 冲突 3 表改名前缀，老 `daily_kline` / `kline_stats` / `hk_kline_stats` 行数迁移前后不变。
- 对照表与迁入时 `COUNT(*)` 见 `reports/migration_20260820.md`。

### 4.3 54 张退役表清理

- 备份目录：**`/root/fin_data_archive_20260820/`**（仅 54 个 `.sql`，合计约 1.26 GiB）。
- 过程日志：`/tmp/fin_data_cleanup_20260820.log`。
- 清单：`*_bak_20260819_archived` / `*_copy`、`cz_strategy_*_{bak,retired}_20260820`、`tushare_sync_progress_{bak,retired}_20260820`。
- 计划：52 张 DROP，2 张 `cz_strategy_{holdings,risk_state}_retired_20260820` 因 portfolio-tracker 引用而 SKIP；复核时这 2 张也不在库内（`remain_retired=[]`）。
- **未 DROP** 在用 40 张；**未触碰** 源 6 库。

### 4.4 7 张 `cz_strategy_*_bak` 误删后恢复

cleanup 把 7 张 `cz_strategy_*_bak_20260820` 按 54 张清单 DROP（备份文件在归档目录）。**2026-08-21** 从 `/root/fin_data_archive_20260820/` 对应 dump 恢复。当前 `fin-data` 中这 7 张 **已存在**，原名 `cz_strategy_*` 与 `*_retired_20260820` **均不存在**。行数：holdings 9161 / index_calendar 80 / index_changes 5068 / period_returns 231 / risk_state 77 / stock_returns 14727 / versions 3。

| 恢复后的表 | 归档文件 | dump 时 COUNT(*) |
|---|---|---:|
| `cz_strategy_holdings_bak_20260820` | `…/cz_strategy_holdings_bak_20260820.sql` | 9,161 |
| `cz_strategy_index_calendar_bak_20260820` | 同名 `.sql` | 80 |
| `cz_strategy_index_changes_bak_20260820` | 同名 `.sql` | 5,068 |
| `cz_strategy_period_returns_bak_20260820` | 同名 `.sql` | 231 |
| `cz_strategy_risk_state_bak_20260820` | 同名 `.sql` | 77 |
| `cz_strategy_stock_returns_bak_20260820` | 同名 `.sql` | 14,727 |
| `cz_strategy_versions_bak_20260820` | 同名 `.sql` | 3 |

字段与用途同原 `cz_strategy_*`（见数据字典）。`agents/portfolio-tracker/scripts/cz_strategy_lookup.py` 仍写 `_retired_20260820` 表名——与当前库内 bak 名不一致，属历史文档已记载的引用漂移。

### 4.5 服务重启上线

代码侧前缀读/写已落地：`core/new_read.py`、`core/dual_write.py`、`jobs/handlers.py`、`jobs/job_manager.py`、`quality/*`、`routes/health_routes.py` 等使用 `` `text_news_flash` `` / `` `core_instruments` `` 等。

当前进程：`fin-data.service` **2026-08-21 00:36:16 CST** 进入 active（本次合并后的前缀读路径上线重启）。

### 4.6 2026-08-21 删除 6 个单库

| 项 | 值 |
|---|---|
| 删除时间 | **2026-08-21 01:30:41–01:30:48 CST**（逐库 `DROP DATABASE`，任一失败即停） |
| 全库备份 | `/root/fin_data_archive_20260820/6dbs_full_backup_20260821.sql`（01:29:23–01:30:33；177,523,942 字节；SHA256 `215acd3c7b93fc186294fad0333f1aef6931b14bf15703fdbb5fb6dba2e000bf`） |
| DROP 结果 | `core` / `market` / `fundamental` / `flow` / `text` / `ops` **6/6 OK**；`SCHEMATA` 已无这 6 名 |
| 复核 | `fin-data` 表数 **88**；`core_instruments=35407`、`market_daily_kline=446050`、`text_news_flash=2820`、`flow_stock_pool=24233`、`flow_concept_topic=12610`、`ops_jobs=23`（与删除前 `COUNT(*)` 一致） |
| 服务复测 | `/health`、`/health/dashboard`（`table`/`table_used` 均为单段前缀表名）、`/api/v1/kline/top`、`ths_flash`/`yp_topic` latest、`/api/v1/jobs` **全部 HTTP 200**，无 1146 |
| cron 写入 | 删除后新增 `cron_logs` **id=94826**（task_id=5 / emo_mover）`2026-08-21T01:32:02+08:00` → `01:32:11` **success** |
| 终态 | **`fin-data` 为唯一业务库，88 表**。未触碰 `fin-data` 任何表/数据；未改代码（本文档除外） |

---

## 5. 分层架构（应用层）

```
┌─────────────────────────────────────────────────────────┐
│                    技能层 (Skills)                        │
│  fin-data-*  （Agent 只打 HTTP，不直连 RDS）              │
├─────────────────────────────────────────────────────────┤
│                    API 层 (FastAPI)                       │
│  app/main.py ← 入口                                      │
│  ├── 通用 sources / flash / kline / sentiment             │
│  ├── strategy / industry-leaders / paper-trade            │
│  ├── jobs / quality / cron                                │
│  └── /static  Web UI                                      │
├─────────────────────────────────────────────────────────┤
│                 查询层 new_read + db 回退                  │
│  前缀新表优先，空/失败/断崖回退老表                        │
├─────────────────────────────────────────────────────────┤
│                    存储层                                  │
│  唯一库 fin-data（88 表）                                  │
│  db_connection.py  MySQL 适配 + 线程级连接池               │
├─────────────────────────────────────────────────────────┤
│              采集 / 作业 / 质量                            │
│  crawl_*  双写前缀表；jobs incremental 写 market_*         │
│  data_mirror 写 mirror_*；quality 写 ops_quality_*        │
├─────────────────────────────────────────────────────────┤
│                  实时数据（多数不落库）                     │
│  腾讯行情 / 海通选股 / 贵金属 / 金十 MCP / ASPD HTTP       │
│  XTick 兼容路由：第三方失败时结构化降级，不作内部依赖       │
└─────────────────────────────────────────────────────────┘
```

核心模块路径（相对 `services/fin_data`）：`app/main.py`、`core/db.py`、`core/db_connection.py`、`core/db_config.py`、`core/new_read.py`、`core/dual_write.py`、`clients/sources.py`、`cron/*`、`jobs/*`、`quality/*`、`crawl/*`、`industry_leaders/`、`sentiment/`、`data_mirror/`。

---

## 6. 数据流（摘要）

**存储型（前缀优先）**：外部 API → `crawl_*.py`（JSON 归档 `data/{source}/` + upsert）→ dual_write 前缀表 → `new_read` / API → 技能 / UI。

**增量行情**：`jobs.handlers` incremental → `market_daily_*` / `market_adj_factor`；镜像管线并行写 `mirror_*`。

**实时型**：外部 API → `realtime_*.py` / MCP，**不写** 88 表（health_probe 只 GET）。

**XTick 历史链（2026-09-04 退役）**：采集链已硬停；5 张新增表及 `market_minute_kline` 只保留历史记录。兼容读穿端点不落库、失败结构化降级；所有内部日线依赖改读 `market_daily_kline`，分钟线无替代时返回 unavailable。

**策略 / 情绪 / 龙头**：策略读多源 API 结果；情绪写 `flow_sentiment`（及开关控制的 `sentiment_cache`）；龙头只写老 `industry_*`。

**贵金属专题（2026-08-21）**：外部抓取（SPDR xlsx / iShares SSR / Socrata CFTC / FXCM / tushare fut+wsr）→ `crawl/crawl_gold_pm.py`（工作日 8:40）→ `gold_pm_daily_snapshot` / `gold_etf_holdings_history` / `gold_cot_weekly` → `/api/v1/composite/gold-*` 读库优先（db_hit）→ dashboard 贵金属页；晨报 `crawl_gold_daily_brief.py`（8:50）→ reports/ + 钉钉推送。详见 [`GOLD_PM.md`](./GOLD_PM.md)。

**金价波动率指数（2026-08-24）**：`core/gold_vol_index.py`（纯 math/bisect，无外部依赖）实现 CBOE VIX 方差复制法（GVZ 完整算法 + Black-76 OTC 扩展 + realized proxy 三窗口/EWMA）→ `composite_routes/gold_vol_index.py`（**async handler 必须 `asyncio.to_thread`**——build 内含阻塞 httpx 实时补尾，同步调用会卡 event loop）→ `GET /api/v1/composite/gold-vol-index` → 贵金属页「金价波动率指数」卡。数据：`gold_pm_daily_snapshot.xau_usd`（FXCM）+ 实时盘中价补尾（`realtime/precious-metals` hf_XAU）；期权链（CBOE GLD / Yahoo crumb / Tushare SHFE）当前均不可得，`gvz=null` 如实标注。详见 [`GOLD_PM.md`](./GOLD_PM.md) §8.5。

---

## 7. 安全与凭证（摘要）

- 管理写操作：`FIN_DATA_ADMIN_PASSWORD` + `X-Admin-Password`（cron CRUD/执行/日志、paper-trade 写）。
- 第三方：`JIN10_MCP_TOKEN` 等只从 env 读；退役的 `XTICK_TOKEN` / `XTICK_BASE_URL` 仅供兼容读穿，不是部署必需项。
- 文档与日志中的 DB 密码一律 `***`。

---

## 8. 相关文档

| 文件 | 角色 |
|---|---|
| [`docs/DATA_DICTIONARY.md`](./DATA_DICTIONARY.md) | **本轮**单库 88 表数据字典 |
| [`docs/db_ref_map.md`](./db_ref_map.md) | 合并前代码引用地图（历史，保留原样） |
| [`docs/old_db_readpath_20260819.md`](./old_db_readpath_20260819.md) | 2026-08-19 老表读路径（历史） |
| [`docs/DATABASE.md`](./DATABASE.md) | 老平铺表说明书（字段仍可用于老表） |
| `../db_inventory.md` | 2026-08-21 00:14 合并前盘点（历史） |
| `../reports/migration_20260820.md` | 41 表迁入对照 |
| `../reports/cleanup_20260820.md` | 54 表清理 |
| `../reports/old_db_retire_plan_20260820.md` | 双写收口 / 空表根因（方案，非执行记录） |
