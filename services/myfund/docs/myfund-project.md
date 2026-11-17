# myfund 项目档案

> 归档时间：2026-08-26（验收轮 C 文档收尾）
> 状态：一期（M1–M5）验收完成，遗留项进入后续迭代
> 上游文档：`myfund-prd.md`（PRD v0.1）、`portwise-ui-visual-analysis.md`（UI 视觉规范）、
> `myfund-acceptance-plan.md`（验收计划 + 执行摘要）、`myfund-acceptance-a-backend.md` / `-a-frontend.md` / `-b.md` / `-c.md`（验收结果）

---

## 1. 项目目标与一期范围

myfund 是面向个人投资者的 AI 投研监控产品，构建于 ai-agent-platform 仓库 fin-data 数据服务之上，
核心体验为「自然语言提问 + 免写代码」：一句话获得 AI 结构化投研解读，把盯盘/条件提醒/定时复盘配置成后台自动化任务。

一期（M1–M5）范围：

| 模块 | 一期状态 | 说明 |
|---|---|---|
| 自选股 | ✅ 完成 | 自选 CRUD + 看板行情（一次批量拉取实时行情） |
| 自选基金 | ✅ 完成 | 自选 CRUD + 净值看板（fund/nav + fund/basic 拼装） |
| 快速诊断 chat | ✅ 完成 | 个股/基金自然语言诊断 + AI 报告（真实 agim harness + bgjob，非降级态） |
| 自动化 | ✅ 完整（v1.2） | 异步创建 + 状态机 + 脚本化执行 + 通知闭环（详见「v1.2 迭代记录」） |
| 消息通道 | ✅ 完整（v1.2） | 5 通道（邮件/飞书/钉钉/微信/QQ）+ 绑定/扫码/outbox/决策链 |
| 注册/登录 | ✅ 完成 | 本地用户名密码（PBKDF2）+ Google OAuth（未配置凭据时 501 占位） |
| 订阅 | ⏳ 占位 | subscription 表 + 权益字段占位，无计费/支付 |

一期不包含：真实多渠道推送、交易/下单、付费计费、港股/美股深度诊断、移动端原生 App。

## 2. 架构与落盘位置

```
apps/myfund-web (SPA, Vite + React)
   │ HTTPS/JSON (JWT Bearer)
services/myfund (FastAPI :8010)        ← 业务 API / 鉴权 / 自选 / 自动化 / chat 编排
   ├─ MySQL 库 myfund（RDS；DB_ENGINE=sqlite 回滚 data/myfund.db.bak）
   │     ← user / watchlist_item / automation_task / message_channel / chat_session / subscription
   └─ fin-data :8000 (数据源, 免鉴权仅本机)  ← 行情 / dossier / 基金 / 搜索
   └─ agim CLI + bgjob (chat 诊断引擎)      ← 进程外复用生产 AgentHarness（只读）
```

| 组件 | 路径 | 说明 |
|---|---|---|
| 后端 | `services/myfund/` | FastAPI + MySQL（`DB_ENGINE=sqlite` 可回滚）+ JWT；`app/main.py` 入口（lifespan 自动建表），模块：auth / watchlist / automation / channels / proxy / chat / config / db / db_engine / schema_mysql |
| 前端 | `apps/myfund-web/` | Vite + React SPA；路由 /login /register / /chat /automations /settings；dev 代理 `/api → localhost:8010` |
| chat 诊断入口 | `services/myfund/scripts/agim_ask.mjs` | standalone Node 脚本，直接 import agim 仓库 dist 产物（`dist/core/llm/registry.js` loadFromConfig + `dist/plugins/agents/agim-agent/factory.js` nativeAgentAdapter），复用生产 AgentHarness 装配，非交互单轮诊断 |
| 数据源 | `services/fin_data`（:8000） | 行情/诊断/基金/搜索全部经它代理；不暴露公网 |
| 部署脚本 | `services/myfund/deploy.sh` | install / start / stop / restart / status / health / logs / systemd-install |

端口约定：8000 = fin-data（已有勿动）；**8010 = services/myfund**（8002 被 resonance.service 占用，已迁移）；前端 dev 由 Vite 配置。

## 3. 关键决定记录

| # | 决定 | 理由 / 备注 |
|---|---|---|
| D1 | 端口 8010（非 PRD 草案的 8002） | 8002 被 resonance.service 常驻占用；README/.env.example/deploy.sh/config.py 已全部对齐 8010 |
| D2 | chat 采用 standalone 脚本 `agim_ask.mjs` 复用 AgentHarness | 进程外复用，不侵入 agim 仓库；脚本直接 import agim dist 生产装配；agim 仓库 cli 改动已回退（工作树干净） |
| D3 | PBKDF2 迭代 260000 | 对齐 PRD 10.3「≥260000」；验收轮 A 当场修复（120000→260000），verify 从存储串读迭代数，旧哈希兼容 |
| D4 | 重试 ≤3 次、指数退避 2s/4s/8s | M3-06 崩溃自恢复；`MYFUND_CHAT_RETRY_MAX=3` / `MYFUND_CHAT_RETRY_BASE_BACKOFF=2` 可覆盖；每次 attempt/backoff/原因写入 bgjob 日志 |
| D5 | 熔断阈值 5 / 冷却 60s | M3-07：连续失败 ≥5 次 → POST /api/chat 503 且不创建 job；冷却窗口内任一成功即重置；`MYFUND_CHAT_BREAKER_THRESHOLD=5` / `MYFUND_CHAT_BREAKER_COOLDOWN=60` |
| D6 | 长消息上限 8000 | PRD 未定义长度上限，验收规范取 8000；超长 Pydantic 422，避免打爆 harness |
| D7 | fund-dossier 禁用 | 上游 `composite/fund-dossier` 稳定 500；基金诊断用 fund/nav + fund/basic 拼装 |
| D8 | AGIM_NODE 默认 bun | 本机 PATH 首位 node 为 /snap/bin/node，stdout 重定向到文件时静默零输出；bun 1.3.14 实测正常；部署差异可 `MYFUND_AGIM_NODE=node` 覆盖 |
| D9 | Google OAuth 占位 | 未配置 GOOGLE_CLIENT_ID/SECRET 时返回 501；state/CSRF 与 302 逻辑已就绪，待真实凭据 |
| D10 | 无 Alembic（迁移前 SQLite / 现 MySQL 同一策略） | 首次启动 lifespan 自动建表（幂等），替代 PRD 的 Alembic 迁移；现 DDL 在 `schema_mysql.py`（24 表） |
| D22 | 默认 MySQL，SQLite 仅回滚 | 2026-08-31 生产切 RDS `myfund`；`db_engine.py` 双引擎 + `adapt_sql()`；本地测试走 MariaDB `myfund_test_local` |

## 4. 验收结论

| 轮次 | 结果 | 关键结论 |
|---|---|---|
| 轮 A 后端 | 23 PASS / 2 FAIL（已修复）/ 1 条件通过 / 3 N/A（29 项） | M1 7/7、跨切面 4/4；M3 非降级态（真实 harness + 真实 bgjob + 真实数据）；FAIL 为 M3-06/M3-07，轮 B 实现后通过；当场修复 chat 未知 job_id 404、PBKDF2 260000。`myfund-acceptance-a-backend.md` |
| 轮 A 前端 | 7/7 PASS | 构建/代理/路由/页面/组件/风格 token/preview 全过。`myfund-acceptance-a-frontend.md` |
| 轮 B | 10/10 PASS | B01–B10：fin-data 不可达降级、token 篡改/过期、输入边界 422、automations/channels 枚举 404、重复 watchlist 409、长消息 422、并发 3×chat 全 done、重试+熔断（含 env 覆盖验证）、全链路回归。`myfund-acceptance-b.md` |
| 轮 C | 以 `myfund-acceptance-c.md` 为准 | 另一条线执行中（消息通道占位/订阅/端到端回归/NFR）；本文档落盘时尚未完结，结果以该文件为准 |

总体判定：一期功能与稳定性验收通过（M3-06/M3-07 已在轮 B 转绿）；跨切面红线全 PASS。

## 5. 遗留与后续（M4/M5 + 观察项）

| # | 遗留项 | 状态/建议 |
|---|---|---|
| L1 | 自动化调度执行（APScheduler）未实现 | `/api/automations` 仅配置 CRUD；定时触发（W1/W3/W4/W6 至少其一跑通）+ 结果回看待 M4 落地 |
| L2 | 消息通道真实推送未接 | 一期仅配置占位（GET/PUT /api/channels）；email/Webhook/IM 实际发送后续版本 |
| L3 | 订阅（支付）未做 | subscription 表 + 权益字段占位；计费/支付不在一期 |
| L4 | Google OAuth 需真实凭据 | 当前 501 占位；配置 GOOGLE_CLIENT_ID/SECRET 后走完整 302 + state/CSRF 链路 |
| L5 | fin-data composite dossier 上游 6s 超时 | stock-dossier 主路径字段级为上游超时（Tushare 受限）；已有原子回退（`_try_composite` 失败触发）；可增强「全字段 error 载荷」识别强制走回退 |
| L6 | 8001 fin_data 旧实例建议清理 | 验收轮 A X-04 观察项：本机 8001 有 fin_data 旧实例绑 0.0.0.0，非 myfund 配置，建议运营侧清理 |
| L7 | node 环境建议 | 默认 bun 跑 agim_ask.mjs；部署机若有真实 node 可 `MYFUND_AGIM_NODE=node` 覆盖（snap node 重定向失效问题） |
| L8 | chat job 归属校验 | `GET /api/chat/jobs/{id}` 未校验 job 归属（任何登录用户可凭 job_id 查他人任务）；验收轮 B 遗留，建议加固 |
| L9 | 熔断计数依赖轮询触达终态 | 无人轮询则终态不计入失败计数；与 POST 侧熔断组合在真实场景足够，非主动探测 |
| L10 | 历史 chat_session 未回填终态 | 轮 A 前创建的 running 快照未回填；如需可做一次性回填 |
| L11 | 前端 Dashboard handleAdd 仅本地 state | 未调后端 watchlist API；与后端联动待后续迭代 |

## 6. 部署说明摘要

### deploy.sh 用法

```bash
cd services/myfund
cp .env.example .env          # JWT_SECRET 必改；按需改其余
bash deploy.sh install        # 建 venv + 装依赖 + 初始化 DB（幂等）
bash deploy.sh start          # 后台启动 0.0.0.0:8010（PID 模式，健康检查就绪）
bash deploy.sh health         # /api/health 探活（HTTP 200 + JSON）
bash deploy.sh stop|restart|status|logs
bash deploy.sh systemd-install # 安装为 systemd 服务（Restart=always，EnvironmentFile=.env）
```

前置依赖：Python 3（venv）+ 本机 `AGIM_HOME/scripts/bgjob`（chat 启用时，先 `agim start` 安装 wrapper）+ fin-data :8000 在跑。

### 环境变量表（全部见 `.env.example`）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `FIN_DATA_BASE_URL` | `http://127.0.0.1:8000` | fin-data 上游基址 |
| `MYFUND_AGIM_ENABLED` | `0` | 1 时 POST /api/chat 真正后台执行 |
| `AGIM_HOME` | `~/.agim` | bgjob wrapper 目录 |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | 空 | 未配置时 Google OAuth 501 |
| `GOOGLE_REDIRECT_URI` | `http://127.0.0.1:8010/api/auth/oauth/google/callback` | 与 config.py 默认一致 |
| `JWT_SECRET` | dev 默认 | 生产必改（`openssl rand -hex 32`） |
| `DB_ENGINE` | `mysql` | `mysql`（生产）或 `sqlite`（回滚） |
| `MYFUND_DB_*` | 见 `.env` | 生产库 `myfund`；密码不入库 |
| `MYFUND_TEST_LOCAL_*` | 本机 MariaDB | `./run_tests.sh` 默认测试库 |
| `DB_PATH` | `services/invstbot/data/myfund.db` | 仅 `DB_ENGINE=sqlite` 回滚路径 |
| `MYFUND_CHAT_RETRY_MAX` | `3` | 内层命令最大尝试次数（含首次） |
| `MYFUND_CHAT_RETRY_BASE_BACKOFF` | `2` | 指数退避基数（秒） |
| `MYFUND_CHAT_BREAKER_THRESHOLD` | `5` | 熔断阈值（连续失败次数） |
| `MYFUND_CHAT_BREAKER_COOLDOWN` | `60` | 熔断冷却（秒） |
| `AGIM_CLI_ENTRY` | `scripts/agim_ask.mjs` | AGIM 诊断入口（可覆盖） |
| `MYFUND_AGIM_NODE` | `bun` | 运行入口的 JS 运行时（可覆盖为 node） |

chat 启用三步：`agim start`（装 bgjob wrapper）→ `.env` 设 `MYFUND_AGIM_ENABLED=1` → `bash deploy.sh restart`。


---

## v1.1 更名与优化

- **更名时间**：2026-08-26（UTC+8），工作区文档批量处理。
- **更名范围**：产品名 PortWise → myfund；目录 services/portwise → services/myfund、apps/portwise-web → apps/myfund-web；数据库文件 portwise.db → myfund.db；前端 token 键 portwise_token → myfund_token；bgjob slug `portwise-dx-*` → `myfund-dx-*`；环境变量 `PORTWISE_*` → `MYFUND_*`（含 AGIM_ENABLED / CHAT_RETRY_MAX / CHAT_RETRY_BASE_BACKOFF / CHAT_BREAKER_THRESHOLD / CHAT_BREAKER_COOLDOWN / AGIM_NODE）；本档案及 PRD / 验收文档按新文件名归档（myfund-*.md）。
- **不变项**：端口 8010、API 路径 `/api/*`、健康检查路径不变。
- **文档侧**：仅本工作区 PROJECTS/ 下文档更名与内容对齐；`portwise-ui-visual-analysis.md` 保留原名（截图品牌名），文首已加说明「截图中产品名 PortWise 为视觉参考品牌，实际产品已更名 myfund」。
- **代码侧**：/root/workspace/ai-agent-platform 的代码更名、CR 与优化由另一条线（cursor）执行，进度与结论以其 FINAL 为准，本文档不代述。

### 回归结论（更名 + CR 后，2026-08-26）

后端全量回归 R01–R11 **11/11 PASS**（真实服务 :8010 + 真实 chat 链路），详见 `myfund-acceptance-regression-backend.md`：

- R01–R08 基础面全过：health（service=myfund）/ 注册登录 me / watchlist 增查删 + 409 / quote/batch 双标（600519+00700）/ stock dossier composite 主路径 / fund dossier nav+basic / automations CRUD / channels PUT+GET。
- R09 真实 chat 全流程通过：POST 202 → bgjob 轮询 done（约 74s）→ 日志 `{"ok":true,"answer":…}` 含现价 1311.21、PE-TTM 20.13 等事实数据；越权隔离（R10）与输入边界（R11）全过。
- 顺手项：`GET /api/chat/jobs/{id}` 增加 `answer` 字段（解析日志 JSON，无则 null），仅改 `app/chat.py`；重跑 R09 验证 answer 正常返回（str，653 字符，含价格/估值事实）。

遗留观察：回归测试账号当时留在 `data/myfund.db`（可删库重建）；**迁移后**生产数据在 MySQL `myfund`，该文件已备份为 `data/myfund.db.bak`。服务回归期间以 bgjob 守护运行、已停（现由 systemd 托管）。

## v1.2 自动化完整化与脚本化（2026-08-27）

### 本批完成

| 能力 | 说明 |
|---|---|
| 异步创建收口 | 任何入口（自定义/模板/chat 提案批准/run-proposal 新建）→ 立即 201 `building` → 后台构建（prompt + 任务包，10min 超时）→ `active`/`failed`（可 rebuild） |
| 任务状态机 | `ALLOWED_TRANSITIONS` 集中校验：draft/pending_approval/building/active/paused/failed/rejected/completed；非法迁移 409；调度仅扫 `enabled=1 AND status=active` |
| 任务脚本化（M1/M2） | 任务包 `data/tasks/{id}/`（task.json + scripts/）；脚本协议 stdout 单行 JSON；tasksdk 数据面白名单（fin-data 8000 + iFund 8003）；creator 规划自动生成包（LLM 抽参数 + 模板组装 + py_compile + dry-run） |
| 推送体系 | 5 通道投递 + outbox + 决策链（任务指定>默认>优先级）；executor 人格（禁 ask_user/proposal）+ summarize 提炼（IM 只推结论、无链接、不截断）；产物有效性校验（半成品不标成功） |
| 调度器查看器 | 任务卡「调度器」→ 弹窗（左任务包目录树 / 右只读代码着色预览）；后端只读 API（归属校验 + realpath 防穿越 + 白名单 + 256KB） |
| 编码 harness | `scripts/verify.sh`（ruff+单测+前端 build+node 测试一站式）、`scripts/smoke_e2e.sh`（8010 端到端冒烟）、`docs/dev-harness.md` |

### 新增关键决定

| # | 决定 | 理由 |
|---|---|---|
| D11 | 创建全部异步（building 状态） | 生成 prompt/任务包耗时，同步会卡 UI；构建中禁编辑/执行/删除/详情（409） |
| D12 | 脚本仅 tasksdk + 标准库（决策 A） | 安全白名单：禁裸网络/写文件；脚本更新走 creator 重规划 |
| D13 | judge 单轮（role=judge 空工具面） | 语义条件判读不探索；解析不出 hit 当未命中静默 |
| D14 | failed 任务可 rebuild | `POST /{id}/rebuild` → building 重新构建（前端卡片已加按钮） |
| D15 | 模板预写 prompt 优先 | 模板创建省一次 LLM 调用；无模板才由 creator 生成 |
| D16 | 构建超时 10min → failed | 防进程重启后 building 永挂；`build_started_at` 列（老库 ALTER 兼容） |

### 验收摘要（2026-08-27）

- 后端单测 **24 模块全绿**（`./run_tests.sh`）；前端 `node --test` **91/91**；`verify.sh` 全量 PASS（58s）
- `smoke_e2e.sh` 6/6 PASS（health → 登录 → 创建 → 立即 building → ≤90s active → prompt 非空 → 清理）
- 真实端到端：任务「盯住苹果股票的价格」创建 → building（详情/run 409 ✓）→ active + prompt 1746 字 + 任务包自动落盘（params 抽取全对：AAPL/US/below/300/30m）
- 安全实测：package/file 路径穿越 → 400；他人任务 → 404
- git：`7782ab8`（通知体系+M1）、`ce55f56`（异步创建+M2）、`96d3d1a`（原子化收口+harness）、`544d3c8`（调度器查看器）、`4763a24`（重建按钮）、`d0624xx`（文档完善）

### 遗留

- `rejected_reason` 同时承载构建错误（计划加独立 `error` 列或前缀约定）
- `ruff format` 存量 ~32 文件未对齐（verify 计 WARN 不挡门禁；后续单独 format chore）
- 前端「重建」按钮已上；chat 提案卡片 building 轮询已上（列表接口绕开详情 409）
- 真实通道凭据（邮件/飞书/QQ/微信激活）实测暂缓，待凭据到位
- 旧任务（无脚本包）仍走 LLM harness 路径，M4 迁移可后续批量做

## v1.3 实时刷新与估算口径升级（2026-08-30）

### 本批完成

| 能力 | 说明 |
|---|---|
| 服务托管 systemd | myfund.service（Restart=always + 开机自启）；经历 nohup→bgjob→systemd 三阶段（502 根因 = nohup 随会话回收） |
| 自选 401 修复 | config.py 从不加载 .env → JWT_SECRET 恒用默认 27 字节；改为 `SERVICE_DIR/.env` 绝对路径加载（64 字节密钥）；前端 401 清会话跳登录 |
| iFund 三净值 | nav API 补 `unit_nav`；区间收益优先 `adj_nav` 序列；C = accum − unit 不再依赖 Tushare 补拉 |
| 002963 区间收益对齐 | iFund 滞后一天时用 Tushare 补最新缺失点 → 3m/6m/12m 逐位对齐天天 |
| 最近交易日口径 | 估算锚定 iFund trade_dates 表（`/api/trade-dates/latest`）；非交易日不返回空，用最近交易日行情估算 |
| ETF 联接血缘 | iFund `fund_etf_linkage` 表（2215 扫描 / 1000 匹配）；myfund etf_linkage 策略（ETF 涨幅 × 0.95）优先于 equity/sector/gold |
| 黄金锚定 | 「上海金」→T+D（**拒绝夜盘价**，15:30 收盘缓存 + `gold_close_cache` 持久化）；否则 AU9999；非交易时段回落实际涨幅并标注 |
| 实时刷新 | 自选股 15s 轮询 + 后端 `STALE_SECONDS=45`；自选基金 20s；行情底色条（涨红/跌绿渐隐） |
| 52w TTL 缓存 | `_52W_CACHE` 1h TTL，A/港/ETF 复用本地日线，ETF 空时才走既有 etf_daily 兜底 |
| 穿透分析 max_iter | 12 → 100（48 仍会截断：10 只基金穿透体检产物只剩开场白的事故教训） |
| 场外 QDII/LOF 过滤 | 自选股 tab 只认场内 exchange（519981/161725 不再误判） |

### 新增关键决定

| # | 决定 | 理由 |
|---|---|---|
| D17 | systemd 托管取代 bgjob/nohup | 崩溃自启 + 开机自启；bgjob 仅保证不被会话回收 |
| D18 | 估算锚定最近交易日 | 非交易日也要估算（用户核心要求），trade_dates 表为锚点 |
| D19 | ETF 血缘优先于行业/黄金映射 | 联接基金场内 ETF 当日价即最佳口径（含 QDII） |
| D20 | T+D 夜盘价一律拒绝 | 上海金按 15:30 收盘结算，夜盘价污染当日估算 |
| D21 | chat/automation max_iter=100 | 金融分析工具轮次多，<48 截断只剩开场白 |

### 验收摘要（2026-08-30）

- myfund 单测 93 全绿；全量模块 0 失败；前端 build `BeyAFc0n`（行情底色条）
- 011609 周末走 etf_linkage：est = 588080 8/28 -1.67% × 0.95 = -1.5865%，nav_date=8/28 ✓
- 穿透体检 48 轮完整产出（3 只基金：总体结论 + 分项 + 组合级 + 数据缺口）
- systemd 崩溃自启实测：kill → 3s 自动拉起（新 PID health ok）
- 52w TTL：同标的 1h 内刷新 0 次上游调用

## v1.4 存储层 SQLite → MySQL（2026-08-31）

生产切到阿里云 RDS MySQL 8.0（库 `myfund`，24 表）。`app/db_engine.py` 提供 sqlite3 兼容 API + `adapt_sql()`；`DB_ENGINE=sqlite` 回滚到 `data/myfund.db.bak`。日常单测默认本机 MariaDB `myfund_test_local`（57 模块 / ~91s）；`MYFUND_TEST_REMOTE=1` 才打 RDS `myfund_test`。架构与踩坑见 `docs/myfund-architecture.md` §4 / §7 / §8；切换记录见 `docs/myfund-mysql-migration.md`。
