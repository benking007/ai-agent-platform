# myfund Harness 与自动化：稳定性 / 健壮性 / 灵活性评估

> 日期：2026-09-01  
> 范围：`agent_runtime` / 角色约束 / 工具面（harness），以及 `scheduler` → `run_automation_task` → `scripts_runner` / LLM 轨（自动化）。  
> 目标：稳定性与健壮性是系统底线；任务通用灵活性是业务差异化。二者需要分层，而不是互相稀释。

---

## 1. 结论先行

当前架构**已经具备可用的运行时护栏**（墙钟超时、loop_guard、上下文压缩、角色门禁、任务包 pipeline、silent 未命中、jsonl 可观测），足以支撑个人投研场景的日常诊断与定时监控。

真正的核心风险不是「缺某几个 if」，而是：

1. **同一套 harness 同时服务交互式 chat 与无人值守自动化**，失败语义、超时预算、工具权限却没有按场景切开。
2. **自动化双轨**（有 `task.json` 的脚本包 vs 无包的纯 LLM）状态机、扣点、通知、产物提炼路径分叉，回归成本随任务类型线性上升。
3. **灵活性被 schema CHECK 和 `TYPE_SPECS` 钉死在 10 个枚举类型上**，新场景要么硬改 DDL，要么退化成「纯 prompt 的 W2/W4」，把稳定性押在模型身上。
4. **调度与执行仍是单进程内存不变量**（`_running`、构建 `_started`、MCP stdio、验证码）。进程重启 = 租约/冷却/并发计数丢失；多 worker 已被拒绝，但这也意味着没有水平扩展与故障隔离。

稳定性评分（主观，相对「个人投研 + 定时监控」目标，不是券商级）：

| 面 | 现状 | 说明 |
|----|------|------|
| Harness 循环健壮性 | **中上** | 护栏多且有效，但工具面过大、取数守卫文档与代码不一致 |
| 自动化执行确定性 | **中** | 脚本轨可预期；LLM 轨与预警降级会把「脚本失败」变成「再调一次模型」 |
| 故障隔离 | **中下** | 无队列、无独立 worker；一次卡死的 LLM/上游会占满 tick 信号量 |
| 任务表达灵活性 | **中** | pipeline + params + judge + `needs_harness` 模型很好，但类型封闭 |
| 可观测与复盘 | **中** | jsonl 有 run 级字段；缺任务级 SLO、缺脚本阶段火焰图、缺用户侧失败归因 |

---

## 2. Harness：它实际是什么

```
用户 / 调度
    │
    ▼
chat.py 或 automation_runner.invoke_agent
    │
    ▼
agent_runtime.run_agent / run_agent_sync
    │  system = AGENTS.{role}.md + HARD_RULES + persona
    │  tools  = TOOL_REGISTRY + user_data MCP + iFund MCP
    ▼
llm.chat_completion  ←→  工具 handler（fin-data / iFund / web / memory）
    │
    ▼
AgentResult（answer / events / usage / tool_calls / finish_reason）
```

角色切分是正确的稳定化手段：

| 角色 | 工具 | 门禁 | 用途 |
|------|------|------|------|
| invest | 全量 | 有 | 交互诊断、提案 |
| executor | 有（跳过门禁） | 无输入门禁 | 已批准任务执行 |
| creator / judge / distill / summarize | **无工具** | 部分跳过 | 规划、判定、提炼 |

这是 harness 最扎实的一层：**用角色把「会不会乱跑工具」从 prompt 纪律提升为代码纪律**。`NO_TOOLS_ROLES` 让 judge/distill 无法再打行情，避免判定环节二次放大成本。

### 2.1 已有、值得保留的护栏

- **循环收敛**：相同工具签名 / 上游全挂 / 连续空结果会软收尾再硬停（`LOOP_GUARD_STREAK`、`EMPTY_RESULT_STREAK`）。
- **确定性工具去重**：`DEDUP_TOOLS` 避免同一参数的持仓/详情反复注入挤爆上下文。
- **上下文压缩**：字符上限 + 工具结果压缩，避免 384K 窗口被 K 线数组撑死。
- **取消协作**：`context._cancel_event` 在墙钟超时后于轮/工具边界收口；自动化还有线程内 `Task.cancel`。
- **单轮 LLM 超时**：首超注入收尾指令，再超 `finish_reason=llm_timeout`。
- **见底中止**：循环内查余额，避免一次深度研究把账户打穿。
- **输入门禁**：invest 拦截改文件 / 执行脚本 / 密钥类请求。

这些说明 harness **不是裸 function-calling 环**，已经按生产事故在打补丁。

### 2.2 稳定性缺口

**A. 交互与无人值守共用一套默认预算**

| 路径 | max_iter | 墙钟 |
|------|----------|------|
| Chat（近期配置） | `CHAT_MAX_ITER`（默认 24） | `CHAT_AGENT_TIMEOUT_SEC`（180s） |
| 自动化 `invoke_agent` | 按角色（executor 偏长） | `AUTOMATION_AGENT_TIMEOUT_SEC`（180s） |
| 深度研究子代理 | `SUB_MAX_ITER=6` | 继承外层 wait_for |

180 秒对「看一眼现价」过长，对「F3 穿透 + 写报告」可能过短。更关键的是：**超时后 `run_agent_sync` 仍可能留下孤儿线程**（文档已承认），上游 HTTP 不一定取消成功。无人值守场景下，孤儿线程会继续占连接池与积分。

**B. 工具面过大，模型选错工具的代价由稳定性买单**

静态注册约 36 + MCP 动态十几个。invest 系统提示同时要求 skill 路由、分析指南、记忆、澄清 JSON、提案 JSON。结果：

- 简单问价也可能先 `list_skills` / `load_analysis_guide`，多轮才碰行情。
- 工具失败文案不统一（`_err` / MCP error / 连接拒绝字符串），loop_guard 靠子串启发式（`UPSTREAM_DOWN_MARKERS`），新错误格式会漏判。
- `fin_data_query` 是泛化逃逸舱：skill 里写了路径就能打。路径有校验，但**把「端点目录」交给 markdown skill**，skill 过期 = 运行时 404 循环。

**C. 文档中的「取数守卫」与代码不一致**

`docs/automation-observability.md` 写明 `FETCH_GUARD_LIMIT=4`、触顶返回 `FETCH_BLOCKED_NOTICE`。当前 `agent_runtime.py` **没有**这套符号。实际只靠 loop_guard 与 DEDUP。  
后果：F1/W6 类任务仍可能在一轮里打爆 fin-data；运维按文档排障会对不上字段。

**D. MCP 是单进程 stdio 总线**

user-data / iFund 各一个子进程。近期加了 RPC 锁，避免多协程写坏帧。但仍是：

- 子进程挂了要整桥重启，所有 in-flight Future 一起失败。
- chat 与自动化共享同一对 MCP，自动化高峰会拖慢前台诊断。
- 没有「MCP 熔断后降级到 HTTP tasksdk」的统一通道（脚本轨有腾讯 qt 备用，harness 轨没有对等降级）。

**E. 输出契约是「模型自觉」**

`ask_user` / `proposal` 靠回答末尾一行 JSON。提炼器（distill）会滤掉这些结构，automation 轨因此要「命中则跳过提炼」。这是脆弱耦合：模型换行、围栏、多打一行，就会变成普通 markdown，状态机进不了 `waiting_user`。

---

## 3. 自动化：灵活性真正落在哪

业务上「通用灵活」不应理解成「任意自然语言每次从零跑 agent」，而应理解成：

> **用稳定的数据面 + 可组合的判定 + 可选的 LLM 润色，表达尽可能多的监控意图。**

代码里其实已经有这个内核，只是被双轨和封闭类型挡住了。

### 3.1 一条任务的理想数据流（脚本包）

```
scheduler 30s tick
  → collect_due（enabled + active + next_run）
  → try_acquire（内存 _running + DB exec_lease_until）
  → 有 task.json？
        是 → pipeline 脚本（tasksdk，stdout 一行 JSON）
              → snapshot.hit / judge
              → 未命中：silent（不推送、不扣点）
              → 命中且 needs_harness：executor 只读快照写结论
              → 命中且纯脚本：_render_template
        否 → 纯 LLM executor（预取快照路径或 EXECUTOR_DATA_HINT）
              → distill 产物 → ask_user / proposal / success / failed
  → notify 决策链 → charge(ref_id=run_id)
```

这套 **pipeline / params / hit / judge / needs_harness** 四元组，是灵活性的正确抽象：

- W3：`fetch_quote + compute_threshold`，`needs_harness=false` → 阈值监控，确定性最高。
- W1：行情 + 事件脚本 + `judge.py` + harness → 「到点了没有」交给模型，但仍先有结构化快照。
- W6 / F1 / F3：先拉数再让 executor 写报告，LLM 不负责发现数据。
- W2 / W4：`HARNESS_ONLY_TYPES`，没有脚本包，灵活性最高、确定性最低。

**稳定的任务是「脚本出 hit，模型写人话」；不稳定的任务是「模型自己决定去哪取数、是否命中」。**

### 3.2 灵活性被什么卡住

**1）`task_type` 是 DDL CHECK，不是插件点**

SQLite / MySQL 都把类型钉死在 W1–W6 + F1–F3。新产品（例如「港股暗盘 + 汇率」）必须：

- 改 schema CHECK（生产账号往往无 ALTER）
- 改 `TYPE_SPECS` / 提案 JSON 枚举 / 前端选项
- 可能还要重建表（SQLite 老库）

这会逼产品经理把新需求塞进 W2（纯理由监控）或 W6（定时报告），**用 prompt 模拟新类型**——灵活性表象下是稳定性回退。

**2）双轨状态机**

| | 脚本轨 | LLM 轨 |
|--|--------|--------|
| 未命中 | `silent` | 无对等概念（模型几乎总会写一段话 → success） |
| 脚本失败 | 腾讯 qt 降级，再失败则 **再调 executor 预警** | 直接 failed |
| 产物 | 快照模板或 harness 正文 | executor + distill，可能 waiting_* |
| 扣点 | 命中且有 answer 才扣；judge 另扣 | 有 answer 就扣 |
| 通知 | silent 不推 | failed/success 都可能推 |

同一用户「盯买点」若构建失败没打出 `task.json`，运行行为会从「可静默」变成「每次都说话」。这不是灵活，是**不可预测**。

**3）构建与运行的时间差**

`build_service` 10 分钟墙钟、内存 `_started`。构建只做 `generate_prompt` + `plan_task_package`（拷贝模板脚本 + `py_compile`）。  
`plan_task_package` 契约是「永不抛」——规划失败任务仍可能 `active` 但无包，之后永远走 LLM 轨。用户以为自己建了「阈值盯盘」，实际每次都在烧 executor。

**4）调度模型偏「全部 due 一起跑」**

tick 内 `Semaphore(4)` + `to_thread(run_automation_task)`。30s 一拍，重启冷静期（interval 无 last 时）减轻了惊群，但：

- 没有全局队列、没有用户级公平调度。
- 一个 180s 的 F3 占一条线程，四条满了，其余 due 只能等下一拍或本拍 gather 结束。
- `collect_due` 与执行之间无「租约先占再算 due」，极端下多 tick 重叠仍可能看见同一批（依赖 DB 租约挡住）。

**5）fix-script 与通用性的冲突**

预警流允许 LLM 改 pipeline 脚本。近期加了 AST 白名单与写回前校验，攻击面小了，但**灵活性入口仍在「改正在跑的 Python」**。这和 tasksdk 白名单是两条哲学：一条是「脚本不可变、参数可变」，一条是「模型可以修脚本」。长期应只保留参数/`task.json` 修补，而不是改 `.py`。

### 3.3 健壮性亮点（应作为标准推广）

- 脚本协议极简：stdout 一行 JSON，stderr 日志，退出码，`--dry-run`。这是可测试、可降级的前提。
- tasksdk 把数据面收口到 fin-data / iFund，模板不裸访问网络（备用 qt 由框架调用）。
- `hit=false` → `silent` 是正确的产品语义（未命中 ≠ 成功推送 ≠ 失败告警）。
- `ref_id=run_id` 让收尾重试不双扣。
- 构建/执行分离，避免在 HTTP 请求里跑 10 分钟 creator。

---

## 4. 二者如何互相伤害

```
        灵活性需求                         稳定性需求
             │                                  │
             ▼                                  ▼
   「用户一句话生成任意监控」          「凌晨 2 点必须静默、可复现、可限流」
             │                                  │
             └──────── 当前实现 ────────────────┘
                      全部灌进同一 harness
```

具体互伤：

1. Chat 为了「像分析师」需要很多工具和 skill；自动化 executor 若共用工具表，就会在已有 snapshot 时仍去 `quote_*` 再打一轮。
2. 自动化为了「失败也给用户一点解释」在脚本失败后召回 executor，等于**用最贵、最不稳的路径做兜底**，还可能写出一篇像成功的分析（`_is_valid_output` 只能挡明显占位）。
3. Deep research 的并行子代理会瞬间放大 MCP/fin-data；调度 tick 同时启动 4 个任务时，前台 chat 与后台监控抢同一上游。
4. 提案 JSON 的 `task_type` 枚举写在 invest 系统提示里，模型「发明」新类型会被 422，用户以为灵活、系统其实拒单。

---

## 5. 优化建议（按杠杆排序）

原则：**灵活性上移到「任务描述层」，稳定性下沉到「运行时内核」。**  
不要再给内核加类型；给描述层加组合。

### P0 — 先让无人值守可预测

1. **切开 Chat harness 与 Automation harness 的工具白名单**  
   - executor / 自动化 invoke：默认只开 snapshot 已覆盖域的只读工具，或 **无工具**（快照已在 prompt 里）。  
   - `needs_harness=true` 的含义改为「润色」，不是「再探索」。  
   - invest / deep research 保持宽工具面。  
   **收益**：自动化成本与失败率立刻下降，chat 能力不损。

2. **补上文档已承诺的取数守卫（或改文档）**  
   - 实现 `FETCH_GUARD_LIMIT`（建议自动化 3、chat 8），触顶只注入指令、不再打上游。  
   - `finish_reason` / jsonl `fetch_calls` 与文档对齐。  
   **收益**：fin-data 被打爆的事故可复盘、可限流。

3. **构建失败不得 silent-fallback 到纯 LLM 轨**  
   - `plan_task_package` 对 `TYPE_SPECS` 内类型：规划失败 → 任务保持 `failed`/`building`，禁止 `active`。  
   - 仅 `HARNESS_ONLY_TYPES` 允许无 `task.json`。  
   **收益**：用户建的「阈值盯盘」行为与类型一致。

4. **脚本失败不要默认再跑 executor**  
   - 数据阶段：qt 降级（已有）→ 仍失败则 `failed` + 短通知「数据源不可用」。  
   - 计算阶段失败：`failed`，可选用户开关「失败时用 AI 解释」。默认关。  
   **收益**：避免「取数挂了却推送一篇像分析的幻觉」。

### P1 — 把灵活性做成组合，而不是新枚举

5. **用「能力谱」替换封闭 `task_type` CHECK**  
   建议任务描述改为稳定字段，类型变成展示标签：

   | 字段 | 作用 |
   |------|------|
   | `fetch` | 脚本名或数据意图（quote / kline / news / funds / estimates） |
   | `compute` | threshold / event / exposure / overlap / 自定义表达式 |
   | `judge` | none / script / llm |
   | `emit` | silent_if_miss / always_report / harness_rewrite |
   | `notify` | 渠道 + 静默策略 |

   W1–F3 变成 **预置谱的别名**（模板），用户或模型可以组合出第 11 种而不改 DDL。  
   迁移：保留 `task_type` 作别名，运行时只认谱字段；CHECK 放宽为 `VARCHAR` + 应用层白名单。

6. **单一运行时内核，双轨收成「有没有 pipeline」一个 if**  
   统一状态机：`running → {silent, success, failed, waiting_*}`。  
   扣点：仅 `success` 且有产物。  
   通知：`silent` 永不推；`failed` 用固定模板；`success` 走决策链。  
   脚本轨与 LLM 轨共用 `_finalize_run` / charge / notify（多数已经共用，缺的是政策一致）。

7. **任务包热更新只改 `task.json` params / pipeline 引用，禁止改 `.py`**  
   fix-script 降级为：改 `params`、换模板脚本、或生成 **新版本目录** `tasks/{id}/v2/`。  
   运行永远指向不可变 blob（内容寻址）。  
   **收益**：可回滚、可审计，灵活性转到参数而不是任意代码。

8. **调度升级为「租约队列」而不是「每拍 gather」**  
   - due 扫描只负责 `INSERT` 到 `automation_run(running)` + 占租约。  
   - 执行器从 running 队列拉取，全局并发、每用户并发分开配（已有 chat 并发可复用思想）。  
   - 进程重启：未过期租约的 running 由下一进程续跑或标记 failed（`settle_stale_runs` 已有一半）。

### P2 — 健壮性与业务体验

9. **工具错误码枚举**  
   handler 统一返回 `{ok, code, retryable, message}`。loop_guard 判 `code` 不判中文子串。MCP / HTTP / 超时映射到同一组 code。

10. **自动化专用熔断**  
    fin-data / iFund / LLM 连续 N 次失败后，本 tick 跳过同类任务，通知「数据面降级」，避免 50 个任务轮流超时 180s。

11. **墙钟与 max_iter 按「发射类型」配置**  
    `emit=silent_if_miss` 的判定任务：30s / 4 iter / 无工具。  
    `emit=harness_rewrite` 的报告任务：180s / 12 iter / 只读工具。  
    Chat 保持现配置。禁止所有路径共用一个 180。

12. **提案与澄清改为工具，而不是正文 JSON**  
    `propose_task` / `ask_user` 作为结构化 tool call（executor 禁用）。解析成功率接近 100%，灵活性从「模型会不会排版」解放出来。

13. **可观测补用户语义**  
    jsonl 已有 `tool_names` / `llm_round_ms`。建议再加：`track`（script|llm）、`stage_failed`、`fallback_used`、`spectrum`（上表字段）、`finish_reason`。前端 `silent` 显示「未命中」已在文档里列为缺口，应落地。

14. **Skill 当作版本化目录，而不是运行时路由真理**  
    skill 发布带 `endpoints[]` schema，启动时校验 fin-data 是否还活着；死链不发给模型。`fin_data_query` 仅允许目录内 path。

---

## 6. 建议的演进顺序（不按日历，按依赖）

```
① 工具白名单按角色切开 + 取数守卫对齐文档
        ↓
② 有 TYPE_SPECS 的任务禁止无包运行；脚本失败默认不召回 LLM
        ↓
③ 运行时政策统一（silent / 扣点 / 通知）
        ↓
④ 任务谱字段（灵活性）+ 放宽 task_type CHECK
        ↓
⑤ 队列化调度 + 上游熔断
        ↓
⑥ 提案/澄清工具化，fix-script 只改 params
```

①–③ 不增加产品表面灵活性，但会让现有 W1–F3 **行为与用户预期一致**，这是「灵活能卖」的前提。  
④ 才是业务制胜点：用组合表达新监控，而不是每个需求加一个 CHECK 枚举。

---

## 7. 明确不建议做的事

- **不要**为了灵活再开一条「完全自由 Python 任务」。即使有 AST 白名单，无人值守执行用户/模型代码仍是稳定性负债。
- **不要**把 deep research 默认接到定时任务。并行子代理是交互分析的奢侈品。
- **不要**在未做 ①② 前扩大 `TYPE_SPECS` 数量——每加一种类型，双轨分叉就多一条测试矩阵。
- **不要**用多 uvicorn worker 换吞吐。内存表与 MCP 不是多进程安全的；要扩展先做队列。

---

## 8. 对照代码锚点

| 主题 | 位置 |
|------|------|
| harness 循环 / 护栏 | `app/agent_runtime.py` |
| 角色与门禁 | `app/agent_prompts.py`，`AGENTS.*.md` |
| 工具与 MCP | `app/agent_tools.py` |
| 调度 | `app/scheduler.py` |
| 执行入口 / LLM 轨 | `app/automation_runner.py`（`invoke_agent`、`run_automation_task`） |
| 脚本轨 | `app/scripts_runner.py`（`run_task_with_scripts`） |
| 类型与包规划 | `app/build_planner.py`（`TYPE_SPECS`、`HARNESS_ONLY_TYPES`） |
| 异步构建 | `app/build_service.py` |
| 可观测（与代码可能漂移） | `docs/automation-observability.md` |

---

## 9. 一句话策略

把 myfund 自动化做成 **「可编程的监控谱 + 可选的写作模型」**，把 harness 做成 **「分场景的受限循环」**。  
灵活性来自谱的组合与模板市场；稳定性来自脚本命中、工具白名单、统一状态机和可取消的墙钟。二者分层之后，才不会在同一个 180 秒循环里互相拆台。
