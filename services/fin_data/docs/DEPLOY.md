# fin-data 部署指南

## 一、环境要求

| 项目 | 要求 |
|------|------|
| OS | Linux（推荐 Ubuntu 22.04+） |
| Python | 3.11+ |
| 数据库 | 阿里云 RDS MySQL 8.0+（或本地 SQLite 用于开发） |
| 内存 | ≥ 1GB |
| 磁盘 | ≥ 2GB（含 .venv） |

## 二、首次部署

### 2.1 克隆代码

```bash
# fin-data 已并入 ai-agent-platform monorepo（原独立 fin-data.git 已废弃归档）
git clone https://github.com/benking007/ai-agent-platform.git
cd ai-agent-platform/services/fin_data
```

### 2.2 安装依赖

```bash
bash deploy.sh install
# 等价于：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

### 2.3 配置 .env

```bash
cp .env.example .env
vi .env
```

**`.env` 文件格式约定**：每行 `KEY=VALUE`，`#` 开头注释。值中含 `;`/`=`/空格等特殊字符可选：
- 直接写：`KEY=abc; def=ghi`（`deploy.sh` 的手写解析器已容错）
- 加外层引号：`KEY='abc; def=ghi'` 或 `"..."`

完整最小配置示例：

```ini
# ── 数据库（生产：凭据不在此文件！见下方「生产凭据」）──
# 本地开发 SQLite：DB_TYPE=sqlite（DB_* 可留空，对应功能降级不崩）
# 本地开发连测试库：DB_TYPE=mysql + MYFUND 同款测试库（见 docs/DEVELOPER-GUIDE.md）

# ── 管理密码（定时任务 + 模拟交易写操作必须设置，否则一律 503）──
# 建议强随机：openssl rand -hex 16
FIN_DATA_ADMIN_PASSWORD=please-change-me

# ── 金十数据 MCP（只填 sk- 开头的 token 本身，不带 Bearer 前缀）──
JIN10_MCP_TOKEN=
# 可选：覆盖端点
# JIN10_MCP_ENDPOINT=https://mcp.jin10.com/mcp

# ── XTick 补充源（白银档；token 填 api.xtick.top 签发值）──
XTICK_TOKEN=
# 可选：覆盖端点（默认 http://api.xtick.top）
# XTICK_BASE_URL=http://api.xtick.top
```

> **生产凭据（2026-09-01 隔离后）**：生产 DB 凭据**不在** `.env`。
> 已移入 `/etc/fin-data-prod.env`（`chmod 600`，仅 root 可读），由 systemd
> `EnvironmentFile` 注入（在 `.env` 之后覆盖同名键）。内容：
> `DB_TYPE=mysql` / `DB_HOST=192.168.0.9` / `DB_PORT=3306` / `DB_USER=findata` /
> `DB_PASSWORD=…` / `DB_NAME=fin-data` / `DB_CHARSET=utf8mb4` /
> `FIN_DATA_ALLOW_PROD_DB_NAME=1`（运维放行键）。
>
> 本地开发使用 SQLite：设置 `DB_TYPE=sqlite` 即可，其他凭证可留空（对应功能会降级，不会崩）。

### 2.3.1 凭证行为对照

| 环境变量 | 未设置时的表现 | 更新后是否需要重启 |
|---------|---------------|-------------------|
| `DB_*`（生产） | 回退默认（127.0.0.1/root/fin-data）；远程+生产库名未放行时 `RuntimeError` 拒绝启动 | 必须 |
| `FIN_DATA_ADMIN_PASSWORD` | 定时任务/交易写操作端点 503；前端可读，但点击提示 | 必须 |
| `JIN10_MCP_TOKEN` | 金十检索和实时行情返回空列表 | 必须 |
| `XTICK_TOKEN` / `XTICK_BASE_URL` | XTick 实时读穿端点 502、crawl 任务失败（`clients/xtick_client.py` 构造时即校验 token） | 必须 |

### 2.4 初始化数据库

```bash
# 创建所有业务表（MySQL 或 SQLite）
bash deploy.sh init-db
```

### 2.5 初始化行业龙头池

```bash
# 初始化表
.venv/bin/python3 -m industry_leaders.cli init

# 导入 12 个行业 seed pack（约 1536 条龙头）
for pack in chip_semiconductor ai_themes ai_devices robotics_automation \
            biotech_pharma hk_biomed hk_cross_theme \
            solar_pv ev_lithium_battery new_energy_equipment auto_intelligence \
            cyclical_materials; do
  .venv/bin/python3 -m industry_leaders.cli seed-pack "$pack"
done

# 清理早期遗留数据
.venv/bin/python3 -m industry_leaders.cli prune-legacy --apply
```

### 2.6 从 SQLite 迁移数据（升级部署）

如果你之前使用 SQLite，需要将数据迁移到 MySQL：

```bash
# 1. 确保 .env 已配置 MySQL 连接
# 2. dry-run 预览
.venv/bin/python3 scripts/migrate_sqlite_to_mysql.py --dry-run

# 3. 实际迁移
.venv/bin/python3 scripts/migrate_sqlite_to_mysql.py --sqlite-path data/fin_data.db

# 4. 仅迁移特定表
.venv/bin/python3 scripts/migrate_sqlite_to_mysql.py --tables industry_categories,industry_leaders,industry_leader_history
```

### 2.7 启动服务

```bash
# 方式一：前台 PID 模式（开发/调试）
bash deploy.sh start

# 方式二：systemd 守护（生产推荐）
sudo bash deploy.sh systemd-install
sudo systemctl start fin-data
```

### 2.8 验证

```bash
# 健康检查
curl http://localhost:8000/health

# 预期返回：
# {"status":"ok","started_at":"...","checks":{"api":true,"database":true,"startup":true}}

# API 快速验证
curl http://localhost:8000/api/v1/sources
curl http://localhost:8000/api/v1/industry-leaders/leaders?limit=3
```

## 三、配置定时任务

```bash
# 行业龙头池每日归集（盘后 16:30）
curl -X POST http://localhost:8000/api/v1/cron/tasks \
  -H 'Content-Type: application/json' \
  -d '{"source_id":"industry_leaders_daily","cron_expr":"30 16 * * 1-5","label":"龙头池-每日"}'

# 行业龙头池周维护建议（周一 09:00）
curl -X POST http://localhost:8000/api/v1/cron/tasks \
  -H 'Content-Type: application/json' \
  -d '{"source_id":"industry_leaders_weekly","cron_expr":"0 9 * * 1","label":"龙头池-周维护"}'

# 龙头选股数据准备（盘后 15:25，早于 Agent 的 15:30）
curl -X POST http://localhost:8000/api/v1/cron/tasks \
  -H 'Content-Type: application/json' \
  -d '{"source_id":"stock_tracker_leader_pick","cron_expr":"25 15 * * 1-5","label":"龙头选股(数据准备)"}'
```

**A股看板 cron（2026-08-24 对齐，`cron/cron_store.py` 内置）**：

| id | source_id | 表达式 | 作用 |
|---|---|---|---|
| 42 | snapshot | `30 16 * * 0-4` | 收盘快照：crawl_a_share --stage close --force（覆盖同日探针占位行；15 端点成功≠False 才写） |
| 51 | preview | `5 9 * * 0-4` | 盘前预览：写 `ai_daily_brief_preview`（读链已放行） |
| 52 | evening | `35 20 * * 0-4` | 晚报：写 `ai_daily_brief_evening` + 刷新 B/C 表 |
| 53 | eastmoney_org_trade_eod | `0 17 * * 0-4` | 龙虎榜 T 日：抓东财机构买卖→写 flow_dragon_tiger（dual_write）+ dragon_tiger 快照 |
| 23/24 | health_probe | `*/5` / `0 * * *` | 探针：--tier safe 只打轻端点；probe 请求带 `?probe=1` 跳过快照回写（防午夜占位） |

**XTick cron（2026-08-23 接入，id 43–50，已内置在 `cron/cron_store.py`）**：
| source_id | id | 表达式 | 状态 |
|---|---|---|---|
| `xtick_news` | 43 | `*/10 9-15 * * 0-4` 多源新闻 | 已启用但 **NO_PERM**（留待升级） |
| `xtick_limitboard` | 44 | `*/5 9-11,13-14 * * 0-4` 涨跌停/炸板 | 已启用但 **NO_PERM** |
| `xtick_emotion` | 45 | `*/5 9-11,13-14 * * 0-4` 打板情绪 | 无权限停用 |
| `xtick_auction` | 46 | `26 9 * * 0-4` 集合竞价详情 | 无权限停用 |
| `xtick_minute1m` | 47 | `40 15 * * 0-4` 1m 分钟K落库 | **启用** |
| `xtick_moneyflow` | 48 | `40 15 * * 0-4` 个股资金流 | 无权限停用 |
| `xtick_amount` | 49 | `40 15 * * 0-4` 成交统计 | **启用** |
| `xtick_fundamental` | 50 | `0 9 * * 0` 股东面周增量（回看近 7 天） | **启用** |

> **启用/停用持久化**：XTick cron 的 `enabled` 由 `cron/cron_store.py` 的 `BUILTIN_CRON_TASKS` 默认值决定；服务启动时 `_ensure_builtin_cron_tasks` 会按默认值重置，**PATCH /api/v1/cron/tasks/{id} 的改动重启后失效**。要改启用状态须改代码默认值并重启。

## 四、日常运维

### 4.1 服务管理

```bash
bash deploy.sh status     # 查看状态 + /health 检查
bash deploy.sh restart    # 重启
bash deploy.sh logs       # 查看日志（tail -f）
bash deploy.sh health     # 详细健康检查
```

### 4.2 systemd 管理

```bash
sudo systemctl status fin-data
sudo systemctl restart fin-data
sudo journalctl -u fin-data -f
```

### 4.3 行业龙头池 CLI

```bash
cd fin-data && source .venv/bin/activate

# 查看全部龙头
python3 -m industry_leaders.cli leader-list --limit 200

# 反查股票
python3 -m industry_leaders.cli by-stock 603501

# 手动触发每日归集
python3 -m industry_leaders.cli import 2026-04-21

# 查看池变化
python3 -m industry_leaders.cli diff 2026-04-01 2026-04-21 --summary

# 导出 CSV
python3 -m industry_leaders.cli export --fmt csv > leaders.csv
```

### 4.4 XTick 建表与验证（2026-08-23）

```bash
# 建表（幂等）：migrations/20260823_xtick_*.sql；执行脚本可参考 scripts/apply_xtick_high_freq.py 的模式
mysql -h "$DB_HOST" -u"$DB_USER" -p"$DB_PASSWORD" fin-data < migrations/20260823_xtick_amount_stat.sql
mysql -h "$DB_HOST" -u"$DB_USER" -p"$DB_PASSWORD" fin-data < migrations/20260823_xtick_fundamental.sql

# 验证 5 张新表
SELECT TABLE_NAME FROM information_schema.TABLES
WHERE TABLE_SCHEMA='fin-data' AND TABLE_NAME IN
('market_amount_stat','fundamental_shareholder_count','fundamental_top_holder',
 'fundamental_top_flow_holder','fundamental_share_capital');

# 手动采集（在 services/fin_data 下，需 .env 配好 XTICK_TOKEN）
.venv/bin/python3 crawl/crawl_xtick.py --task minute1m --trade-date 2026-08-23
.venv/bin/python3 crawl/crawl_xtick.py --task amount
.venv/bin/python3 crawl/crawl_xtick.py --task shareholdercount --start-date 2026-08-16

# 验证 API
curl "http://localhost:8000/api/v1/xtick/amount"
curl "http://localhost:8000/api/v1/xtick/deep?symbol=600000"
```

**重启注意**：XTick 采集直写 MySQL（不走 dual_write 开关）；token 改动后必须重启（`bash deploy.sh restart`）；cron 启用状态改动见 §三 的持久化说明（改 `cron_store.py` 默认值）。

## 五、数据库配置说明

### 5.1 配置文件 `.env`

| 变量 | 含义 | 默认值 |
|------|------|--------|
| `DB_TYPE` | 数据库类型 | `sqlite` |
| `DB_HOST` | MySQL 主机 | `127.0.0.1` |
| `DB_PORT` | MySQL 端口 | `3306` |
| `DB_NAME` | 数据库名 | `fin-data` |
| `DB_USER` | 用户名 | `root` |
| `DB_PASSWORD` | 密码 | — |
| `DB_CHARSET` | 字符集 | `utf8mb4` |
| `DB_SQLITE_PATH` | SQLite 路径 | `data/fin_data.db` |
| `XTICK_TOKEN` | XTick 白银档 token（api.xtick.top） | — |
| `XTICK_BASE_URL` | XTick 端点覆盖 | `http://api.xtick.top` |

### 5.2 双后端兼容

项目通过 `db_connection.py` 抽象层同时支持 MySQL 和 SQLite：

- **MySQL 模式**（`DB_TYPE=mysql`）：使用 PyMySQL 驱动连接阿里云 RDS
- **SQLite 模式**（`DB_TYPE=sqlite`）：使用本地文件数据库（开发/测试）

切换只需修改 `.env` 中 `DB_TYPE`，无需改代码。

### 5.3 MySQL 建库

在 RDS 控制台或 MySQL 客户端执行：

```sql
CREATE DATABASE IF NOT EXISTS `fin-data`
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

CREATE USER 'fin_data'@'%' IDENTIFIED BY 'your_password';
GRANT ALL PRIVILEGES ON `fin-data`.* TO 'fin_data'@'%';
FLUSH PRIVILEGES;
```

## 六、systemd 配置详解

`bash deploy.sh systemd-install` 会创建 `/etc/systemd/system/fin-data.service`：

| 参数 | 值 | 说明 |
|------|-----|------|
| `Restart` | `always` | 任何退出原因都重启（含 OOM） |
| `RestartSec` | `5` | 重启间隔 5 秒 |
| `WatchdogSec` | `120` | 2 分钟无响应自动重启 |
| `StartLimitBurst` | `5` | 5 分钟内最多重启 5 次 |
| `ExecStartPost` | curl /health | 启动后 3 秒检查健康 |
| `EnvironmentFile` | `-…/fin_data/.env` **+** `-/etc/fin-data-prod.env` | 后者覆盖同名 DB 键（2026-09-01 起） |

> **生产凭据隔离**（2026-09-01）：unit 必须有两个 EnvironmentFile——`.env`（API 键）
> 与 `/etc/fin-data-prod.env`（DB 键，root-only）。**不要**把 `DB_*` 写回 `.env`。
> 若手动改 unit 后记得 `systemctl daemon-reload && systemctl restart fin-data`。

## 七、故障排查

| 症状 | 检查 | 解决 |
|------|------|------|
| `/health` 返回 503 | 查看 `startup_errors` 字段 | 修复对应组件（db/industry_leaders/scheduler） |
| `database is locked` | SQLite 并发写冲突 | 迁移到 MySQL 或确认 WAL 模式已启用 |
| 进程启动后退出 | `journalctl -u fin-data -n 50` | 检查 Python 依赖 / .env 配置 |
| MySQL 连接超时 | RDS 白名单/安全组 | 添加服务器 IP 到 RDS 白名单 |
| 定时任务/交易写操作 503 `服务端未配置管理密码` | `.env` 里缺 `FIN_DATA_ADMIN_PASSWORD` | 填充并 `bash deploy.sh restart` |
| 情绪分析社区分长期中性 | 东方财富股吧/基金吧采集失败 | 检查 `crawl_guba` 网络可达性；快讯仍可用 |
| 检索页金十数据列表空 | `JIN10_MCP_TOKEN` 未配置或过期 | 填 `.env` 并重启；注意**不要带 `Bearer ` 前缀**，代码自行拼 |
| MySQL 建索引报 1071 key too long | 老表列类型是 VARCHAR(512)，新索引列合计超 3072B | 代码已用 `(191)` 前缀索引绕过；如果表里有重复数据阻止 UNIQUE 重建，跑 `python3 scripts/fix_yp_topic_dups.py --apply` |
| 热门题材显示重复 | 唯一索引历史上没建成功导致数据累积 | `python3 scripts/fix_yp_topic_dups.py` 预览 → `--apply` 去重 + 重建索引 |
| 单个 HTTP 请求耗时 >10s | 可能没拉最新代码导致无连接池 | 确认 `git log -1` 指向最新 main；清 `__pycache__` 后 `bash deploy.sh restart` |
| 龙头池为空 | `python3 -m industry_leaders.cli leader-list` | 执行 seed-pack 初始化 |
| `/api/v1/xtick/*` 返回 502 或 crawl 报 NO_PERM / XTickError | XTick token 无效 / 权限不足 | 检查 `.env` `XTICK_TOKEN`；白银档无 `core/*`、`hot/*`、`quant/*` 权限（news/limitboard 等 NO_PERM 留待升级） |
| cron 里 XTick 任务状态与 PATCH 设置不一致 | `_ensure_builtin_cron_tasks` 启动时按 `BUILTIN_CRON_TASKS` 默认值重置 | 改 `cron/cron_store.py` 默认值后重启 |

### 7.1 常用手动命令

```bash
# 验证服务版本
curl -s http://localhost:8000/ | grep -oE 'v=[0-9a-z]+-claude' | head -1

# 金十 MCP 自检（自动从 .env 读 token）
python3 jin10_handler.py

# 去重 + 重建 yp_topic UNIQUE 索引（先 dry-run 再 --apply）
python3 scripts/fix_yp_topic_dups.py
python3 scripts/fix_yp_topic_dups.py --apply

# 单独重跑某个爬虫
python3 crawl_yp_topic.py
python3 crawl_sentiment.py
python3 crawl_sentiment_popular.py

# JSON 回灌到 DB（支持 MySQL/SQLite）
python3 sync_to_db.py --date 2026-04-22
```

## 八、安全建议

1. `.env` 文件已加入 `.gitignore`，**不要提交到 Git**；`/etc/fin-data-prod.env` 更严禁入库
2. RDS 密码使用 16+ 位强密码
3. RDS 白名单仅开放服务器 IP，不要 `0.0.0.0/0`
4. systemd 服务建议用专用用户运行（而非 root）
5. 定期备份 MySQL：`mysqldump -h <host> -u <user> -p fin-data > backup.sql`
6. **服务账号用最小权限**（当前 `findata@%`：仅 fin-data 库 SELECT/INSERT/UPDATE/DELETE/CREATE，
   无 DROP/ALTER/TRUNCATE）——TRUNCATE 在 MySQL 需 DROP 权限，DB 引擎层拒绝清表
7. **测试/脚本禁止裸跑连生产**：任何连库进程必须注入 prod.env
   （systemd EnvironmentFile / cron `set -a; . /etc/fin-data-prod.env; set +a;`）；
   `core/db_config.py` import 期硬闸兜底（远程+生产库名未放行 → 拒绝启动）
