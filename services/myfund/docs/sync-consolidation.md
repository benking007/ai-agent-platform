# myfund 数据同步/采集脚本盘点与按类别归并方案

> 盘点日期：2026-09-02（Asia/Shanghai）  
> 盘点范围：`services/myfund/scripts/`、相关 `app/` 调用链、root crontab、落盘的 systemd unit，以及 fin-data / iFund 的对应能力。  
> 盘点口径：只读静态检查当前工作树（包括未提交内容）；未运行任何 myfund 脚本、测试、迁移或采集任务，未访问任何数据库，未执行服务启停。本文只是后续实施方案，不代表已经迁移或停用任务。

## 1. 结论摘要

`scripts/` 中共有 43 个 Python/JavaScript/shell 代码入口或辅助文件；其中真正承担同步、采集、数据/Schema 迁移的核心入口为 10 个，另外 33 个是 MCP/只读桥、冒烟、测试编排、部署或诊断辅助，不应混入生产数据同步清单。

核心 10 项的主归属结论：

| 主归属 | 数量 | 项目 |
|---|---:|---|
| → fin-data | 3 | `refresh_quotes.py`、`refresh_market_cap.py`、`sync_security_catalog.py` |
| → ifund | 0 | 当前脚本层没有公募基金主数据采集器；公募链路实际在应用内直读 iFund |
| 保留 myfund | 2 | `fetch_snapshot.py`、`migrate_schema.py` |
| 下线/废弃 | 5 | `migrate_automation_warning.py`、`migrate_chat_job.py`、`migrate_session_uuid.py`、`migrate_chat_message_to_jsonl.py`、`migrate_sqlite_to_mysql.py`（均须先核验完成状态，再从可执行入口退役） |

这里的“→ fin-data”是**数据采集与标准化主归属**，不是把 `watchlist_item` 等用户表搬到 fin-data。`refresh_quotes.py` 和 `refresh_market_cap.py` 是混合职责：外部市场数据应由 fin-data 提供统一 contract，myfund 仅保留以用户自选为范围的读取/投影逻辑；旧 cron 在消费者完成切换后下线。

脚本层没有项目需要整体迁到 iFund，不代表 myfund 没有公募重复数据。`app/fund_nav.py` / `app/fund_estimate.py` 当前按请求读取 iFund，并把原始净值副本写入 `fund_nav_cache`；后续应把公募原始事实收口到 iFund，而 `fund_estimate_cache`、`fund_estimate_error` 这类 myfund 自有估算结果仍保留在 myfund。

## 2. 核心脚本清单

### 2.1 同步/采集

| 脚本 | 数据源（直接 → 最终） | 读取与落地 | 数据类别 | cron / systemd / 应用内调用 | 主归属与建议 |
|---|---|---|---|---|---|
| `scripts/fetch_snapshot.py` | fin-data HTTP → 本地 `market_daily_kline` / XTick / Tushare A、HK 日线 | 不写 MySQL；原子写 `data/snapshots/{task_id}/{run_id}/{kind}.json` | A 股、港股任务快照；不是公募净值 | 无 root cron；`app/scripts_runner.py` → `app/automation_runner.py:_try_snapshot_injection()` 直接 import 并调用，故可被应用内定时任务和手工任务触发；systemd 仅因承载应用而间接触发 | **保留 myfund**。快照是任务运行产物，属于业务编排；行情事实继续只读 fin-data。不得迁到 iFund |
| `scripts/refresh_quotes.py` | fin-data `/api/v1/realtime/quotes` → 腾讯；52 周数据再经 XTick、Tushare ETF daily、yfinance history | 读 `watchlist_item`；upsert `quote_cache`（价格、涨跌、日高低、52 周高低等） | A 股、港股、美股、场内 ETF；场外 `.OF` 不取 52 周，但仍会进入全自选批量实时请求 | root cron 每 15 分钟直接执行；应用并不调用脚本文件，但 `GET /api/watchlist/quotes` 发现 3 秒过期时会直接调用相同的 `app.quotes.refresh_quotes_for_items()`；systemd 承载该 API 路径 | **→ fin-data（取数/标准化）**；myfund 仅留用户自选范围投影。先解决 contract 与批量限制，再停 cron，避免 cron 与请求触发双写 |
| `scripts/refresh_market_cap.py` | fin-data HTTP → Tushare `stock/daily-basic.total_mv`、`etf/share-size.total_size`；HK/US 走 yfinance `web/quote.market_cap` | 读 `quote_cache`、`watchlist_item`；更新/插入 `quote_cache.market_cap` | A 股、港股、美股、场内 ETF；明确跳过场外 `.OF` | root cron 每日 02:20；未发现 systemd timer 或应用内直接调用 | **→ fin-data**。先形成统一的 `market_cap/size + currency + unit + as_of + source` contract；myfund 只按自选读取，不再自行逐标的拉取 |
| `scripts/sync_security_catalog.py` | fin-data HTTP → Tushare `stock/basic`、`hk/basic`、`us/basic`、`etf/basic` | 全量删除后写 `security_catalog` | A 股、港股、美股、场内 ETF 证券目录；ETF 虽标 `type=fund`，仍是交易所证券，不是场外公募主数据 | root cron 每日 02:10；未发现 systemd timer 或应用内直接调用；`app/watchlist.py` 搜索和添加校验读取该表 | **→ fin-data**。以 fin-data `core_instruments`（辅以 `hk_basic` / `etf_basic` 镜像）作为 canonical instrument master，myfund 改为版本化读取/缓存 |

### 2.2 Schema / 数据迁移

| 脚本 | 数据源 | 读取与落地 | 数据类别 | cron / systemd / 应用内调用 | 主归属与建议 |
|---|---|---|---|---|---|
| `scripts/migrate_schema.py` | `app.schema_mysql.MYSQL_SCHEMA`、MySQL `information_schema`、`MYFUND_DBA_*` / `MYFUND_DB_*` 环境 | 对 myfund MySQL 的 `MYSQL_TABLES` 建表并补列；当前列表实际为 **25 表**，不是部分文档中的 24 表 | myfund 用户业务 Schema / DBA 运维 | 无 cron、无 timer、无应用直接执行；运维文档要求人工 DBA 通道。systemd 启动时 `init_db()` 只以服务账号做 best-effort 的重叠补建 | **保留 myfund**，但应收敛为唯一、版本化、可审计的 myfund Schema 迁移入口。实施前修正本文第 6 节列出的脚本缺陷 |
| `scripts/migrate_automation_warning.py` | 当前 myfund MySQL/SQLite schema | 给 `automation_run.warning` 补列 | 用户业务数据 / 一次性 Schema 迁移 | 无 cron/systemd 直接调用；`init_db()` 已调用相同 `ensure_automation_run_warning_column()` | **下线/废弃**。确认各环境列已存在后，保留迁移记录，不再保留独立可执行入口 |
| `scripts/migrate_chat_job.py` | 当前 myfund MySQL/SQLite schema | 创建或重建 `chat_job` | 用户业务数据 / 一次性 Schema 迁移 | 无 cron/systemd 直接调用；`init_db()` 和 chat_job CRUD 均调用同一 `ensure_chat_job_table()` | **下线/废弃**。注意底层 ensure 在旧 `session_id` 为整数时会 DROP + CREATE，并非只有 `CREATE IF NOT EXISTS` |
| `scripts/migrate_session_uuid.py` | 当前 `chat_session`、`chat_job` | 给 `chat_session.session_uuid` 回填 UUID/唯一索引；创建或重建 `chat_job` | 用户业务数据 / 一次性 Schema+数据迁移 | 无 cron/systemd 直接调用；`init_db()` 已运行相同 ensure 函数 | **下线/废弃**。先核对所有 session 已回填、唯一索引存在及 chat_job 数据无需旧结构恢复 |
| `scripts/migrate_chat_message_to_jsonl.py` | `chat_session`、`chat_message` | 不写目标 MySQL 表；把消息导出至 `data/sessions/{session_uuid}.jsonl`，并可能先修改 `chat_session` schema/数据 | 用户业务数据 / 一次性存储迁移 | 无 cron/systemd/app 直接调用；仅文档/人工入口 | **下线/废弃（完成核验后）**。在全量行数/会话数、抽样顺序与文件完整性对账前不可删除；已有文件即跳过会掩盖半文件 |
| `scripts/migrate_sqlite_to_mysql.py` | 本地 `data/myfund.db` 的同名表 | 对当前 `MYSQL_TABLES` 逐表 `DELETE` 后批量写 myfund MySQL；`--recreate` 可 DROP 全表再建；时间字段统一 +8h | 一次性 SQLite→MySQL 迁移，混合用户业务、缓存与目录数据 | 无 cron/systemd/app 调用；运维文档人工入口 | **下线/废弃（完成核验后）**。先固化历史迁移报告/备份/恢复办法；不得作为日常同步或灾备恢复工具直接复用 |

`MYSQL_TABLES` 当前 25 表为：`chat_job`、`chat_message`、`chat_session`、`notification_outbox`、`notification_binding`、`notification_channel`、`subscription`、`watchlist_item`、`watchlist_group`、`user_point_transaction`、`user_point_account`、`user_memory`、`automation_confirm`、`automation_run`、`automation_task`、`message_channel`、`task_template`、`model`、`quote_cache`、`security_catalog`、`fund_estimate_error`、`fund_estimate_cache`、`fund_nav_cache`、`gold_close_cache`、`user`。

## 3. 调用关系与真实调度面

### 3.1 root crontab（生产静态配置）

| 时间 | 入口 | 环境/日志 | 结论 |
|---|---|---|---|
| `10 2 * * *` | `scripts/sync_security_catalog.py` | source `/etc/myfund-prod.env`；`logs/security_sync.log` | 直接生产调用方，切换目录能力前不可先删 cron |
| `*/15 * * * *` | `scripts/refresh_quotes.py` | source `/etc/myfund-prod.env`；`logs/refresh_quotes.log` | 与 API 请求触发的 3 秒 stale 刷新并存 |
| `20 2 * * *` | `scripts/refresh_market_cap.py` | source `/etc/myfund-prod.env`；`logs/market_cap.log` | 直接生产调用方 |
| `30 2 * * *` | `backup/scripts/myfund_daily_backup.sh` | 仓库 backup 日志 | 是备份，不属于本次同步脚本归并；改表归属时必须同步调整备份范围 |

未在检查到的 `/etc/systemd/system`、系统 unit 目录或 cron 目录中发现上述迁移脚本、`fetch_snapshot.py` 的 timer/unit 直接调用。这里的“未发现”仅覆盖本机已检查的静态配置；外部编排平台、其他账号 crontab 或其他主机仍需在实施前列入变更单确认。

### 3.2 systemd 与应用内触发

- `/etc/systemd/system/myfund.service` 只启动 `uvicorn app.main:app`（8010），并声明 `After=fin-data.service ifund.service`；它不直接执行三条同步 cron。
- FastAPI lifespan 执行 `init_db()`、启动 `app.scheduler.scheduler_loop()`，并拉起 `user_data_mcp.py` 与 `ifund_mcp.mjs` 两个 stdio 子进程。
- `scheduler_loop()` 调度的是 myfund 用户自动化任务；任务统一执行链会调用 `fetch_snapshot.run_fetch()`，因此 `fetch_snapshot.py` 是**应用运行时依赖**，不能按“无 cron”误判为闲置脚本。
- `GET /api/watchlist/quotes` 遇到缓存超过 3 秒会异步调用 `refresh_quotes_for_items()`；这与 15 分钟 cron 写同一 `quote_cache`，是两个独立触发面。
- systemd 启动的 `init_db()` 会调用 `ensure_automation_run_warning_column()`、`ensure_chat_job_table()`、`ensure_chat_session_uuid_column()`；三个同名迁移脚本是重复入口，而非 systemd 对脚本的直接调用。

## 4. 非同步脚本完整排除清单

下表覆盖核心 10 项以外的 33 个代码文件。它们仍可能访问 API、写测试数据或生成本地证据，但不承担生产数据域同步；归并时不得把“冒烟有副作用”误当成“同步任务”。所有项目均未发现 root cron/systemd timer 直接调用。

| 脚本 | 数据源 | 直接/间接落地 | 类别 | 调用关系与处置 |
|---|---|---|---|---|
| `scripts/_jwt_secret.py` | 环境变量、myfund `.env` | 无 DB | 冒烟辅助 | 被多项 Playwright smoke import；非独立调度入口，保留随测试工具治理 |
| `scripts/clarify_round_smoke.py` | `https://myfund.work` UI/API | 间接产生 chat/session/job/automation 业务数据及截图 | 用户业务冒烟 | 人工；不归数据域，运行需显式测试账号/清理策略 |
| `scripts/e2e_watchlist.py` | 本机 myfund 8010 API、经应用访问上游 | 间接写 `user`、`watchlist_group`、`watchlist_item`、`quote_cache`、`automation_*`；脚本注明测试用户残留 | 用户业务 E2E | 人工；不是同步器 |
| `scripts/f123_smoke.py` | 本机 myfund API；iFund/fin-data 经应用；并直接 `get_conn()` | 直接插 `user`，间接写 watchlist、automation/run、基金缓存/产物；默认不删除测试用户 | 公募业务冒烟 | 人工；高副作用测试，不纳入同步 cron |
| `scripts/fin_data_mcp.mjs` | fin-data OpenAPI 与只读 GET | 无 MySQL；会写 `.fin_data_openapi_cache.json` | 非公募多域只读 MCP 桥 | 仅测试/人工引用，未发现应用注册；评估与 `app.agent_tools` 原生 fin-data 工具重复后再决定保留或废弃 |
| `scripts/fix_create_chain_smoke.py` | 生产 Web UI + 本机 8010 API | 间接写 chat/session/automation | 用户业务 UI 冒烟 | 人工；不是同步器 |
| `scripts/flicker_chat_send.py` | 生产 Web UI | 间接写 chat/session；写 `scripts/flicker-evidence/*.json` | UI 取证 | 人工；证据生成器 |
| `scripts/fund_watchlist_smoke.py` | iFund 8003、fin-data 8000，经 `FundDataClient` | 主流程不写净值/估算缓存（`estimate` 默认 `write_cache=False`）；黄金分支仍可能更新 `gold_close_cache` | 公募估算冒烟 | 人工；不是生产同步器，副作用需在测试说明中显式化 |
| `scripts/guides_mcp.mjs` | 本地分析指南 Markdown | 无 DB | 只读 MCP 桥 | 未发现应用拉起；当前应用直接读取 guides，评估重复后处置 |
| `scripts/h1a_smoke.py` | 本机 API、LLM/工具链 | 间接写 user/chat/session/job；含子测试调用 | 用户业务冒烟 | 人工 |
| `scripts/h1b_smoke.py` | 本机 API、LLM；直接只读 myfund DB 检查 | 间接写 user/chat/session/job/user_memory | 用户业务冒烟 | 人工 |
| `scripts/h2_smoke.py` | agent/LLM/fin-data 工具；`run_tests.sh` | 无固定业务表，可能走工具读链 | Agent 冒烟/测试编排 | 人工；不是采集器 |
| `scripts/h3_smoke.py` | fin-data、Web 搜索/抓取、agent；`run_tests.sh` | 无固定业务表 | 工具路由冒烟 | 人工 |
| `scripts/h4_smoke.py` | agent/LLM、Web 构建/浏览器；`run_tests.sh` | 本地截图/构建产物 | 交互冒烟 | 人工 |
| `scripts/h5_smoke.py` | 生产 Web UI | 可能间接读写 chat/session/job | UI 冒烟 | 人工 |
| `scripts/h6_smoke.py` | 生产 Web UI/API | 主要读取会话状态，UI 交互可能产生业务数据 | UI 冒烟 | 人工 |
| `scripts/h7_shots.py` | 生产 Web UI | 本地截图 | UI 取证 | 人工；无数据同步 |
| `scripts/h7_smoke.py` | 生产 Web UI | 可能间接写 chat/session/job；本地截图 | UI 冒烟 | 人工 |
| `scripts/ifund_mcp.mjs` | iFund 8003 只读 API | 无 myfund MySQL | 公募只读 MCP 桥 | **应用 lifespan 直接拉起**；保留 myfund 作为 iFund 消费适配器，不是采集/迁移脚本 |
| `scripts/p2a_smoke.py` | 代表性 fin-data/iFund/本地工具 | 无固定落库表 | 工具冒烟 | 人工 |
| `scripts/p2b_smoke.py` | agent/LLM/工具链 | 无固定落库表 | Agent 冒烟 | 人工 |
| `scripts/p3_smoke.py` | 本机 myfund API、agent/LLM；DB 只读核对 | 间接写 user/chat/session/job/point transaction；临时上传文件 | 用户业务冒烟 | 人工 |
| `scripts/p4_smoke.py` | mock + 真实 LLM judge | 无金融数据表 | Agent/角色冒烟 | 人工 |
| `scripts/p5_smoke.py` | 本地指南、fin-data/agent | 无固定落库表 | 投研链路冒烟 | 人工 |
| `scripts/probe_deps.js` | `/root/workspace/agim` 本地源码树 | 无 DB | 依赖诊断 | 人工；应归工具/诊断类，不属于数据同步 |
| `scripts/setup_mail.sh` | apt/系统配置/互联网包源 | 修改系统邮件服务配置（若执行） | 部署脚本 | 人工且高副作用；与金融数据归并无关 |
| `scripts/setup_mail_v2.sh` | apt/系统配置/互联网包源 | 修改系统邮件服务配置（若执行） | 部署脚本 | 人工且高副作用；与金融数据归并无关 |
| `scripts/sidebar_admin_group_smoke.py` | 生产 Web UI | 本地截图/localStorage；无固定 DB 写入 | UI 冒烟 | 人工 |
| `scripts/sidebar_notify_order_smoke.py` | 生产 Web UI/API | 本地截图/localStorage；主要读取用户资料 | UI 冒烟 | 人工 |
| `scripts/smoke_e2e.sh` | 本机 myfund 8010 API | 间接写/删 `automation_*` 等测试业务数据 | E2E 冒烟 | 人工；不是同步器 |
| `scripts/user_data_mcp.py` | myfund MySQL 只读连接或 SQLite `mode=ro` | 只读 `watchlist_group`、`watchlist_item` | 用户业务只读 MCP 桥 | **应用 lifespan 直接拉起**；保留 myfund，非同步器 |
| `scripts/verify.sh` | 本地源码、测试、前端构建 | 测试库/构建产物，按设计不应访问生产 | 质量门禁 | 人工；本次未运行。myfund 测试仍只能通过 `./run_tests.sh` 所建立的隔离链路 |
| `scripts/websearch_smoke.py` | SearXNG、Web、agent/LLM | 无固定 DB 表 | Web 工具冒烟 | 人工 |

`scripts/` 下的 PNG、HTML、Markdown、`flicker-evidence/`、`__pycache__/` 等是证据、说明或运行产物，不是代码入口；`.fin_data_openapi_cache.json` 是 `fin_data_mcp.mjs` 的本地 OpenAPI 缓存，不是金融事实表。

## 5. 与 fin-data / iFund 能力重叠

| myfund 入口/旁路 | 已有上游能力 | 重叠判断 | 目标边界 |
|---|---|---|---|
| `refresh_quotes.py` + `app.quotes` | fin-data `/api/v1/realtime/quotes` 已封装腾讯实时行情；`/api/v1/xtick/kline-market`、`/api/v1/tushare/etf/daily`、`/api/v1/web/history` 已提供 52 周数据来源 | myfund 没有独立外部源，主要重复做 symbol 映射、限速、52 周聚合和缓存写回；请求触发与 cron 还重复执行 | fin-data 输出统一 quote/extrema contract；myfund 只关联 `watchlist_item` 并保留必要的用户读模型，不保留另一套源站策略 |
| `refresh_market_cap.py` | fin-data 已有 `market_daily_basic.total_mv`、Tushare daily-basic、ETF share-size、web/quote/yfinance | 源能力已齐，但跨 CN/HK/US/ETF 的统一单位/币种/as-of contract 尚未收口 | fin-data 提供统一市值/规模字段并记录 provenance；myfund 不再自行做万元→元和逐标的 fallback |
| `sync_security_catalog.py` | fin-data 已有 `core_instruments` 目标模型及 stock/hk/us/etf basic 路由/镜像 | myfund 的 `security_catalog` 是另一个证券主目录，且每日全量重建 | fin-data 为唯一证券目录；myfund 搜索/添加校验读 API 或版本化本地投影。场外公募目录仍由 iFund 提供 |
| `fetch_snapshot.py` | fin-data `market_daily_kline`、XTick market/local、Tushare A/HK daily | 取数能力完全在 fin-data；myfund 唯一职责是把某次任务输入固化为文件产物 | 保留 myfund 快照编排和文件生命周期；fin-data 不感知 `task_id/run_id` |
| `app/fund_nav.py` / `app/fund_estimate.py`（非脚本旁路） | iFund 已有基金目录、详情、持仓、`fund_nav` 三净值及日常 cron；主源东财 F10，降级 AkShare/东财 JS，复权补充 Tushare | myfund 按请求直读 iFund 是正确方向；`fund_nav_cache` 仍复制原始公募事实，区间收益已改为直读 iFund `fund_details` | 原始净值/详情/持仓 **→ iFund**；myfund 仅留 60 秒进程缓存和业务估算结果。Tushare fund/nav 只作 iFund/交叉验证兜底，不成为 myfund 主源 |
| `fund_estimate_cache` / `fund_estimate_error` | iFund 不提供 myfund 的盘中估算、偏差学习或用户展示策略 | 非重复，是 myfund 业务派生数据 | **保留 myfund**；必须在字段中记录输入源版本/as_of，避免把派生值误当基金事实 |
| `gold_close_cache`（非脚本旁路） | fin-data 已有贵金属实时/日度/快照能力与 `gold_*` 数据 | myfund 在估算路径持久化 AU9999/AUTD 收盘涨跌，是非公募事实副本 | 原始黄金收盘事实 **→ fin-data**；myfund 可保留估算时使用的输入引用或短 TTL 读缓存 |
| 三个细粒度 Schema 脚本 | `app.db.init_db()` 已运行同一 ensure；`migrate_schema.py` 又做统一 DDL | 重复入口，且服务启动与 DBA 通道的权限/行为不一致 | 独立细粒度脚本退役；myfund 只保留版本化 DBA migration，应用启动只校验/告警，不承担生产 DDL |

特别说明：`fetch_snapshot.py` **不是** iFund 净值采集的重复实现。它只接受 `market=a/hk` 的证券 K 线并写任务快照；把它归到 iFund 会破坏既定域边界。真正与 iFund 重叠的是应用内的 `fund_nav_cache` 原始净值副本，而非该脚本。

## 6. 实施前必须处理的风险

| 风险 | 静态证据/影响 | 控制措施 |
|---|---|---|
| cron 调用方断裂 | 三条 root cron 直接引用原脚本绝对工作目录；先移动/删除会立刻停止更新 | cron 是最后切换项；先部署新能力、影子比对、切消费者，再逐条 disable，至少观察两个交易周期后归档 |
| `security_catalog` 被清空或部分市场消失 | `_upsert_many()` 无条件先 `DELETE FROM security_catalog`；所有上游失败时 `mapped=[]` 仍会清表；单市场失败也会用不完整集合覆盖全表 | 新目录用 staging + 完整性阈值 + 原子版本切换；按市场记录成功状态，禁止空/部分快照晋升 canonical |
| 多标的快照互相覆盖 | 自动化循环对每个 symbol 使用同一 `{task_id}/{run_id}/kline_daily.json`；`os.replace` 原子但每次覆盖前一个 symbol，最终通常只剩最后一只 | contract 改为单文件多 symbol envelope，或 kind/path 含规范化 symbol；切换前用多标的任务做只读/隔离环境验收 |
| quote 双触发和空值覆盖 | root cron 全量刷新；API 3 秒 stale 又异步刷新。quote 缺失时 upsert 对 `price/change/day_*` 使用无条件覆盖，可能把旧值写成 NULL | 单一刷新所有者 + 分布式/DB 租约；定义 patch 语义，失败/缺字段不覆盖旧值；运行状态可观测 |
| 批量上限不匹配 | myfund 把全部 `watchlist_item` 一次传给 realtime；fin-data `/realtime/quotes` 上限 100 | myfund 或 fin-data client 显式分片、限并发、合并部分失败；记录请求覆盖数与返回覆盖数 |
| 数据表归属混淆 | `quote_cache` 同时含用户范围投影和通用市场字段；`fund_nav_cache`/`gold_close_cache` 是原始事实副本 | 逐字段判定 canonical、projection、derived；用户关系留 myfund，原始市场/基金事实分别归 fin-data/iFund，禁止跨库直接写 |
| symbol、市场与基金类别混淆 | 场内 ETF 在目录中是 `type=fund`，场外基金也用 `fund`；`.OF` 仅在部分函数跳过；CN/HK/US 前缀/后缀规则分散 | 建统一 instrument id/market/exchange/asset_type contract；明确 `listed_etf` 与 `otc_public_fund`，禁止只靠 `type=fund` 分流 |
| 单位、币种、时点不明确 | A 股 total_mv 与 ETF total_size 从“万元”乘 10000，HK/US web market_cap 未持久化 currency；`quote_cache` 无 source/as_of/unit | 上游响应必须包含 `value/unit/currency/as_of/source`，消费者不再自行猜单位；空值不覆盖 |
| 凭据跨域 | myfund cron source `/etc/myfund-prod.env`，fin-data/iFund 使用各自 prod env；迁移脚本还支持 DBA 凭据 | 新任务只拿本域最小权限；myfund 不持有 fin-data/iFund 写凭据；DBA migration 与服务账号彻底分离，日志不打印 secret |
| 一次性迁移的破坏性与伪 dry-run | SQLite→MySQL 逐表 DELETE，`--recreate` DROP 全表；即使 `--dry-run` 也会创建 MySQL 连接。脚本文案“24 表”已落后于当前 25 表 | 退役前封存校验报告与哈希；如需恢复，另做受控恢复 runbook，不复用旧脚本裸跑；任何演练只在隔离测试库 |
| JSONL 导出幂等不完整 | 目标文件存在即整 session 跳过；若前次只写了一部分，重跑不会修复 | 使用临时文件+原子 rename、消息数/hash manifest 和可重建策略；核验完成后再退役 |
| `migrate_schema.py` 并非可靠版本迁移 | `expected` 字典重复定义 `chat_session`，后一个 `session_uuid` 会覆盖前一组列；脚本未覆盖 `app_settings`、`automation_config` 等启动时另建表；无迁移版本表 | 在实施阶段改造成有版本号、checksum、up/down/verify 的迁移清单；应用启动只做 schema version check。本文阶段不修改代码 |
| iFund 上游稳定性 | iFund 已有 20:00/08:00/12:00 净值 cron，但现有 review 记录连接/FD、并发和多入口风险 | myfund 切掉原始净值副本前，先完成 iFund 水位、连接池、成功/no-data 状态与质量 SLA；不能因“已有接口”直接删缓存 |
| 未纳管调用方 | 本次只检查本机 root cron、常见 cron/unit 路径和仓库引用，不能证明其他账号/主机/外部平台无调用 | 变更前用部署清单、全主机 crontab/timer、日志访问者和 owner 签字做最终调用方审计 |

## 7. 建议实施顺序

### 阶段 0：冻结事实与定义验收口径

1. 指定唯一 owner：公募事实=iFund，非公募事实=fin-data，用户关系/任务/派生估算=myfund。
2. 为 instrument、realtime quote、52 周高低、市值/规模、公募净值定义版本化 contract，必须含 symbol/market/type、单位、币种、as_of、source、空值/错误语义。
3. 建立现状基线：每条旧任务的目标数、返回数、落库数、最新时间、失败数；只在隔离环境验证，不用生产库跑测试。

### 阶段 1：先补齐上游 canonical 能力

1. fin-data：把 `core_instruments` 做成可分页、带版本/完整性门槛的三地+场内 ETF 主目录。
2. fin-data：提供批量 quote/extrema/market-cap contract，解决 100 条分片、HK/US 币种、ETF size 与市值语义，不让 myfund 自行拼源。
3. iFund：确认 `fund_nav`、`fund_details`、`fund_holdings` 的水位、质量与 SLA；先处理其现有同步 review 中的资源泄漏/失败闭环问题。

### 阶段 2：切换 myfund 读路径，保留可回退影子

1. `security_catalog`：新读路径先 shadow 比较代码数、市场覆盖、名称/交易所差异；达标后搜索/添加校验改读 fin-data。
2. quote/market cap：myfund 只按 `watchlist_item` 请求上游并生成用户投影；短期保留旧 `quote_cache` 作为回退，不允许 fin-data 读取 myfund 用户表。
3. 公募：读 iFund 原始净值/详情/持仓；`fund_nav_cache` 降为短 TTL/兼容层后移除持久事实职责；保留 `fund_estimate_cache` 与误差学习表。
4. 快照：保留 myfund 文件产物，修复多 symbol contract 后只从 fin-data 取 K 线；不迁到 iFund。

### 阶段 3：逐条切断旧调度

1. 先切 `sync_security_catalog.py` 的消费者，再停 02:10 cron。
2. 完成统一 market-cap contract 并验证币种/单位后，停 02:20 cron。
3. 最后处理 `refresh_quotes.py`：确认请求触发/新刷新器覆盖率、限流和失败回退后，停每 15 分钟 cron，消除双触发。
4. 每条 cron 单独变更、单独观察、可单独恢复；不要一次删除三条。

### 阶段 4：退役一次性迁移入口

1. 核验 `automation_run.warning`、`chat_job`、`chat_session.session_uuid` 在所有目标环境的 schema/data 状态。
2. 对 JSONL 导出做会话数、消息数、顺序、hash 抽样；对 SQLite→MySQL 保存最终表级对账和备份恢复说明。
3. 将完成的迁移记录转为不可误执行的历史文档/版本记录，再从运维入口移除；`migrate_schema.py` 替换为正式版本迁移体系后才成为唯一 DBA 入口。

### 阶段 5：监控与收尾

1. fin-data/iFund 各自监控 freshness、coverage、source、fallback、no-data、rate-limit、attempt、watermark；myfund 只监控消费延迟与用户投影命中率。
2. 连续至少两个交易周期无差异、无旧日志增长、无调用方访问后，才允许移动/归档旧文件。
3. 同步更新备份、灾备、凭据、runbook 和 dashboard，确保表归属改变后没有“备份仍成功但漏了 canonical 数据”的假象。

## 8. 证据索引

- myfund 核心脚本：`scripts/fetch_snapshot.py`、`scripts/refresh_quotes.py`、`scripts/refresh_market_cap.py`、`scripts/sync_security_catalog.py`、`scripts/migrate_*.py`。
- myfund 运行调用链：`app/main.py:78`、`app/scheduler.py:270`、`app/automation_runner.py:1387`、`app/scripts_runner.py:1239`、`app/watchlist.py:275`、`app/quotes.py:138`、`app/fund_nav.py:96`、`app/fund_estimate.py:1360`、`app/db.py:901`。
- myfund Schema：`app/schema_mysql.py:29`（25 表）与 `app/schema_mysql.py:111` / `:124` / `:418`。
- 本机调度：`/var/spool/cron/crontabs/root:60`、`:63`、`:66`；`/etc/systemd/system/myfund.service:3`、`:11`。
- fin-data 对应能力：`services/fin_data/services/realtime_quotes.py`、`routes/realtime_routes.py:89`、`routes/xtick_routes.py:156`、`routes/web_quote_routes.py:397`、`migrations/phase1_schema.sql:6`、`:75`、`:95`；现有审查 `services/fin_data/docs/sync-review-findata.md`。
- iFund 对应能力：`/root/workspace/ifund/backend/scripts/daily_nav_sync.py`、`backend/app/fund_nav/fetch/worker.py`、`backend/app/fund_nav/fetch/eastmoney.py`、`backend/app/fund_nav/crud/nav_crud.py`；现有审查 `/root/workspace/ifund/backend/docs/sync-review-ifund.md`。

