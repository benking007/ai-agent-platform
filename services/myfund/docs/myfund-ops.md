# myfund 运维手册（2026-08-30 重写）

## 1. 部署架构

```
浏览器 → caddy(443) → myfund.work → 127.0.0.1:8010 myfund (FastAPI, systemd)
                                          ├── fin-data :8000（行情/代理/Tushare mirror）
                                          └── iFund   :8003（公募基金主源, systemd）
```

| 服务 | 端口 | 托管方式 | 说明 |
|------|------|----------|------|
| myfund | 8010 | **systemd** `myfund.service` | 本站后端 |
| fin-data | 8000 | systemd `fin-data.service` | 金融数据聚合（腾讯 qt / ASPD / Tushare 代理 / MySQL mirror；XTick 仅退役兼容） |
| iFund | 8003 | systemd `ifund.service` | 公募基金数据主源（含 trade_dates / fund_etf_linkage / 三净值 API） |

**部署史**（避免重蹈覆辙）：曾用 `nohup ... &` 起 uvicorn → 进程随 agim_exec 会话被回收（两次 502 根因）→ 改 bgjob 托管 → 最终 2026-08-30 迁移 **systemd**（崩溃自启 Restart=always + 开机自启）。**禁止再裸 nohup 起服务**。

## 2. systemd 运维

```bash
systemctl status myfund        # 状态
systemctl restart myfund       # 重启（代码改动后）
journalctl -u myfund -n 50     # 日志（uvicorn 也 append 到 logs/uvicorn.log）
systemctl is-active myfund; systemctl is-enabled myfund
```

`/etc/systemd/system/myfund.service` 关键项：
- `ExecStart=.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8010`
- `Restart=always` / `RestartSec=3`：崩溃 3 秒自动拉起（已实测 kill 后自愈）
- `EnvironmentFile=-.env`：config.py 以 `SERVICE_DIR/.env` **绝对路径**加载（JWT_SECRET 64 字节密钥；旧 27 字节默认密钥 token 一律失效，用户需重新登录）

## 3. 发布流程（前端）

前端 `apps/myfund-web/` build 后由后端直接 serve `dist/`（**无需重启后端**）：

```bash
cd apps/myfund-web && npm run build
# 验证：curl -s :8010/api/health | jq .frontend_build  ← 应显示新 hash
# 用户侧：强刷 Ctrl+F5 拿新产物
```

## 4. 缓存与限流防护（2026-08-30 实况）

| 层 | 机制 | 说明 |
|----|------|------|
| 实时行情缓存 | `quote_cache` 表 + `STALE_SECONDS=45` | 45s 过期 → 前端 15s 轮询触发异步刷新 |
| 52 周高低 | `_52W_CACHE` 进程内 **1h TTL** | A/港/ETF 读本地日线；ETF 空时才走既有 etf_daily 兜底 |
| 基金净值兜底 | fin-data `data_mirror`（MySQL `mirror_fund_nav` 等 10 表） | read-through + **限流回退快照**，常用基金 0 远程调用 |
| 持仓兜底 | Tushare `fund/portfolio` 1h LRU（fin-data 侧） | 同参数 1h 内不打上游 |
| 黄金收盘 | `gold_close_cache` 表（持久化） | 交易日 upsert、非交易日读库（防 push2 周末 date 错乱污染） |

**Tushare 限流影响面**（全部降级、不崩）：
- 估算：mirror 回退快照 / 软失败降级（`_soft_get`）
- 自选股：仅 ETF 52 周高低 `—`（try/except 捕获）
- 唯一报错点：`/api/search`（`_proxy_get` 硬失败 → 502），且基金搜索走 iFund 不受影响

## 5. 实时刷新机制（前端）

| 页面 | 轮询 | 机制 |
|------|------|------|
| 自选股（Watchlist.jsx） | **15s 固定轮询** | 后端 45s 过期即异步刷新，下一轮拿新行情 |
| 自选基金（FundWatchlist.jsx） | 20s 固定轮询 | 估算/净值静默刷新 |

**行情底色条**：每轮与上一轮次对比——涨 → 红底渐隐（`wl-flash-up`）、跌 → 绿底渐隐（`wl-flash-down`），1.8s ease-out 动画，2.2s 清除状态（A 股习惯红涨绿跌）。

## 6. 穿透分析（chat）

- `chat.py` / `automation_runner.py` 的 agent `max_iter=100`（曾 12 → 48 → 100；**低于 48 会截断导致产物只剩开场白**——2026-08-30 事故）。
- 产物落盘 = chat 最终 answer 文本 → `data/workspaces/{uid}/artifacts/analyses/*.md|html`，事件含 `artifact` 事件。
- 分析任务（穿透体检等）工具轮次多，估算用时 3–10 分钟。

## 7. 健康检查

```bash
curl -s :8010/api/health   # {status, frontend_build, ...}
curl -s -o /dev/null -w "%{http_code}" https://myfund.work/
```

## 8. 存储引擎：MySQL 生产 / SQLite 回滚

生产默认 `DB_ENGINE=mysql`，库名 `myfund`（腾讯云 TDSQL MySQL 8.0.30 @192.168.0.9；2026-08-31 自阿里云 RDS 迁移）。**生产 DB 凭据不在 `.env`**：已移入 `/etc/myfund-prod.env`（`chmod 600`，仅 root 可读），由 systemd `EnvironmentFile` 注入（在 `.env` 之后覆盖同名键）。服务账号为 `myfund@%`（2026-09-10 实测授予 SELECT/INSERT/UPDATE/DELETE/CREATE/ALTER/INDEX/REFERENCES/CREATE VIEW，**无 DROP/TRUNCATE**；`init_db` 的新列自愈因此可实际生效）。生产 schema 变更统一用 **myfund 账号**执行并留存记录（2026-09-10 起 root 已收回，生产库仅 myfund 账号可连）。凭据禁止写入源码 / 日志 / 报告 / 文档。双引擎设计与本地测试方案见 `docs/myfund-architecture.md` §4 / §7；上线切换记录见 `docs/myfund-mysql-migration.md`。

8010 由 **systemd** `myfund.service` 托管（`Restart=always`）。代码改动后 `systemctl restart myfund.service`。不要 `kill`，不要用 bgjob / nohup 再拉起第二个 uvicorn，否则会和 systemd 抢端口。

日常单测默认打本机 MariaDB `myfund_test_local`（`./run_tests.sh`）。`MYFUND_TEST_REMOTE=1` 才打远程 RDS `myfund_test`（上线前兼容验证，全量 30–60 分钟，日常勿打）。**禁止**对生产库 `myfund` 跑测试。

### 回滚到 SQLite

1. `systemctl stop myfund`
2. 若迁移后文件已改名为 `data/myfund.db.bak`：`mv data/myfund.db.bak data/myfund.db`
3. `.env` 设 `DB_ENGINE=sqlite`（`DB_PATH` 默认 `data/myfund.db`）。`MYFUND_DB_*` 可留着备用，sqlite 路径不读它们。
4. `systemctl start myfund`
5. 确认：`curl -s 127.0.0.1:8010/api/health` 为 ok；`lsof -p $(systemctl show -p MainPID --value myfund) | grep myfund.db` 应看到 sqlite 文件；不应再有到 RDS `:3306` 的 ESTAB。

最小 smoke（不写生产 MySQL）：

```bash
cd /root/workspace/ai-agent-platform/services/myfund
DB_ENGINE=sqlite DB_PATH=/tmp/myfund-rollback-smoke.db MYFUND_ALLOW_DEV_SECRET=1 \
  MYFUND_SCHEDULER_ENABLED=0 .venv/bin/python -c \
  "from app.db import init_db, is_mysql; init_db(); assert not is_mysql(); print('sqlite-ok')"
```

### 再切回 MySQL

1. `systemctl stop myfund`
2. `.env` 设 `DB_ENGINE=mysql`（库名 `myfund`，不要用 `myfund_test`）
3. `systemctl start myfund`
4. `ss -tnp | grep 8010` 的进程应对 `:3306` 有连接；`data/myfund.db` 行数/体积不再增长。

数据迁移脚本：`scripts/migrate_sqlite_to_mysql.py`（时间字段 UTC+8h）。存量 `data/myfund.db` 迁移后改名为 `data/myfund.db.bak`，不删除。测试默认写本机 `myfund_test_local`；远程只允许写 RDS 库 `myfund_test`。

### 每日自动备份（2026-09-01 上线）

- 脚本：`backup/scripts/myfund_daily_backup.sh`（在仓库根 `backup/` 下，gitignore 排除）
- cron：`30 2 * * *`（避开 02:10/02:15/02:20 的 myfund 定时任务）
- 产物：`backup/myfund_YYYYMMDD_HHMMSS.sql.gz`（约 700K，逻辑备份，`mysqldump --single-transaction --no-tablespaces`）
- 保留：最近 14 天，自动清理更早
- 日志：`backup/logs/myfund-backup.log`（状态/大小/耗时）；cron 输出进 `backup/logs/cron.log`
- 凭据：复用 `/etc/myfund-prod.env`（myfund 账号；无 PROCESS 权限 → `--no-tablespaces` 跳过，逻辑备份不需要）
- 手动跑：`/root/workspace/ai-agent-platform/backup/scripts/myfund_daily_backup.sh`
- **fin-data 备份未建**：fin-data 数据可重爬（crawl 链路），当前仅 myfund 每日备份；如需加 fin-data 备份复用同脚本模式（凭据 /etc/fin-data-prod.env + DB_NAME=fin-data）

### 生产 schema 变更流程（权限隔离后必读）

服务账号 `myfund@%` **无 ALTER/DROP/CREATE**（2026-08-31 权限隔离）。因此：

- **新表**：代码在 `app/schema_mysql.py`（MySQL DDL）与 `app/db.py`（SQLite DDL）各加一段
  `CREATE TABLE IF NOT EXISTS ...`，并加入 `MYSQL_TABLES` 清单。生产库的新表由
  **`scripts/migrate_schema.py`（myfund 账号）**建（留存操作记录），服务启动的 `init_db` 在
  myfund 现有权限下通常可自愈生效（2026-09-10 实测），被拒时只日志告警不崩（见下）。
- **新列 / 改列**：在 `app/db.py` 的 `_migrate_mysql` 的 `extras` 字典补条目
  （与现有列声明风格一致），然后执行迁移脚本补列。
- **数据迁移**（非纯 DDL）：沿用 `scripts/migrate_*.py` 惯例写专用脚本，用 myfund 账号跑。

**迁移脚本用法**：

```bash
cd /root/workspace/ai-agent-platform/services/myfund
set -a; . /etc/myfund-prod.env; set +a   # myfund 账号（生产仅此账号可连）
# 预览（dry-run，不执行）
MYFUND_ALLOW_PROD_DB_NAME=1 \
MYFUND_DBA_HOST=$MYFUND_DB_HOST MYFUND_DBA_USER=$MYFUND_DB_USER MYFUND_DBA_PASSWORD=$MYFUND_DB_PASSWORD \
  .venv/bin/python scripts/migrate_schema.py --dry-run
# 执行（全量：建缺表 + 补缺列；幂等可重复）
MYFUND_ALLOW_PROD_DB_NAME=1 \
MYFUND_DBA_HOST=$MYFUND_DB_HOST MYFUND_DBA_USER=$MYFUND_DB_USER MYFUND_DBA_PASSWORD=$MYFUND_DB_PASSWORD \
  .venv/bin/python scripts/migrate_schema.py
# 只迁移单表
MYFUND_ALLOW_PROD_DB_NAME=1 \
MYFUND_DBA_HOST=$MYFUND_DB_HOST MYFUND_DBA_USER=$MYFUND_DB_USER MYFUND_DBA_PASSWORD=$MYFUND_DB_PASSWORD \
  .venv/bin/python scripts/migrate_schema.py --table fund_nav_return
```

安全边界：脚本拒绝非测试库名，生产库名需 `MYFUND_ALLOW_PROD_DB_NAME=1` 显式放行；
只做 DDL（CREATE/ALTER），绝不 TRUNCATE/DROP 数据表。

**服务启动时的自动补列行为**：`init_db → _migrate_mysql` 发现缺列会尝试 ALTER（myfund 账号具备该权限，通常直接成功；被拒时**只打 warning 不崩溃**，服务自愈优先）。因此 schema 变更后
必须跑一遍迁移脚本确认；列自愈通常已生效，但**约束/索引等不在自愈范围**（如 2026-09-10 screen_badcase 的 CHECK 约束需单独执行）。

**环境隔离硬闸（import 期）**：`app/config.py` 在 import 时校验 DB 目标——远程主机 +
生产库名（myfund/fin-data）且未显式放行 → 直接 RuntimeError 拒绝启动。生产由
`/etc/myfund-prod.env`（含 `MYFUND_ALLOW_PROD_DB_NAME=1`）注入，测试由 `run_tests.sh`
注入 `myfund_test*`；两者均正常放行。`conftest.py` 另兜底 pytest 裸跑（目标库非
`*_test*` 即 SystemExit）。**测试必须走 `./run_tests.sh`（unittest 逐文件隔离 +
本地库注入），禁止裸跑 pytest / unittest / python -c 直连。**

## 9. 数据源铁律速查

- Tushare 基金代码一律 `{code}.OF`（**禁止**按 A 股规则判 SH/SZ——519981 会被误判 .SH）。
- iFund detail `fund_type` 恒 `non_stock` 无区分度，权威类型在 `/api/fund/list` 的 `type`。
- QDII 判断只扫名称/类型，禁止扫基准。
- `fund_holdings` 不可用作 ETF 血缘证据（联接基金季报穿透股票/债券）。
- 区间收益唯一标准 `app/returns.py`（fq 前复权），禁止各处自行实现。
