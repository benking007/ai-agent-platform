# myfund 系统架构（2026-09-05）

> 本文从「系统构成 + 数据流 + 存储（MySQL 双引擎）+ 本地测试 + 安全」描述 myfund 全貌。
> 估算口径 / 运维与回滚 / 上线切换记录分别见 `docs/myfund-estimation.md`、`docs/myfund-ops.md`、`docs/myfund-mysql-migration.md`。
> 面向“高自由度投资策略管理平台”的目标领域模型与演进路线见 `docs/strategy-platform-architecture.md`。

## 1. 系统构成与部署拓扑

```
浏览器 (myfund.work SPA)
   │  HTTPS
   ▼
caddy (:443 反代) ──► myfund (FastAPI, 127.0.0.1:8010, systemd myfund.service)
                          │
        ┌─────────────────┼──────────────────────┐
        ▼                 ▼                      ▼
   fin-data (:8000)   iFund (:8003)         data/workspaces/{uid}/
   行情聚合/代理      公募基金主源            产物/任务包/chat 日志
   (systemd)          (systemd ifund)
```

| 组件 | 角色 |
|------|------|
| myfund | 业务后端：认证、自选、估算、自动化任务、chat 诊断、通知 |
| fin-data | 数据面聚合：腾讯 qt 实时、ASPD、Tushare 代理 + MySQL data_mirror；XTick 仅退役兼容 |
| iFund | 公募基金主源：详情/类型/持仓/净值（三净值）/ trade_dates / fund_etf_linkage |
| MySQL `myfund`（阿里云 RDS 8.0） | myfund 自身业务库（**24 表**）。默认 `DB_ENGINE=mysql`；`DB_ENGINE=sqlite` 仅回滚到 `data/myfund.db`（备份 `data/myfund.db.bak`） |
| 文件系统 | `data/workspaces/{uid}/artifacts`（产物）、`data/jobs/{id}/`（chat job 日志）、`data/tasks/{id}/`（任务包） |

进程模型：单 uvicorn 进程 + `lifespan` 内长驻 scheduler / chat sweeper（30s 调度 tick）。
无独立 worker 队列；异步任务（chat/构建/刷新）由 `background_tasks.py` 统一保留强引用、记录异常，并在停机时拒绝新任务、取消和收敛存量任务。长驻组件异常退出会把 health 对应组件标为 `degraded`。
`WORKERS`/`UVICORN_WORKERS`/`WEB_CONCURRENCY` > 1 时启动拒绝（`MYFUND_DEBUG=1` 仅告警）。

工具面：静态注册约 36 个 + user_data MCP 3 个（watchlist_*）+ iFund MCP 约 11 个（`ifund_` 前缀）。

## 2. 模块职责（app/）

| 模块 | 职责 |
|------|------|
| `main.py` | FastAPI 入口：lifespan 建表、隔离启动可选组件、监管 scheduler/sweeper，并挂载业务路由 |
| `background_tasks.py` | 进程内后台协程统一监管、异常观测和停机收敛 |
| `config.py` | 环境变量（**以 `SERVICE_DIR/.env` 绝对路径加载**；`DB_ENGINE` / `MYFUND_DB_*` / `DB_PATH`） |
| `db.py` | 建表/连接/迁移；`get_conn()` 按 `config.DB_ENGINE` 分派（mysql 默认 / sqlite 回滚） |
| `db_engine.py` | sqlite3 兼容 API + MySQL 连接池 + `adapt_sql()` 运行时方言翻译 |
| `schema_mysql.py` | 24 表 MySQL DDL（utf8mb4_unicode_ci / InnoDB） |
| `auth.py` | 注册/登录/JWT/Google OAuth；401 修复后前端清会话跳登录 |
| `watchlist.py` | 自选列表 CRUD + quote_cache 读写 + **45s 过期受监管异步刷新** |
| `quotes.py` | 行情刷新引擎：腾讯 qt 批量实时价、52 周高低（**1h TTL 缓存**，A/港/ETF 读本地日线） |
| `fund_estimate.py` | **净值估算引擎**（九类策略 + ETF 血缘 + 最近交易日锚定 + 黄金规则），含 `FundDataClient`（iFund/fin-data/tushare 数据客户端） |
| `returns.py` | 区间收益唯一标准（fq 前复权/日历月回退） |
| `proxy.py` | fin-data 代理（quote batch / dossier / search / 52w 上游） |
| `chat.py` | 首页会话应用层：创建 job、选择研究策略、重试/降级、计费和产物收口 |
| `agent_harness.py` | Chat/Automation 统一控制面合同：AgentRun identity/spec、模式分派、事件关联、SubagentRun 投影 |
| `agent_runtime.py` | Agent 执行引擎（LLM loop、工具调用、todo、上下文预算与截断保护） |
| `agent_orchestrator.py` | 交互式研究策略：规划、并行只读 child、确定性 gate、父 Agent 成稿 |
| `automation.py` | 自动化任务 CRUD + 状态机 + 异步创建收口 |
| `automation_runner.py` | 自动化 Agent transport adapter（同步兼容、受控线程、取消/观测、调用重试） |
| `automation_orchestrator.py` | 自动化编排策略（隔离 workspace、all-settled、证据 gate、补缺与最终化） |
| `scripts_runner.py` | 任务脚本化执行（task.json pipeline → subprocess 脚本链） |
| `strategy_contract.py` | 策略定义/编译执行计划的规范快照、递归脱敏与稳定指纹 |
| `build_planner.py` / `build_service.py` | creator 规划 + 异步构建（10min 超时） |
| `scheduler.py` | 30s tick：扫 due 自动化任务 + 构建巡检 |
| `notify.py` / `channels.py` | 5 通道通知（email/飞书/钉钉/微信/QQ）+ outbox + 决策链 |
| `tasksdk/` | 任务脚本数据面白名单 SDK（fin-data 8000 + iFund 8003） |
| `artifacts.py` | 产物落盘（analyses MD/HTML，write_artifact） |

## 3. 核心数据流

### 3.1 自选股实时刷新
```
前端 15s 轮询 GET /api/watchlist/quote-items
  → is_stale(updated_at, STALE_SECONDS=45)？
    → 过期：返回 stale=true + 受监管后台刷新 refresh_quotes_for_items
      → 腾讯 qt 批量实时价（1 次调用全列表）
      → 52 周高低：_52W_CACHE 命中（1h）复用；miss 读本地日线，ETF 空时 etf_daily，美股 web/history
      → upsert quote_cache
  → 前端下一轮 15s 后拉到新行情 → 行情底色条（涨红/跌绿渐隐）
```

### 3.2 基金估算
```
GET /api/fund/{code}/estimate
  → iFund detail + holdings + class（权威类型/仓位）
  → load_nav_history（iFund 三净值，adj 序列优先）
  → classify_strategy → 九类之一
  → ETF 血缘：/api/fund/{code}/linkage 命中且腾讯 ETF 行情可用 → etf_linkage（涨幅×0.95）
  → 黄金类：上海金→T+D（拒夜盘价）/ AU9999 / 伦敦金；非交易时段回落实际涨幅
  → 时间锚定：/api/trade-dates/latest（最近交易日）
  → 兜底：Tushare fund/nav（fin-data mirror）、fund/portfolio（LRU 1h）、fund/div
  → est 输出（est_change_pct/confidence/strategy/note/disclaimer/nav_date）
```

### 3.3 Chat 穿透诊断
```
POST /api/chat → job（status running）→ AgentHarness(AgentRun/v1)
  → 自适应目标判断（普通会话不再提供“研究模式”开关）
    → quick / 非资产研究：single strategy
    → focused 资产研究：1 个初始 child，最多 2 轮证据研究
    → comprehensive 资产研究：2 个初始 child，最多 3 轮证据研究
  → agent_runtime（focused child 最多 8 轮；comprehensive child 最多 10 轮）
  → 工具面：watchlist / iFund / fin-data / web / memory / todo
  → 子研究统一投影 SubagentRun/v1（父 turn 保留最终回复权）
  → 确定性 gate 逐项核验目标维度；只对未覆盖维度派发补研 child
  → 报告 Harness 检查最终正文覆盖；漏答时基于已有证据最多修订 1 次
  → 事件流（todo/tool/thinking/answer/artifact）写 data/jobs/{id}/log.txt
  → 完成：answer 落 chat_message + generate_analysis_artifacts（analyses/*.md|html）
  → 产物内容 = 最终 answer 文本（故 answer 截断 → 空壳产物，max_iter 保护线 48+）
```

研究深度是 Harness 的内部决策，不是用户协议。`research_mode` 已从公开请求 schema 删除；Pydantic 的兼容解析会忽略旧客户端残留字段，前端发送层也会主动剔除。完成状态同时要求“证据目标达成”和“读者终稿覆盖目标”，任一不满足均返回 `partial`，避免把降级单代理答案误报为完整研究。

### 3.4 自动化任务
```
创建（自定义/模板/chat 提案/run-proposal）→ status=building
  → 后台构建（creator 生成 prompt + 任务包 data/tasks/{id}/，10min 超时）
  → active → scheduler 30s 扫描 due（enabled=1 AND active）
  → 命中：冻结规范策略快照 + 编译执行计划 + 配置哈希
  → scripts_runner 执行脚本包（tasksdk 白名单）→ 证据索引与产物
  → AgentHarness(AgentRun/v1) → automation_orchestrator
  → 资产分析任务在创建/执行边界自动补齐可衡量研究维度
  → SubagentRun/v1 + 证据 gate + 最多 3 轮缺口补研 + executor 成稿
  → notify（决策链：任务指定>默认>优先级）
```

每个新 run 的 `manifest.json` 保存不可变 `strategy_snapshot`、`strategy_hash`、
`task_definition_hash` 与 `config_hash`。重复恢复只能提交相同内容；历史策略可通过
`GET /api/automations/runs/{run_id}/strategy` 由本人审计。旧 run 没有快照时明确返回 404，
不使用当前任务定义伪造历史状态。

上图是**旧任务包轨道**。含 `definition.params.workflow` 图（或 `task_type=workflow`）的任务走
**工作流轨道**：`automation_runner` 分流到 `workflow_runner.run_workflow_task`，按
「哨兵（脚本/闸门/监听源）→ 材料（因子/数据接口）→ Harness 成稿 → 通知」执行，不经过 orchestrator。
两轨共用脚本库与 `automation_run`。工作流轨道的现状、契约、评估与路线统一从
`docs/workflow-docs-index.md` 进入。

## 4. 存储（MySQL 33 表，双引擎）

生产默认 **阿里云 RDS MySQL 8.0.28**，库名 `myfund`。DDL 权威源：`app/schema_mysql.py`（`MYSQL_TABLES` 33 张，含应用配置/审计表）。迁移前曾用本机 SQLite；现 SQLite 仅作回滚和隔离测试。

| 域 | 表 |
|----|----|
| 用户 | `user` / `user_memory` / `subscription` |
| 自选 | `watchlist_group` / `watchlist_item` / `quote_cache` / `security_catalog` |
| 基金 | `fund_nav_cache` / `fund_estimate_cache` / `fund_estimate_error` / `gold_close_cache` |
| 聊天 | `chat_session` / `chat_message` |
| 自动化 | `automation_task` / `automation_run` / `automation_confirm` / `task_template` |
| 投资组合 | `portfolio` / `portfolio_snapshot` |
| 策略与评估 | `strategy` / `strategy_revision` / `strategy_binding` / `strategy_evaluation` |
| 通知 | `notification_channel` / `notification_binding` / `notification_outbox` / `message_channel` |
| 积分 / 模型 | `user_point_account` / `user_point_transaction` / `model` |

外部存储：fin-data MySQL（行情/镜像）、iFund SQLite/MySQL（基金库，**不是** myfund 业务库）、文件系统（产物/任务包/job 日志）。

### 4.1 双引擎兼容

`app/db_engine.py` 对外保持 **sqlite3 兼容 API**（`execute` / `Row` / `lastrowid` / 事务 `with`），业务代码继续写 `?` 占位符。`app/db.py` 的 `get_conn()`：

| `DB_ENGINE` | 行为 |
|-------------|------|
| `mysql`（默认） | 连接池 + `adapt_sql()` 运行时翻译 + `schema_mysql.py` 建表 |
| `sqlite`（回滚） | `sqlite3.connect(DB_PATH)`，WAL / `busy_timeout=5000` / `foreign_keys=ON` |

`adapt_sql()` 翻译要点：`?` → `%s`、字面量 `%` 转义（避免 `LIKE '%x%'` 被当成占位符）、`AUTOINCREMENT` → `AUTO_INCREMENT`、`datetime('now')` → `NOW()`、`INSERT OR IGNORE` / `ON CONFLICT` → `INSERT IGNORE` / `ON DUPLICATE KEY`、`||` → `CONCAT`、`PRAGMA table_info` → `information_schema.columns`、保留字反引号。InnoDB 死锁会使整笔事务失效，连接层不会只重试失败语句；需要重试的业务事务必须在事务边界外整体重放。

### 4.2 连接配置（键名，无明文）

> **2026-09-01 环境隔离**：生产 DB 凭据**不在** `services/invstbot/.env`——已移入
> `/etc/myfund-prod.env`（`chmod 600`，仅 root 可读），systemd `EnvironmentFile` 注入
> （在 `.env` 之后覆盖同名键）。`.env` 仅保留 `JWT_SECRET` 等非 DB 键 + `MYFUND_TEST_LOCAL_*`
> 测试键。服务账号 `myfund@%`（2026-09-10 实测含 CREATE/ALTER/INDEX，无 DROP/TRUNCATE；root 已收回，生产仅 myfund 账号可连）。
> 禁止写入源码 / 文档 / 日志。

| 键 | 说明 |
|----|------|
| `DB_ENGINE` | `mysql`（生产）或 `sqlite`（回滚） |
| `MYFUND_DB_HOST` / `PORT` / `USER` / `PASSWORD` / `NAME` | 生产库 `myfund`（RDS `192.168.0.9:3306`，账号 `myfund`，见 `/etc/myfund-prod.env`） |
| `MYFUND_ALLOW_PROD_DB_NAME` | 运维放行键（仅存于 prod.env）；`app/config.py` import 期硬闸：远程+生产库名未放行 → 拒绝启动 |
| `DB_PATH` | 仅 `DB_ENGINE=sqlite` 使用，默认 `data/myfund.db` |
| `MYFUND_TEST_LOCAL_*` | 本机 MariaDB 测试库（见 §8） |
| `MYFUND_TEST_REMOTE=1` | `./run_tests.sh` 切远程 RDS `myfund_test` |

建库：生产 / 测试库由运维预建；应用 `init_db()` 幂等 `CREATE TABLE IF NOT EXISTS`，不 DROP。
**生产 schema 变更（新表/新列）走 `scripts/migrate_schema.py`（myfund 账号）**（2026-09-10 实测 myfund 具备 CREATE/ALTER、无 DROP/TRUNCATE；
服务启动自动补列/建表通常可自愈，被拒时只告警不崩）。
**迁移台账（2026-09-16 起）**：`schema_migrations(name, applied_at, applied_by, note)` 记录 `migrations/*.sql`
是否已在本库执行。新 schema 变更一律写 `migrations/YYYYMMDD_<topic>.sql`，不再往 `init_db` 里追加 `ADD COLUMN`；
DBA 手工执行后用 `scripts/migrate_schema.py --mark-applied <文件名> --note <工单/执行人>` 登记，
`--list-migrations` 逐文件看登记状态。MySQL 模式服务启动会对**未登记**文件打 WARNING（只提醒不执行，
对纯 `ADD COLUMN`/`CREATE TABLE IF NOT EXISTS` 文件顺带探测对象是否已存在；`MYFUND_SKIP_MIGRATION_CHECK=1` 可关）。
备份与回滚：每日备份 cron 见 `myfund-ops.md` §8
（`backup/scripts/myfund_daily_backup.sh`，02:30）；回滚：`data/myfund.db.bak` + `.env` 改
`DB_ENGINE=sqlite` + `systemctl restart myfund.service`（步骤见 `myfund-ops.md` §8）。

## 5. 安全边界

- **JWT 认证**：HS256，7 天；密钥来自 `.env`（64 字节）；401 → 前端清会话跳 `/login?expired=1`
- **数据面隔离**：任务脚本仅 tasksdk（fin-data + iFund 白名单端点），禁裸网络/写文件
- **产物访问**：`/api/artifacts` 归属校验 + realpath 防穿越/符号链接逃逸 + 256KB 上限；签名 URL 绑定 avatar/artifact 用途，JWT 不进入 query string
- **运行审计**：策略、执行定义和运行配置递归脱敏后冻结并计算哈希，历史 run 不被当前配置覆盖
- **代理层**：`_proxy_get` 上游失败 502（搜索等硬依赖）；`_soft_get` 软失败降级（估算/行情）
- **估算容错**：`estimate()` 全异常兜底返回 empty_estimate，不 500
- **限流防护**：52w 1h TTL、行情 45s 过期、Tushare 走 mirror/LRU（见 ops 文档 §4）

## 6. 演进注意

- 一切收益率走 `returns.py`、估算走 `fund_estimate.py`，禁止旁路实现
- 新数据源先经 fin-data 代理接入（保持 myfund 单数据面）
- 服务重启策略：代码改动 **`systemctl restart myfund.service`**（`Restart=always`）；**禁止** `kill` / nohup / bgjob 另起 8010。前端 build 无需重启（实时 serve dist）
- 写 SQL 仍可用 sqlite3 风格（`?` / `INSERT OR IGNORE` / `||`）；新 DDL 进 `schema_mysql.py`，不要给 TEXT 列写字面量默认值（见 §8）

## 7. 本地化测试方案（核心）

日常单测**禁止打生产 RDS `myfund`**，也**不要**把全量套件默认打到远程 `myfund_test`（单次查询约 144ms，全量 30–60 分钟）。

### 7.1 本机 MariaDB（默认）

| 项 | 值 |
|----|----|
| 引擎 | 本机 MariaDB 10.11，`mariadb.service`，`127.0.0.1:3306` |
| 测试库 / 账号 | `myfund_test_local` / `myfund_test@localhost`（仅本库权限） |
| 密码 | `.env` 的 `MYFUND_TEST_LOCAL_PASSWORD`（及 `MYFUND_TEST_LOCAL_HOST/PORT/USER/NAME`），不入库 |
| `sql_mode` 对齐 RDS | `ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION`，写在 `/etc/mysql/mariadb.conf.d/99-myfund-test.cnf` |
| 连接层再叠 | `ANSI_QUOTES,PIPES_AS_CONCAT`（`db_engine.py` init_command） |

```bash
cd services/invstbot
./run_tests.sh                          # 默认本地 MariaDB；基线 57 模块 0 失败 ~91s
./run_tests.sh tests/test_db_mysql.py   # 单文件
```

`run_tests.sh` 行为：

- `DB_ENGINE=mysql`，未设 `MYFUND_TEST_REMOTE` 时注入 `MYFUND_TEST_LOCAL_*` → `MYFUND_DB_*`
- `/tmp/myfund-run-tests.lock` **flock 串行**（并行会互相 TRUNCATE）
- 套件启动时 `init_db()` **预热 schema 一次**（幂等 CREATE）；每模块子进程只 **TRUNCATE 清数据**，不 DROP/重建 24 表
- 逐文件子进程隔离（不要 `unittest discover` 一次加载——连接配置会在 import 期打架）

**环境隔离兜底（2026-09-01）**：
- `app/config.py` import 期硬闸：MySQL + 远程 + 生产库名未放行 → `RuntimeError`（任何进程生效）
- `conftest.py`：pytest 裸跑目标库非 `*_test*` → `SystemExit(3)`（run_tests.sh 走 unittest，另由
  config 硬闸兜底）
- 生产凭据在 `/etc/myfund-prod.env`（root-only），`.env` 无生产 DB 键——测试/裸跑进程拿不到钥匙
- **测试必须走 `./run_tests.sh`**；禁止裸 `python -m pytest` / `unittest` / `python -c` 直连

### 7.2 远程 RDS `myfund_test`（上线前最终兼容）

```bash
MYFUND_TEST_REMOTE=1 ./run_tests.sh     # 走 .env 的 RDS + 库名 myfund_test
```

日常勿打。用途：确认 MariaDB 10.11 与 RDS 8.0.28 方言/严格模式一致。

### 7.3 基线

| 门禁 | 结果 |
|------|------|
| 本地 `./run_tests.sh` | 57 模块 0 失败，约 91s |
| `bash scripts/verify.sh --python-only` | `ruff_check=0`；`ruff format` 为既有债（不挡门禁） |

偶发 fin-data MCP / automation summarize flake 与本迁移无关。

## 8. 迁移踩坑（写代码时对照）

| 现象 | 根因 | 处理 |
|------|------|------|
| 1101 `BLOB, TEXT, GEOMETRY or JSON column can't have a default value` | MySQL 8.0 禁止 TEXT 列字面量默认值 | schema 去掉 TEXT 默认 / 短列改 `VARCHAR` / 写入路径显式给值。`adapt_sql` 对 `DEFAULT ''` 会包成 `DEFAULT ('')`，新表仍优先不给 TEXT 默认 |
| 1265 / 1292 / 1366 截断或非法值 | 严格模式把 `''` / `nan` / `inf` 写入 `DOUBLE` 当错误 | `quotes.py` / `fund_estimate.py` 的 `_num()` 拒绝空串与非有限数，存 **NULL** |
| `\|\|` 拼接失败 | SQLite 字符串 `\|\|` ≠ MySQL（即便开了 `PIPES_AS_CONCAT`，字面量与标识符仍要稳） | `adapt_sql` 把 `\|\|` 改成 `CONCAT(...)` |
| `?` vs `%s` | pymysql 用 `%s`；`LIKE '%stats%'` 的 `%` 会被当成占位符 | 先 `%` → `%%`，再 `?` → `%s` |
| lastrowid 指到已删行 / 401 | 连接级 `insert_id()` 是 session 残留（TRUNCATE / INSERT IGNORE 后仍可能非 0） | 只用**本次 cursor** 的 `lastrowid` |
| 死锁 1213 | InnoDB 事务交叉；死锁后整笔事务已回滚 | 连接层不重试单条语句；由业务服务在完整事务边界外整体重放，并保证幂等 |
| 远程全量极慢 | RDS RTT ~144ms/查询 | 日常走本机 MariaDB；远程仅最终兼容 |

数据迁移脚本：`scripts/migrate_sqlite_to_mysql.py`（时间字段按 UTC+8h 校正）。存量 `data/myfund.db` 迁移后改名为 `.bak`，不删除。
