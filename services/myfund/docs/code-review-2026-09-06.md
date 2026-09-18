# myfund / fin-data 深度代码审查（2026-09-06）

> 范围：`163e4b8..0ad18a3`（9 月 1 日 CR 合入 `main` 之后至最新远端）。
> 第一轮覆盖到 `e9dec63`（151 提交）；**补轮**覆盖 `e9dec63..0ad18a3` 两笔修复（见 §10）。
> 方法：对照编排核、自动化管线、鉴权/工具、fin-data 同步与前端接入，交叉核对关键函数与测试。
> **只出审查结论，不改业务代码。** 优先项见 §8。

---

## 0. 结论摘要

这段时间把产品从「单 agent + 多轨自动化」推进成 **自适应研究编排 + 统一自动化管线 + 诚实终态 + 数据规范同步**。共享契约下沉到 `orchestration_core`，自动化统一走 `scripts_runner → orchestrator → gate`，对话侧有 named research packet / solo 快路径 / 缺口决策。测试体量明显加大。

当前最严重的问题仍集中在三类（部分是 9 月 1 日 CR 的延续，且被新代码放大）：

1. **任务脚本沙箱被 `import app` 打穿**——子进程 env 白名单挡不住 `app.config` 重新读 `.env`；fix-script AST 白名单仍允许顶层 `app`。
2. **证据覆盖率可以虚报**——legacy 子结果在 `success` 时把全部必答维度标成已覆盖；自动化仍无 named packet。新闻 child 已强制挂上 `news/web_search/web_fetch`（§10），双源**工具面**已补，双源**证据**仍靠 gate 的「空结论缺 web」规则。
3. **快照全局命名空间**——`data/snapshots/{task_id}/{run_id}` 无 `user_id`，invest 对话可挂 `read_snapshot_file`。

其余为：空 pipeline / 模板跳过 lint、6h 租约孤儿、emergency 伪装成 partial、fin-data 任务写接口缺第二层管理鉴权、`web_fetch` 无单请求超时。

**安全基线（JWT、路径穿越、chat IDOR、产物 HTML sandbox、工具 `_user_id` 防伪造）仍然成立。** 新风险主要在「声明成功 / 覆盖完整」与真实证据之间的缝隙，以及脚本执行面。

---

## 1. 系统画像（本区间变化）

```
浏览器 SPA
  → FastAPI myfund :8010
        ├─ chat 默认 ADAPTIVE
        │     decide_adaptive_research
        │       → estimate_research_feasibility
        │       → solo 快路径 或 Flash planner + named_research_packet
        │       → 并行 child → deterministic gate → 缺口 wave → report harness
        ├─ 自动化统一管线
        │     definition / 可选磁盘包
        │       → pipeline 脚本（可空）→ judge → automation_orchestrator
        │       → final gate → 落盘 / 通知 / 版本快照 / 反馈
        ├─ fin-data :8000
        │     Tushare 目录 + canonical/shadow + 新闻 failover + jobs
        └─ MySQL/SQLite
```

政策变化（相对 9 月 1 日加固口径）：

| 当时口径 | 现在 |
|----------|------|
| 有模板类型必须有任务包 | `requires_task_package()` **恒为 False**，无磁盘包可用内存 definition |
| 无包禁止纯 LLM 轨（W2/W4 例外） | `allows_llm_track()` 兼容旧调用，实际都进同一管线并最终 Task Agent |
| 脚本失败默认不召回 LLM | **仍成立**；`ai_explain_on_fail` 可经 `task.json` params 打开 |

这是有意的「引擎自由化」，但把 9 月 1 日的任务包门槛从硬闸改成了软契约。审查按**当前代码意图**评，同时标出回退风险。

---

## 2. 做得好的地方

| 领域 | 实践 |
|------|------|
| 契约分层 | `orchestration_core` 纯函数：预算、覆盖率、缺口状态机、可行性估计，chat/automation 可复用 |
| Named packet（chat） | `_normalize_chat_plan` 强制 packet 类型、工具 allowlist 交集、点名维度不可偷偷扩维 |
| 终态诚实方向 | `status` 与 `outcome_status` 分层；stalled 轮次 `finalize_partial`；新闻 freshness 可强制 partial |
| 执行包冻结 | `freeze_execution_package` 拒绝 symlink、限制文件数/体积，降低运行中篡改 |
| 工具上下文 | `bind_tool_context_args` 剥离模型伪造的 `_` 私有键；chat 子代理排除 workspace 读工具 |
| 产物 / 签名 | artifact 文件签名绑定 purpose；HTML 预览 `sandbox` 不含 `allow-scripts` |
| 管理后端 | `/api/admin/*`、`chat_gate_admin`、调点均 `get_admin_user` |
| 数据 fail-closed | 空上游跳过 rt_snapshot；空批不推进 watermark；XTick 采集默认退役 |
| 测试 | `test_orchestration_core`、`test_chat_orchestration_m2`、`test_automation_orchestrator`、`report_regression`、gold standard 覆盖面大 |
| 反馈边界 | 运行反馈不进 versioned definition，有长度上限 |

---

## 3. P0 / 高危

### P0-1 脚本子进程可通过 `import app` 绕过 env 白名单读到 `.env` 密钥

- **位置**：`app/scripts_runner.py` `run_script` / `_script_base_env`；`app/config.py` `_load_env_file`（模块 import 即读 `SERVICE_DIR/.env`）；模板脚本如 `templates/task_scripts/fetch_multi.py` 直接 `from app.db import get_conn`
- **问题**：`_script_base_env` 正确过滤了子进程继承的 `JWT_SECRET` 等（有单测）。但 `PYTHONPATH` 指向服务目录，脚本 `import app` 会执行 `config.py` 顶层 `_load_env_file`，把磁盘 `.env` **写回子进程 `os.environ`**。同时可 `get_conn()` 拿到完整库连接。
- **触发**：任意正常 pipeline（模板已 import app）；或用户对 warning run 调 fix-script，LLM 写出含 `import app` 的脚本（AST 允许，见 P0-2）。
- **建议**：
  1. 子进程设 `MYFUND_DISABLE_DOTENV=1`，`_load_env_file` 见标志则跳过；
  2. 脚本只允许 `tasksdk` / `_common`，禁止顶层 `app`；
  3. DB 访问只走 scoped tasksdk，禁止裸 `get_conn()`；
  4. 补 **真实 subprocess + import app** 集成测试（现有测试只断言构造出的 env dict）。

### P0-2 fix-script AST 白名单仍含 `"app"`（放大 P0-1）

- **位置**：`scripts_runner.py` `_SCRIPT_IMPORT_ALLOW`；`automation.py` `POST /tasks/{id}/fix-script`
- **问题**：9 月 1 日 CR 已指出「LLM 修脚本 = 租户内任意代码执行」。本区间统一管线后脚本执行更频繁，白名单仍含 `app`。认证用户即可扩大本地危害（读密钥、扫库、经已有 DB 会话做事）。
- **触发**：对含 warning 的 run 调 fix-script；模型返回通过 AST 的恶意脚本。
- **建议**：白名单去掉 `app`；fix-script 只改 `params` / 引用模板脚本名，禁止写任意 `.py` 全文（或写后需人工确认）。与 9 月 1 日 P0-4 同一优先级，尚未收敛。

---

## 4. P1

### P1-1 legacy 子结果在 success 时虚报维度覆盖

- **位置**：`agent_orchestrator.py` `_child_result_contract`
- **问题**：无结构化 `coverage` 时，`status == "success"` 则 `covered_candidates = required`（全部必答维度），不要求 claim 绑定 dimension。
- **触发**：子代理输出散文 / JSON 解析失败走 legacy，但工具至少调用一次、文本够「实质」，`_assess_child_result` 给 success。
- **建议**：legacy 一律只认 `fact_dimensions`；绑不上维度最高 `partial`；补负例：legacy 散文不得让 gate 覆盖率 100%。

### P1-2 快照无用户隔离（跨租户读）

- **位置**：`snapshot.py` `resolve_snapshot_path` / `read_snapshot`；`agent_tools.py` `_h_read_snapshot_file`
- **问题**：路径 `data/snapshots/{task_id}/{run_id}/{kind}.json`，只校验落在 snapshots 根下。chat 编排子代理已排除该工具，**invest 全量 TOOL_REGISTRY 仍包含**。
- **触发**：已登录用户对话中模型被诱导传入他人可预测的 `task_id/run_id`。
- **建议**：路径加 `user_id` 前缀，或读时 DB 校验 `automation_task.user_id`；invest 默认不下发该工具。补跨用户负例测试。

### P1-3 任务包门槛被政策函数掏空 + 空 pipeline 直进编排

- **位置**：`automation_policy.py` `requires_task_package` 恒 `False`；`build_planner.py` 未知 `task_type` → `pipeline: []` 且 `planned: True`；`scripts_runner` 空 pipeline 跳过脚本/judge
- **问题**：自定义 `task_type` 可构建成功并跳过 fetch/judge/silent，直接 orchestrator。judge miss → silent 对此类任务无效。
- **触发**：创建不在 `TYPE_SPECS` 的类型并 build。
- **建议**：无 pipeline 必须显式 `execution_mode: orchestrator_only` 且要求 `required_dimensions` + `output_contract`；或恢复「无包不得 active」。

### P1-4 模板构建跳过 Creator `plan_lint`

- **位置**：`build_service.py` `run_build`：`if not template_prompt` 才 lint，否则 `skipped: True`
- **问题**：W1–W6 / `template_id` / 已有 template_prompt 不校验万金油维度、scope、blocking unresolved。
- **触发**：模板创建或 rebuild。
- **建议**：模板走轻量 lint（scope / blocking / data_requirements），或预置已 lint 通过的 draft 快照。补「模板跳过」回归测试。

### P1-5 自动化编排未强制 named packet / 双源（与 chat 不对称）

- **位置**：chat `agent_orchestrator._normalize_chat_plan` 有强制；`automation_orchestrator._normalize_assignment` 无 `packet_type` / `require_dual_source`
- **问题**：自动化新闻任务 child 可单源出结论；gate 只拦「空结论且无 web 证据」，不强制双结构化源。
- **补轮（`4df023c`）**：新闻维度（含早报/晨报）在 plan 规范化与 `_child_tools_for_assignment` **强制挂上** `news` / `web_search` / `web_fetch`，并写入 child `manifest.tool_scope`。空结论缺 web 证据仍 `retry`。这修的是「planner 只建议 `read_run_file`」那类生产失败，**不是** named packet，也**不是**「必须出现两条独立 evidence source」的硬门。
- **建议**：assignment 规范化对齐 chat packet 字段；gate 增加「新闻维度 ≥2 独立 evidence source」（工具挂上 ≠ 实际调用/落证）。

### P1-6 非基础设施失败收成 emergency partial，易被当成「有报告」

- **位置**：`scripts_runner.py` `_finish_from_executor` / `_complete_contract_partial`
- **问题**：编排/executor 业务失败 → 模板 emergency 报告 + `status=partial` + `outcome_status=emergency`，且可能仍通知。只读 `status` 的客户端会高估质量。
- **建议**：emergency 用 `failed` 或强制 `degraded: true` 且弱通知；UI/API 以 `outcome_status` 为权威展示。

### P1-7 DB 租约 6 小时，崩溃后长时间不可再跑

- **位置**：`automation_runner.py` `_LEASE_SECONDS = 6 * 3600`；`_try_db_lease` 把 `exec_lease_until` 写成**获取时刻**，用 `now - 6h` 判断过期
- **问题**：`settle_stale_runs` 只收口 run，不释放 task 租约。kill -9 / OOM 后同任务最长 6h `skipped`。
- **建议**：租约改为 `now + TTL`；scheduler 清理「无 running run 但 lease 未过期」的孤儿；TTL 缩到 30–60min + heartbeat。

### P1-8 fin-data 任务引擎 / 质量巡检写接口无第二层管理鉴权

- **位置**：`services/fin_data/routes/jobs_routes.py` `POST /api/v1/jobs` 及 pause/resume/retry/cancel；`quality_routes` 的 run（对照 `cron_routes.require_admin_password`）
- **问题**：仅全局 `FIN_DATA_TOKEN` / localhost 旁路。持 token 的 dashboard 用户或同机进程可触发 `full_build` / 全量巡检。cron 写接口有 admin password，jobs 没有。
- **建议**：写操作加 `Depends(require_admin_password)` 或独立 ops token。

### P1-9 `web_fetch` 无 per-request 超时，且解析与建连分离

- **位置**：`agent_tools.py` `_h_web_fetch`（`timeout=None`）；`public_http_url_error` 先 DNS 再 `httpx` 建连
- **问题**：慢源/hold connection 只靠外层墙钟；存在 DNS rebinding 窗口。redirect 逐跳验 hostname，未 pin 首次 IP。
- **建议**：connect/read 分项超时对齐 `_tool_timeout_cap`；绑定解析 IP 或禁跟随 redirect。补 rebinding / 302→内网 单测。

### P1-10 积分扣到 0 为止，不硬拒绝长任务

- **位置**：`points.py` `consume_points`；`chat.py` 入口仅 `balance <= 0` 拒绝
- **问题**：余额很少仍可跑完整编排/自动化，实际消耗可大于余额。
- **建议**：预扣/冻结，或不足即 fail-closed。

---

## 5. P2

| ID | 位置 | 问题 | 建议 |
|----|------|------|------|
| P2-1 | `agent_orchestrator.parse_judge_json` | legacy deep_research judge 失败默认 `hit=True` | 失败标 unknown / partial |
| P2-2 | `report_quality._expectation_covered` | 50% 关键词即算覆盖，短词易误匹配 | gate 从严、advisory 从宽 |
| P2-3 | `chat.py` 终态 | `ok: true` + `partial: true` 并存；error 事件改写成 thinking | 增加 `success`；流式保留 degraded |
| P2-4 | `orchestration_core.decide_gap_handling` | `self_supplement` 文案说主代理补证，实现直接进 harness | 补 bounded supplement loop 或改文案 |
| P2-5 | `guides_files.update_guides_file` | PUT 无体积上限；guide 即全局提示词 | max_length + 版本审计 |
| P2-6 | `automation_versions.restore_task_package` | 回滚只从模板 copy 脚本，丢失定制 `.py` | 快照纳入 scripts 内容或 hash |
| P2-7 | `scheduler.py` breaker | 进程内计数，多实例无效 | 共享状态或单 leader |
| P2-8 | `auth.py` `user_email_verify` | 改邮箱不 bump `token_version` | 变更后失效旧 JWT |
| P2-9 | `myfund-web` `/admin/*` | 仅 `RequireAuth`，admin 在页内二次判断 | `RequireAdmin` 路由守卫 |
| P2-10 | `ChatStream.jsx` | 主回复未剥未解析 tool XML；无 `rehype-sanitize` | 与后端 `strip_unparsed_tool_call_xml` 对齐；限制 `javascript:` |
| P2-11 | `notify.py` | 通道密钥明文 JSON | 与 model api_key 同样加密 |
| P2-12 | fin-data `data_board` / dashboard quality | 双层缓存，刷新打不穿 15min | admin `?refresh=1` + 展示 cache age |
| P2-13 | fin-data `_auth_ok` | 允许 `?token=` | 生产禁用 query token |
| P2-14 | mirror vs canonical | mirror 先 commit，canonical 失败仍对外读 mirror | 切 `canonical` 前盯 `shadow_write_audit` |
| P2-15 | `_child_tools_for_assignment` | 新闻硬规则绕过 `general_data_web` | 见 §10.3 |
| P2-16 | `_NEWS_DIMENSION_RE` | 裸「消息」过宽 | 见 §10.3 |
| P2-17 | 过程稿正则 | 能漏 `I've confirmed`，也能误伤 Key facts 小节 | 见 §10.3 |
| P2-18 | `_report_harness_materials` | 丢掉整个 `summary` | 可只留剥稿后的结论 |

---

## 6. 测试缺口

- 真实 subprocess：`import app` 后 `os.environ` 不得出现 `JWT_SECRET`
- legacy 散文子结果不得使 coverage=1.0
- `read_snapshot_file` 跨用户 `task_id` 负例
- 模板构建走 lint / 空 pipeline 不得 active
- 租约孤儿：无 running run 时应收口 lease
- `web_fetch` DNS rebinding / 302 内网
- 飞书 callback 错误 HMAC
- 主聊天正文含 `<tool_calls>` 不得渲染

---

## 7. 与 2026-09-01 CR 的对照

| 9 月 1 日项 | 本区间状态 |
|-------------|------------|
| P0 验证码比对 / vision 路径 / PYTHONPATH 覆盖 | **仍在**；本审查未复现回退 |
| P0-4 LLM 修脚本 = 任意代码 | **未收敛**，且 `import app` 使密钥面更大（本轮 P0-1/P0-2） |
| 有模板必须有任务包 | **政策撤销**（`requires_task_package` 恒 False）→ 本轮 P1-3 |
| 脚本失败不召回 LLM | **仍默认关闭**；params 可打开（P1 弱） |
| 单进程假设（验证码/熔断/锁） | **仍在**；scheduler breaker 仍进程内（P2-7） |

---

## 8. 建议落地顺序（下一轮再改代码）

1. **P0-1 / P0-2**：禁 dotenv 重载 + 收窄 import + 真实 subprocess 测试  
2. **P1-1 / P1-2**：coverage 虚报 + 快照归属  
3. **P1-3 / P1-4**：空 pipeline / 模板 lint  
4. **P1-5 / P1-6**：新闻证据双源硬门（不仅挂工具）+ emergency 展示  
5. **P1-7 / P1-8 / P1-9**：租约 TTL、jobs 管理鉴权、web_fetch 超时  

---

## 9. 审查范围与方法说明

- 第一轮：`163e4b8` → `e9dec63`
- 补轮：`e9dec63` → `0ad18a3`（`4df023c` 新闻 child 强制 web 工具；`0ad18a3` 剥离过程草稿）
- 已对 P0-1、P0-2、P1-1～P1-5、P1-7、P1-8 及补轮两笔 diff 做源码核对
- 未跑全量官方 `./run_tests.sh`，未做动态 exploit
- 前端 XSS / markdown 为静态结论，需在浏览器补一轮点击验证

---

## 10. 补轮（`e9dec63..0ad18a3`）

远端 `main` 在第一轮 CR 之后又进了 **2** 个提交，均针对自动化早报/新闻失败形态（如 run-866：planner 不挂 web、成稿带英文过程稿）。

### 10.1 变更摘要

| 提交 | 做什么 |
|------|--------|
| `4df023c` `enforce web tools for news children` | `is_news_dimension` 扩到早报/晨报/morning brief；`_normalize_assignment` 与 `_child_tools_for_assignment` 强制加入 `news/web_search/web_fetch`；child `manifest.json` 记录 `tool_scope` |
| `0ad18a3` `strip process drafts from reports` | harness 材料只留结构化字段（去掉 `summary`/`runtime`）；`_conclusion_only_summary` / `_strip_leading_process_text` / `report_quality` 过程稿正则对齐英文「I have confirmed / Let me / Key facts」；从首个 Markdown 标题起发布 |

测试：新闻 child 即使 `general_data_web=false` 仍挂上 web 工具；非新闻 child 不挂；空内部新闻 + 无 web 证据 → gate `retry`；英文过程稿 + `# 金银市场早报` 能剥到标题。

### 10.2 对上一轮条目的影响

| 条目 | 补轮后 |
|------|--------|
| P0-1 / P0-2 脚本沙箱 | **未动** |
| P1-1 coverage 虚报 | **未动** |
| P1-2 快照归属 | **未动** |
| P1-3 / P1-4 空包 / 模板 lint | **未动** |
| P1-5 双源不对称 | **部分关闭**：工具面强制挂上；证据面仍是「空结论才要 web」，不是「必须双源都用过」 |
| P1-6 emergency partial | **未动** 终态语义；成稿更干净，emergency 维度摘要会剥过程段 |
| P1-7～P1-10、P2 其余 | **未动** |

### 10.3 补轮新问题

#### P2-15 新闻硬规则绕过 `general_data_web` 开关

- **位置**：`automation_orchestrator._child_tools_for_assignment`；单测 `test_news_child_requires_web_tools_even_when_planner_omits_them` 显式关掉 `general_data_web` 仍断言 `web_search`/`web_fetch` 在 allowlist
- **问题**：引擎配置「关闭联网」对新闻 child 不生效。若开关本意是合规/成本熔断，早报任务仍会打公开网。
- **建议**：文档写明 F1 优先于 tool_groups；或熔断时改为「禁止出空结论成功」而不是暗中打开 web。

#### P2-16 `消息` 子串过宽，非新闻 child 也可能被挂上三件套

- **位置**：`automation_policy._NEWS_DIMENSION_RE` 含 `消息`
- **问题**：objective / dimension 里出现「消息面」「没有消息」「资金消息」即 `is_news_dimension=True`，进而强制 `news/web_search/web_fetch`，多耗 token，且可能把非新闻任务送进新闻 gate。
- **建议**：去掉裸 `消息`，或要求与新闻/资讯/快讯/早报共现；补「计算均线 + 消息面」负例。

#### P2-17 过程稿剥离是启发式，能漏也能误伤

- **位置**：`_LEADING_PROCESS_RE`、`_CHILD_PROCESS_PARAGRAPH_RE`、`_PROCESS_PREAMBLE_RE`
- **问题**：从首个 `#` 标题切开能修好 run-866；`I've confirmed` / `Here are the key facts` 仍可能漏。正文合法小节「Key facts:」若出现在标题前会被整段丢掉。无标题的合格中文「核心结论」报告若前缀匹配失败，可能整篇带着过程稿通过 `_CHINESE_REPORT_FEATURE_RE`。
- **建议**：剥稿后仍跑 `_is_valid_report`（已有）；对无标题中文报告在特征句之前同样切一刀；补「I've confirmed」与「正文 Key facts 小节」两例。

#### P2-18 harness 不再传入 child `summary`

- **位置**：`_report_harness_materials` 白名单字段
- **问题**：防止过程稿进成稿，方向对。若 `facts` 为空、有用信息只在 `summary`，writer 会少上下文，更容易走 emergency。
- **建议**：可保留一份 `_conclusion_only_summary(summary)` 而不是整字段丢掉。

### 10.4 补轮做得好的点

- F1 写成运行时契约而不是 planner 提示，并在 plan.json 与最终工具装配两处落地，避免只改一处被 raw `run_child` 绕过。
- `tool_scope` 落入 child manifest，事后能对「当时到底给了哪些工具」审计。
- 成稿材料与过程叙述分离；从 Markdown 标题起发布，避免漏空行时误删第一节。
- 回归对准具体生产失败形态（run-866 英文稿、planner 漏 web），而不是只改文案。

