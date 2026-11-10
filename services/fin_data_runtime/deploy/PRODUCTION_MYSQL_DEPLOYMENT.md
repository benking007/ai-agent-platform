# 金融数据开放平台（318 项 OpenAPI）生产环境 MySQL 部署与定时采集运维手册

> **适用版本**：`schemaVersion=6` / `mappingVersion=5`（全目录 **318 项** OpenAPI，含 A股/板块/指数/公募基金/宏观/产业链/期货/债券/现货 + 美股 `api-301..309` + 港股 `api-310..318`）  
> **生产数据库**：MySQL 8.0+ / MariaDB 10.11+（`utf8mb4`）  
> **核心存储原则**：权威表数据集（`a_daily`, `a_daily_basic`, `a_factor`, `hk_daily`, `industry_daily`, `etf_daily`, `etf_factor`）直接读取 `market_*` / `mirror_*` 权威表，在 `open_market_snapshot` 中仅写入轻量级水位头（`market-watermark-v1`），不在 `open_market_record` 中存储重复日线 JSON 副本。

---

## 1. 生产服务拓扑与端口规划

| 服务组件 | 监听端口 | 启动入口 / 容器服务 | 绑定数据库（MySQL） | 职责说明 |
|---|---:|---|---|---|
| `fin-data` 主服务 | `127.0.0.1:8000` | `uvicorn app.main:app --host 127.0.0.1 --port 8000` | `fin-data`（读写） | 主业务 API、内置 APScheduler 定时调度器（`cron_tasks`） |
| `dashboard` 控制台 | `127.0.0.1:8001` | `uvicorn server:app --host 127.0.0.1 --port 8001` | — | 内部运维监控与定时任务状态面板 |
| `fin-data` `open_service` | `127.0.0.1:8002` | `uvicorn open_service:create_app --factory --host 127.0.0.1 --port 8002` | `fin-data`（只读 `SELECT`） | 开放平台只读数据源服务（含 A股/港股/美股/宏观/文本/产业链路由） |
| `iFund` 公募基金源 | `127.0.0.1:8003` | `waitress-serve --host=127.0.0.1 --port=8003 --call open_data_service:create_app` | `ifund`（只读 + `api_tokens.last_used_at` `UPDATE`） | 公募基金开放只读源（PAT 换取短期 JWT + `/api/open-data/v1/*`） |
| `myfund` 主站后端 | `127.0.0.1:8010` | 主站 `uvicorn app.main:app --port 8010` | `myfund` | 主站业务与 `/api/auth/data-platform/*` SSO 授权码交换 |
| `fin_data_compat` 网关 | `127.0.0.1:8020` | `uvicorn compat.main:app --host 127.0.0.1 --port 8020` | `financial_open_platform`（读写） | 开放平台公共 API 网关（318 项接口鉴权、配额、计费、遥测）与文档门户静态站 |
| `fin_data_chart` 渲染 | `127.0.0.1:8021` | `node services/fin_data_chart/server.mjs` | 无状态 | 隔离 ECharts SSR PNG 渲染服务（`api-186, 187`） |
| `findata-collector` | 后台常驻 | `python3 -m runtime run --manifest ...` | `fin-data`（读写） | 租约式持久采集执行器（11 个 Manifest） |
| `ifund-collector` | 后台常驻 | `python3 -m runtime run --manifest collection-plan.json` | `ifund`（读写） | 公募基金 14 张 `open_fund_*` 表持久采集执行器 |

---

## 2. MySQL 生产数据库准备与兼容性说明

### 2.1 MySQL 兼容性保障机制

本代码库已针对生产端 **MySQL 8.0+ / MariaDB 10.11+** 完成全面双引擎适配：
1. **方言自适应与保留字转义（`services/fin_data/core/db_connection.py`）**：
   - `DB_TYPE=mysql` 时自动启用 `PyMySQL` 连接池与 `_MySQLCursorWrapper`；
   - 自动将 SQLite 语法改写为标准 MySQL 语法（`INSERT OR IGNORE INTO` → `INSERT IGNORE INTO`、`INSERT OR REPLACE INTO` → `REPLACE INTO`、`ON CONFLICT(...) DO UPDATE SET col=excluded.col` → `ON DUPLICATE KEY UPDATE col=VALUES(col)`、`substr(` → `SUBSTRING(`）；
   - 对 MySQL 保留字列名（`rank`, `date`, `name`, `level`, `status`, `type`, `source`, `open`, `close`, `change`, `read`, `check` 等）自动补齐反引号 `` ` ``，同时保持 `CREATE/ALTER TABLE` 中的 `DATE` 类型与 `START TRANSACTION READ ONLY` 事务语法原样执行。
2. **显式引擎分支**：
   - `services/fin_data/jobs/sync_definitions.py` (`seed_sync_definitions`) 与 `quality/quality_store.py` (`seed_default_checks`) 均通过 `is_mysql()` 显式使用 `ON DUPLICATE KEY UPDATE` 与 `INSERT IGNORE INTO`；
   - `core/open_market_products.py`、`open_products/supplementary_cache.py`、`open_products/announcement_archive.py` 等模块的索引检查（`SHOW INDEX FROM ...`）、字节统计（`LENGTH(payload)`）与只读事务（`START TRANSACTION READ ONLY`）均原生支持 MySQL；
   - `services/fin_data_compat/compat/db.py` 原生支持 `COMPAT_DB_ENGINE=mysql`，使用 `SELECT ... FOR UPDATE` 行级锁保证并发配额扣减与 Key 轮换的事务隔离性。

### 2.2 建库与最小权限账号创建（DBA 执行）

```sql
-- 1. 创建三个 utf8mb4 数据库（如 fin-data 与 ifund 已存在则直接复用）
CREATE DATABASE IF NOT EXISTS `fin-data`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `ifund`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `financial_open_platform`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- 2. 授予读写采集账号权限（供主服务、collector 与迁移使用）
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON `fin-data`.* TO 'fin_data_rw'@'APP_HOST';

GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, TRIGGER
  ON `ifund`.* TO 'ifund_rw'@'APP_HOST';

GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON `financial_open_platform`.* TO 'compat_gateway'@'APP_HOST';

-- 3. 授予开放只读源账号权限（供 :8002 open_service 与 :8003 ifund 读服务使用）
GRANT SELECT ON `fin-data`.* TO 'fin_data_ro'@'APP_HOST';
GRANT SELECT ON `ifund`.* TO 'ifund_ro'@'APP_HOST';
-- 注：ifund 迁移生成 api_tokens 表后，执行：
GRANT UPDATE (last_used_at) ON `ifund`.`api_tokens` TO 'ifund_ro'@'APP_HOST';

FLUSH PRIVILEGES;
```

> **注意**：`ifund` 的 ETF 映射表包含不可变事实触发器守卫。若生产 MySQL 开启了 binlog，请确保 `log_bin_trust_function_creators=1` 或由 DBA 账号执行首次 `migrate`。

---

## 3. 生产环境变量配置模板

### 3.1 `services/fin_data/.env`（`:8000` 主服务、`:8002` `open_service` 及采集任务共用）

```dotenv
# MySQL 数据库配置
DB_TYPE=mysql
DB_HOST=10.0.0.10
DB_PORT=3306
DB_NAME=fin-data
DB_USER=fin_data_rw
DB_PASSWORD=<STRONG_MYSQL_PASSWORD>
DB_CHARSET=utf8mb4
FIN_DATA_ALLOW_PROD_DB_NAME=1

# 服务监听与内部鉴权令牌（至少 32 位随机 hex）
FIN_DATA_HOST=127.0.0.1
FIN_DATA_PORT=8000
FIN_DATA_TOKEN=<64_HEX_SHARED_WITH_COMPAT_FINDATA_TOKEN>
FIN_DATA_ADMIN_PASSWORD=<STRONG_ADMIN_PASSWORD>

# Tushare Token 与全局跨进程限流状态文件
FIN_DATA_TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
FIN_DATA_TUSHARE_LIMITER_STATE=/var/lib/financial-data/tushare-global-rate.json
FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN=100
```

> `:8002` `open_service` 建议使用只读账号 `DB_USER=fin_data_ro` 启动，从数据库层强制只读隔离。

### 3.2 `ifund` 生产环境变量（`:8003` 服务与 `ifund-collector`）

```dotenv
DB_BACKEND=mysql
IFUND_DB_HOST=10.0.0.10
IFUND_DB_PORT=3306
IFUND_DB_NAME=ifund
IFUND_DB_USER=ifund_rw
IFUND_DB_PASSWORD=<STRONG_MYSQL_PASSWORD>
SECRET_KEY=<64_HEX_IFUND_JWT_SECRET>
IFUND_AUTO_MIGRATE=0
TUSHARE_ENDPOINT=https://api.tushare.pro
TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
FIN_DATA_OPEN_BASE_URL=http://127.0.0.1:8002/api/open-data/v1
FIN_DATA_OPEN_TOKEN=<SAME_AS_FIN_DATA_TOKEN>
FIN_DATA_TUSHARE_LIMITER_STATE=/var/lib/financial-data/tushare-global-rate.json
FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN=100
IFUND_OPEN_BENCHMARK_ROLES_FILE=/etc/financial-data/fund-benchmark-roles.json
IFUND_OPEN_REPORT_CACHE_DIR=/var/lib/financial-data/ifund-report-cache
```

### 3.3 `services/fin_data_compat/.env`（`:8020` 开放平台网关）

```dotenv
COMPAT_DB_ENGINE=mysql
COMPAT_DB_HOST=10.0.0.10
COMPAT_DB_PORT=3306
COMPAT_DB_NAME=financial_open_platform
COMPAT_DB_USER=compat_gateway
COMPAT_DB_PASSWORD=<STRONG_MYSQL_PASSWORD>
COMPAT_AUTO_MIGRATE=0

COMPAT_PUBLIC_ORIGIN=https://api.invstbot.com
COMPAT_SSO_ORIGIN=https://invstbot.com
COMPAT_SSO_API_ORIGIN=http://127.0.0.1:8010
DATA_PLATFORM_CLIENT_ID=api-docs
DATA_PLATFORM_CLIENT_SECRET=<64_HEX_SHARED_WITH_MYFUND_SSO>

COMPAT_FINDATA_URL=http://127.0.0.1:8002
COMPAT_FINDATA_TOKEN=<SAME_AS_FIN_DATA_TOKEN>
COMPAT_IFUND_URL=http://127.0.0.1:8003
COMPAT_IFUND_PAT=<ifd_SERVICE_PAT_TOKEN>
COMPAT_CHART_URL=http://127.0.0.1:8021
COMPAT_CHART_TOKEN=<64_HEX_SHARED_WITH_CHART_SERVICE>
COMPAT_OPS_TOKEN=<64_HEX_OPERATOR_BEARER_TOKEN>

COMPAT_RUNTIME_STATUS_FILE=/var/lib/financial-data/findata-status.json,/var/lib/financial-data/ifund-status.json
COMPAT_WEB_DIST=/opt/ai-platform/apps/fin-data-api-web/dist
```

---

## 4. 数据库 Schema 迁移与服务启动步骤

### 4.1 显式数据库 Schema 迁移（MySQL）

在启动只读服务与网关前，按顺序对三个 MySQL 数据库执行显式迁移：

```bash
# 1. fin-data 权威基础表与开放平台专属表迁移（安装 schema_version=6）
cd /opt/ai-platform/services/fin_data
set -a && source .env && set +a
PYTHONPATH=. python3 scripts/migrate_open_platform.py --base-schema

# 2. iFund 基础表、14 张 open_fund_* 产品表及触发器守卫迁移（安装 schemaVersion=6）
cd /opt/ifund/backend
set -a && source /etc/financial-data/ifund.env && set +a
PYTHONPATH=. python3 -m app.open_data.product_worker migrate --base-schema

# 3. 签发 iFund 网关专用服务 PAT（仅首次部署执行，将输出的 ifd_... 填入 COMPAT_IFUND_PAT）
PYTHONPATH=. python3 -m app.open_data.service_pat create \
  --create-service-user svc-data-platform --name gateway-source \
  --output /etc/financial-data/secrets/ifund-service.pat
chmod 600 /etc/financial-data/secrets/ifund-service.pat

# 4. fin_data_compat 网关库迁移（安装 users, api_keys, key_policies, principal_policies, api_requests 等）
cd /opt/ai-platform/services/fin_data_compat
set -a && source .env && set +a
PYTHONPATH=. python3 scripts/manage.py migrate

# 5. 构建前端门户静态资源
cd /opt/ai-platform/apps/fin-data-api-web
npm ci && npm run build
```

### 4.2 启动方式选择

- **方式 A：Docker Compose 容器化编排（推荐独立生产主机使用）**
  直接使用 `services/fin_data_runtime/deploy/compose.yaml` 与 `scripts/deploy.py`：
  ```bash
  cd /opt/ai-platform/services/fin_data_runtime
  python3 scripts/deploy.py preflight --env-file /etc/financial-data/platform.env
  python3 scripts/deploy.py build     --env-file /etc/financial-data/platform.env
  python3 scripts/deploy.py migrate   --env-file /etc/financial-data/migrate.env
  python3 scripts/deploy.py start     --env-file /etc/financial-data/platform.env
  python3 scripts/deploy.py verify    --env-file /etc/financial-data/platform.env
  ```
- **方式 B：Systemd / 进程级守护（与现有 `:8000` `fin-data` 同机部署时使用）**
  1. `:8000` 主服务：`cd /opt/ai-platform/services/fin_data && bash deploy.sh restart`（自动加载内置 APScheduler `cron_tasks`）；
  2. `:8002` 开放只读源：`uvicorn open_service:create_app --factory --host 127.0.0.1 --port 8002`；
  3. `:8003` iFund 只读源：`waitress-serve --host=127.0.0.1 --port=8003 --call open_data_service:create_app`；
  4. `:8021` 图表服务：`CHART_SERVICE_TOKEN=... node services/fin_data_chart/server.mjs`；
  5. `:8020` 兼容网关：`uvicorn compat.main:app --host 127.0.0.1 --port 8020`；
  6. 常驻采集器：启用 `services/fin_data_runtime/deploy/financial-collection.service`。

---

## 5. 全量定时采集任务清单与运维配置（7 大组）

定时任务分布在以下三处，三处各管各的任务，必须同时部署，不能任选其一。每个采集任务只归一处调度，归属记录在 `services/fin_data/cron/task_decisions.py`，CI 用 `scripts/check_task_inventory.py --fail-on-overlap` 检查没有重复。下表是 2026-11-06 的任务清单，其中开放平台产品（D1）已改由持久租约运行器调度，`a_stock_basic` / `hk_basic` / `etf_daily` 已改由同步定义调度（D4），以 `services/fin_data/docs/deploy-collection-task-convergence-20261110.md` 为准：
1. **APScheduler 内置任务表**：`services/fin_data/cron/cron_store.py` (`SOURCE_COMMANDS` + `BUILTIN_CRON_TASKS`)
2. **系统 Crontab 配置文件**：`services/fin_data/cron/fin_data_crontab.txt`
3. **持久租约运行器 Manifests**：
   - `services/fin_data/config/{open-base,open-market,open-financial,hk-margin,stock-signals,etf-realtime}-runtime.json`
   - `services/fin_data/open_products/{economy,remaining,research,chain,tail}_runtime_jobs.json`
   - `/opt/ifund/config/open-data/collection-plan.json`

### 5.1 7 大定时采集与清理任务总表（北京时间 UTC+8）

> **星期字段说明**：下表 `Crontab` 列使用标准 Linux vixie cron（`1-5` = 周一至周五）；在 `fin-data` 进程内 APScheduler `cron_tasks` 中自动对应为 `0-4`（周一至周五）。

| 组别 | 任务 ID (`source_id`) | 目标落库表（MySQL） | 解锁/保鲜的 OpenAPI 端点 | 执行命令入口 | Crontab 表达式 (UTC+8) |
|---|---|---|---|---|---|
| **1. 盘中实时行情与高频资金流**<br>(交易日 09:15–15:05) | `rt_a_stock_feed` | `open_market_snapshot` (`rt_stock`) | `api-029, 030, 032, 129` | `python3 scripts/open_market_runtime.py rt-feed --kind a` | `*/2 9-11,13-15 * * 1-5` |
| | `rt_index_feed` | `open_market_snapshot` (`rt_index`) | `api-147` | `python3 scripts/open_market_runtime.py rt-feed --kind index` | `*/2 9-11,13-15 * * 1-5` |
| | `rt_industry_feed` | `open_market_snapshot` (`rt_industry`) | `api-030, 123, 126, 129` | `python3 scripts/open_market_runtime.py rt-feed --kind industry` | `*/2 9-11,13-15 * * 1-5` |
| | `rt_cls_concept_feed` | `open_market_snapshot` (`cls_plate`) | `api-124, 127, 130` | `python3 scripts/open_market_runtime.py cls --kind plate --scope {symbol}` | `*/3 9-11,13-15 * * 1-5` |
| | `rt_stock_moneyflow` | `open_stock_flow_generation/snapshot` | `api-031` | `python3 -m open_products.stock_signals_worker flow-market` | `*/2 9-11,13-15 * * 1-5` |
| | `rt_sz_etf_iopv` | `rt_etf_iopv_snapshot`, `open_etf_realtime_*` | `api-226` | `python3 -m open_products.etf_realtime_worker` | `*/1 9-11,13-15 * * 1-5` |
| **2. 日终行情与横截面筛选**<br>(交易日 16:10–21:20，美股次日 10:00) | `a_stock_basic` / `hk_basic` / `etf_daily` | `core_instruments`, `core_trade_calendar`, `core_industry_*` | `api-001..005, 007, 010, 099, 136, 156, 157, 176` | `python3 scripts/open_base_runtime.py <equity\|etf\|hk\|indexes\|calendar\|industry>` | `10 16 * * 1-5` |
| | `a_share_market_snapshot` | `market_daily_kline`, `market_adj_factor`, `market_daily_basic` + 轻量水位 | `api-012, 013, 015..017, 020..025, 076, 077, 085, 090..092, 131, 133, 300` | `python3 crawl/crawl_a_share.py --stage close --force` | `30 16 * * 1-5` |
| | `eod_market_cross_section` | `open_market_snapshot` (`market_daily`, `market_limits`, `market_moneyflow`) | `api-006, 018, 019, 026, 089, 141` | `python3 scripts/open_market_runtime.py market --dataset <market_daily\|market_limits\|market_moneyflow>` | `50 16 * * 1-5` |
| | `eod_daily_screens` | `open_market_snapshot` (`screen_trend/pattern/volume`) | `api-086, 087, 088` | `python3 scripts/open_market_runtime.py screen --date $(date +\%F)` | `10 17 * * 1-5` |
| | `block_trade_daily` + 两融/龙虎榜 | `flow_block_trade`, `flow_dragon_tiger`, `flow_margin`, `open_market_snapshot` | `api-027, 028, 100, 101, 102` | `python3 crawl/crawl_block_trade.py` + `open_market_runtime.py market` | `40 17 * * 1-5` |
| | `eod_cb_and_tail_daily` | `open_cb_batch`, `open_cb_row`, `open_supplementary_*` | `api-290, 292, 293, 296, 297, 298` | `python3 -m open_products.tail_worker <cb-master\|cb-coupons\|cb-ratings\|cb-daily\|valuation-latest>` | `15 18 * * 1-5` |
| | `hk_daily` / `hsgt_daily` | `market_daily_kline`, `market_adj_factor`, `flow_hsgt_flow`, `open_market_snapshot` | `api-174, 175, 177..185, 310..318` | `ops_sync_definitions.hk_daily` + `crawl_hsgt.py` + `hk_margin_worker` | `20 20 * * 1-5` |
| | `us_daily` / `us_sparse_fina_daily` | `market_daily_kline`, `market_adj_factor`, `mirror_us_*` | `api-301..309` | `ops_sync_definitions.us_daily` + `crawl_detail_gap_refresh.py --job us` | `0 10 * * 2-6` |
| **3. 财报三表、公司治理与一致预期**<br>(交易日 17:25–20:10) | `fina_event_daily` | `fina_dividend`, `fina_repurchase`, `open_market_snapshot` (`stock_*`) | `api-008, 009, 011, 014, 094, 097, 105..107, 110, 111, 113, 115, 116, 118, 119, 122` | `python3 crawl/crawl_fina_event.py` + `open_market_runtime.py market` | `25 17 * * 1-5` |
| | `financial_statement_daily` | `fundamental_financial_statement`, `fundamental_fina_indicator`, `open_financial_*` | `api-033..084, 138..140, 171..173` | `python3 crawl/crawl_financial_statement.py` + `open_market_runtime.py financial` | `10 18 * * 1-5` |
| | `gov_margin_targets_esg` | `open_supplementary_batch/fact` | `api-093, 103, 104` | `python3 -m open_products.hk_margin_worker <rates\|targets>` + `stock_signals_worker esg` | `35 19 * * 1-5` |
| | `aspd_consensus_daily` + 行业聚合 | `fundamental_consensus_estimate`, `open_market_snapshot` (`stock_forecasts`, `aggregate_*`) | `api-125, 135, 137, 144..146, 159, 282..285` | `python3 crawl/crawl_aspd_consensus.py` + `open_market_runtime.py aggregate` | `30 19 * * 1-5` |
| **4. 新闻快讯、研报、公告 PDF 与产业链**<br>(每 5 分钟 + 盘后 17:30–21:40) | `text_news_rolling` | `open_text_news_batch` | `api-160, 161` | `python3 -m open_products.text_catalog_worker news` | `*/5 * * * *` |
| | `tushare_announcements_daily` | `text_announcement`, `open_announcement_catalog_*`, `open_announcement_archive*` | `api-063, 095, 096, 098, 108, 109, 112, 114, 117, 120, 121, 168..170, 222` | `python3 crawl/crawl_tushare_announcements.py --days 2` + `open_market_runtime.py catalog/events` | `30 17 * * *` |
| | `aspd_research_daily` | `open_research_snapshot/scope`, `open_text_research_index`, `open_report_text_*` | `api-161..167` | `python3 -m open_products.research_worker collect` / `collect-pdf` | `30 18 * * 1-5` |
| | `text_chain_and_proposals` | `open_chain_snapshot`, `open_supplementary_*` | `api-221, 275..281, 291, 295` | `python3 -m open_products.chain_worker issuer` + `remaining_worker` + `tail_worker` | `40 21 * * 1-5` |
| **5. 宏观经济、收益率曲线与商品现货**<br>(每日早间 07:30–08:45) | `macro_economy_curves` | `open_tushare_monthly*`, `open_market_snapshot` (`eco_*`) | `api-188, 189, 202..204, 206..208, 217, 294` | `python3 -m open_products.economy_runtime --kind <kind>` | `30 7 * * *` |
| | `fred_macro_daily` + 官方宏观/能源/期货 | `flow_macro_indicator`, `open_supplementary_batch/fact` | `api-190..201, 205, 209..216, 218..220, 286..289, 299` | `python3 -m open_products.remaining_worker collect` + `chain_worker lme` + `tail_worker weekly` | `45 8 * * *` |
| **6. iFund 公募基金全集**<br>(交易日 20:00–22:00) | `ifund_base_sync` | `funds`, `fund_basic_ext`, `fund_types`, `fund_nav`, `fund_details`, `fund_holdings`, `fund_manager_tenure`, `fund_div_split`, `open_fund_base_watermark` | `api-232, 233, 235..237, 239, 245, 246, 249, 250, 256..258, 261` | `python3 -m app.open_data.product_worker collect --kind <base-*>` | `30 20 * * 1-5` |
| | `ifund_extended_products` | `open_fund_product_batch/fact`, `open_fund_etf_*`, `open_fund_concept_*`, `open_fund_manager_directory*` | `api-142, 143, 223, 231, 234, 238, 240..244, 247, 248, 251..255, 259, 260, 262..274` | `python3 -m app.open_data.product_worker collect --kind <kind>`（由 `ifund-collector` 按 `collection-plan.json` 调度） | `0 21 * * 1-5` |
| **7. 冗余快照与网关日志清理**<br>(每日凌晨 03:30–03:45) | `open_market_prune_daily` | `open_market_snapshot`, `open_market_snapshot_meta`, `open_market_record` | 自动清理 >48h 旧快照并将权威表快照转为轻量水位（`open_market_record` 日线冗余行保持 `0`） | `python3 scripts/open_market_runtime.py prune --max-age-hours 48 --keep-latest 1` | `30 3 * * *` |
| | `compat_diagnostics_prune` | `financial_open_platform.request_diagnostics` | 清理 >30 天诊断明细，保留计费账本 | `python3 scripts/manage.py prune-diagnostics --days 30` | `45 3 * * *` |

---

## 6. 生产就绪探针验证与排障

部署并启动服务后，依次执行以下探针验证：

```bash
# 1. 验证 fin-data 主服务与 APScheduler 定时任务注册状态
curl -fsS http://127.0.0.1:8000/health | jq .

# 2. 验证 fin-data 开放只读源 (:8002) schemaVersion=6 与各表就绪状态
curl -fsS -H "X-Fin-Data-Token: $FIN_DATA_TOKEN" \
  http://127.0.0.1:8002/api/open-data/v1/_ready | jq .

# 3. 验证 iFund 开放只读源 (:8003) PAT 换取 JWT 与 schemaVersion=6
IFUND_JWT=$(curl -fsS -X POST -H "Authorization: Bearer $COMPAT_IFUND_PAT" \
  http://127.0.0.1:8003/api/auth/token/exchange | jq -r .access_token)
curl -fsS -H "Authorization: Bearer $IFUND_JWT" \
  http://127.0.0.1:8003/api/open-data/v1/_ready | jq .

# 4. 验证图表渲染服务 (:8021)
curl -fsS http://127.0.0.1:8021/health | jq .

# 5. 验证开放平台网关 (:8020) 全局就绪与依赖健康
curl -fsS http://127.0.0.1:8020/api/compat/v1/health | jq .
curl -fsS -H "Authorization: Bearer $COMPAT_OPS_TOKEN" \
  http://127.0.0.1:8020/ops/readiness | jq .
```

### 预期标准状态
- `:8000/health`：`status="ok"`, `scheduler_registration.status="ok"`
- `:8002/api/open-data/v1/_ready`：`status="ready"`, `schemaVersion=6`
- `:8003/api/open-data/v1/_ready`：`status="ready"`, `schemaVersion=6`
- `:8020/ops/readiness`：`status="ready"`, `database="ok"`, `dependencies.{findata,ifund,sso,chart}.status="ok"`
