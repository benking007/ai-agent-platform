# myfund 投资策略平台目标架构

> 状态：架构审查与演进基线（2026-09-05）。本文定义 myfund 从“对话 + 自动化功能集合”演进为“高自由度投资策略管理平台”的领域边界、运行模型和分阶段路线。系统现状与部署细节见 `myfund-architecture.md`。
> MySQL 生产迁移、验证和回滚步骤见 `mysql-strategy-platform-rollout.md`。

## 1. 结论

myfund 已具备可用的对话 Agent、数据工具、自动化构建、定时执行、报告产物和通知链路，但当前中心对象仍是 `chat job` 与 `automation_task`，不是“投资策略”。这会造成五个结构性问题：

1. 对话中的分析结论不能稳定沉淀为可版本化、可比较、可复用的策略。
2. `automation_task` 同时承担策略定义、调度、启停、构建、执行租约和通知绑定，职责过载。
3. 组合诊断依赖自选列表或自然语言上下文，缺少持仓、权重、成本、交易和估值快照等事实模型。
4. 执行结果以报告为终点，缺少信号、决策、后验表现和用户反馈，无法衡量策略是否有效。
5. 调度与执行仍在单进程内；已有租约和停机收敛能力，但还不具备横向扩展、积压治理和独立故障域。

目标不应是立即拆成大量微服务。推荐先建设“模块化单体控制面 + 可独立部署的执行 worker”，先把领域边界、契约和数据模型做对，再按负载拆服务。

## 2. 产品语义

平台中的“策略”是一个可版本化的研究与监控程序，而不是一段 prompt，也不等同于一个 cron 任务。它至少包含：

| 维度 | 含义 |
|---|---|
| Intent | 用户目标、假设、适用范围、完成判据 |
| Universe | 标的集合、组合、筛选器或动态数据集 |
| Trigger | 定时、事件、价格/指标条件或手动触发 |
| Analysis | 数据需求、指标、分析步骤和必要维度 |
| Decision | 信号规则、置信度、风险约束和建议边界 |
| Output | 结构化结果、报告、证据与解释契约 |
| Delivery | 通知渠道、静默规则、升级规则 |
| Evaluation | 后验窗口、基准、命中定义和用户反馈 |

myfund 当前定位应保持为“研究、诊断、监控与决策支持”。如果未来接入券商交易，必须新增独立的交易授权、适当性、风控、双重确认和审计域，不能让研究 Agent 直接获得下单权限。

## 3. 目标领域模型

### 3.1 聚合与职责

| 聚合 | 核心实体 | 负责 | 不负责 |
|---|---|---|---|
| Research Workspace | Conversation、Message、Insight、Citation | 对话上下文、可引用洞察、证据 | 调度与执行状态 |
| Portfolio | Portfolio、Account、Position、Transaction、ValuationSnapshot | 真实/模拟组合事实与时间切片 | 分析 prompt |
| Strategy | Strategy、StrategyRevision、StrategyBinding | 策略身份、不可变版本、绑定对象 | run 的瞬时状态 |
| Automation | Schedule、TriggerPolicy、DeliveryPolicy | 何时触发、如何通知 | 策略正文 |
| Execution | StrategyRun、StepRun、Evidence、Artifact、Signal | 一次确定版本的执行与结果 | 修改策略版本 |
| Evaluation | EvaluationWindow、Outcome、Feedback | 后验表现、质量与用户反馈 | 生产执行调度 |
| Capability | Capability、CapabilityVersion、PermissionPolicy | 工具/数据源能力、版本与授权 | 用户投资数据 |

关键关系：

```mermaid
erDiagram
    STRATEGY ||--o{ STRATEGY_REVISION : versions
    STRATEGY_REVISION ||--o{ STRATEGY_BINDING : applies_to
    PORTFOLIO ||--o{ STRATEGY_BINDING : target
    STRATEGY_REVISION ||--o{ SCHEDULE : triggered_by
    STRATEGY_REVISION ||--o{ STRATEGY_RUN : snapshots
    STRATEGY_RUN ||--o{ EVIDENCE : cites
    STRATEGY_RUN ||--o{ ARTIFACT : produces
    STRATEGY_RUN ||--o{ SIGNAL : emits
    SIGNAL ||--o{ OUTCOME : evaluated_by
    CONVERSATION ||--o{ INSIGHT : distills
    INSIGHT }o--o{ STRATEGY_REVISION : promotes_to
```

### 3.2 版本规则

- `Strategy` 是长期身份，只存名称、所有者和当前发布版本。
- `StrategyRevision` 一经发布不可修改；用户编辑产生新 revision。
- 一次 `StrategyRun` 必须固定 revision、执行计划、参数、能力版本、数据时点和配置指纹。
- 展示层可以说“编辑策略”，存储层必须是“创建新版本并切换绑定”。
- 历史 run 永远读取自身快照，不回查当前策略定义来解释历史结果。

代码已实现兼容底座：`strategy_contract.py` 将现有数据库任务与磁盘执行包投影为规范快照；run manifest 冻结该快照和哈希，并通过 `GET /api/automations/runs/{run_id}/strategy` 提供本人审计查询。Phase 1 又新增数据库级 `strategy / strategy_revision / strategy_binding`。旧任务仅在创建、显式修改或导入时投影为不可变 revision；执行期只读取已有 binding 指向的 revision，未绑定任务继续从 `automation_task` 直接执行，避免运行时把旧 task 定义反向覆盖已发布版本。

### 3.3 当前已落地的 Phase 1 兼容模型

当前实现刻意选择“可增量上线”的最小闭环：

| 能力 | 当前实现 | 后续扩展 |
|---|---|---|
| 组合事实 | `portfolio` 保存身份、当前快照指针和乐观锁版本；`portfolio_snapshot` 保存精确十进制持仓、币种、时点和内容哈希 | Account、Transaction、现金流、公司行动与估值归因 |
| 策略版本 | `strategy` + 不可变 `strategy_revision`；同内容哈希幂等，更新必须携带当前 revision | 编译校验、审批流、多人协作与 revision diff |
| 旧任务兼容 | `strategy_binding` 把 revision、portfolio 与 `automation_task` 关联；显式 task 写操作同事务生成 revision，已绑定执行以 revision 为真源，未绑定执行降级读取 task | 从 task 内嵌 schedule/delivery 逐步拆出独立聚合 |
| 运行审计 | `automation_run` 固化 strategy、revision、portfolio snapshot 和 definition hash | 独立 `strategy_run`、对象存储 URI、能力版本与数据血缘 |
| 评估底座 | 显式 evaluation contract 按 horizon 建 `strategy_evaluation`；支持结构化 outcome/metrics/evidence 与用户反馈 | 自动行情对齐、交易日窗口、Signal/Outcome、质量看板 |

核心 API：

```text
POST /api/portfolios
POST /api/portfolios/{id}/snapshots
POST /api/strategies
POST /api/strategies/{id}/revisions
POST /api/strategies/{id}/publish
POST /api/strategies/import/automations
POST /api/strategies/automations/{task_id}/portfolio-binding
PUT  /api/strategies/automations/{task_id}/evaluation-contract
GET  /api/strategy-evaluations
POST /api/strategy-evaluations/{id}/complete
PATCH /api/strategy-evaluations/{id}/feedback
```

API 只在用户显式声明 evaluation contract 后创建评估项，不从 Markdown 报告猜测信号。新领域表尚未由 DBA 迁移时，旧自动化创建和运行仍保持兼容；迁移后可通过批量 import 接管历史任务。

## 4. 目标运行架构

```mermaid
flowchart LR
    UI["Web / Mobile UI"] --> BFF["API / BFF"]
    BFF --> CONV["Conversation Coordinator"]
    BFF --> STUDIO["Strategy Studio"]
    BFF --> PORT["Portfolio Service"]
    CONV --> COMP["Strategy Compiler"]
    STUDIO --> COMP
    COMP --> META[("Metadata DB")]
    META --> SCHED["Scheduler / Trigger Engine"]
    SCHED --> QUEUE["Durable Job Queue"]
    QUEUE --> WORKER["Strategy Worker Pool"]
    WORKER --> TOOL["Capability Gateway"]
    TOOL --> DATA["Market / Fund / User Data"]
    WORKER --> OBJ[("Artifact & Evidence Store")]
    WORKER --> OUTBOX[("Notification Outbox")]
    OUTBOX --> CHANNEL["Channel Workers"]
    WORKER --> EVAL["Evaluation Engine"]
    EVAL --> META
```

### 4.1 控制面

保留 FastAPI 作为控制面，承载认证、对话、组合、策略 CRUD、版本发布、调度配置和结果查询。控制面只负责校验与投递，不在请求生命周期执行长任务。

`Strategy Compiler` 将对话或表单输入编译为统一契约，并执行四类校验：

1. 语义校验：目标、标的、触发器和输出是否完整。
2. 能力校验：所需数据源和工具版本是否存在、当前用户是否有权使用。
3. 风险校验：是否越过研究边界、是否缺失必要免责声明或人工确认。
4. 可执行校验：预算、超时、步骤依赖和输出 schema 是否闭合。

### 4.2 执行面

执行面从数据库调度扫描中解耦，通过持久队列接收 `{run_id, revision_id, snapshot_hash}`。Worker 只加载不可变快照，所有写操作带 `run_id + step_id + attempt` 幂等键。

需要支持：

- 至少一次投递，业务步骤幂等；不宣称“恰好一次”。
- lease + heartbeat + fencing token，旧 worker 即使恢复也不能覆盖新 owner 的结果。
- 错误分类：用户配置错误不重试；限流/超时指数退避；数据缺失按策略降级；代码缺陷进入死信队列。
- 分层预算：run 总预算、步骤预算、工具预算、模型预算；取消信号逐层传播。
- 每用户、每策略、每能力的并发限制和全局背压。
- 重试仅重放安全步骤；外部通知和未来交易类副作用必须走 outbox 与幂等消费。

### 4.3 能力网关

Agent 不直接拥有任意工具。能力注册表至少描述：

```json
{
  "key": "fund.holdings",
  "version": "2.1",
  "input_schema": {},
  "output_schema": {},
  "permission": "portfolio:read",
  "freshness_sla": "T+1",
  "timeout_ms": 8000,
  "side_effect": "read",
  "data_classification": "user_financial"
}
```

运行快照记录实际命中的能力版本和来源。这样同一策略在数据源升级后仍可解释“当时为什么得到该结论”。

## 5. 两条核心用户链路

### 5.1 对话到策略

```mermaid
sequenceDiagram
    participant U as User
    participant C as Conversation
    participant P as Strategy Compiler
    participant V as Validator
    participant S as Strategy Store
    U->>C: “每周检查我的基金组合是否风格漂移”
    C->>C: 分析并生成可引用 Insight
    C->>P: 提升为 Strategy Draft
    P->>V: 校验组合、指标、数据、时区、通知
    V-->>U: 展示可读摘要与缺失项
    U->>S: 确认发布 revision 1
    S-->>U: shadow/active 策略与下次运行时间
```

UX 上必须区分“本次回答”“保存为洞察”“创建策略”三个动作。系统不能把普通聊天自动变成持续运行任务；持久化和通知都需要显式确认。

### 5.2 定时策略执行

```mermaid
sequenceDiagram
    participant T as Trigger Engine
    participant Q as Queue
    participant W as Worker
    participant G as Capability Gateway
    participant O as Outcome/Evaluation
    T->>Q: 幂等创建 run(snapshot_hash)
    Q->>W: lease run
    W->>G: 按数据计划读取带 as_of 的事实
    G-->>W: 数据 + 来源 + 新鲜度
    W->>W: 计算、判断、生成证据与信号
    W->>Q: 原子完成 run + outbox
    W-->>O: 注册后验评估窗口
```

## 6. 状态机

策略版本建议采用：

```text
draft → validating → shadow → active ↔ paused → archived
             └────→ invalid
```

- `shadow`：实际执行但不主动通知，用于验证数据与误报。
- `active`：允许按 delivery policy 通知。
- 任何实质编辑产生新 revision，新版本重新经过 validating/shadow。

执行状态建议采用：

```text
queued → leased → running → succeeded | partial | skipped | failed | cancelled
                   └──────→ waiting_user
```

`silent` 应成为 `skipped` 的 reason，而不是与成功/失败同层的特殊终态；`waiting_proposal` 属于工作流状态，不应混入执行结果状态。

## 7. 数据与审计要求

每个可用于投资判断的事实至少携带：

- `as_of`：事实对应的市场/披露时点。
- `observed_at`：系统实际获取时间。
- `source` 与 `source_version`。
- `freshness` 与是否降级。
- 原始证据引用或内容哈希。

报告是视图，不是唯一事实。`Signal`、`MetricObservation`、`Evidence` 应结构化存储，Markdown/HTML 由它们渲染。这样才能做跨 run 对比、策略回测、告警去重和质量评估。

存储建议：

- MySQL：用户、组合、策略元数据、revision、schedule、run、signal、outbox、evaluation。
- 对象存储：大体积输入快照、证据、报告、模型过程产物；数据库只存 URI、hash、size、media type。
- Redis/队列：调度去重、短租约、速率限制和 durable job；不能作为策略真相源。
- 行情/基金时序库：由 fin-data/iFund 管理，myfund 通过能力网关访问，不复制业务权威数据。

## 8. 当前代码的拆分建议

当前自动化与 Agent 核心文件合计超过两万行，模块边界已经不能靠文件内约定维持。推荐按下面顺序拆，不要求立即拆部署单元：

| 当前模块 | 目标模块 |
|---|---|
| `automation.py` | `strategy/api.py`、`strategy/application.py`、`automation/api.py`、`automation/policies.py` |
| `automation_runner.py` | `execution/service.py`、`execution/state_machine.py`、`execution/lease.py`、`delivery/service.py` |
| `scripts_runner.py` | `execution/pipeline.py`、`execution/subprocess.py`、`execution/finalizer.py` |
| `automation_orchestrator.py` | `orchestration/planner.py`、`orchestration/gate.py`、`orchestration/evidence.py`、`orchestration/synthesizer.py` |
| `agent_runtime.py` | `agent/session.py`、`agent/budget.py`、`agent/tool_loop.py`、`agent/finalization.py` |
| `agent_tools.py` | `capabilities/registry.py`、`capabilities/gateway.py`、按领域拆 adapter |
| `chat.py` | `conversation/api.py`、`conversation/application.py`、`conversation/jobs.py` |

拆分时先提取纯领域对象与接口，再移动实现；不要一边改行为一边机械移动数千行代码。

## 9. 分阶段迁移

### Phase 0：运行契约与审计底座（本轮已完成）

- 统一策略定义/运行快照。
- 递归移除内部字段与凭据。
- 冻结 task definition、运行配置和策略快照并记录哈希。
- 提供 run 级本人审计查询。

### Phase 1：一等策略与组合模型（兼容闭环已落地）

已新增 `strategy`、`strategy_revision`、`strategy_binding`、`portfolio`、`portfolio_snapshot`，并让旧 `automation_task` 通过显式写入投影与未绑定执行降级继续工作；已绑定执行不再从 task 反向生成版本。先不删除旧列。组合当前状态由不可变快照表达，避免在 Account/Transaction 语义尚未稳定前提前固化错误的交易模型。待继续完成：对话 Insight 提升策略、账户/交易/现金流、独立 schedule/delivery。

### Phase 2：调度控制面与执行面分离

新增 durable queue、worker、heartbeat、fencing token、dead-letter 和 run 幂等键。FastAPI 仍可与 scheduler 同部署，但执行 worker 独立伸缩。迁移期同时保留进程内 runner，通过 feature flag 按任务灰度。

### Phase 3：结构化信号与评估闭环（底座已前置）

已前置 `strategy_evaluation`、显式 horizon/benchmark/metrics contract、结构化 outcome/evidence 与 user feedback。待新增 `signal`、`metric_observation`、自动行情对齐和评估 worker，进而支持 shadow 运行、告警精确率、漏报反馈、相对基准表现与成本统计。

### Phase 4：开放能力与生态

建设 capability registry、版本兼容和权限策略；模板/插件只声明能力，不直接注入任意代码。对高风险能力启用审批、隔离执行和更细审计。

## 10. 架构验收指标

| 目标 | 建议门槛 |
|---|---|
| 可解释性 | 100% run 可定位策略 revision、快照 hash、数据 as_of 和证据来源 |
| 调度可靠性 | due-to-queue P99 < 60s；重复投递不产生重复通知 |
| 执行恢复 | worker 异常后 lease 到期可恢复；旧 owner 无法覆盖新结果 |
| 隔离 | 单用户/单策略超额负载不会耗尽全局 worker |
| 质量 | 必要分析维度覆盖率可计算；partial 不冒充 success |
| 安全 | 快照、日志、产物和 API 不出现凭据；跨用户资源恒为 404 |
| 用户体验 | 用户能看懂“使用了哪个策略版本、数据时点、为什么触发、下一次何时执行” |

只有当这些指标可观测，myfund 才从“能定时调用 Agent”升级为“可被投资者长期信任的策略平台”。
