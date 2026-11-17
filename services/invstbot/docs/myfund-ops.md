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

### 2.1 SIGTERM 与长连接收敛（2026-11-03）

Uvicorn 0.52.4 先排空 HTTP 连接/请求，再发 `lifespan.shutdown`。用户事件 SSE 长期保活，原默认请求排空没有期限，会阻止应用进入关闭阶段。当前应用在 lifespan 中链式注册已有 Uvicorn 信号处理器，SIGTERM/SIGINT 到来时先在事件循环中关闭任务接收、唤醒用户流和分析流，使生成器退出；原 Uvicorn 信号语义保留。单独断开 SSE 不把后台分析标为完成，也不改回放游标。

关闭时先并发取消调度、sweeper、消息监听等生产循环，再收敛任务、关闭 MCP 和 HTTP 客户端。应用清理共享 25 秒期限，每一步有独立等待和耗时/超时日志。一个 stopper 无响应时其余资源仍可关闭。ext-watch 先置协作停止标志，停止后不发起下一项盯盘工作；已经发出的通知仍补写 receipt。

`deploy.sh` 两种启动模板均增加 `--timeout-graceful-shutdown 15`，为仍未结束的请求提供 Uvicorn 取消兜底。应用信号通知对现有裸 `uvicorn app.main:app` unit 也生效。旧生产 unit 不会因修改模板自动更新；若补充此参数，只附加这一参数并保留现有 Host/Port/User/EnvironmentFile 等设置。systemd 的 TimeoutStopSec/KillMode/信号策略保持原值。

本机验收命令（随机回环端口、合成 ASGI、真实两类 SSE 及 SIGTERM，不初始化生产组件或数据库）：

```bash
.venv/bin/python scripts/test_graceful_shutdown_local.py
```

该测试刻意保留 Uvicorn 无上限的请求排空配置，2026-11-03 本机约 0.24 秒完成 lifespan，未用 SIGKILL。该耗时仅代表本机合成流测试。取消 `to_thread` 不能终止物理线程，Python 默认 executor 退出仍会等待已经开始的同步 I/O；现有 MySQL/行情/通知超时继续约束其等待。日志中的 `thread_still_running`、`underlying_io_may_still_run` 明确保留这一状态，不把有界 await 当作线程已结束。

上线验收仍需值班记录真实 restart 秒数、完整 shutdown 日志、前后 PID、是否 SIGKILL，以及 `/api/health`。本次代码修复未执行线上 restart，也未调整 systemd 超时或生产环境变量。

本次隔离回归共 1366 项，失败仍为原 main 基线的 11 个断言失败及 8 个错误，没有新增失败；3 项真实 MySQL 条件测试跳过。新的信号/流清理、独立关闭步骤、ext-watch 停机及台账核验测试通过，尚不能替代真实主机的停机和 schema 验收。

### 2.2 遗留迁移台账核验（2026-11-03）

对象由启动自举或人工迁移建成后，仍需登记 `schema_migrations`。以下命令在部署后的既有 DBA 凭据环境中由值班执行；本次本地修复没有修改线上台账：

```bash
.venv/bin/python scripts/migrate_schema.py --list-migrations
.venv/bin/python scripts/migrate_schema.py --reconcile-ledger --note 'verified deployed schema 2026-11-03'
.venv/bin/python scripts/migrate_schema.py --list-migrations
```

`--reconcile-ledger` 只核验以下四个固定版本：

- `20261026_mybot_model_stream.sql`
- `20261027_mybot_web_push.sql`
- `20261028_connector_notion_oauth.sql`
- `20261103_mybot_transcript_compaction.sql`

核验包括 SQL 文件指纹、所声明列的类型/可空性/默认值、自增及自动更新时间、主键和命名索引的顺序/唯一性/前缀，以及本迁移新建表的 InnoDB/utf8mb4 存储契约。仅 ALTER 的既有表不被强套新表存储要求。模型流迁移中的固定 PREPARE/EXECUTE 用只读 schema 后置条件核验，不执行动态 SQL。这四个版本没有真实数据 UPDATE；其它数据修复不会仅凭表存在被确认。

完整 `present` 才写台账。`missing`、`unknown`、`changed` 会列出诊断并返回非零，已核验通过的其它条目可独立登记。也可用 `--mark-present FILE...` 精确选择；未审阅文件不会自动登记。重复执行保持幂等，已登记项不重复写。`--list-migrations`、`--verify-only` 不创建台账表、不执行 DDL；核验登记模式在台账表不存在时最多创建该台账表，不修改业务表。

已知对象缺失或定义不兼容时，保留告警并单独安排迁移。旧 `--mark-applied` 继续保留人工登记语义；此遗留优先使用带核验的新模式。使用 `--unmark-applied FILE` 可撤销错误登记，该操作只影响台账。台账对齐无需重启服务，禁止为消告警裸跑默认全量迁移。

## 3. 发布流程（前端）

InvstBot / MyBot 产品面默认读 `apps/mybot-web/dist`（`FRONTEND_DIST` 可覆盖绝对路径）。`/api/health` 的 `frontend_build` 取该目录 `assets/index-*.js` 指纹。build 后由后端直接 serve（**无需重启后端**）：

```bash
cd apps/mybot-web && npm run build
# 验证：curl -s :8010/api/health | jq .frontend_build  ← 应显示新 hash
# 用户侧：强刷 Ctrl+F5 拿新产物
# 若仍需临时 serve 旧 myfund-web：FRONTEND_DIST=/abs/path/apps/myfund-web/dist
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
cd /root/workspace/ai-agent-platform/services/invstbot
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
cd /root/workspace/ai-agent-platform/services/invstbot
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
