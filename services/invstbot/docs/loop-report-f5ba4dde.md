# myfund（原 PortWise）建设 Loop 结案分析报告

- **Loop ID**: f5ba4dde-76a2-4385-8e82-10a154fd5abe
- **轮次**: 11 轮（Round 1–11，planning 全程）
- **时间**: 2026-08-26（UTC+8）
- **派工统计**: 子代理派发 23 次（其中 2 次被用户中途停止后改道）+ loop_verdict 11 次（continue ×10，stop ×1，独立评估器 2 次均同意）
- **结论**: 目标达成（met=true，评估器 agree）。产品从零建设到更名、三轮验收、CR 优化、回归全绿，全部闭环。

---

## 1. 任务背景与目标

运营方要求在 ai-agent-platform 仓库下围绕 fin-data 服务构建一个**独立子服务产品**：自选股/自选基金 + 个股基金快速诊断（chat）+ 自动化 + 消息通道配置 + 注册登录 + 订阅，第一期范围锁定「自选股与自选基金」。硬性要求：

1. 先写详细 PRD（有截图风格基准）；
2. 注册登录支持 Google 账号 + 用户名密码；
3. chat 模块从 agim 代码仓库抽取 harness 与 loop 工程核心构建，保证 harness 稳定性；
4. 金融 API 由 fin-data 端点直接提供；
5. 完成建设后**至少 3 轮验收**。

执行中追加两个方向（Round 10）：派 cursor 做代码 CR/测试/优化 + 全项目更名 PortWise → **myfund**。

---

## 2. 执行过程与轮次时间线

| 轮次 | 主题 | 派工 | 关键产出 |
|---|---|---|---|
| R1 | 侦察三线 | 3 | 截图视觉还原规范、仓库+harness 调研、fin-data API 目录 |
| R2 | 开发奠基 | 3 | PRD（13 章）、后端骨架（13 端点）、前端骨架（6 页面） |
| R3 | 集成联调 | 2 | E2E 冒烟 12/12、自动化/消息通道/chat 接线（冒烟 32/32） |
| R4 | 端口/入口/回退 | 3 | 端口 8002→8010、agim ask 线被停（无产物）、dossier 三层回退 |
| R5 | 重跑+验收准备 | 2 | agim ask 二次被停、验收轮 A 清单（29 项） |
| R6 | chat 打通 | 1 | standalone agim_ask.mjs + chat 端到端（10s→done，真实回答） |
| R7 | 验收轮 A | 2 | 后端 23 PASS/2 FAIL + 前端 7/7 |
| R8 | 验收轮 B | 1 | 稳定性 10/10（重试/熔断真实验证）+ agim 仓库回退 |
| R9 | 验收轮 C | 2 | job 归属修复 + 端到端 10/10；文档收尾 + 项目档案 |
| R10 | 更名+CR | 2 | cursor 更名 myfund + 11 项 CR 优化；文档 7 文件更名对齐 |
| R11 | 回归验收 | 2 | 前端接线 5 项修复；后端 R01–R11 全 PASS |

---

## 3. 关键发现与证据

### 3.1 侦察阶段（R1）

- **截图还原**：8 张截图实为「创建自动监控任务」单流程的 8 个形态（模板卡→配置表单→添加标的弹窗→条件配置→成功态→盯盘看板→AI 报告），产品定位 = 自然语言提问 + 免写代码的 AI 组合监控/盯盘助手。产出完整风格 token（主绿 #00BD7D、背景 #FCFCFC/#FAFAFA、侧栏 #F7F7F7、输入框 #F2F2F2、圆角 8–12px、涨绿跌红），归档 `PROJECTS/portwise-ui-visual-analysis.md`。
- **仓库事实**：ai-agent-platform = Python FastAPI（:8000 fin-data）+ Vite SPA + APScheduler + MySQL/SQLite，子服务先例 `services/fin_data`；agim = TS/Node，harness 主循环为第三方 `@earendil-works/pi-agent-core` 的 AgentHarness，loop 状态机在 `core/loop-*.ts`。**语言栈异构 → 只能 HTTP/文件级接线**（Python 无法 import TS）。
  - **迁移后注记（2026-08-31）**：上表「MySQL/SQLite」在侦察时指 fin-data 先例 + myfund 当时的 SQLite 业务库。myfund 自身现已默认 MySQL（RDS `myfund`，24 表），SQLite 仅回滚。本 loop 结案结论不改写。
- **fin-data API**：基址 `http://127.0.0.1:8000` 免鉴权、406 路径；个股/基金/行情/搜索四类端点齐全；**已知禁用项 fund-dossier（稳定 500）**、港股限频 1 次/小时、A 股日线 T+1。

### 3.2 关键工程决策（含证据）

| 决策 | 内容 | 依据/证据 |
|---|---|---|
| 端口 8010 | 不用 8002 | 8002 被 resonance.service 常驻占用（实测 ss -ltnp） |
| chat 复用方式 | standalone 脚本 `services/myfund/scripts/agim_ask.mjs`，import agim dist 生产装配（loadFromConfig + nativeAgentAdapter） | agim CLI 无非交互入口；两次子代理尝试加 ask 子命令均被用户停止 → 改为零侵入方案（用户选定） |
| 密码哈希 | PBKDF2 迭代 260000（对齐 PRD） | 验收 A 当场修复，旧哈希兼容 |
| 稳定性 | 重试 ≤3 次指数退避（2s/4s）+ 熔断连续失败 ≥5 → 503、冷却 60s + 长消息上限 8000 字符 | 验收 B 需求 M3-06/M3-07，全部真实验证（B09） |
| 数据层 | SQLite WAL + busy_timeout=5000 + 组合索引（watchlist(user_id,type)、chat_session(user_id,job_id)） | cursor CR 轮落地。**迁移后注记**：生产改 MySQL 连接池 + `adapt_sql()`；WAL/busy_timeout 仅 `DB_ENGINE=sqlite` 回滚路径仍生效 |
| dossier 可用性 | 三层策略：25s 主路径 → 原子端点并发拼装回退（8s 独立超时、30s 总预算）→ 结构化降级 | 假上游 500/超时验证 15/15 |
| 更名 | PortWise → myfund（目录/环境变量 MYFUND_*/DB 文件/localStorage/bgjob slug） | cursor 轮，源码零残留，文档 grep 核对 |

### 3.3 chat 真实链路证据（核心交付）

- 全链路：`POST /api/chat`（202 + job_id）→ bgjob wrapper 后台执行 `agim_ask.mjs` → `GET /api/chat/jobs/{id}` 轮询（含 answer 字段，从日志提取）→ done。
- 多次真实调用耗时：59s / 74s / 148s / 10s（简单 prompt），回答均含事实数据：
  - 「收盘 1304.00、跌 0.05%」与 quote/batch 完全一致（验收 A）；
  - 「现价 1311.21、PE-TTM 20.13、净利 -1.95%」（回归 R09）；
  - 「现价 1309.21 元(+0.40%)、PE(TTM) 约 20 倍、市值 1.64 万亿」（回归后 answer 字段验证）。
- 特殊字符 prompt（引号/反引号/$）原样传递不炸 shell；并发 3 任务独立完成（43s）。

---

## 4. 交付物清单

| 类别 | 位置 | 说明 |
|---|---|---|
| PRD | `PROJECTS/myfund-prd.md` | 13 章，覆盖 8 大模块/认证/风格/架构/数据模型/NFR/里程碑 |
| 后端 | `/root/workspace/ai-agent-platform/services/myfund/` | FastAPI :8010；auth/watchlist/proxy(回退)/chat/automations/channels；JWT + pbkdf2(260k)；重试/熔断/限长/归属校验；deploy.sh + .env.example + README |
| chat 脚本 | `services/myfund/scripts/agim_ask.mjs` | standalone，复用 agim 生产装配，零侵入 agim 仓库 |
| 前端 | `/root/workspace/ai-agent-platform/apps/myfund-web/` | Vite+React；登录/注册/自选看板/诊断 chat（轮询）/自动化/消息渠道；风格 token 与截图规范一致；Dashboard 已接真实 API |
| 验收报告 | `PROJECTS/myfund-acceptance-{plan,a-backend,a-frontend,b,c,regression-backend,regression-frontend}.md` | 三轮验收 + 回归全记录 |
| 项目档案 | `PROJECTS/myfund-project.md` | 关键决定 D1–D10、遗留 L1–L11、v1.1 更名与回归结论 |
| 视觉规范 | `PROJECTS/portwise-ui-visual-analysis.md` | 截图风格基准（保留原名，注明品牌已更名） |

---

## 5. 验收结论汇总

| 轮次 | 范围 | 结果 |
|---|---|---|
| 验收 A（功能正确性） | 后端 29 项清单 + 前端 | 后端 23 PASS + 1 条件通过 + 2 FAIL（当场修复）+ 3 N/A；前端 7/7。修复：jobs/{id} 404、PBKDF2 260k |
| 验收 B（稳定性与边界） | 10 项 | 10/10。重试耗尽（1/3→2s→2/3→4s→3/3→failed）、熔断（5 连败→503→冷却恢复）真实验证；fin-data 不可达不崩溃；3 并发 chat 全 done |
| 验收 C（端到端） | 10 项 | 10/10。全新用户全流程 + 越权隔离（u2 读 u1 job 404、PATCH 404） |
| 回归（更名+CR 后） | 前端 5 项 + 后端 11 项 | 前端 5/5（build+preview 200）；后端 R01–R11 全 PASS（真实 chat 74s 含事实） |

独立评估器（AGIM_LOOP_EVALUATOR）两轮均 agree，认为证据具体充分；仅指出截图仍显示 PortWise 属品牌残留小瑕疵（不影响目标达成）。

---

## 6. 风险与遗留清单（后续里程碑）

**短期（M4/M5 内）**
- L1 自动化任务仅 CRUD，**调度执行（APScheduler）+ next_run_at 未实现**——一期核心的「自动化」尚未真正跑起来；
- L2 消息通道仅配置落库，**真实推送（email/webhook/IM）未接**；
- L3 订阅（支付/计费）未做；
- L4 Google OAuth 需真实凭据，且 **state 未落库校验（CSRF 缺口）**；
- L5 项目目录未 git 提交（services/invstbot、apps/myfund-web 为未跟踪状态，首次 commit 才有历史）。

**运维/上游**
- L6 fin-data composite/stock-dossier 聚合内部子查询间歇 6s 超时（直连验证为上游问题，PortWise 已有回退兜底，建议上游排查）；
- L7 本机 8001 有 fin_data 旧实例绑 0.0.0.0（建议清理）；
- L8 运行时：本机 snap node 重定向静默零输出 → AGIM_NODE 默认 bun；部署环境建议装真实 node 或统一运行时；
- L9 测试账号残留 dev DB（data/myfund.db），上线前需清库重置。**迁移后注记**：该文件已备份为 `data/myfund.db.bak`；生产以 MySQL `myfund` 为准，测试走 `myfund_test_local`。

**体验/工程**
- L10 看板行情价格尽力富化（行情接口不可用时显示 —）；注册成功未自动登录；搜索框为占位；
- L11 冒烟脚本散落 /tmp，未固化为仓库内 pytest 套件；无 ruff 质量门。

---

## 7. 可执行建议（按优先级）

**P0（上线前必须）**
1. **自动化调度执行**：接入 APScheduler，automation_task 按 schedule_type/value 触发，落地 next_run_at 持久化；先支持 daily/cron 两种最简调度；
2. **真实推送最小闭环**：先接 email（复用 ai-agent-platform/lib 的 email_sender 先例），channel.enabled=true 时把自动化报告/chat 结果推送出去；
3. **安全补缺**：Google OAuth state 落库校验；auth 端点加限流（防爆破）；JWT_SECRET/GOOGLE_* 从 systemd env 注入（当前 .env.example 仅样例）；
4. **git 入库**：首次 commit services/invstbot + apps/myfund-web，建立版本基线。

**P1（一期体验补完）**
5. 前端：注册成功自动登录；搜索框接 fin-data 代码/名称联想（visual 规范有「添加股票」联想先例）；看板支持自选排序；
6. 测试固化：把 /tmp 冒烟脚本迁移为 `services/myfund/tests/` pytest 套件 + 前端 playwright 冒烟，纳入部署前检查；
7. 环境治理：清理 8001 旧实例；统一 node/bun 运行时并在 README/deploy.sh 固化；上线前清 dev DB。

**P2（二期/上游协作）**
8. 订阅与计费（订单/配额表 + 权益校验）；
9. 与 fin-data 侧协作排查 composite dossier 6s 超时根因（建议其聚合子查询并行化 + 分源超时）；
10. 港股/美股 dossier 回退支持（当前回退仅拼 A 股 sh 前缀）；
11. chat 多轮上下文（chat_session 已建表，可扩展 messages 关联）。

---

## 8. 文档索引

- 本报告：`PROJECTS/loops/f5ba4dde-76a2-4385-8e82-10a154fd5abe.md`
- 项目档案：`PROJECTS/myfund-project.md`
- PRD：`PROJECTS/myfund-prd.md`
- 验收计划/报告：`PROJECTS/myfund-acceptance-*.md`（plan、a-backend、a-frontend、b、c、regression-backend、regression-frontend）
- 视觉规范：`PROJECTS/portwise-ui-visual-analysis.md`
- 代码：`/root/workspace/ai-agent-platform/services/myfund/`、`/root/workspace/ai-agent-platform/apps/myfund-web/`
