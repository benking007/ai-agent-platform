# MyFund Agent / Harness 架构审查与收口方案

> 日期：2026-09-05  
> 范围：首页会话、自动化创建、自动化执行、主/子 Agent、Harness、会话与运行观测  
> 参考：AGIM `AgentBase`、`SubagentRun`、父 Agent 控制权、session binding 设计

## 1. 结论

MyFund 当前不是“有两套 Agent”，而是“同一个 `run_agent` 外围存在多套运行控制面”：

- 首页会话在 `chat.py` 内负责模式路由、重试、墙钟、降级答案、事件转换和计费；
- 普通对话编排由 `agent_orchestrator.py` 负责规划、并行 child、核验和成稿；
- 自动化单 Agent 在 `automation_runner.py` 内另建线程、取消、重试、观测和返回合同；
- 自动化多 Agent 又由 `automation_orchestrator.py` 建立一套文件隔离、child、gate、补缺轮次和最终化。

底层循环复用了，但运行身份、状态、生命周期、Subagent 语义和观测没有成为平台级合同。因此新增一种入口、运行模式或 Agent 角色时，容易继续复制控制逻辑。

正确的收口方式不是把 chat 和 automation 强行改成同一套编排算法。两者风险模型不同，应该统一“运行合同和生命周期”，保留不同的“编排策略和产品策略”。

## 2. 现状调用链

```mermaid
flowchart TD
  C["首页 POST /api/chat"] --> CJ["chat job"]
  CJ --> CR["chat.py 路由/重试/降级"]
  CR --> S["run_agent"]
  CR --> CO["agent_orchestrator"]
  CO --> CC["executor children"]
  CC --> S

  A["自动化创建/定时触发"] --> SR["scripts_runner"]
  SR --> AO["automation_orchestrator"]
  AO --> AR["automation_runner.invoke_agent"]
  AR --> T["daemon thread + asyncio.run"]
  T --> S
```

共有能力散落在不同边界：

| 能力 | Chat | Automation |
|---|---|---|
| 运行身份 | job id + session id，未进入 runtime 合同 | automation run id + task id，子调用另行生成状态 |
| 模式路由 | single / deep / orchestrated | script pipeline / orchestrated / creator / distill |
| 超时取消 | uvicorn loop + `wait_for` | daemon thread + Future + cancel event + run fence |
| 子 Agent | 内存 child result + UI event | 文件隔离 child workspace + result.json |
| 最终化 | 对话部分答案 | gate + harness writer + emergency report |
| 观测 | job event / log / status | manifest / observation / run DB |

## 3. 与 AGIM 的关键差异

AGIM 的核心不是“能调多个模型”，而是把语义边界钉死：

1. Subagent 是父 turn 保留用户回复权时派出的隔离工人；同族换模型和跨 adapter 都属于同一个语义。
2. 每次调用有独立、可关联的运行身份；并发调用的派生状态不能放到 adapter 单例上。
3. session、agent/backend 选择、父子关系和用户控制权是不同概念。
4. brief 至少表达 objective、output format、boundaries、done when。
5. 同族与跨 adapter 最终都投影为统一 `SubagentRun`，父 Agent 只消费受限摘要并负责合成。

MyFund 当前相应信息大多隐含在 `role`、`mode`、`context['_...']` 和各类 result dict 中，缺少一个稳定的上层合同。

## 4. 严格 CR 发现

### P1：运行控制面分裂

`chat.py` 和 `automation_runner.py` 都直接组装 runtime 参数，各自决定超时、重试、错误和结果字段。任何 runtime 参数新增都必须同步修改多个入口，且很难证明语义一致。

本轮处理：引入 `agent_harness.py`，以 `AgentRunSpec` 作为统一输入，以 `AgentRunIdentity` 作为统一关联信息；chat 的三种路由和 automation 的同步调用都经过 Harness。

### P1：context 复制会切断取消与观测

自动化线程包装曾在进入 worker 前再次 `dict(context)`。`_cancel_event` 恰好是引用对象，部分场景仍能工作；但 worker 新建的 `_observation_sink`、`_agent_task` 和 `_run_fence` 不会回到调用方字典，超时响应可能丢失已完成工具和 token 观测，调用方也无法看到同一个执行控制面。

本轮处理：线程适配器使用同一个可变控制面；请求参数仍通过 `AgentRunSpec` 保持不可变。

### P1：Chat child 与 Automation child 没有统一语义

Chat child 面向 UI 输出 `child_started/child_complete`；Automation child 面向磁盘输出 `result.json`。二者没有共同 run id、parent run id、target、brief 和终态枚举，后续无法用一套前端卡片、审计查询、成本树或取消接口展示。

本轮处理：两条路径均额外输出 `SubagentRun/v1`，保留原字段兼容现有前端与任务产物。

### P1：运行身份和会话身份耦合不足

Chat session、chat job、automation task、automation run 和 child id 分散在不同存储中。无法从任一 child 稳定反查“谁拥有最终回复、属于哪个产品入口、哪个会话/任务触发”。

本轮处理：新增统一 identity envelope；持久化索引表留到下一阶段，避免在合同尚未稳定时同时迁移 MySQL/SQLite schema。

### P1：两条路径没有共享容量与公平调度

Chat child 使用进程内 asyncio semaphore，Automation child 使用另一套进程级 threading semaphore；两者只限制自己，看不到对方。多个 scheduler run 与一个深度会话可同时把 fin-data、模型并发和数据库连接推到各自上限之和，交互请求也没有优先级或配额保障。

后续应由 Harness 提供进程级 capacity governor，按 `surface/stage/backend/tool_group` 计量；总上限统一，Chat 保留少量交互保底槽，Automation 支持排队与 deadline-aware 放弃。不能只把两个现有 semaphore 的数字改成一样。

### P1：从会话创建自动化后的血缘会断开

会话里的 proposal/TaskDraft 可以生成 automation task，但执行期只知道 task/run，无法稳定追溯创建它的 AgentRun、会话轮次和确认版本。产品诊断“为什么这个策略这样执行”时，审计链只能靠 prompt 和零散字段拼接。

M2 repository 需要把 `origin_agent_run_id/origin_session_id/origin_message_id` 固化到 automation definition version；后续修改生成新版本，不覆盖历史血缘。

### P2：`context` 仍是隐式控制总线

`_hard_deadline_monotonic`、`_automation_config`、`_run_workspace`、`_agent_task` 等 magic key 数量过多。拼写错误不会在边界失败，而是在运行中表现为超时、权限或落盘异常。

本轮只把运行身份移入 typed envelope。后续应把 deadline、cancellation、workspace、observation、tool policy 拆成显式 dataclass；legacy dict 作为迁移适配层保留一段时间。

### P2：角色、执行模式与权限策略混在一起

`executor`、`automation_child`、`automation_parent` 同时表达提示词身份、工具权限、最终输出协议和编排层级。Chat child 与 Automation child 即使都做只读研究，也会走不同的 role 分支。

后续应引入独立维度：`persona_role`、`orchestration_role`、`tool_policy`、`output_contract`。旧 role 映射到四维配置，不再继续新增条件分支。

### P2：规划器绕过统一 runtime

Chat 的拆解/规划/校验存在直接 `chat_completion('flash')` 调用。虽然局部累计了 usage，但没有完整继承统一 event、policy、cancellation、backend resolution 和 audit 合同；`flash` 也是硬编码。

后续应把 planner、critic、writer 都注册为 Harness stage，使用“显式 backend > role binding > 父 backend > 可用默认”的解析顺序。

### P2：同步/异步桥接仍然重复

自动化由于 scheduler 和同步 pipeline 的历史原因使用 daemon thread + `asyncio.run`；chat 直接运行在 uvicorn loop。当前保留这两种 transport adapter，但取消、identity 和结果合同已经统一。下一阶段应让 scheduler 投递异步 AgentRun，由单一受监管 runner 执行；同步 facade 只留给迁移调用点。

### P3：核心文件过大

`agent_runtime.py`、`agent_orchestrator.py`、`automation_orchestrator.py`、`scripts_runner.py` 同时包含合同、策略、执行和输出细节，修改影响面难以评估。

拆分应沿稳定边界进行，而不是按行数拆文件：contracts、policy、runtime adapter、orchestration strategy、finalizer、repository。

## 5. 目标架构

```mermaid
flowchart TD
  API["Chat / Automation / API"] --> APP["Agent Application Service"]
  APP --> H["Agent Harness\nidentity · lifecycle · cancellation · events"]
  H --> R1["Single strategy"]
  H --> R2["Interactive research strategy"]
  H --> R3["Automation strategy"]
  R1 --> L["Agent Runtime Loop"]
  R2 --> SUB["Subagent Dispatcher"]
  R3 --> SUB
  SUB --> L
  L --> TB["Tool Bus + Policy"]
  H --> STORE["Run Repository / Event Store"]
  STORE --> MYSQL["MySQL production"]
  STORE --> SQLITE["SQLite tests"]
```

职责约束：

| 层 | 只负责 | 不负责 |
|---|---|---|
| API / scheduler | 鉴权、输入、提交、查询 | 模型重试和 child 调度 |
| Application Service | 会话/任务与 AgentRun 的绑定、幂等提交 | tool loop |
| Harness | identity、生命周期、取消、事件、transport adapter | 投资业务拆解 |
| Strategy | plan/fan-out/gate/finalize | DB/API 细节 |
| Runtime Loop | LLM turn、tool dispatch、loop guard | 产品状态机 |
| Tool Bus | schema、权限、超时、审计、结果边界 | 最终报告写作 |
| Repository | portable persistence、租约、查询 | 执行策略 |

## 6. 统一合同

### AgentRun/v1

```json
{
  "schema_version": 1,
  "run_id": "myfund-dx-...",
  "parent_run_id": "automation-run-...",
  "session_id": "chat-session-...",
  "surface": "chat|automation",
  "mode": "adaptive|single|deep_research|orchestrated",
  "requested_mode": "adaptive",
  "role": "invest|automation_parent|...",
  "backend": "pro|flash|...",
  "status": "running|completed|partial|failed|timeout|cancelled"
}
```

### SubagentRun/v1

```json
{
  "schema_version": 1,
  "run_id": "subrun-...",
  "parent_run_id": "...",
  "surface": "chat|automation",
  "target": {
    "kind": "same_family",
    "agent": "myfund",
    "role": "executor",
    "backend": "flash"
  },
  "brief": {
    "objective": "...",
    "output_format": "ChildResultContract/v1",
    "boundaries": [],
    "done_when": []
  },
  "status": "completed|partial|failed|timeout|cancelled",
  "summary": "...",
  "tool_calls": [],
  "usage": {}
}
```

旧的 `child_terminal_counts`、`rounds`、child UI event 和 result.json 都继续保留。新合同是稳定投影，不要求两种编排立刻共享同一内部实现。

## 7. Chat 与 Automation 的策略差异必须保留

| 维度 | Chat | Automation |
|---|---|---|
| 最终控制权 | 当前用户 turn | automation run |
| 交互 | 可 ask_user / 用户停止 | 无人值守，不能等待用户 |
| 时延偏好 | 优先首屏反馈与阶段性答案 | 优先确定性、证据落盘和可恢复 |
| child 隔离 | 内存隔离即可起步 | 必须 workspace、manifest、证据路径隔离 |
| 失败输出 | 可返回明确 partial | silent/partial/fail 由任务合同决定 |
| 工具策略 | 用户上下文下的只读分析 + 经批准动作 | 默认最小只读 allowlist，写动作必须预编译 |

统一 Harness 不等于统一默认值。每个 surface 必须有显式 policy profile，禁止用大量 `if role == ...` 隐式推断。

## 8. MySQL / SQLite 持久化约束

下一阶段增加 `agent_run` / `agent_run_event` / `subagent_run` repository 时：

1. 业务代码只使用 repository，不直接拼方言 SQL。
2. 主键使用应用生成的字符串/UUID，避免依赖 MySQL 自增语义来构造父子树。
3. status、surface、mode 使用短字符串并在应用层校验；SQLite 测试不能跳过相同约束测试。
4. JSON 字段通过现有 DB adapter 编解码；查询关键字段单独列化，不依赖 SQLite/MySQL JSON 函数差异。
5. 时间统一存 UTC 文本或统一精度的时间列，不把 monotonic deadline 持久化；恢复时根据 wall-clock deadline 重新计算。
6. lease/version 使用条件更新实现幂等状态迁移；MySQL 与 SQLite 都测试重复提交、并发完成、超时恢复。
7. migration 先 expand、双写/回填、再切读，最后 contract；不得在应用启动时 destructive rebuild。

## 9. 分阶段路线

### M0（本轮已完成）

- 新增统一 AgentRun identity/spec/result contract；
- Chat single/deep/orchestrated 通过一个 Harness 分派入口；
- Automation `invoke_agent` 使用相同 Harness contract；
- 修复自动化线程 context 复制导致的控制面分裂；
- Chat 与 Automation 都输出 `SubagentRun/v1`；
- 新字段只增不删，兼容现有 API、前端、manifest 和测试打桩点。

### M1（自适应研究闭环，已完成）

- 普通会话删除“研究模式”UI 和公开 API 字段；旧客户端残留属性由兼容解析忽略，不能再强制路由；
- Harness 根据请求目标识别 quick、focused、comprehensive，不把“是否研究”交给用户猜测；
- 资产研究在执行前形成确定性 `required_dimensions`，规划器只负责分组，不能改名、遗漏或扩张完成标准；
- focused 初始派发 1 个 child、单 child 最多 8 轮、最多 2 个研究 wave；comprehensive 初始派发 2 个 child、单 child 最多 10 轮、最多 3 个 wave；
- 每轮以有 dimension 绑定的事实/推断核验覆盖率，只针对仍缺失的维度补发最多 1 个 child；达到目标、耗尽轮次、token、墙钟或无可执行缺口时停止；
- 最终报告另做一次目标覆盖检查，漏答时仅基于已接受材料修订 1 次；仍未达成、规划降级或预算不足均明确返回 `partial`；
- 自动化创建的 fallback 和自动化执行的 generic dimension 同样使用资产研究目标编译器，保留显式任务合同的优先级；
- 本阶段只增加运行时合同与观测字段，不新增表、列或数据库方言，SQLite 测试与 MySQL 生产部署无需 schema 迁移。

### M2（下一阶段）

- 提取 `AgentControlContext`：deadline、cancel、workspace、observation、tool policy；
- planner/critic/writer 全部注册为 Harness stage，去除直接 `chat_completion`；
- 用 `SubagentSpec` 统一 child brief、backend resolution、深度/并发/token cap；
- 增加跨 Chat/Automation 的 capacity governor 与交互保底配额；
- child 事件从 queued → running → terminal 完整闭环，拒绝时也关闭 pending 卡。

### M3

- 增加双数据库兼容的 AgentRun repository 和 event store；
- Chat job、automation run 作为 owner 绑定 AgentRun，不再承担 Agent 内部状态；
- 统一取消、重试、恢复和成本树查询 API；
- 前端使用同一 Subagent 卡片展示 chat/automation，只以 badge 区分执行策略。

### M4

- scheduler 改为投递受监管异步 AgentRun；
- 删除大部分同步 daemon bridge 和 legacy magic context；
- 按 contracts/policies/strategies/adapters/repositories 拆分 God files。

## 10. Eval 与验收

| 维度 | 必测案例 | 判定 |
|---|---|---|
| 路由 | chat single/deep/orchestrated；automation creator/executor/orchestrated | 每次只有一个 AgentRun identity，mode 正确 |
| 父子树 | 两 child 成功、一个失败、一个超时、用户取消 | 每个计划 child 都有且只有一个终态 |
| 父控制权 | child 返回 ask_user/提案/过程文本 | child 不能夺取用户回复权，父负责合成 |
| 权限 | child 请求超出 inherited allowlist | fail closed，不能扩权 |
| 超时 | LLM、tool、child、总墙钟分别超时 | 取消可传播，已有 usage/tool observation 不丢 |
| 降级 | planner 失败、部分证据、writer 失败 | 返回明确 partial 或 fail，不伪成功 |
| 幂等 | 重复 scheduler tick、恢复后再次完成 | 不重复 child、不重复计费、不重复通知 |
| 数据库 | 全套 SQLite；关键状态机 MySQL | 两库状态和字段合同一致 |
| UX | 刷新、断线重连、Stop child | 卡片不幽灵、不倒退、终态可追溯 |

当前 M0 的价值是先建立“只有一个运行语义”的事实源。后续优化必须继续向 Harness 和统一合同收敛，不能再从 chat 或 automation 边界直接新增一套模型调用、线程或 child 状态。
