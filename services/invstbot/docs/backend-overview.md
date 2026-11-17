# InvstBot 后端概览（原 myfund 后端）

自选股 / 自选基金 + 自动化任务（异步创建 → 脚本化执行 → 多通道通知）后端。
FastAPI 服务，端口 **8010**（原 8002 已被 resonance.service 常驻占用，故迁移至 8010；PRD 8.3 中的 8002 以实际部署为准），
金融数据全部由 fin-data 服务（`services/fin_data`，端口 8000）代理提供。

MyBot 微投研支持提示词生成、浏览器自测、账号应用库、沙箱运行及匿名分享；
行情、基础分析、公开网页与只读 MCP 通过受控数据桥读取。
浏览器环境、后台 MCP 白名单及部署验收见 [微投研部署与接口说明](docs/mybot-micro-research.md)。

## 目录结构

```
services/invstbot/
├── app/
│   ├── __init__.py
│   ├── main.py          # FastAPI 入口（lifespan 自动建表）
│   ├── config.py        # 环境变量配置（端口/上游/JWT/重试/熔断/tasks_root 等）
│   ├── db.py            # get_conn() 按 DB_ENGINE 分派（mysql 默认 / sqlite 回滚）+ 建表/迁移
│   ├── db_engine.py     # sqlite3 兼容 API + MySQL 连接池 + adapt_sql() 方言翻译
│   ├── schema_mysql.py  # 33 表 MySQL DDL
│   ├── auth.py          # 注册 / 登录 / JWT / Google OAuth / /api/user/me
│   ├── watchlist.py     # 自选列表 CRUD（stock / fund）
│   ├── automation.py    # 自动化任务：CRUD + 异步创建 + 状态机 + run/confirm/approve/rebuild
│   ├── automation_runner.py  # 调度执行器：LLM harness（executor/summarize 角色）+ 通知收尾
│   ├── scripts_runner.py     # 任务脚本化执行：task.json pipeline → subprocess 脚本链
│   ├── strategy_contract.py  # 规范策略快照、递归脱敏与稳定指纹
│   ├── background_tasks.py   # 进程内后台任务监管、异常观测与停机收敛
│   ├── build_service.py      # 异步构建：submit_build / run_build / 构建超时巡检
│   ├── build_planner.py      # creator 规划：生成 prompt + 抽取参数 + 组装任务包（M2）
│   ├── package_view.py       # 任务包只读浏览 API（目录树 / 文件内容，含安全防护）
│   ├── scheduler.py     # 调度 tick（30s 扫描 due 任务 → 触发执行/构建巡检）
│   ├── tasksdk/         # 数据面白名单 SDK（fin-data 8000 + ifund 8003，供任务脚本使用）
│   ├── channels.py      # 旧 PUT /api/channels/{type}（message_channel 占位）
│   ├── notify.py        # 消息通道 CRUD + email/飞书/钉钉/微信/QQ 投递 + outbox + 决策链
│   ├── proxy.py         # fin-data 代理（quote / dossier，含 composite 回退）
│   ├── chat.py          # AGIM 快速诊断（bgjob 后台执行）+ 任务状态 + 重试/熔断
│   └── tests/           # 单测（24 模块，./run_tests.sh）
├── scripts/
│   ├── agim_ask.mjs     # AGIM 诊断入口（--role creator/executor/summarize）
│   ├── verify.sh        # 编码质量门禁（ruff + 单测 + 前端 build + node 测试）
│   └── smoke_e2e.sh     # 8010 端到端冒烟（health→登录→创建→building→active→清理）
├── skills/              # fin-data 方法论 SKILL.md 副本（H3；见下方同步命令）
├── templates/task_scripts/   # 任务脚本模板库（fetch_*/compute_*/render_report/_common）
├── docs/                # 文档（dev-harness / fin-data-endpoints / 验收 / 架构等）
├── data/
│   ├── myfund.db.bak    # 迁移前 SQLite 备份（仅 DB_ENGINE=sqlite 回滚时用；生产读 MySQL）
│   ├── workspaces/{user_id}/artifacts/   # 任务产物
│   └── tasks/{task_id}/ # 任务脚本包（task.json + scripts/，见「任务脚本化」）
├── requirements.txt
├── .env.example
├── deploy.sh
└── README.md
```

## Agent skills

`skills/` 存放技能目录，分两类：

- **fin-data-* 方法论副本**（约 80 个 `SKILL.md`）：来自 `/root/workspace/skills/fin-data-*`，低频手动同步：

```bash
cp -r /root/workspace/skills/fin-data-* skills/
```

- **SkillPay 商品包**（`skills/myfund-watch`、`skills/myfund-stock-analysis`、`skills/myfund-stock-pick`，本目录是权威源）：
  登记在 `app/skillpay_registry.py`，不进站内 agent 目录，但作为官方 Bot 技能可见。随包发布用
  `scripts/package_skill.sh <name>`（输出到 `/var/www/downloads/<name>.zip`，旧包自动备份）。
  `ext_cli/myfund_watch.py` 只是兼容壳，转发到 `skills/myfund-watch`。售卖与计费的 `/ext/v1` 路由在 `services/myfund`。

InvstBot 不读工作区别的 skill 目录。

## 快速启动

```bash
cd services/invstbot
cp .env.example .env        # 按需修改（JWT_SECRET 必改；Google OAuth 第一期可留空）
bash deploy.sh install      # 建 venv + 装依赖 + 建表
bash deploy.sh start        # 后台启动（0.0.0.0:8010）
bash deploy.sh health       # 健康检查
# 其他：stop / restart / status / logs / systemd-install
```

> 生产以 systemd 托管（`bash deploy.sh systemd-install && bash deploy.sh cutover`，单元名 `invstbot-api`）。
> 角色拆分、cutover/rollback 与从 `services/myfund` 迁移运行时数据见 [README](../README.md)。

手工启动（前台调试）：

```bash
cd services/invstbot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn invstbot_api.asgi:app --host 0.0.0.0 --port 8010 --reload
```

## 环境变量（见 .env.example）

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `FIN_DATA_BASE_URL` | `http://127.0.0.1:8000` | fin-data 上游基址 |
| `MYFUND_FIN_DATA_BASE` | 同 `FIN_DATA_BASE_URL` | tasksdk 的 fin-data 基址（优先） |
| `MYFUND_IFUND_TOKEN` | 空 | iFund（:8003）PAT/JWT；无 token 时 fund() 回退 Tushare |
| `MYFUND_TASKS_ROOT` | `data/tasks` | 任务脚本包根目录（每个任务一个子目录） |
| `MYFUND_AGIM_ENABLED` | `0` | 1 时 POST /api/chat 真正后台执行 agim CLI |
| `AGIM_HOME` | `~/.agim` | agim 安装目录（bgjob wrapper 位于 `${AGIM_HOME}/scripts/bgjob`） |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | 空 | 未配置时 Google OAuth 返回 501 |
| `GOOGLE_REDIRECT_URI` | `http://127.0.0.1:8010/api/auth/oauth/google/callback` | Google 回调地址（config.py 默认值同为 8010，两处一致） |
| `JWT_SECRET` | 开发默认值 | 生产必须改（建议 `openssl rand -hex 32`） |
| `DB_ENGINE` | `mysql` | `mysql`（生产默认）或 `sqlite`（回滚）。回滚步骤见 `docs/myfund-ops.md` §8 |
| `MYFUND_DB_HOST` / `PORT` / `USER` / `PASSWORD` / `NAME` | 见 `/etc/myfund-prod.env` | 生产库 `myfund`（RDS `192.168.0.9`，账号 `myfund` 最小权限）。**2026-09-01 起凭据不在 `.env`**：在 `/etc/myfund-prod.env`（root-only，systemd 注入）。凭据只从环境变量读，禁止写入源码。日常测试走本机 `MYFUND_TEST_LOCAL_*`，勿打生产库。生产 schema 变更走 `scripts/migrate_schema.py`（DBA 通道） |
| `MYFUND_TEST_LOCAL_HOST` / `PORT` / `USER` / `PASSWORD` / `NAME` | 本机 MariaDB | `./run_tests.sh` 默认目标（库 `myfund_test_local`）。密码只写 `.env` |
| `MYFUND_TEST_REMOTE` | 空 | `=1` 时全量套件改打远程 RDS `myfund_test`（上线前兼容验证，日常勿打） |
| `DB_PATH` | `services/invstbot/data/myfund.db` | 仅 `DB_ENGINE=sqlite` 回滚路径（备份为 `data/myfund.db.bak`） |
| `MYFUND_CHAT_MAX_CONCURRENT_JOBS` | `10` | 单用户同时 running 的普通对话上限 |
| `MYFUND_CHAT_MAX_ITER` | `100` | 普通对话的 Agent 最大轮次（`get_chat_gate_config().max_rounds`：env/进程 > DB > 本默认） |
| `MYFUND_CHAT_AGENT_TIMEOUT_SEC` | `600` | 所有 attempt 共享的主执行墙钟（秒） |
| `MYFUND_CHAT_TOOL_TIMEOUT_SEC` | `120` | 规划、普通工具、慢数据源统一的外层单工具超时；工具内部不再嵌套分档 |
| `MYFUND_CHAT_FINALIZATION_TIMEOUT_SEC` | `300` | 主墙钟后最多一次独立收尾调用；不从 600s 主预算预留时间 |
| `MYFUND_CHAT_RETRY_MAX` | `5` | provider 最大尝试次数（含首次；LLMError 400 也重试） |
| `MYFUND_CHAT_RETRY_BASE_BACKOFF` | `2` | 重试指数退避基数（秒：2s/4s/8s…） |
| `AGIM_CLI_ENTRY` | `scripts/agim_ask.mjs` | AGIM 诊断入口（可覆盖为任意等价 CLI，须接受 `--prompt/--json/--timeout`） |
| `MYFUND_AGIM_NODE` | `bun` | 运行 agim 入口的 JS 运行时（见下方说明） |
| `MYFUND_WECHAT_BOT_TOKEN` | 空 | 微信 iLink 全局 bot_token（也可 `~/.agim/wechat-credentials.json`） |
| `MYFUND_PUBLIC_BASE_URL` / `APP_BASE_URL` | `http://127.0.0.1:8010` | 对外访问基址（飞书 OAuth 回调 / 二维码授权 URL；**生产须公网 HTTPS**） |
| `MYFUND_QQ_APP_ID` / `MYFUND_QQ_CLIENT_SECRET` / `MYFUND_QQ_GROUP_OPENID` | 空 | QQ 官方机器人凭据占位；设置页表单优先 |
| `MYFUND_SMOKE_USER` / `MYFUND_SMOKE_PASS` | 空 | `scripts/smoke_e2e.sh` 冒烟凭据（不写死） |

## 任务脚本化（核心机制）

每个任务可有**脚本包** `{MYFUND_TASKS_ROOT}/{task_id}/`，由创建时的异步构建自动生成（M2 creator 规划）：

```
data/tasks/{task_id}/
├── task.json          # schema v2 执行声明：{pipeline, judge, needs_harness, harness_role, retry, params, notify}
├── scripts/           # fetch_*.py / compute_*.py / render_report.py / _common.py
├── README.md          # 生成说明
└── .last_output.json  # 最近一次脚本快照（调试/模板渲染用）
```

**脚本协议**：
- 入口：`python scripts/<stage>.py --task-id N --date YYYY-MM-DD [--param k=v]`
- stdout 仅一行 JSON：`{"ok": true, "data": {...}}` 或 `{"ok": false, "error": "..."}`；日志走 stderr
- 单脚本超时由执行侧统一为 300s，task.json 的旧 `timeout_sec` 不再控制运行预算；失败默认重试 1 次
- 依赖仅限 **tasksdk + 标准库**（禁裸网络/写文件——安全白名单）

**执行决策**（`scripts_runner.py`）：
| 场景 | 行为 |
|------|------|
| 硬条件未命中 / judge 未命中 | 静默记 run（0 LLM），写快照 |
| 命中 + `needs_harness=false` | 模板渲染输出 → 产物 → 通知 |
| 命中 + `needs_harness=true` | 快照注入 → executor LLM 润色 → 产物 → 通知 |
| pipeline 失败 | 硬条件任务静默 failed；分析任务推送失败原因 |

**tasksdk**（`app/tasksdk/`）：`quote / kline / money_flow / announcements / news / fundamentals / research / gold / bond / fund / calc`；
覆盖 A 股（腾讯实时/ASPD/东财）、美股、港股、指数、黄金、债券（中债/美债收益率）、基金（iFund :8003 + Tushare 兜底）、期货期权、宏观。
数据源清单见 `docs/fin-data-endpoints.md`。

### 区间收益率口径标准（唯一计算入口）

**所有区间收益/收益率计算一律走 `app/returns.py` 公共模块**（`interval_return` / `period_returns` / `nav_change` / `annualized`），禁止各处自行实现。HTTP 入口：`GET /api/fund/{code}/returns?period=3m,6m,12m,1y,ytd&nav_type=fq&as_of=YYYY-MM-DD`。

口径（已标准化的约定）：

- **默认 `nav_type=fq`（前复权单位净值，对齐蚂蚁/天天等平台）**：`fq = accum_nav - C`，`C = 最新累计每份分红 = accum_latest - unit_latest`（iFund 无 unit 时补拉 Tushare 取单位净值；C 缺失退回累计净值口径）。000001 验证：12m = +25.02%（平台显示 25.01%）
- `nav_type=accum`：累计净值口径（含历史分红基数，涨幅被摊薄，如 000001 12m 仅 +7.28%）
- `nav_type=unit`：原始单位净值（**严格只认 unit_nav**，iFund 无该字段时返回 None，不回落 accum）
- 基准点**按日历月回退**（8/28 的 3 个月前 = 5/28），**禁止用自然日 90/180/365 回退**（曾因 5/29 大跌日误取基准导致收益率正负翻转）；`days=` 仅作兼容保留
- 基准/最新点取「≤ 目标日**最近**净值点」（非交易日自动前移）；历史不足对应期限返回 `None`
- `1y` = 日历 12 个月；`ytd` = 当年 1/1 前最近净值（上年年末）
- 年化：`(1+r)^(365/days)-1`

### 数据源优先级约束（公募基金）

**所有公募基金数据一律以 iFund（:8003）为主要数据源**：权威类型（`/api/fund/list` 的 `type` 字段）、详情、持仓、净值（三净值 `unit_nav`/`accum_nav`/`adj_nav`）、仓位（`position_stock/position_bond`）；Tushare（fin-data :8000）仅作补充/兜底（季报全持仓、净值交叉验证），且 `fund/nav` 走 fin-data `data_mirror` 本地镜像（生产 0 远程调用）。已踩坑（禁止回退）：

- iFund detail 的 `fund_type` 恒为 `non_stock` 无区分度，权威类型在 list 接口 `type`
- `classify_strategy`：fund_class（list.type）优先，名称关键词兜底；QDII 判断只扫名称/类型，禁止扫基准（基准含「恒生×10%」的 A 股基金会误判 QDII）
- Tushare `fund/basic` 在 fin-data 仅局部缓存（如 000628 查不到），不可作类型主源
- Tushare 基金代码一律 `{code}.OF`（禁止按 A 股规则判 SH/SZ——519981 会被误判 .SH）
- `fund_holdings` 不可用作 ETF 血缘证据（联接基金季报穿透股票/债券，不含目标 ETF）

### 净值估算（摘要）

估算入口 `app/fund_estimate.py`，**完整口径见 `docs/myfund-estimation.md`**。要点：

- **最近交易日锚定**：iFund `trade_dates` 表 + `GET /api/trade-dates/latest`；非交易日不返回空，基于最近交易日行情估算
- **ETF 联接血缘优先**：`fund_etf_linkage` 表命中且场内 ETF 行情可用 → `est = etf涨幅 × 0.95`（confidence 0.9），优先级高于 equity/sector/gold
- 策略九类：passive / gold / qdii / enhanced / sector / equity / fof / bond / money
- 黄金：名含「上海金」→ T+D（**拒绝夜盘价**，用 15:30 收盘缓存 `gold_close_cache` 表）；否则 AU9999；非交易时段回落最近交易日实际涨幅（标注 disclaimer）
- 区间收益优先 `adj_nav` 序列，C = accum − unit；iFund 滞后时 Tushare 补最新缺失点（002963 逐位对齐天天）

### 实时刷新与缓存（自选页）

- 自选股 15s 固定轮询、自选基金 20s 轮询；后端 `STALE_SECONDS=45`（quotes.py），过期异步刷新腾讯行情
- **行情底色条**：与上一轮次对比，涨→红底渐隐、跌→绿底渐隐（`wl-flash-up/down`）
- **52 周高低 1h TTL 缓存**（`_52W_CACHE`）：A/港/ETF 优先读本地 `market_daily_kline`，ETF 空时沿用 `etf_daily` 兜底
- Tushare 限流影响面：估算 mirror 回退 / 软失败降级；仅 `/api/search` 可能 502（基金搜索走 iFund 不受影响）

**任务状态机**（`automation.py` 集中校验，非法迁移 409）：
```
draft → building | pending_approval | rejected
pending_approval → building | rejected
building → active | failed
active → paused | completed
paused → active | completed
failed → building          # 仅 rebuild
rejected / completed → ∅
```

**异步创建收口**：自定义 / 模板 / chat 提案批准 / run-proposal 新建——任何入口创建任务都
立即落库 `status=building` → 后台构建（生成 prompt + 任务包，10 分钟超时）→ `active`；构建失败 `failed`（可 rebuild）。
构建期间 PATCH / DELETE / run / 详情返回 409。

## 端点清单

### 用户与认证
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/auth/register` | 注册 `{username, password}`，pbkdf2_hmac 加盐哈希（260000 迭代），返回 JWT |
| POST | `/api/auth/login` | 登录，返回 JWT（HS256，7 天） |
| GET | `/api/auth/oauth/google` | 跳转 Google 授权页（未配置 env 时 501） |
| GET | `/api/auth/oauth/google/callback` | 回调：换 token + 取用户信息 + 签发 JWT |
| GET | `/api/user/me` | 当前用户（需 JWT） |

### 自选列表（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/watchlist?type=stock\|fund` | 查询自选（type 可选） |
| POST | `/api/watchlist` | 添加 `{type, symbol, name?, market?}`，按 user+type+symbol 去重（重复 409） |
| DELETE | `/api/watchlist/{id}` | 删除本人自选条目（不存在/非本人 404） |

身份规则（`asset_identity.v1.json`）只缩小市场。港股代码不再被当成唯一的 equity；美股没有上游 venue 时不默认 NASDAQ，`NASDAQ:` / `NYSE:` / `AMEX:` 前缀仍沿用用户写明的交易所。能连上 `GET /api/v1/instruments` 时，粗类和 venue 以主表为准，对不上就返回多个候选。自选写入的 `exchange` 用主表或请求里的声明，缺省留空。不用名称把港股猜成 ETF 或指数。

### 基金区间收益率（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/fund/{code}/returns` | 区间收益率（唯一标准，见「区间收益率口径标准」）；参数 `period=3m,6m,12m,1y,ytd`（默认 3m,6m,12m）、`nav_type=accum\|unit`、`as_of=YYYY-MM-DD` |
| GET | `/api/fund/{code}/estimate` | 净值估算（口径见 `docs/myfund-estimation.md`） |
| GET | `/api/fund/{code}/linkage` | ETF 联接血缘（iFund `fund_etf_linkage` 表，经代理） |
| GET | `/api/trade-dates/latest` | 最近交易日（估算时间锚点） |
| GET | `/api/fund-linkage/count` | 血缘匹配统计（high/medium/未匹配） |

### 自动化任务（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/automations` | 我的任务列表（新→旧，含 status 供轮询） |
| POST | `/api/automations` | **异步创建**：立即 201 `{id, status: "building"}`；后台生成 prompt + 任务包 → active/failed。body：`{name, task_type, schedule_type, schedule_value, symbols?, enabled?, notify_channel?, prompt?, template_id?}`；task_type/schedule_type 非法 422；notify_channel 非法平台 400 |
| GET | `/api/automations/{id}` | 详情；building 时 409 |
| PATCH | `/api/automations/{id}` | 部分更新（仅本人；building 409；无字段 400，不存在 404） |
| DELETE | `/api/automations/{id}` | 删除（仅本人，204；building 409；不存在 404） |
| POST | `/api/automations/{id}/run` | 立即执行（building 409；并发防抖 409；202 异步返回） |
| POST | `/api/automations/{id}/rebuild` | 重建（仅 failed；→ building 重新构建） |
| POST | `/api/automations/{id}/approve` | 批准提案（pending_approval → building + 异步构建） |
| POST | `/api/automations/{id}/reject` | 拒绝提案（pending_approval → rejected） |
| POST | `/api/automations/generate` | 仅生成 prompt（不落库；前端已不依赖，保留兼容） |
| GET | `/api/automations/{id}/package/tree` | 任务包文件树 `{exists, files:[{path,size}]}`；无包 exists:false；排除 __pycache__/*.pyc |
| GET | `/api/automations/{id}/package/file?path=` | 任务包文件内容（**只读**：realpath 越界 400、256KB 上限、白名单 .py/.json/.md/.txt/.log、二进制 415；他人任务 404） |
| GET | `/api/automations/runs?task_id=&limit=&offset=` | 运行记录列表 |
| GET | `/api/automations/runs/{id}/strategy` | 查看本人 run 冻结的策略定义、编译执行计划及完整性哈希；旧 run 无快照返回 404 |
| POST | `/api/automations/runs/{id}/confirm` | 确认项应答（`{answer, rerun}`）→ 重跑 |
| POST | `/api/automations/runs/{id}/proposal` | run 产物提案 apply/reject |
| POST | `/api/automations/tasks/{id}/supplement` | 补充材料后重跑（`{content, rerun}`） |
| GET | `/api/automations/runs/lookup?run_id=&output_name=` | 按 run_id / 产物名查 run |
| DELETE | `/api/automations/runs/{id}` | 删除 run |

> task_type：W1_WATCH_TIME / W2_WATCH_REASON / W3_CONDITION / W4_PORTFOLIO_REVIEW / W5_INDUSTRY_CHAIN / W6_SCHEDULED_REPORT
> schedule_type：cron / interval / daily。调度 tick 30s 扫 due 任务（仅 `enabled=1 AND status=active`）。

### 消息通道（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/channels` | 当前用户通道 `[{id,platform,enabled,is_default,bindings,config_meta}]`；密钥脱敏，不含 authCode/appSecret/bot_token |
| POST | `/api/channels` | 创建 `{platform,config}`；`(user_id,platform)` 已存在则 409。email 自动按 recipients 生成 binding |
| PATCH | `/api/channels/{id}` | `{enabled?}` 独立开关；`{is_default:true}` 先清该用户其它默认再置本通道（唯一）；`{config?}` 整体覆盖（仅本人；非本人 404） |
| POST | `/api/channels/{id}/test` | 写 outbox（kind=test）并同步投递；email 按 recipient、飞书/钉钉 webhook POST 一次；微信无 context 返回 200 + expired（不 500）；QQ 走官方机器人 HTTP API |
| POST | `/api/channels/{id}/bind-start` | 微信：调 iLink get_bot_qrcode，返回 `{qr_url, session, qr_data_url?}`；无全局 bot_token 则 409。飞书 `app_oauth`：`{authorize_url, qr_data_url?}`；`webhook` 模式 400；无 appId/appSecret 409。钉钉 400 |
| GET | `/api/channels/{id}/bind-status` | 微信：wait / scaned / confirmed / expired。飞书 oauth：`ready` / `bound`（有 binding=bound） |
| GET | `/api/channels/feishu/callback` | 飞书 OAuth 回调（**无 JWT**）：校验 HMAC `state`，换 token 写 binding，302 `/settings/notifications?feishu=bound\|failed` |
| POST | `/api/channels/{id}/unbind` | `{binding_id}` 删除绑定 |
| PUT | `/api/channels/{type}` | **兼容旧设置页**：UPSERT `message_channel`；type 仅 wechat/email/telegram（非法 422） |

### fin-data 代理
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/quote/batch?symbols=a,b,c` | 代理 `fin-data /api/v1/realtime/quotes`（超时 5s，上游不可达 502） |
| GET | `/api/dossier/stock/{code}` | 代理 `fin-data /api/v1/composite/stock-dossier?code=...&preset=basic`（composite 失败时回退原子端点拼装，返回 200 + source 标注） |
| GET | `/api/dossier/fund/{code}` | 组合 `fund/nav` + `fund/basic`（fund-dossier 已知 500，禁止使用） |

### Chat 快速诊断（均需 JWT）
| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/chat` | `{message, symbols?}`（message ≤8000 字符，超长 422），经 bgjob wrapper 后台执行 AGIM CLI，返回 202 `{job_id, log_path}`；`MYFUND_AGIM_ENABLED!=1` 时 501；熔断打开时 503 不创建 job |
| GET | `/api/chat/jobs/{job_id}` | 查询 bgjob 状态与日志尾部；未知 job_id 404；终态（done/failed）回写 chat_session.status 并计入熔断计数 |

### 其他
| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查（生产仅 status / frontend_build；`MYFUND_DEBUG=1` 才带 service / fin_data_base_url） |

## 编码验证（harness）

```bash
cd services/invstbot
bash scripts/verify.sh            # 一站式门禁：ruff + 后端单测 + 前端 build + node 测试
bash scripts/verify.sh --python-only   # 仅后端
bash scripts/verify.sh --web-only      # 仅前端
MYFUND_SMOKE_USER=… MYFUND_SMOKE_PASS=… bash scripts/smoke_e2e.sh  # 8010 端到端冒烟
```
详见 `docs/dev-harness.md`（含模板脚本开发流程：py_compile → --dry-run → 单测）。

## 说明

- 数据库：默认 **MySQL**（`DB_ENGINE=mysql`，生产库 `myfund`，33 表，DDL 见 `app/schema_mysql.py`）；
- Strategy Platform Phase 1 的 MySQL 先迁移后发布流程见 `docs/mysql-strategy-platform-rollout.md`。
  `DB_ENGINE=sqlite` 仅回滚到 `data/myfund.db`（备份 `data/myfund.db.bak`）。lifespan 幂等建表。
  `user` / `watchlist_item` / `automation_task` / `message_channel` / `chat_session` 为第一期表，`subscription` 为订阅占位表。
  消息通道正式表：`notification_channel`（含 `is_default`）/ `notification_binding` / `notification_outbox`。
  运行记录：`automation_run`（status/trigger/output/confirm/proposal 全链路）。
  任务表 `automation_task.notify_channel` 存平台名（wechat/feishu/dingtalk/email/qq），v1 无任务级开关。
  双引擎与本地测试方案见 `docs/myfund-architecture.md` §4 / §7。
- **通知决策链（v1）**：`send_notification(user_id, kind, payload, task_notify_channel=)`
  1. 任务指定渠道存在且 enabled → 用之（reason=`task`）
  2. 否则用户默认渠道（`is_default=1` 且 enabled）→ 用之（reason=`default`）
  3. 否则按启用通道优先级 wechat > dingtalk > feishu > email > qq 取首个（reason=`priority`）
  4. 无 enabled 通道 → 不写 outbox（reason=`no_channel`）
  主渠道失败则降级：默认渠道 → 其余 enabled 按优先级逐个试；微信 `expired`（30 分钟窗口）视为不可达，不再重试微信。
  每次尝试按 binding 写 outbox；任一成功即 `sent`；全部失败 `failed` 并汇总 `last_error`。
  任务执行收尾（success/failed/waiting_user/waiting_proposal）推送 `kind=run_{status}`，payload 含 task_name / summary(≤120) / `/artifacts?path=&run_id=` / pending。
  推送口径：**提案不推 IM**；IM 只推大模型提炼的正文结论（summarize 角色），不带产物链接、不硬截断。
- **推送人话化**：`--role executor`（执行人格，禁 ask_user/proposal）；`--role summarize`（推送前 LLM 提炼 ≤400 字结论）；
  产物有效性校验（<200 字或占位词 → failed「执行未产出有效结论」），杜绝「已被取消」式困惑推送。
- **通道密钥**：`config` 入库原文（无 Fernet 依赖）；API 回传仅 `config_meta`（recipients 数量 / 有无 webhook 等），
  `authCode` / `appSecret` / `bot_token` / `secret` / `clientSecret` 永不回传。后续升级应用层加密。
- **策略平台目标架构**：领域边界、策略版本、组合事实模型、durable queue/worker 与评估闭环见
  `docs/strategy-platform-architecture.md`。当前 run manifest 已冻结递归脱敏后的策略/执行/配置快照并记录哈希。
- **QQ 官方机器人接入**（本批代码 + 配置占位 + mock 单测；真实凭据后续实测）：
  1. 打开 [q.qq.com](https://q.qq.com) 用个人实名入驻，创建机器人，取得 AppID / Token / AppSecret。
  2. 将机器人拉进目标 QQ 群，记录该群 `group_openid`。
  3. 环境变量（也可在设置页 QQ 卡表单填写，表单优先）：`MYFUND_QQ_APP_ID`、`MYFUND_QQ_CLIENT_SECRET`、`MYFUND_QQ_GROUP_OPENID`。
  4. 取 token：`POST https://bots.qq.com/app/getAppAccessToken`（JSON `{appId, clientSecret}` → `{access_token}`，缓存 2h）；推送：`POST https://api.sgroup.qq.com/v2/groups/{group_openid}/messages`（`msg_type=0` 文本）。
  5. 设置页 QQ 卡已启用（AppID / ClientSecret / 群 openid + 测试按钮），标注「需官方机器人凭据」。
- **飞书两种模式**：
  1. **Webhook（默认）**：自定义机器人 URL + 可选加签 `secret`，投递 `POST webhook` 文本消息；无需扫码绑定。
  2. **扫码绑定（`mode=app_oauth`）**：自建应用 OAuth。设置页填 `appId` / `appSecret` →「保存并生成二维码」→ 扫码授权。
     - 授权 URL：`https://open.feishu.cn/open-apis/authen/v1/authorize`（`scope=contact:user.base:readonly`，`state={channel_id}.{hmac_sha1[:16]}`）。
     - 回调：`GET {MYFUND_PUBLIC_BASE_URL}/api/channels/feishu/callback?code=&state=`（无 JWT，凭 HMAC 定位 channel）→ 换 `user_access_token` 写 binding（`open_id` / `name`）→ 302 设置页。
     - 投递：`app_access_token`（缓存 2h，401 重取一次）+ `POST /open-apis/im/v1/messages?receive_id_type=open_id`。
     - **生产前置**：飞书开放平台「安全设置 → 重定向 URL」须登记公网 **HTTPS** 回调域名；本机 `127.0.0.1` 仅开发自测。
- **微信二维码**：`bind-status` / `bind-start` 在首次 confirmed 前返回 `qr_data_url`（后端优先 python `qrcode`，否则 subprocess 调 agim 的 npm `qrcode`；都没有则降级为文本链接）。全局 token：`MYFUND_WECHAT_BOT_TOKEN` 或 `~/.agim/wechat-credentials.json`。
- **agim_ask `--role`**：`creator` 生成四段任务提示词 + 参数抽取；`executor` 供已批准自动化任务执行（保留投资分析，去掉「任务构建者」人格，禁止输出 `ask_user` / `proposal`）；`summarize` 推送前提炼。对话诊断（`chat.py`）不传 `--role`，仍走 INVEST 沙箱。
- AGIM 诊断通道：`run_agim_diagnosis()` 拼装 `bgjob start <slug> -- bash -c '<内层脚本>'` 命令后台执行
  （见 `app/chat.py`）。内层脚本运行 `scripts/agim_ask.mjs`——standalone Node 脚本，直接 import agim 仓库
  已编译产物（`dist/core/llm/registry.js` 的 loadFromConfig + `dist/plugins/agents/agim-agent/factory.js`
  的 nativeAgentAdapter），复用生产 AgentHarness 装配（provider 解析 + 工具面 + system prompt），
  非交互单轮诊断，不依赖 TTY。`MYFUND_AGIM_ENABLED=1` 且 `${AGIM_HOME}/scripts/bgjob` 存在时才真正执行
  （bgjob wrapper 需先 `agim start` 安装）。
- **AGIM_NODE 默认 bun 的原因**：本机 PATH 首位 node 为 `/snap/bin/node`（snap 软链），其 stdout 被重定向到
  普通文件时（bgjob 正是写 log 文件）会静默零输出；`/usr/local/bin/bun` 1.3.14 实测可正常跑 agim_ask.mjs
  且文件重定向输出完整。部署环境差异可经 `MYFUND_AGIM_NODE=node` 覆盖为任意解释器。
- 普通对话稳定性：provider/网络/LLMError 400 最多尝试 `MYFUND_CHAT_RETRY_MAX=5` 次，所有 attempt
  共享 600s 主墙钟。会话级失败熔断已删除；某个工具连续错误、超时或空结果 5 次后，仅在本轮剩余任务中
  跳过该工具，不终止会话。规划、普通工具、慢数据源统一由 runtime 外层 120s 超时覆盖。
- 收尾取舍：不再提前预留 30s。主执行可完整使用 600s；耗尽墙钟/轮次后，允许一次最长 300s 的无工具
  收尾调用（因此极端总时长可达约 900s）。若无任何 LLM 成功产出，runtime 会按「请求目标、执行统计、
  分类原因、有限结论、下一步」生成确定性事实总结；0 数据、收尾失败和 attempt 耗尽均以
  `done + partial=true + 非空 answer` 落盘，不以 `failed/error` 或空答案结束。
- 依赖保持精简（fastapi / uvicorn / pyjwt / httpx），无编译依赖。

## 相关文档

- `docs/dev-harness.md` —— 编码验证工具与模板脚本开发流程
- `docs/fin-data-endpoints.md` —— fin-data / iFund 数据源端点清单（tasksdk 数据面）
- `docs/myfund-architecture.md` —— **系统架构**（拓扑/模块职责/核心数据流/存储/安全）
- `docs/myfund-estimation.md` —— **净值估算口径**（策略路由 / 最近交易日锚定 / 黄金规则 / ETF 血缘 / 兜底链）
- `docs/myfund-ops.md` —— **运维手册**（systemd 部署 / 发布流程 / 缓存限流 / MySQL↔SQLite 回滚）
- `docs/myfund-mysql-migration.md` —— SQLite→MySQL 上线切换与回滚记录
- `services/myfund/docs/myfund-project.md`、`myfund-prd.md`、`myfund-acceptance-*.md` —— myfund 产品档案、需求与验收记录
- 架构设计（任务脚本化/异步创建）：`PROJECTS/myfund-task-scripts-architecture.md`（agim 工作区）
