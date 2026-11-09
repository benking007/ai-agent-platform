# 金融数据开放平台（318 项 OpenAPI）生产环境 MySQL 部署与定时采集运维手册

> **适用版本**：`schemaVersion=6` / `mappingVersion=5`（全目录 **318 项** OpenAPI，含 A股/板块/指数/公募基金/宏观/产业链/期货/债券/现货 + 美股 `api-301..309` + 港股 `api-310..318`）  
> **生产数据库**：MySQL 8.0+ / MariaDB 10.11+（`utf8mb4`）  
> **核心存储原则**：权威表数据集（`a_daily`, `a_daily_basic`, `a_factor`, `hk_daily`, `industry_daily`, `etf_daily`, `etf_factor`）直接读取 `market_*` / `mirror_*` 权威表，在 `open_market_snapshot` 中仅写入轻量级水位头（`market-watermark-v1`），不在 `open_market_record` 中存储重复日线 JSON 副本。

本手册覆盖两种部署方式，**变量名互不通用**：

| 方式 | 适用场景 | 配置 | 完整步骤 |
|---|---|---|---|
| **A：Docker Compose** | 独立生产主机 | 一份 `/etc/financial-data/platform.env`（§3.1，与 `deploy/.env.example` 相同），由 `scripts/deploy.py` 读取 | [`DEPLOYMENT.md`](../DEPLOYMENT.md) §3–§12；本手册 §2、§3.1、§4.2、§5、§6 为补充 |
| **B：systemd / 进程级** | 与现有 `:8000` fin-data 同机 | 每个进程一份环境文件（§3.2–§3.6） | 本手册 §2–§6 |

---

## 1. 生产服务拓扑与端口规划

| 服务组件 | 监听端口 | 启动入口（方式 B；cwd 见括号） | 绑定数据库（MySQL） | 职责说明 |
|---|---:|---|---|---|
| `fin-data` 主服务 | `127.0.0.1:8000` | `uvicorn app.main:app --host 127.0.0.1 --port 8000`（`services/fin_data`，由 `deploy.sh` 启动） | `fin-data`（读写 + 自有表 DDL，见 §2.2） | 主业务 API、内置 APScheduler 定时调度器（`cron_tasks`） |
| `dashboard` 控制台 | `127.0.0.1:8001` | `uvicorn server:app --host 127.0.0.1 --port 8001`（`apps/dashboard`） | — | 内部运维监控与定时任务状态面板 |
| `fin-data` `open_service` | `127.0.0.1:8002` | `uvicorn open_service:create_app --factory --host 127.0.0.1 --port 8002`（`services/fin_data`） | `fin-data`（`fin_data_reader`，只读） | 开放平台只读数据源服务（含 A股/港股/美股/宏观/文本/产业链路由） |
| `iFund` 公募基金源 | `127.0.0.1:8003` | `waitress-serve --host=127.0.0.1 --port=8003 --call open_data_service:create_app`（ifund 仓库） | `ifund`（`ifund_reader`：只读 + `api_tokens.last_used_at` `UPDATE`） | 公募基金开放只读源（PAT 换取短期 JWT + `/api/open-data/v1/*`） |
| `myfund` 主站后端 | `127.0.0.1:8010` | 主站 `uvicorn app.main:app --port 8010` | `myfund` | 主站业务与 `/api/auth/data-platform/*` SSO 授权码交换 |
| `fin_data_compat` 网关 | `127.0.0.1:8020` | `uvicorn compat.main:app --host 127.0.0.1 --port 8020`（`services/fin_data_compat`） | `financial_open_platform`（`financial_gateway`，读写） | 开放平台公共 API 网关（318 项接口鉴权、配额、计费、遥测）与文档门户静态站 |
| `fin_data_chart` 渲染 | `127.0.0.1:8021` | `node server.mjs`（`services/fin_data_chart`） | 无状态 | 隔离 ECharts SSR PNG 渲染服务（`api-186, 187`） |
| `findata-collector` | 后台常驻 | `python3 -m runtime run --manifest ...`（`financial-collection.service`） | `fin-data`（`fin_data_collector`） | 租约式持久采集执行器（11 个 Manifest） |
| `ifund-collector` | 后台常驻 | `python3 -m runtime run --manifest /opt/ifund/config/open-data/collection-plan.json`（ifund 仓库） | `ifund`（`ifund_collector`） | 公募基金 14 张 `open_fund_*` 表持久采集执行器 |

---

## 2. MySQL 生产数据库准备与兼容性说明

### 2.1 MySQL 兼容性保障机制

本代码库已针对生产端 **MySQL 8.0+ / MariaDB 10.11+** 完成双引擎适配：
1. **方言自适应与保留字转义（`services/fin_data/core/db_connection.py`）**：
   - `DB_TYPE=mysql` 时自动启用 `PyMySQL` 连接池与 `_MySQLCursorWrapper`；
   - 自动将 SQLite 语法改写为标准 MySQL 语法（`INSERT OR IGNORE INTO` → `INSERT IGNORE INTO`、`INSERT OR REPLACE INTO` → `REPLACE INTO`、`ON CONFLICT(...) DO UPDATE SET col=excluded.col` → `ON DUPLICATE KEY UPDATE col=VALUES(col)`、`substr(` → `SUBSTRING(`）；
   - 对 MySQL 保留字列名（`rank`, `date`, `name`, `level`, `status`, `type`, `source`, `open`, `close`, `change`, `read`, `check` 等）自动补齐反引号 `` ` ``，同时保持 `CREATE/ALTER TABLE` 中的 `DATE` 类型与 `START TRANSACTION READ ONLY` 事务语法原样执行。
2. **显式引擎分支**：
   - `services/fin_data/jobs/sync_definitions.py` (`seed_sync_definitions`) 与 `quality/quality_store.py` (`seed_default_checks`) 均通过 `is_mysql()` 显式使用 `ON DUPLICATE KEY UPDATE` 与 `INSERT IGNORE INTO`；
   - `open_products/supplementary_cache.py`、`open_products/announcement_archive.py` 的索引检查（`SHOW INDEX FROM ...`），`core/open_market_products.py`、`open_products/supplementary_cache.py` 的字节统计（`LENGTH(payload)`），以及 `core/open_market_products.py` 的只读事务（`START TRANSACTION READ ONLY`）均原生支持 MySQL；
   - `services/fin_data_compat/compat/store.py` 在 `COMPAT_DB_ENGINE=mysql` 时用 PyMySQL 建连（`Store.transaction()`，`READ COMMITTED`），并在 `_principal()` 中以 `SELECT ... FOR UPDATE` 行级锁保证并发配额扣减与 Key 轮换的事务隔离性。
3. **网关库配置必须显式**（`services/fin_data_compat/compat/config.py`、`scripts/manage.py`）：
   - 网关进程（`compat.main`）：`COMPAT_DB_ENGINE=mysql` 必须显式写出。进程环境里有 `DB_TYPE=mysql` 而没有 `COMPAT_DB_ENGINE` 时启动即失败，不会静默落到空的 SQLite 库；
   - `scripts/manage.py`：没有 `COMPAT_DB_ENGINE` 时按 `DB_TYPE` / `DB_BACKEND` 推出引擎；库名取 `COMPAT_DB_NAME` → `PLATFORM_DB_NAME`，主机、端口、账号、密码按 `COMPAT_DB_*` → `PLATFORM_DB_*` → `DB_*` 逐项回退；两个库名都没有时以退出码 2 报 `configuration error`；
   - 不再用 `SHOW DATABASES` 自动探测库名（旧逻辑会优先选中历史库 `fin_data_open`）；
   - `COMPAT_DB_ENGINE=mysql` 与 `COMPAT_AUTO_MIGRATE=1` 互斥，MySQL 只走显式 `manage.py migrate`。

### 2.2 建库与账号（DBA 执行）

账号名与 `deploy/.env.example`、[`DEPLOYMENT.md`](../DEPLOYMENT.md) §4.2 一致。两种部署方式用同一套账号：

| 账号 | 库 | 权限 | 使用者 | 方式 A 变量 | 方式 B 变量 |
|---|---|---|---|---|---|
| `fin_data_collector` | `fin-data` | DML；**方式 B 另加 `CREATE, ALTER, INDEX`**（见下方注意） | findata-collector；方式 B 的 `:8000` 主服务及其 APScheduler 子进程 | `FINDATA_DB_USER` | §3.2、§3.4 `DB_USER` |
| `fin_data_reader` | `fin-data` | `SELECT` | `:8002` `open_service` | `FINDATA_READ_DB_USER` | §3.3 `DB_USER` |
| `ifund_collector` | `ifund` | DML | ifund-collector；fin-data 侧 `ifund_base_sync` / `ifund_extended_products` | `IFUND_DB_USER` | §3.5、§3.2 `IFUND_DB_USER` |
| `ifund_reader` | `ifund` | `SELECT` + `UPDATE (last_used_at) ON api_tokens` | `:8003` iFund 只读源 | `IFUND_READ_DB_USER` | §3.5 `ifund-read.env` 的 `IFUND_DB_USER` |
| `financial_gateway` | `financial_open_platform` | DML | `:8020` 网关、`manage.py` 运维命令 | `PLATFORM_DB_USER` | §3.6 `COMPAT_DB_USER` |
| `fin_data_migrate` / `ifund_migrate` / `financial_gateway_migrate` | 各自库 | DML + `CREATE, ALTER, INDEX, REFERENCES`；ifund 另需 `TRIGGER` | 仅迁移（及首次签发 PAT） | `migrate.env` 中替换上面三组 `*_DB_USER` | §4.3 的 `*-migrate.env` |

```sql
-- 1. 创建三个 utf8mb4 数据库（如 fin-data 与 ifund 已存在则直接复用）
CREATE DATABASE IF NOT EXISTS `fin-data`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `ifund`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE IF NOT EXISTS `financial_open_platform`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- 2. 运行账号（用户需已由 DBA 创建并限制来源 Host）
GRANT SELECT, INSERT, UPDATE, DELETE ON `fin-data`.* TO 'fin_data_collector'@'APP_HOST';
GRANT SELECT ON `fin-data`.* TO 'fin_data_reader'@'APP_HOST';
GRANT SELECT, INSERT, UPDATE, DELETE ON `ifund`.* TO 'ifund_collector'@'APP_HOST';
GRANT SELECT ON `ifund`.* TO 'ifund_reader'@'APP_HOST';
GRANT SELECT, INSERT, UPDATE, DELETE ON `financial_open_platform`.* TO 'financial_gateway'@'APP_HOST';

-- 3. 迁移账号（只出现在迁移配置里）
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON `fin-data`.* TO 'fin_data_migrate'@'APP_HOST';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES, TRIGGER
  ON `ifund`.* TO 'ifund_migrate'@'APP_HOST';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON `financial_open_platform`.* TO 'financial_gateway_migrate'@'APP_HOST';

-- 4. 仅方式 B：:8000 主服务每次启动执行 init_db() / init_cron_tables()（CREATE TABLE IF NOT EXISTS、ALTER 补列），
--    MySQL 对这类语句先校验 CREATE/ALTER 权限，运行账号缺权限时 /health 会因 startup_errors 返回 503。
GRANT CREATE, ALTER, INDEX ON `fin-data`.* TO 'fin_data_collector'@'APP_HOST';

-- 5. §4.3 迁移生成 api_tokens 表后再执行（空库提前授予会因表不存在而失败）：
GRANT UPDATE (last_used_at) ON `ifund`.`api_tokens` TO 'ifund_reader'@'APP_HOST';

FLUSH PRIVILEGES;
```

> **注意**：`ifund` 的 ETF 映射表包含不可变事实触发器守卫。若生产 MySQL 开启了 binlog，请确保 `log_bin_trust_function_creators=1` 或由 DBA 账号执行首次 `migrate`（详见 `DEPLOYMENT.md` §4.3）。

---

## 3. 生产环境变量配置模板

### 3.0 先选模板

| 部署方式 | 文件 | 谁读取 | 模板 |
|---|---|---|---|
| A：Compose | `/etc/financial-data/platform.env`（0600）；迁移时另复制 `migrate.env` | `scripts/deploy.py` 按字面值读取并校验，再由 `deploy/compose.yaml` 映射成各容器内的变量 | §3.1 |
| B：systemd | `services/fin_data/.env`（`:8000`）、`/etc/financial-data/open-service.env`（`:8002`）、`/etc/financial-data/collection.env`（采集器）、`/etc/financial-data/ifund.env` + `ifund-read.env`（ifund 仓库进程）、`services/fin_data_compat/.env`（`:8020`）、`/etc/financial-data/chart.env`（`:8021`） | 各进程直接读取 | §3.2–§3.6 |

- `deploy.py` 只认 §3.1 的变量名，`REQUIRED` 共 30 项；把 §3.2–§3.6 的 `DB_*`、`COMPAT_DB_*` 等写进 `platform.env` 会被 `preflight` 判为缺变量。
- §3.2–§3.6 是进程内变量名，方式 A 下由 `compose.yaml` 自动生成，不需要手写。两套名字的对应关系见 §3.7。
- 所有文件都按字面值 `KEY=value` 书写：不写 `export`、变量引用、命令替换或行尾注释；文件权限 0600，不提交进 Git。

### 3.1 方式 A：`/etc/financial-data/platform.env`（Docker Compose）

内容与仓库中的 `services/fin_data_runtime/deploy/.env.example` 完全一致，复制后填值（首次生成可直接用 `DEPLOYMENT.md` §5.1 的脚本，它会生成随机密钥并写成 0600）：

```dotenv
# Docker Compose (scripts/deploy.py) only. systemd/process deployments use the per-process
# templates in PRODUCTION_MYSQL_DEPLOYMENT.md section 3.2-3.6; the names below are not read there.
# Copy outside the repository, chmod 600. All values are literal, no shell expansion.
# Every <...> must be replaced: deploy.py rejects '<' in secrets and requires >= 32 characters.
RELEASE_VERSION=20261106-v5
# Independent ifund checkout root; must contain Dockerfile.open-data.
IFUND_SOURCE_DIR=/opt/ifund

# fin-data: collector/migration account (FINDATA_DB_*) and read-only :8002 account (FINDATA_READ_DB_*).
FINDATA_DB_HOST=mysql.internal
FINDATA_DB_PORT=3306
FINDATA_DB_NAME=fin-data
FINDATA_DB_USER=fin_data_collector
FINDATA_DB_PASSWORD=<collector-password>
FINDATA_READ_DB_USER=fin_data_reader
FINDATA_READ_DB_PASSWORD=<reader-password>

# ifund: collector/migration account (IFUND_DB_*) and read-only :8003 account (IFUND_READ_DB_*).
IFUND_DB_HOST=mysql.internal
IFUND_DB_PORT=3306
IFUND_DB_NAME=ifund
IFUND_DB_USER=ifund_collector
IFUND_DB_PASSWORD=<collector-password>
IFUND_READ_DB_USER=ifund_reader
IFUND_READ_DB_PASSWORD=<reader-password>

# Gateway platform database; compose maps PLATFORM_DB_* to COMPAT_DB_* inside the gateway.
PLATFORM_DB_HOST=mysql.internal
PLATFORM_DB_PORT=3306
PLATFORM_DB_NAME=financial_open_platform
PLATFORM_DB_USER=financial_gateway
PLATFORM_DB_PASSWORD=<gateway-password>

FIN_DATA_TOKEN=<at-least-32-random-characters>
IFUND_SECRET_KEY=<at-least-32-random-characters>
CHART_SERVICE_TOKEN=<at-least-32-random-characters>
COMPAT_OPS_TOKEN=<at-least-32-random-characters>
COMPAT_IFUND_PAT=<dedicated-service-PAT-created-by-ifund-operator>
DATA_PLATFORM_CLIENT_SECRET=<same-secret-as-registered-in-myfund-issuer>
COMPAT_PUBLIC_ORIGIN=https://api.invstbot.ai
COMPAT_SSO_ORIGIN=https://invstbot.ai
COMPAT_SSO_API_ORIGIN=http://myfund.internal:8010
PORTAL_BIND_PORT=8020
# Parent directory mode 0700; files mode 0444 so non-root container UIDs can read bind secrets.
# OPS_TOKEN_FILE must contain exactly COMPAT_OPS_TOKEN; TUSHARE_TOKEN_FILE only the 40-80 hex token.
OPS_TOKEN_FILE=/etc/financial-data/secrets/ops_token
TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
# Use verified exact benchmark expressions only; an empty object {} means no configured benchmark role.
FUND_BENCHMARK_ROLES_FILE=/etc/financial-data/fund-benchmark-roles.json

# Aggregate ceiling shared by both collectors; configure within provider authorization.
TUSHARE_REQUESTS_PER_MINUTE=100
```

`deploy.py preflight`（`read_env()` + `docker compose config`）的校验规则：

| 规则 | 涉及变量 |
|---|---|
| 文件必须是 0600（组和其他用户无任何权限），每行 `KEY=value`，值不做展开 | 整个文件 |
| 30 项必填且非空：`RELEASE_VERSION`、`IFUND_SOURCE_DIR`、`FINDATA_DB_HOST/NAME/USER/PASSWORD`、`FINDATA_READ_DB_USER/PASSWORD`、`IFUND_DB_HOST/NAME/USER/PASSWORD`、`IFUND_READ_DB_USER/PASSWORD`、`PLATFORM_DB_HOST/NAME/USER/PASSWORD`、`FIN_DATA_TOKEN`、`IFUND_SECRET_KEY`、`DATA_PLATFORM_CLIENT_SECRET`、`COMPAT_OPS_TOKEN`、`CHART_SERVICE_TOKEN`、`COMPAT_IFUND_PAT`、`COMPAT_PUBLIC_ORIGIN`、`COMPAT_SSO_ORIGIN`、`COMPAT_SSO_API_ORIGIN`、`OPS_TOKEN_FILE`、`TUSHARE_TOKEN_FILE`、`FUND_BENCHMARK_ROLES_FILE` | 见左 |
| 可选（有缺省值）：`FINDATA_DB_PORT` / `IFUND_DB_PORT` / `PLATFORM_DB_PORT`（3306）、`PORTAL_BIND_PORT`（8020）、`TUSHARE_REQUESTS_PER_MINUTE`（100） | 见左 |
| 只允许 `[a-zA-Z0-9_.-]{1,80}`，作为不可变镜像标签 | `RELEASE_VERSION` |
| 至少 32 个字符且不含 `<`（模板占位符必须替换） | `FIN_DATA_TOKEN`、`IFUND_SECRET_KEY`、`DATA_PLATFORM_CLIENT_SECRET`、`COMPAT_OPS_TOKEN`、`CHART_SERVICE_TOKEN` |
| 只写源（scheme + host[:port]），不带路径、查询串或凭据；前两个在非回环地址上必须是 HTTPS | `COMPAT_PUBLIC_ORIGIN`、`COMPAT_SSO_ORIGIN`、`COMPAT_SSO_API_ORIGIN` |
| 绝对路径、文件已存在且不超过 100 KB；前两个的父目录不能对其他用户开放 | `OPS_TOKEN_FILE`、`TUSHARE_TOKEN_FILE`、`FUND_BENCHMARK_ROLES_FILE` |
| 文件内容（去掉首尾空白）必须等于 `COMPAT_OPS_TOKEN` | `OPS_TOKEN_FILE` |
| 只含 40–80 位十六进制 token | `TUSHARE_TOKEN_FILE` |
| JSON 对象或数组（初期可用 `{}`） | `FUND_BENCHMARK_ROLES_FILE` |
| 目录下必须有 `Dockerfile.open-data`，因此要先完成 §4.2 的 ifund clone | `IFUND_SOURCE_DIR` |
| 首次构建/迁移时可先填 `bootstrap-not-for-runtime`，§4.3 签发真实 PAT 后替换，替换前不要启动 gateway | `COMPAT_IFUND_PAT` |

`preflight` 不验证数据库连通、密码或供应商授权；这些在迁移和 §6 探针时检查。

### 3.2 方式 B：`services/fin_data/.env`（`:8000` 主服务及其 APScheduler 子进程）

`deploy.sh start` 与 `deploy.sh systemd-install` 生成的 unit（`EnvironmentFile=-.../services/fin_data/.env`）都读这个文件；`core/db_config.py` 也会补读其中未在进程环境里出现的键。

```dotenv
DB_TYPE=mysql
DB_HOST=mysql.internal
DB_PORT=3306
DB_NAME=fin-data
DB_USER=fin_data_collector
DB_PASSWORD=<collector-password>
DB_CHARSET=utf8mb4
FIN_DATA_ALLOW_PROD_DB_NAME=1

FIN_DATA_HOST=127.0.0.1
FIN_DATA_PORT=8000
FIN_DATA_ADMIN_PASSWORD=<at-least-32-random-characters>

FIN_DATA_TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
FIN_DATA_TUSHARE_LIMITER_STATE=/var/lib/financial-data/tushare-global-rate.json
FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN=100

IFUND_DB_BACKEND=mysql
IFUND_DB_HOST=mysql.internal
IFUND_DB_PORT=3306
IFUND_DB_NAME=ifund
IFUND_DB_USER=ifund_collector
IFUND_DB_PASSWORD=<collector-password>
IFUND_BACKEND_DIR=/opt/ifund/backend

PLATFORM_DB_HOST=mysql.internal
PLATFORM_DB_PORT=3306
PLATFORM_DB_NAME=financial_open_platform
PLATFORM_DB_USER=financial_gateway
PLATFORM_DB_PASSWORD=<gateway-password>
```

- `FIN_DATA_ALLOW_PROD_DB_NAME=1`：库名为 `fin-data` 且主机非回环时，缺这一项进程会在 import 期拒绝启动。
- `:8000` **不读** `FIN_DATA_TOKEN`。它的访问令牌在 `FIN_DATA_TOKEN_FILE`（缺省为运行用户的 `~/.fin-data/token`，不存在时首次启动自动生成）。不要在本文件写 `FIN_DATA_TOKEN`：`deploy.sh` 的健康检查会优先拿它访问 `:8000`。
- `FIN_DATA_ADMIN_PASSWORD`：`/api/v1/cron/*` 管理接口的 `X-Admin-Password`；未配置时这些接口返回 503。
- `IFUND_DB_*` 是 **fin-data 侧**访问 ifund 库的变量，供 `ifund_base_sync` / `ifund_extended_products`（`scripts/run_ifund_open_sync.py`）与基金市场构建（`core/ifund_db.py`）使用：
  - `core/ifund_db.py` 依次读 `IFUND_DB_URI` → `IFUND_DB_BACKEND`（缺省 `mysql`）→ `IFUND_DB_HOST/PORT/USER/PASSWORD/NAME`，**不读 `DB_BACKEND`**；`IFUND_DB_USER` / `IFUND_DB_PASSWORD` 留空时会退回 fin-data 的 `DB_USER` / `DB_PASSWORD`，连错账号。
  - `run_ifund_open_sync.py` 先合并 `/etc/financial-data/ifund.env`、`$IFUND_BACKEND_DIR/.env`，再以进程环境覆盖；后端类型按 `IFUND_DB_BACKEND` → `DB_BACKEND` → `DB_TYPE` 取第一个非空值。它要改写 ifund 水位表，所以用 `ifund_collector`。
  - `IFUND_BACKEND_DIR` 指向 §4.2 的 `/opt/ifund/backend`；未设置时脚本按 `/root/workspace/ifund/backend` → `/opt/ifund/backend` → `/home/ubuntu/ifund/backend` 猜测。
- `PLATFORM_DB_*` 供 APScheduler 任务 `compat_diagnostics_prune` 使用（§5.2）。这个任务在 `services/fin_data` 下执行 `../fin_data_compat/scripts/manage.py prune-diagnostics`，`:8000` 进程本身不读这些变量。各项取值规则：
  - 环境来源：子进程继承 `:8000` 的进程环境，其中已有本文件的 `DB_TYPE=mysql` 和 `DB_*`。`manage.py` 再补读 `services/fin_data_compat/.env`（§3.6，存在时），最后补读本文件。补读只填进程环境里没有的键。
  - 库名：取 `COMPAT_DB_NAME`，没有时取 `PLATFORM_DB_NAME`。两者都没有时，任务以退出码 2 失败（`configuration error`）。
  - 主机、端口、账号、密码：逐项按 `COMPAT_DB_*` → `PLATFORM_DB_*` → `DB_*` 取第一个非空值。如果最后落到 `DB_*`，任务会用 `fin_data_collector` 去连 fin-data 库所在的主机，没有网关库权限，readiness 检查不过，任务以退出码 1 失败（`prune-diagnostics refused`）。
  - 写 `PLATFORM_DB_*` 而不写 `COMPAT_DB_*`：本文件会进入 `:8000` 的进程环境，`COMPAT_DB_*` 一旦写在这里，会压过 §3.6 的同名配置；`PLATFORM_DB_*` 只在 §3.6 缺项时生效。同机已有 §3.6 时也保留这一组，两边的取值必须一致。
  - 账号用 `financial_gateway`（§2.2），它对 `request_outcomes` 有 `SELECT` 与 `DELETE` 权限。

### 3.3 方式 B：`/etc/financial-data/open-service.env`（`:8002` `open_service`）

```dotenv
DB_TYPE=mysql
DB_HOST=mysql.internal
DB_PORT=3306
DB_NAME=fin-data
DB_USER=fin_data_reader
DB_PASSWORD=<reader-password>
DB_CHARSET=utf8mb4
FIN_DATA_ALLOW_PROD_DB_NAME=1
FIN_DATA_TOKEN=<at-least-32-random-characters>
FIN_DATA_OPEN_MAX_INFLIGHT=4
```

- `DB_USER` 必须是只读的 `fin_data_reader`（方式 A 下即 `FINDATA_READ_DB_USER`，compose 用它覆盖 fin-data 容器的 `DB_USER`）。四个 `DB_*` 都要写全：缺的键会从 `services/fin_data/.env` 补读，变成读写账号。
- `FIN_DATA_TOKEN` 少于 32 个字符时 `create_app()` 直接报错。所有路径（包括 `/health`）都要带 `X-Fin-Data-Token`。网关的 `COMPAT_FINDATA_TOKEN` 和 ifund 的 `FIN_DATA_OPEN_TOKEN` 填同一个值。

### 3.4 方式 B：`/etc/financial-data/collection.env`（`financial-collection.service`）

```dotenv
DB_TYPE=mysql
DB_HOST=mysql.internal
DB_PORT=3306
DB_NAME=fin-data
DB_USER=fin_data_collector
DB_PASSWORD=<collector-password>
DB_CHARSET=utf8mb4
FIN_DATA_ALLOW_PROD_DB_NAME=1
OPEN_COLLECTION_PYTHON=/opt/ai-platform/services/fin_data/.venv/bin/python
FIN_DATA_TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
FIN_DATA_TUSHARE_LIMITER_STATE=/var/lib/financial-data/tushare-global-rate.json
FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN=100
```

- 与 compose 的 `findata-collector` 环境逐项对应。`OPEN_COLLECTION_PYTHON` 未设置且 `services/fin_data/.venv/bin/python`、`venv/bin/python` 都不存在时，采集器报 `configure OPEN_COLLECTION_PYTHON or a service virtualenv`。
- unit 以 `User=fin-data` 运行（`ProtectHome=true`、`ReadWritePaths=/var/lib/financial-data ...`），所以 Tushare token 与限流状态目录要对 `fin-data` 组可读写，见 §4.1。
- 状态快照写到 `/var/lib/financial-data/collection-status.json`（unit 的 `--snapshot`），§3.6 的 `COMPAT_RUNTIME_STATUS_FILE` 必须指向它。

### 3.5 方式 B：ifund 仓库进程（`:8003` 与 ifund-collector）

以下变量由**独立 ifund 仓库**读取，名字与 compose 的 `x-ifund-env` 相同，本仓库无法逐项核对。`DB_BACKEND` 是 ifund 仓库自己的开关，与 §3.2 中 fin-data 侧的 `IFUND_DB_BACKEND` 是两回事，两处都要写。

`/etc/financial-data/ifund.env`（ifund-collector 与 `:8003` 共用）：

```dotenv
DB_BACKEND=mysql
IFUND_DB_HOST=mysql.internal
IFUND_DB_PORT=3306
IFUND_DB_NAME=ifund
IFUND_DB_USER=ifund_collector
IFUND_DB_PASSWORD=<collector-password>
SECRET_KEY=<at-least-32-random-characters>
IFUND_AUTO_MIGRATE=0
TUSHARE_ENDPOINT=https://api.tushare.pro
TUSHARE_TOKEN_FILE=/etc/financial-data/secrets/tushare_token
FIN_DATA_OPEN_BASE_URL=http://127.0.0.1:8002/api/open-data/v1
FIN_DATA_OPEN_TOKEN=<same-as-FIN_DATA_TOKEN-in-open-service.env>
FIN_DATA_TUSHARE_LIMITER_STATE=/var/lib/financial-data/tushare-global-rate.json
FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN=100
IFUND_OPEN_BENCHMARK_ROLES_FILE=/etc/financial-data/fund-benchmark-roles.json
IFUND_OPEN_REPORT_CACHE_DIR=/var/lib/financial-data/ifund-report-cache
OPEN_COLLECTION_PYTHON=/opt/ifund/backend/venv/bin/python
```

`/etc/financial-data/ifund-read.env`（只给 `:8003`，作为第二个 `EnvironmentFile` 覆盖账号，等价于 compose 中 ifund 容器的 `IFUND_READ_DB_*` 覆盖）：

```dotenv
IFUND_DB_USER=ifund_reader
IFUND_DB_PASSWORD=<reader-password>
```

### 3.6 方式 B：`services/fin_data_compat/.env`（`:8020` 网关与 `manage.py`）

```dotenv
COMPAT_DB_ENGINE=mysql
COMPAT_DB_HOST=mysql.internal
COMPAT_DB_PORT=3306
COMPAT_DB_NAME=financial_open_platform
COMPAT_DB_USER=financial_gateway
COMPAT_DB_PASSWORD=<gateway-password>
COMPAT_AUTO_MIGRATE=0

COMPAT_PUBLIC_ORIGIN=https://api.invstbot.ai
COMPAT_SSO_ORIGIN=https://invstbot.ai
COMPAT_SSO_API_ORIGIN=http://127.0.0.1:8010
DATA_PLATFORM_CLIENT_ID=api-docs
DATA_PLATFORM_CLIENT_SECRET=<same-secret-as-registered-in-myfund-issuer>

COMPAT_FINDATA_URL=http://127.0.0.1:8002
COMPAT_FINDATA_TOKEN=<same-as-FIN_DATA_TOKEN-in-open-service.env>
COMPAT_IFUND_URL=http://127.0.0.1:8003
COMPAT_IFUND_PAT=<ifd-service-PAT-from-section-4.3>
COMPAT_CHART_URL=http://127.0.0.1:8021
COMPAT_CHART_TOKEN=<same-as-CHART_SERVICE_TOKEN-in-chart.env>
COMPAT_OPS_TOKEN=<at-least-32-random-characters>

COMPAT_RUNTIME_STATUS_FILE=/var/lib/financial-data/collection-status.json,/var/lib/financial-data/ifund-collection-status.json
COMPAT_WEB_DIST=/opt/ai-platform/apps/fin-data-api-web/dist
```

- `uvicorn compat.main:app` **不会**自己加载这个文件，必须由 systemd `EnvironmentFile=` 注入（§4.4）；`scripts/manage.py` 会自行读取它（缺的键再从 `services/fin_data/.env` 补）。
- `COMPAT_DB_ENGINE=mysql` 与 `COMPAT_DB_NAME` 都必须显式写出（§2.1 第 3 点），缺任一项网关直接拒绝启动。`manage.py` 的回退规则见 §3.2 中 `PLATFORM_DB_*` 一条。
- `COMPAT_FINDATA_URL` 缺省是 `:8000`，必须改成 `:8002`。
- `DATA_PLATFORM_CLIENT_SECRET`、`COMPAT_OPS_TOKEN` 少于 32 个字符时网关拒绝启动；`COMPAT_PUBLIC_ORIGIN` 在非回环地址上必须是 HTTPS。
- `COMPAT_RUNTIME_STATUS_FILE`：第一个路径对应 `financial-collection.service` 的 `--snapshot`，第二个必须与 ifund-collector 的 `--snapshot` 参数一致。任一文件超过 180 秒未更新，网关判 `worker_status=offline`。网关运行用户要能读这两个文件（加入 `fin-data` 组）。
- `COMPAT_WEB_DIST` 只用于方式 B；方式 A 的门户已打进 gateway 镜像。可选 `COMPAT_CORS_ORIGINS`（逗号分隔，缺省为门户源 + SSO 源）。

`/etc/financial-data/chart.env`（`:8021`，令牌不放进命令行参数）：

```dotenv
CHART_SERVICE_TOKEN=<at-least-32-random-characters>
```

### 3.7 两套变量名对照

| `platform.env`（方式 A） | compose 中进入哪个容器、成为什么变量 | 方式 B 写在哪里 |
|---|---|---|
| `FINDATA_DB_HOST` / `FINDATA_DB_PORT` / `FINDATA_DB_NAME` | fin-data、findata-collector、findata-migrate：`DB_HOST` / `DB_PORT` / `DB_NAME`（另固定 `DB_TYPE=mysql`、`FIN_DATA_ALLOW_PROD_DB_NAME=1`） | §3.2、§3.3、§3.4 的 `DB_HOST` / `DB_PORT` / `DB_NAME` |
| `FINDATA_DB_USER` / `FINDATA_DB_PASSWORD` | findata-collector、findata-migrate：`DB_USER` / `DB_PASSWORD` | §3.2、§3.4 的 `DB_USER` / `DB_PASSWORD` |
| `FINDATA_READ_DB_USER` / `FINDATA_READ_DB_PASSWORD` | fin-data（`:8002`）：覆盖 `DB_USER` / `DB_PASSWORD` | §3.3 的 `DB_USER` / `DB_PASSWORD` |
| `IFUND_DB_HOST/PORT/NAME/USER/PASSWORD` | ifund-collector、ifund-migrate：同名 `IFUND_DB_*`（另固定 `DB_BACKEND=mysql`、`IFUND_AUTO_MIGRATE=0`） | §3.5 `ifund.env`；fin-data 侧另见 §3.2 的 `IFUND_DB_*` + `IFUND_DB_BACKEND` |
| `IFUND_READ_DB_USER` / `IFUND_READ_DB_PASSWORD` | ifund（`:8003`）：覆盖 `IFUND_DB_USER` / `IFUND_DB_PASSWORD` | §3.5 `ifund-read.env` |
| `PLATFORM_DB_HOST/PORT/NAME/USER/PASSWORD` | gateway、gateway-migrate：`COMPAT_DB_HOST/PORT/NAME/USER/PASSWORD`（另固定 `COMPAT_DB_ENGINE=mysql`、`COMPAT_AUTO_MIGRATE=0`） | §3.6 的 `COMPAT_DB_*` |
| `FIN_DATA_TOKEN` | fin-data：`FIN_DATA_TOKEN`；gateway：`COMPAT_FINDATA_TOKEN`；ifund：`FIN_DATA_OPEN_TOKEN` | §3.3 `FIN_DATA_TOKEN` = §3.6 `COMPAT_FINDATA_TOKEN` = §3.5 `FIN_DATA_OPEN_TOKEN` |
| `IFUND_SECRET_KEY` | ifund：`SECRET_KEY` | §3.5 `SECRET_KEY` |
| `CHART_SERVICE_TOKEN` | chart：`CHART_SERVICE_TOKEN`；gateway：`COMPAT_CHART_TOKEN` | `chart.env` = §3.6 `COMPAT_CHART_TOKEN` |
| `COMPAT_OPS_TOKEN` | gateway：同名 | §3.6 同名 |
| `OPS_TOKEN_FILE` | secret `ops_token`，供 prometheus / alertmanager / operations-alert-receiver | 方式 B 不部署这组监控，无对应项 |
| `COMPAT_IFUND_PAT`、`DATA_PLATFORM_CLIENT_SECRET`、`COMPAT_PUBLIC_ORIGIN`、`COMPAT_SSO_ORIGIN`、`COMPAT_SSO_API_ORIGIN` | gateway：同名（`DATA_PLATFORM_CLIENT_ID=api-docs` 固定） | §3.6 同名 |
| `TUSHARE_TOKEN_FILE` | secret `tushare_token`，容器内为 `/run/secrets/tushare_token`（`TUSHARE_TOKEN_FILE`、`FIN_DATA_TUSHARE_TOKEN_FILE`） | §3.2、§3.4、§3.5 直接写主机路径 |
| `FUND_BENCHMARK_ROLES_FILE` | ifund-collector：挂载为 `/etc/open-data/fund-benchmark-roles.json`（`IFUND_OPEN_BENCHMARK_ROLES_FILE`） | §3.5 `IFUND_OPEN_BENCHMARK_ROLES_FILE` |
| `TUSHARE_REQUESTS_PER_MINUTE` | 各 collector：`FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN` | §3.2、§3.4、§3.5 `FIN_DATA_TUSHARE_GLOBAL_RATE_PER_MIN` |
| `RELEASE_VERSION` / `IFUND_SOURCE_DIR` / `PORTAL_BIND_PORT` | 镜像标签 / ifund 镜像构建上下文 / edge 的主机端口 | 方式 B 无对应项；ifund 源码位置见 §3.2 `IFUND_BACKEND_DIR` |
| —（compose 固定为 `/runtime/findata.json,/runtime/ifund.json`） | gateway：`COMPAT_RUNTIME_STATUS_FILE` | §3.6 `COMPAT_RUNTIME_STATUS_FILE` |

---

## 4. 源码准备、Schema 迁移与服务启动

方式 A 的完整顺序是 `DEPLOYMENT.md` §3 → §5 → §7 → §8 → §9 → §10（目录与固定版本 → 私有配置 → 预检构建 → 迁移 → PAT → 启动）。下面 §4.1、§4.3、§4.4 写方式 B；§4.2 两种方式都要做。

### 4.1 目录与平台源码（方式 B）

```bash
sudo -i
umask 077
getent passwd fin-data >/dev/null || \
  useradd --system --home-dir /var/lib/financial-data --shell /usr/sbin/nologin fin-data
install -d -m 0755 /opt
install -d -m 0710 -g fin-data /etc/financial-data
install -d -m 0750 -g fin-data /etc/financial-data/secrets
install -d -m 0750 -o fin-data -g fin-data /var/lib/financial-data

git clone git@github.com:benking007/ai-agent-platform.git /opt/ai-platform
git -C /opt/ai-platform checkout --detach <PLATFORM_COMMIT>
```

方式 B 的部分进程以非 root 运行（采集器为 `fin-data`），所以 `/etc/financial-data` 用 `0710 root:fin-data`（只允许进入，不能列目录），secrets 父目录用 `0750 root:fin-data`，`tushare_token` 与 `fund-benchmark-roles.json` 写成 `0440 root:fin-data`；各 `*.env` 由 systemd 以 root 读取，保持 `0600 root`。其他用户对这些路径没有任何权限。Tushare token 的写入方法同 `DEPLOYMENT.md` §5.3，把最后的 `p.chmod(0o444)` 换成 `os.chown(p, 0, grp.getgrnam('fin-data').gr_gid); p.chmod(0o440)`（脚本开头补 `import grp, os`）。

各服务的依赖：

```bash
cd /opt/ai-platform/services/fin_data && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cd /opt/ai-platform/services/fin_data_compat && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cd /opt/ai-platform/services/fin_data_chart && npm ci --omit=dev
```

不要用 `bash deploy.sh install` 装 fin-data：它最后的 `init-db` 步骤检查 SQLite 文件 `data/fin_data.db`，MySQL 部署下必然报“数据库创建失败”并以非 0 退出。

### 4.2 iFund 源码与版本固定（两种方式都需要）

```bash
git clone git@github.com:benking007/ifund.git /opt/ifund
git -C /opt/ifund checkout --detach <IFUND_COMMIT>
test -f /opt/ifund/Dockerfile.open-data                          # 方式 A：deploy.py 校验 IFUND_SOURCE_DIR
test -f /opt/ifund/backend/app/open_data/product_worker.py       # 方式 B：迁移、PAT、run_ifund_open_sync.py 需要
```

- `<PLATFORM_COMMIT>` 与 `<IFUND_COMMIT>` 必须成对选择，当前已验收组合见 `DEPLOYMENT.md` 开头的表格；升级时两个仓库一起换，不能只换一边。
- 方式 B 还需按 ifund 仓库自身说明在 `/opt/ifund/backend` 建虚拟环境。`run_ifund_open_sync.py` 依次查找 `venv/bin/python3.12`、`venv/bin/python3`、`.venv/bin/python3`，都没有时退回当前解释器（通常缺依赖）。

### 4.3 显式 Schema 迁移与 PAT（方式 B）

先定义一个按字面值加载环境文件再执行命令的函数（与 `deploy.py` 一样不经 shell 展开，密码里的 `$` 原样保留）：

```bash
run_with_env() {
  python3 - "$@" <<'PY'
import os, sys
from pathlib import Path
env = dict(os.environ)
for raw in Path(sys.argv[1]).read_text().splitlines():
    line = raw.strip()
    if not line or line.startswith('#') or '=' not in line:
        continue
    key, _, value = line.partition('=')
    value = value.strip()
    if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
        value = value[1:-1]
    env[key.strip()] = value
os.execvpe(sys.argv[2], sys.argv[2:], env)
PY
}
```

复制三份迁移配置，只把账号换成 §2.2 的迁移账号：

```bash
install -m 0600 /opt/ai-platform/services/fin_data/.env        /etc/financial-data/fin-data-migrate.env  # 改 DB_USER / DB_PASSWORD
install -m 0600 /etc/financial-data/ifund.env                    /etc/financial-data/ifund-migrate.env     # 改 IFUND_DB_USER / IFUND_DB_PASSWORD
install -m 0600 /opt/ai-platform/services/fin_data_compat/.env   /etc/financial-data/gateway-migrate.env   # 改 COMPAT_DB_USER / COMPAT_DB_PASSWORD
```

按顺序执行：

```bash
# 1. fin-data 权威基础表与开放平台专属表（schema_version=6）
cd /opt/ai-platform/services/fin_data
run_with_env /etc/financial-data/fin-data-migrate.env env PYTHONPATH=. \
  .venv/bin/python scripts/migrate_open_platform.py --base-schema

# 2. iFund 基础表、14 张 open_fund_* 产品表及触发器守卫（与 compose ifund-migrate 服务的命令相同）
cd /opt/ifund/backend
run_with_env /etc/financial-data/ifund-migrate.env env PYTHONPATH=. \
  venv/bin/python -m app.open_data.product_worker migrate --base-schema

# 3. 签发 iFund 网关专用服务 PAT（仅首次）。--output 指向当前用户可写的临时目录，
#    再用 install 以 0600 放进 0750 的 secrets 目录；输出文件必须事先不存在。
PAT_DIR=$(mktemp -d)
run_with_env /etc/financial-data/ifund-migrate.env env PYTHONPATH=. \
  venv/bin/python -m app.open_data.service_pat create \
  --create-service-user svc-data-platform --name gateway-source \
  --output "$PAT_DIR/ifund-service.pat"
install -m 0600 -o root -g root "$PAT_DIR/ifund-service.pat" /etc/financial-data/secrets/ifund-service.pat
rm -f "$PAT_DIR/ifund-service.pat" && rmdir "$PAT_DIR"

# 4. fin_data_compat 网关库（users, api_keys, key_policies, principal_policies, api_requests, request_outcomes 等）
cd /opt/ai-platform/services/fin_data_compat
run_with_env /etc/financial-data/gateway-migrate.env env PYTHONPATH=. \
  .venv/bin/python scripts/manage.py migrate

# 5. 构建前端门户静态资源
cd /opt/ai-platform/apps/fin-data-api-web
npm ci && npm run build
```

- 第 3 步的 `service_pat` 参数属 ifund 仓库；stdout 不含完整 PAT，记录输出中的 `user_id` / `token_id` 以便轮换。服务用户已存在时改用 `--user-id N`，不要重复创建同名用户。
- 迁移完成后由 DBA 执行 §2.2 第 5 条 `ifund_reader` 列权限。
- 把 PAT 写入网关配置，不经过终端输出：

```bash
python3 - <<'PY'
from pathlib import Path
env = Path('/opt/ai-platform/services/fin_data_compat/.env')
token = Path('/etc/financial-data/secrets/ifund-service.pat').read_text().strip()
if not token.startswith('ifd_'):
    raise SystemExit('PAT文件无效')
lines = env.read_text().splitlines()
if sum(line.startswith('COMPAT_IFUND_PAT=') for line in lines) != 1:
    raise SystemExit('需要恰好一条COMPAT_IFUND_PAT配置')
env.write_text('\n'.join('COMPAT_IFUND_PAT=' + token if line.startswith('COMPAT_IFUND_PAT=') else line
                         for line in lines) + '\n')
env.chmod(0o600)
print('网关配置已更新PAT')
PY
```

方式 A 的 PAT 在容器内签发，见 `DEPLOYMENT.md` §9（同样先写容器内 `/tmp`，再 `docker cp` 并 `chmod 0600`）。

### 4.4 启动方式

- **方式 A：Docker Compose**（`DEPLOYMENT.md` §7–§10）：
  ```bash
  cd /opt/ai-platform/services/fin_data_runtime
  python3 scripts/deploy.py preflight --env-file /etc/financial-data/platform.env
  python3 scripts/deploy.py build     --env-file /etc/financial-data/platform.env
  python3 scripts/deploy.py migrate   --env-file /etc/financial-data/migrate.env   # platform.env 的副本，三组 *_DB_USER 换成迁移账号
  # DEPLOYMENT.md §9 签发 PAT 并写回 platform.env；§10.1 有限基础预热
  python3 scripts/deploy.py start     --env-file /etc/financial-data/platform.env
  python3 scripts/deploy.py verify    --env-file /etc/financial-data/platform.env
  ```
- **方式 B：systemd / 进程级**：
  1. `:8000` 主服务：`cd /opt/ai-platform/services/fin_data && bash deploy.sh systemd-install`（或 `bash deploy.sh restart`）。进程启动时初始化 `cron_tasks` 并启动内置 APScheduler（§5.1）。
  2. `:8002` 开放只读源：
     ```ini
     [Service]
     User=fin-data
     WorkingDirectory=/opt/ai-platform/services/fin_data
     EnvironmentFile=/etc/financial-data/open-service.env
     Environment=PYTHONPATH=/opt/ai-platform/services/fin_data
     ExecStart=/opt/ai-platform/services/fin_data/.venv/bin/uvicorn open_service:create_app --factory --host 127.0.0.1 --port 8002
     ```
  3. `:8003` iFund 只读源（ifund 仓库）：`EnvironmentFile=/etc/financial-data/ifund.env` 与 `EnvironmentFile=/etc/financial-data/ifund-read.env`（顺序不可颠倒），`ExecStart=... waitress-serve --host=127.0.0.1 --port=8003 --call open_data_service:create_app`。
  4. `:8021` 图表服务：`WorkingDirectory=/opt/ai-platform/services/fin_data_chart`、`EnvironmentFile=/etc/financial-data/chart.env`、`ExecStart=/usr/bin/node server.mjs`（缺省监听 `127.0.0.1:8021`；必须在该目录下启动，`render.mjs` 与 `node_modules` 按相对路径加载）。
  5. `:8020` 兼容网关：`WorkingDirectory=/opt/ai-platform/services/fin_data_compat`、`EnvironmentFile=/opt/ai-platform/services/fin_data_compat/.env`、`SupplementaryGroups=fin-data`、`ExecStart=/opt/ai-platform/services/fin_data_compat/.venv/bin/uvicorn compat.main:app --host 127.0.0.1 --port 8020`。
  6. 常驻采集器：`install -m 0644 /opt/ai-platform/services/fin_data_runtime/deploy/financial-collection.service /etc/systemd/system/`，配好 §3.4 的 `collection.env` 后 `systemctl enable --now financial-collection`；ifund-collector 由 ifund 仓库提供，`--snapshot` 写到 `/var/lib/financial-data/ifund-collection-status.json`。不要与 Compose 的两个 collector 同时运行。

---

## 5. 定时任务归属与全量清单

### 5.1 归属原则

| 机制 | 负责什么 | 配置 |
|---|---|---|
| **APScheduler**（`:8000` 进程内） | **全部定时任务的唯一归属**。时区固定 `Asia/Shanghai`，不受主机时区影响；星期字段 `0`=周一，`0-4`=周一至周五 | `services/fin_data/cron/cron_store.py`：`BUILTIN_CRON_TASKS`（何时跑）+ `SOURCE_COMMANDS`（跑什么，cwd 为 `services/fin_data`）；运行时状态在 `fin-data` 库 `cron_tasks` / `cron_logs` |
| **版本化同步**（同在 APScheduler 内） | `ops_sync_definitions` 中 `activation_state='active' AND enabled=1 AND is_current=1` 的定义 | `services/fin_data/jobs/sync_definitions.py`；seed 新定义一律为 `registered`、`enabled=0`，代码中没有自动激活路径（§5.2 末尾） |
| **持久采集器**（findata-collector / ifund-collector） | 非定时：按 manifest 的 `interval`、依赖和租约持续推进逐代码/逐日期的范围（`{symbol}`、`{start}`、`{end}` 等由 universe 展开） | §1 列出的 11 个 fin-data manifest 与 ifund 的 `collection-plan.json` |
| **系统 crontab** | **只放不在 APScheduler 里的条目**（§5.3） | `services/fin_data/cron/fin_data_crontab.txt` |

方式 A 的 Compose 不包含 `:8000` 主服务，只提供两个持久采集器；§5.2 的定时任务仍由按原流程部署的 `:8000` 进程执行。持久采集器与 APScheduler 都覆盖的范围（例如实时日行情）要按 `DEPLOYMENT.md` §10.2 核对归属，同一采集只保留一处。

**内置任务的 seed 语义**：`:8000` 每次启动执行 `init_cron_tables()`，只插入 `cron_tasks` 中缺失的内置任务；已有任务的 `enabled` 永远不被启动改写，`cron_expr` 仅在运维没有改过时随版本升级。停用或改点用管理接口，重启后保持：

```bash
ADMIN=$(sed -n 's/^FIN_DATA_ADMIN_PASSWORD=//p' /opt/ai-platform/services/fin_data/.env)
curl -sS -H "X-Admin-Password: $ADMIN" http://127.0.0.1:8000/api/v1/cron/tasks \
  | jq '.tasks[] | {id, source_id, cron_expr, enabled}'
curl -sS -X PATCH -H "X-Admin-Password: $ADMIN" -H 'Content-Type: application/json' \
  --data '{"enabled": 0}' http://127.0.0.1:8000/api/v1/cron/tasks/<TASK_ID>
unset ADMIN
```

（`:8000` 对不带 `X-Forwarded-*` 头的回环请求默认免 token；设置了 `FIN_DATA_ALLOW_LOCALHOST_BYPASS=0` 时另加 `-H "X-Fin-Data-Token: $(cat ~/.fin-data/token)"`，令牌文件以 `:8000` 运行用户为准。）

### 5.2 APScheduler 内置任务清单（北京时间）

下表 `cron_expr` 列是 `cron_store.py` 中的原值，**APScheduler 语义（0=周一）**，不要直接抄进系统 crontab。“实际执行命令”列即 `SOURCE_COMMANDS` 中的命令，`python3` 代表 `:8000` 所用解释器。表中未覆盖的部分由持久采集器负责（第 5 列注明），手工补跑命令见 §5.4。

| 组别 | `source_id` | `cron_expr` | 实际执行命令（cwd=`services/fin_data`） | 覆盖范围 / 由谁补全其余部分 |
|---|---|---|---|---|
| **1. 盘中实时** | `rt_a_stock_feed` | `*/2 9-11,13-15 * * 0-4` | `python3 scripts/open_market_runtime.py rt-feed --kind a` | `open_market_snapshot`(`rt_stock`)；`api-029, 030, 032, 129` |
| | `rt_index_feed` | `*/2 9-11,13-15 * * 0-4` | `python3 scripts/open_market_runtime.py rt-feed --kind index` | `rt_index`；`api-147` |
| | `rt_industry_feed` | `*/2 9-11,13-15 * * 0-4` | `python3 scripts/open_market_runtime.py rt-feed --kind industry` | `rt_industry`；`api-030, 123, 126, 129` |
| | `rt_cls_concept_feed` | `*/3 9-11,13-15 * * 0-4` | `python3 scripts/open_market_runtime.py cls --kind plate --scope CLS80006` | 只刷新固定概念 `CLS80006`；全部概念由采集器 `market-cls-plate`（`cls-universe` 展开）负责；`api-124, 127, 130` |
| | `rt_stock_moneyflow` | `*/2 9-11,13-15 * * 0-4` | `python3 -m open_products.stock_signals_worker flow-market` | `open_stock_flow_generation/snapshot`；`api-031` |
| | `rt_sz_etf_iopv` | `*/1 9-11,13-15 * * 0-4` | `python3 -m open_products.etf_realtime_worker` | `rt_etf_iopv_snapshot`、`open_etf_realtime_*`；`api-226` |
| **2. 日终行情** | `a_stock_basic` | `10 16 * * 0-4` | `python3 crawl/crawl_a_stock_basic.py --refresh-statuses` | A 股主档 L/D/P 状态 |
| | `hk_basic` | `20 16 * * *` | `python3 crawl/crawl_hk_basic.py` | 港股主档 |
| | `etf_daily` | `35 16 * * 0-4` | `python3 crawl/crawl_etf.py` | ETF 主档与日线 |
| | `a_share_market_snapshot` | `30 16 * * 0-4` | `python3 crawl/crawl_a_share.py --stage close --force` | `market_daily_kline`、`market_adj_factor`、`market_daily_basic` + 轻量水位 |
| | `eod_market_cross_section` | `50 16 * * 0-4` | `python3 -c ...`：取不晚于当日的最新 `market_daily_kline.trade_date`，调用 `core.open_market_products.market_day(d)` | 涨跌分布日终截面；`market_daily` / `market_limits` / `market_moneyflow` 逐日快照由采集器 `open-market-runtime.json` 负责；`api-006, 018, 019, 026, 089, 141` |
| | `eod_daily_screens` | `10 17 * * 0-4` | `python3 -c ...` → `scripts/open_market_runtime.py screen --date <最新交易日>` | `screen_trend/pattern/volume`；`api-086, 087, 088` |
| | `block_trade_daily` | `40 17 * * 0-4` | `python3 crawl/crawl_block_trade.py` | `flow_block_trade`；两融/龙虎榜快照（`market_margin`、`stock_top`、`stock_block`）由采集器负责；`api-027, 028, 100, 101, 102` |
| | `eod_cb_and_tail_daily` | `15 18 * * 0-4` | `python3 -c ...` → `python3 -m open_products.tail_worker valuation-latest --end <昨天>` | 只刷新公开估值；`cb-master` / `cb-coupons` / `cb-ratings` / `cb-daily` 由采集器 `tail_runtime_jobs.json` 按转债代码展开 |
| | `hsgt_daily` | `20 8 * * 0-4` | `python3 crawl/crawl_hsgt.py` | 次一工作日 08:20 拉上一港股交易日南向资金（`flow_hsgt_flow`） |
| | `us_sparse_fina_daily` | `15 7 * * *` | `python3 crawl/crawl_detail_gap_refresh.py --job us` | 美股稀疏财务预热 |
| **3. 财报与治理** | `fina_event_daily` | `25 17 * * 0-4` | `python3 crawl/crawl_fina_event.py` | `fina_dividend`、`fina_repurchase` 等；逐股 `events` / `market` 快照由采集器负责 |
| | `financial_statement_daily` | `10 18 * * 0-4` | `python3 crawl/crawl_financial_statement.py` | 三大表按公告日增量；`financial --kind ... --stock-code ...` 由采集器 `open-financial-runtime.json` 负责 |
| | `gov_margin_targets_esg` | `35 19 * * 0-4` | `python3 -m open_products.hk_margin_worker rates` | 只覆盖 `rates`（`api-103`）；`targets`（`api-104`）与 `esg`（`api-093`）由采集器 `hk-margin-runtime.json` / `stock-signals-runtime.json` 负责 |
| | `aspd_consensus_daily` | `30 19 * * 0-4` | `python3 crawl/crawl_aspd_consensus.py --limit 800` | `fundamental_consensus_estimate`（断点续跑）；行业聚合 `aggregate` 由采集器负责 |
| **4. 文本与产业链** | `text_news_rolling` | `*/5 * * * *` | `python3 -m open_products.text_catalog_worker news` | `open_text_news_batch`；`api-160, 161` |
| | `tushare_announcements_daily` | `30 17 * * *` | `python3 crawl/crawl_tushare_announcements.py --days 2` | `text_announcement`；`catalog` / `events` 由采集器负责 |
| | `aspd_research_daily` | `30 18 * * 0-4` | `python3 crawl/crawl_aspd_research.py --limit 800` | 研报列表；`research_worker collect / collect-pdf` 由采集器 `research_runtime_jobs.json` 负责 |
| | `text_chain_and_proposals` | `40 21 * * 0-4` | `python3 -c ...`：`chain_worker.universe()` 后逐个 `chain_worker.collect(announcement_id)`，再刷新 `open_chain_snapshot` 有效期 | 产业链图谱；转债预案（`tail_worker proposals`）与 `remaining_worker` 由采集器负责 |
| **5. 宏观** | `macro_economy_curves` | `30 7 * * *` | `python3 -c ...` → `python3 -m open_products.economy_runtime --kind yield-curve --start 2020-01-01 --end <今天>` | 只刷新收益率曲线；其余 `--kind` 由采集器 `economy_runtime_jobs.json` 负责 |
| | `fred_macro_daily` | `45 8 * * *` | `python3 crawl/crawl_fred_macro.py` | `flow_macro_indicator`；官方宏观/能源/期货（`remaining_worker`、`chain_worker lme`、`tail_worker weekly`）由采集器负责 |
| **6. iFund** | `ifund_base_sync` | `30 20 * * 0-4` | `python3 scripts/run_ifund_open_sync.py --kind base` | 找到 `$IFUND_BACKEND_DIR` 时调用 ifund `product_worker collect --kind base-master --ttl-seconds 86400 --end <今天>`，再刷新 `open_fund_base_watermark`；其余 `base-*` 由 ifund-collector 负责 |
| | `ifund_extended_products` | `0 21 * * 0-4` | `python3 scripts/run_ifund_open_sync.py --kind extended` | 同上，`--kind purchase-status-all`；其余扩展产品由 ifund-collector 按 `collection-plan.json` 负责 |
| **7. 清理** | `open_market_prune_daily` | `30 3 * * *` | `python3 scripts/open_market_runtime.py prune --max-age-hours 48 --keep-latest 1` | `open_market_snapshot`、`open_market_snapshot_meta`、`open_market_record` 过期快照 |
| | `compat_diagnostics_prune` | `45 3 * * *` | `python3 ../fin_data_compat/scripts/manage.py prune-diagnostics --days 30` | 删除 `financial_open_platform.request_outcomes` 中 `recorded_at` 超过 30 天的行；`request_metrics` 与计费账本保留。配置来自 `:8000` 进程环境（即 `services/fin_data/.env`），缺项再从 `services/fin_data_compat/.env` 补，见表后说明。手工执行可加 `--dry-run`，只统计不删除 |

**`compat_diagnostics_prune` 的配置前提**：这个任务由 `:8000` 的 APScheduler 在 `services/fin_data` 目录下调起，子进程继承 `:8000` 的进程环境，其中含 `DB_TYPE=mysql`，所以 `manage.py` 按 MySQL 处理。下面两种情况任务都会失败，调度记录里能看到对应的退出码。

| 情况 | 结果 |
|---|---|
| 进程环境与两份 `.env` 中既没有 `COMPAT_DB_NAME`，也没有 `PLATFORM_DB_NAME` | 退出码 2，`configuration error: COMPAT_DB_ENGINE=mysql requires COMPAT_DB_NAME (or PLATFORM_DB_NAME) ...` |
| 有库名，但账号、密码、主机回退到了 `DB_*`（即 `fin_data_collector` 和 fin-data 库所在主机） | 退出码 1，`prune-diagnostics refused: platform schema is not ready ...` |

处理方法：在 `services/fin_data/.env` 里写全 §3.2 的 `PLATFORM_DB_*`。方式 A 中网关在 Compose 内运行，`:8000` 所在主机通常没有 `services/fin_data_compat/.env`，这一组是唯一来源。上线后先在 `services/fin_data` 下手工执行下面的命令，输出的 `target` 应为 `engine=mysql host=<网关库主机>:3306 database=financial_open_platform table=request_outcomes`：

```bash
cd /opt/ai-platform/services/fin_data && run_with_env .env .venv/bin/python ../fin_data_compat/scripts/manage.py prune-diagnostics --days 30 --dry-run
```

**版本化同步中未激活的两条**（`ops_sync_definitions`，seed 后为 `activation_state='registered'`、`enabled=0`；仓库代码中没有任何把它们改成 `active` 的路径，因此默认**不会被调度**）：

| `definition_key` | `cron_expr`（APScheduler 语义） | 内容 | 现状 |
|---|---|---|---|
| `hk_daily` | `20 20 * * 0-4`（周一至周五 20:20） | `legacy_mirror_refresh`：`mirror_hk_daily` → `market_daily_kline`（港股日线） | 未激活；港股日线不会被定时刷新 |
| `us_daily` | `0 10 * * 1-5`（**周二至周六** 10:00，故意如此） | `us_daily_incremental`：`mirror_us_daily` → `market_daily_kline`（美股日线，覆盖率不足时每小时重试到 17:00） | 未激活；美股日线不会被定时刷新 |

是否启用由运维决定。启用方式与 `services/fin_data/docs/runbooks/us-product-master.md` §5 相同：先手工跑一轮确认，再执行下面的 SQL 并重启 `:8000`（启动日志出现 `active_sync_definitions=`）；回滚把两列改回 `registered` / `0` 后同样重启。

```sql
SELECT definition_key, cron_expr, activation_state, enabled, is_current
FROM ops_sync_definitions WHERE definition_key IN ('hk_daily', 'us_daily') AND is_current=1;

UPDATE ops_sync_definitions SET activation_state='active', enabled=1
WHERE definition_key='hk_daily' AND is_current=1;
```

### 5.3 系统 crontab：只放非调度器条目

- 系统 crontab 只承载**不在 `BUILTIN_CRON_TASKS` 中**的作业，例如黄金跟踪 Agent 脚本、ifund 仓库自己的净值/持仓同步脚本、MySQL 不可写时的 Yahoo SQLite 回退。凡是与 §5.2 某个内置任务执行同一命令的行都不能出现在 crontab 中，否则同一天会打两次上游。
- 文件顶部必须有：

  ```cron
  SHELL=/bin/bash
  CRON_TZ=Asia/Shanghai
  ENV_FILE=/opt/ai-platform/services/fin_data/.env
  FIN_DATA_DIR=/opt/ai-platform/services/fin_data
  ```

  条目用 `source $ENV_FILE`，`/bin/sh`（dash）下没有 `source`；缺 `CRON_TZ` 时钟点随主机时区偏移。仓库样例 `fin_data_crontab.txt` 里的 `/root/workspace/...` 路径要换成实际部署目录。
- crontab 是 vixie 语义：星期 `1-5` = 周一至周五，与 APScheduler 的 `0-4` 对应。安装前对照 `crontab -l` 与 §5.2，确认没有重复条目。

### 5.4 手工补跑与排障命令（参数已按各脚本 argparse 核对）

方式 B 在 `services/fin_data` 下以采集器账号执行（`run_with_env` 见 §4.3）：

```bash
fd() { (cd /opt/ai-platform/services/fin_data && \
  run_with_env /etc/financial-data/collection.env env PYTHONPATH=. .venv/bin/python "$@"); }
```

方式 A 下 `scripts/` 与 `open_products` 的命令用 `DEPLOYMENT.md` §7 的 `dc` 函数，把 `fd` 换成 `dc run --rm --no-deps findata-collector python`；`crawl/*.py` 与 `run_ifund_open_sync.py` 属 `:8000` 侧任务，在 `:8000` 所在主机用其 `.env` 执行（表中已注明）。日期一律 `YYYY-MM-DD`；股票代码为 `core_instruments.symbol` 形式（如 `600519.SH`）。

| 用途 | 命令 | 必填参数与取值 |
|---|---|---|
| 基础主档 | `fd scripts/open_base_runtime.py equity`（或 `etf` / `hk` / `indexes`） | 无 |
| 交易日历 | `fd scripts/open_base_runtime.py calendar --market SH --start 2026-11-01 --end 2026-11-30` | `--market {SH,SZ,BJ,HK}`、`--start`、`--end` |
| 申万行业 | `fd scripts/open_base_runtime.py industry --version SW2021` | `--version {SW2014,SW2021}` |
| 申万成分 | `fd scripts/open_base_runtime.py industry-members --index-code <申万三级指数代码>` | `--index-code` |
| 实时日行情 | `fd scripts/open_market_runtime.py rt-feed --kind a` | `--kind {a,index,industry}` |
| 财联社板块 | `fd scripts/open_market_runtime.py cls --kind plate --scope CLS80006` | `--kind {membership,plate}`、`--scope`（plate 为概念代码，可由 `cls-universe` 列出；membership 为股票代码） |
| 全市场日终快照 | `fd scripts/open_market_runtime.py market --dataset market_daily --subject '*' --start 2026-11-06 --end 2026-11-06` | `--dataset`（`market_daily` / `market_limits` / `market_moneyflow` / `market_margin` 等）、`--subject`（全市场类为 `*`，逐股类如 `stock_top` / `stock_block` 为股票代码）、`--start`、`--end` |
| 每日选股快照 | `fd scripts/open_market_runtime.py screen --date 2026-11-06` | `--date` |
| 财务产品 | `fd scripts/open_market_runtime.py financial --kind income --stock-code 600519.SH --start 2020-01-01 --end 2026-11-06` | `--kind {income,bs,cf,indicator,express,audit,business}`、`--stock-code`、`--start`、`--end` |
| 行业聚合 | `fd scripts/open_market_runtime.py aggregate --product 125 --code <申万指数代码> --start ... --end ...` | `--product {125,144,145,146,159}`、`--code`、`--start`、`--end` |
| 公司事件 | `fd scripts/open_market_runtime.py events --product 95 --stock-code 600519.SH --start ... --end ...` | `--product`（取值见 `--help`）、`--stock-code`、`--start`、`--end` |
| 公告目录 | `fd scripts/open_market_runtime.py catalog --day 2026-11-06` | `--day` |
| 快照清理 | `fd scripts/open_market_runtime.py prune --max-age-hours 48 --keep-latest 1` | 均有缺省值 |
| 公开估值 | `fd -m open_products.tail_worker valuation-latest --end 2026-11-05` | `--end`（缺省今天；定时任务用昨天） |
| 转债主档 | `fd -m open_products.tail_worker cb-master --start 2026-01-01 --end 2026-11-06` | `--start` / `--end`（缺省 2026-01-01 / 今天） |
| 转债明细 | `fd -m open_products.tail_worker cb-daily --code 113052.SH --start ... --end ...`（或 `cb-coupons` / `cb-ratings`） | `--code` 必须匹配 `\d{6}\.(SH\|SZ)`，否则运行时报错 |
| 期货周库存 | `fd -m open_products.tail_worker weekly --code <品种代码> --start ... --end ...` | `--code` 为 1–4 位大写字母 |
| 转债预案 | `fd -m open_products.tail_worker proposals --code 600519.SH --start ... --end ...` | `--code` 匹配 `\d{6}\.(SH\|SZ\|BJ)` |
| 两融与港股 | `fd -m open_products.hk_margin_worker rates`（或 `targets` / `names` / `transfers`）；`fd -m open_products.hk_margin_worker shares --stock-code <港股代码>` | `shares` 需 `--stock-code` |
| 资金流与 ESG | `fd -m open_products.stock_signals_worker flow-market`；`... esg --stock-code 600519.SH`；`... flow --stock-codes 600519.SH,000001.SZ` | `esg` 需 `--stock-code`，`flow` 需 `--stock-codes` |
| 深交所 ETF 实时 | `fd -m open_products.etf_realtime_worker` | 无 |
| 新闻滚动 | `fd -m open_products.text_catalog_worker news` | 位置参数 `{news,index-backfill}` |
| 研报 | `fd -m open_products.research_worker collect --stock-code 600519.SH`；`... collect-pdf --stock-code 600519.SH --guid <GUID>` | `collect` 需 `--stock-code`；`collect-pdf` 需 `--stock-code`、`--guid` |
| 产业链 | `fd -m open_products.chain_worker issuer --announcement-id <ID>`；`fd -m open_products.chain_worker lme` | `issuer` 需 `--announcement-id`（整数） |
| 官方宏观等 | `fd -m open_products.remaining_worker collect --job-file open_products/jobs/remaining-192.json --begin-date ... --end-date ...` | `--job-file` 必填（`open_products/jobs/remaining-*.json`） |
| 宏观曲线 | `fd -m open_products.economy_runtime --kind yield-curve --start 2020-01-01 --end 2026-11-06` | `--kind {government,yield-curve,shibor,credit-note,cdb,us-yield-curve,fred,money,cpi,ppi,pmi}`、`--start`、`--end` |
| A 股收盘快照（`:8000` 侧） | `fd crawl/crawl_a_share.py --stage close --force` | `--stage {preview,close,evening}`（缺省 close） |
| Tushare 公告（`:8000` 侧） | `fd crawl/crawl_tushare_announcements.py --days 2` | `--days` 缺省 3；超过 60 天需 `--force` |
| 详情缺口（`:8000` 侧） | `fd crawl/crawl_detail_gap_refresh.py --job us` | `--job {bank,us,feeder}` |
| iFund 同步 | `cd /opt/ai-platform/services/fin_data && run_with_env .env env PYTHONPATH=. .venv/bin/python scripts/run_ifund_open_sync.py --kind base` | `--kind {base,extended}`；需要 §3.2 的 `IFUND_*` 变量，所以用 `:8000` 的 `.env` |
| 网关诊断清理 | `cd /opt/ai-platform/services/fin_data_compat && run_with_env .env env PYTHONPATH=. .venv/bin/python scripts/manage.py prune-diagnostics --days 30 --dry-run` | 先 `--dry-run` 看待删行数，再去掉该参数执行；方式 A 为 `dc exec -T gateway python scripts/manage.py prune-diagnostics --days 30 --dry-run` |

---

## 6. 生产就绪探针验证与排障

下面的命令用 `curl -sS` 而不是 `-f`：失败时服务会返回 503 + JSON 正文，`-f` 会把正文吞掉。方式 A 中除 `/live` 外的私有端口不对主机发布，用 `dc exec -T gateway python ...` 或 `deploy.py verify` 代替。

```bash
# 1. fin-data 主服务 (:8000) 与 APScheduler 注册状态（回环直连默认免 token，见 §5.1）
curl -sS http://127.0.0.1:8000/health \
  | jq '{status, checks, startup_errors, scheduler: .scheduler_registration.status}'

# 2. fin-data 开放只读源 (:8002)：所有路径都要 token
FIN_DATA_TOKEN=$(sed -n 's/^FIN_DATA_TOKEN=//p' /etc/financial-data/open-service.env)
curl -sS -H "X-Fin-Data-Token: $FIN_DATA_TOKEN" http://127.0.0.1:8002/health | jq .
curl -sS -H "X-Fin-Data-Token: $FIN_DATA_TOKEN" http://127.0.0.1:8002/api/open-data/v1/_ready \
  | jq '{service, schemaVersion, database, status, dataStatus,
         not_ok: (.tables // {} | with_entries(select(.value != "populated" and .value != "present")))}'

# 3. iFund 开放只读源 (:8003)：PAT 换 JWT 后查 _ready（接口属 ifund 仓库）
COMPAT_IFUND_PAT=$(sed -n 's/^COMPAT_IFUND_PAT=//p' /opt/ai-platform/services/fin_data_compat/.env)
IFUND_JWT=$(curl -sS -X POST -H "Authorization: Bearer $COMPAT_IFUND_PAT" \
  http://127.0.0.1:8003/api/auth/token/exchange | jq -r '.access_token // .token')
curl -sS -H "Authorization: Bearer $IFUND_JWT" http://127.0.0.1:8003/api/open-data/v1/_ready \
  | jq '{service, schemaVersion, status}'

# 4. 图表渲染服务 (:8021)：/health 免 token，/ready 需要 token
CHART_SERVICE_TOKEN=$(sed -n 's/^CHART_SERVICE_TOKEN=//p' /etc/financial-data/chart.env)
curl -sS http://127.0.0.1:8021/health | jq .
curl -sS -H "X-Fin-Data-Token: $CHART_SERVICE_TOKEN" http://127.0.0.1:8021/ready | jq .

# 5. 开放平台网关 (:8020)
curl -sS http://127.0.0.1:8020/live | jq .
curl -sS http://127.0.0.1:8020/api/compat/v1/health | jq .data
COMPAT_OPS_TOKEN=$(sed -n 's/^COMPAT_OPS_TOKEN=//p' /opt/ai-platform/services/fin_data_compat/.env)
curl -sS -H "Authorization: Bearer $COMPAT_OPS_TOKEN" http://127.0.0.1:8020/ops/readiness \
  | jq '{status, data_status, data_api_expected, data_api_not_ready, database,
         dependencies, worker_status: .collection.worker_status, collection_status: .collection.status}'
unset FIN_DATA_TOKEN COMPAT_IFUND_PAT IFUND_JWT CHART_SERVICE_TOKEN COMPAT_OPS_TOKEN
```

### 6.1 各探针的真实返回结构与判定

| 探针 | 返回结构 | 通过条件 | 常见非通过状态 |
|---|---|---|---|
| `:8000/health` | `{"status", "started_at", "checks": {"api", "database", "startup", "scheduler_registration"}, "database_pool", "startup_errors": [...], "scheduler_registration": {"status", "ops_cron": {...}, "versioned_sync_cron": {..., "registered": N}}}`；任一 `checks` 为 false 时 `status="degraded"` 且 HTTP 503 | HTTP 200、`status="ok"`、`startup_errors=[]`，**并且** `scheduler_registration.status="ok"` | `scheduler_registration.status="not_run"` 表示调度器根本没启动，但 `checks.scheduler_registration` 仍为 true、HTTP 仍是 200，必须单独看该字段；`"degraded"` 表示 ops/版本化 cron 注册失败（看 `ops_cron.error` / `versioned_sync_cron.error`）；`startup_errors` 含 `db.init_db` 多为运行账号缺 DDL（§2.2 第 4 条） |
| `:8002/health` | `{"service": "fin-data-open-data", "status": "ok"}` | HTTP 200 | 无 token 或 token 不符为 401 `{"error": "unauthorized"}` |
| `:8002/api/open-data/v1/_ready` | `{"service": "fin-data-open-data", "schemaVersion": 6, "database": "ok", "status": "ready"\|"not_ready", "tables": {<表名>: "populated"\|"empty"\|"missing", ..., "market_payload_hash_schema": "present"\|"missing"}, "dataStatus": "populated"\|"partial", "watermarks": {"financial", "market", "macro", "supplementary"}}`；连库失败时只有 `{"service", "schemaVersion", "database": "unavailable", "status": "not_ready"}` | HTTP 200、`status="ready"`：没有 `missing` 表、`market_payload_hash_schema="present"`、`open_platform_schema` 有 `schema_version=6`，且 `core_instruments`、`core_trade_calendar` 均为 `populated` | 首次部署在基础预热（`DEPLOYMENT.md` §10.1 或 §5.4 的 `equity` / `calendar`）之前必然 `not_ready`（两张核心表为 `empty`）；`missing` 表示迁移未完成；`dataStatus="partial"` 只说明部分水位为空，不影响 `status` |
| `:8003/api/open-data/v1/_ready` | ifund 仓库定义；网关只校验 `service="ifund-open-data"`、`schemaVersion=6`、`status="ready"` | 三项同时满足 | PAT 无效时换 JWT 失败，网关侧表现为 `dependencies.ifund.status="unavailable"` |
| `:8021/health` | `{"status": "ok"}`（在 token 校验之前返回） | HTTP 200 | — |
| `:8021/ready` | `{"service": "fin-data-chart", "status": "ready", "capacity": 2, "inflight": N}` | HTTP 200 | token 不符为 401 `{"error": "unauthorized"}` |
| `:8020/live` | `{"service": "fin-data-compat", "status": "ok"}` | HTTP 200 | 只说明网关进程存活 |
| `:8020/api/compat/v1/health` | 总是 HTTP 200：`{"code": 0, "message": "ok", "data": {"version": "1.0.0", "status": "ok"\|"degraded", "dependencies": {"findata": "ok"\|"unavailable", "ifund": "ok"\|"unavailable"}}}` | `data.status="ok"`（`findata` = `COMPAT_FINDATA_URL` + `/health` 带 token 返回 200；`ifund` = `COMPAT_IFUND_URL` + `/api/health` 返回 200） | 外层 `code=0`、`message="ok"` 不代表依赖正常，要看 `data.status` |
| `:8020/ops/readiness` | `{"service": "fin-data-compat", "status": "ready"\|"not_ready", "data_status": "complete"\|"partial", "data_api_expected": N, "data_api_not_ready": M, "database": "ok"\|"unavailable", "dependencies": {"findata", "ifund", "sso", "chart"}（每项 `{"status": "ok"\|"not_ready"\|"unconfigured"\|"unavailable"}`）, "collection": {"status", "worker_status", "products": {...}}}`；`ready` 时 HTTP 200，否则 503 | `status="ready"`：`database="ok"`、四个依赖全为 `ok`、`collection.worker_status="online"` | `findata` 依赖等价于 `:8002/_ready` 为 `ready`，基础预热前必然 `not_ready`；`sso`：`DATA_PLATFORM_CLIENT_SECRET` 为空时 `unconfigured`，主站未部署 `/api/auth/data-platform/readiness` 或 issuer 与 `COMPAT_SSO_ORIGIN` 不一致时 `unavailable` / `not_ready`——只部署本栈、未接主站 SSO 时 readiness 必然 503；`chart`：`COMPAT_CHART_TOKEN` 为空时 `unconfigured`；`worker_status="offline"`：`COMPAT_RUNTIME_STATUS_FILE` 中任一快照 180 秒内未更新或不可读（未配置时 `collection.status="unconfigured"`，同样不通过） |

- `status="ready"` 与 `data_status="partial"` 可以同时出现：服务可用，但并非所有 `api-001..300` 有源接口都已采齐。
- 方式 A 的 `deploy.py verify` 就是在 gateway 容器内调用 `/ops/readiness`（`scripts/check_readiness.py`），仅在 `status="ready"` 时退出码为 0。
- `/ops/*` 只供内网运维；外层 HTTPS 入口应对公网 `/ops/` 返回 404（`DEPLOYMENT.md` §11）。
