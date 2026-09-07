# myfund 编排架构调整需求说明书 —— 主代理主体化（子代理定位为并行加速外援）

- 版本：v0.1（讨论稿，未排期、未实施）
- 日期：2026-09-06
- 状态：需求说明，供程序员复核现状与排期参照；**不构成代码改动**
- 关联案例：chat session 267（f1e35858，「分析个股 600570」，主代理未按框架成稿）；
  chat session 262（symbols 注入，comprehensive 过重）；automation run 861/864（预算/新闻源问题，仅部分相关）
- 关联文件：`STOCK_ANALYSIS_GUIDE.md`（385 行，个股分析框架 A-L 模块，load_analysis_guide 返回全文）、
  `app/agent_orchestrator.py`、`app/orchestration_core.py`、`app/agent_prompts.py`、
  `app/automation_runner.py`、`app/automation_policy.py`、`app/automation_orchestrator.py`
- 关联既有文档：`docs/automation-creator-optimization-requirements.md`（creator 侧）、
  `docs/automation-run864-review.md`（执行侧 run 复盘）、`docs/agent-harness-architecture-review.md`

---

## 1. 背景与目标

### 1.1 触发

chat session 267（2026-09-06 11:02，job 130）暴露系统性架构问题：用户请求「分析个股 600570」，
orchestrated 模式下最终成稿只有 3 章（价格趋势 / 基本面 / 风险观察），与产品定义的个股分析框架
（`STOCK_ANALYSIS_GUIDE.md` 模块 A-L，含估值分析 E、资金筹码 G、公告消息催化剂 H、情景推演 J 等）
明显不符。逐环排查发现：**这不是主代理偷懒，而是编排架构把主代理的执行权整体架空**——主代理
在成稿阶段被 `tools_allowlist=[]` 禁止任何工具调用，分析框架（guide）虽由子代理读取，但验收
（deterministic gate）只认决策层裁剪后的 3 条 required_dimensions，完整框架在进入执行链前即被丢弃，
且无任何环节复核。

### 1.2 用户对子代理的定位设定（2026-09-06 确认）

> 子代理定位于：主代理基于用户分析需求进行任务拆解时，从预算和时间估算角度评估，发现通过主代理
> 无法完成的情况下，将部分任务分给子代理，以加速该分析任务的完成。

即：
1. **主代理是默认执行主体**：读框架 → 拆解 → 评估 → 自己能做就自己做；
2. **子代理是外援/加速器**：仅在主代理预算或时间不足时启用，分担**部分**（点名）任务；
3. 主代理保留框架把控、核验、补研与成稿权。

### 1.3 目标

把 chat 与 automation 两条链路的编排模型，从「planner 拆解 → 子代理全覆盖取数 → 确定性 gate 验收
→ 哑成稿器」的流水线，调整为「主代理为主体：读框架、评估、单干或点名派发、核验补研、按框架成稿，
子代理并行加速」的模型。自动化（automation）侧同构：**automation 的 executor（执行主体）即主代理**，
child 为外援。

### 1.4 范围

- chat：adaptive / orchestrated 链路（run_orchestrated_chat 及其子组件）；
- automation：自动化任务执行链路（automation_runner → plan → round child → gate → verdict → finalize）；
- 公共：分析框架（guide）与验收语义、预算/时间估算、事实可追溯性要求。
- 不含：creator 创建期（见既有 creator 需求书）、fin-data 上游修复、前端展示。

---

## 2. 现状（逐环机制梳理，供复核基线）

### 2.1 chat orchestrated 链路（session 267 实际路径）

| 环节 | 现状 | 代码锚点 |
|---|---|---|
| 1. adaptive 决策 | 按资产类型/深度/标数决定 mode、depth、required_dimensions、initial_child_count、max_waves；**FOCUSED 深度把资产维度从 5 裁剪为 [首、次、尾] 3 条**（stock 砍掉估值、资金/事件）；用户输入无「全面/深度」词且单标的 → 必 focused | orchestration_core.py:1278-1280（asset_research_dimensions）、1472-1482（深度决策） |
| 2. planner 拆解 | LLM 按 required_dimensions 拆互补子任务（267 拆 1 个 task），task 带 objective/required_dimensions/tool_scope/guide_type | agent_orchestrator.py:1619（_plan_orchestrated_chat）、ORCHESTRATED_PLANNER_SYSTEM |
| 3. 子代理执行 | executor 首个工具 load_analysis_guide 读框架，按「必须覆盖」+guide 取数，输出结构化 JSON（claims 挂 dimension、gaps） | agent_prompts.py ORCHESTRATED_RESEARCH_EXECUTOR_PROMPT（229-）、agent_orchestrator.py:1730（_child_research_prompt） |
| 4. wave/gate | deterministic gate 只统计 **assignments 里 required_dimensions 的并集** 覆盖率；全覆盖 → pass → 不再派 follow-up；267 场景 3/3 pass | agent_orchestrator.py:2150（_deterministic_gate）、3180-3240（wave 循环） |
| 5. 成稿 harness | gate usable 后成稿；**tools_allowlist=[]（零工具）**；系统提示词明令「分项研究已完成取数和换源；本阶段只根据所给完整材料成稿，不得再次调用工具」 | agent_orchestrator.py:2711（_run_report_harness）、2790-2810（run_agent tools_allowlist=[]）、204-214（成稿约束） |
| 6. 质量评估 | report_dimension_coverage 只对 required_dimensions 打分；gate pass + 报告覆盖 3 维 → goal_reached=true（框架缺章不被发现） | agent_orchestrator.py:3250-3290 |

### 2.2 automation 链路

| 环节 | 现状 | 说明 |
|---|---|---|
| 1. 任务契约 | compile_task_prompt 固化「执行指引+汇报指引」，含 required_dimensions | automation_creator.py:910 |
| 2. plan/round | 每轮 1-2 child；child 按契约取数出结构化 result（facts/coverage） | automation_runner.py |
| 3. gate | deterministic gate 按维度覆盖率验收；retryable gap 决定是否下一轮 | automation_orchestrator.py |
| 4. verdict | verdict LLM 只评 gate 与子结果，**不自行取数** | AUTOMATION_PARENT_VERDICT_PROMPT |
| 5. finalize | report writer（synthesis）**已挂只读金融工具**（report_writer_tools_for），可补少量关键数据 | automation_policy.py:121、AUTOMATION_PARENT_SYNTHESIS_PROMPT |

### 2.3 关键事实（与 267 现象直接相关）

1. **框架（guide）在子代理手里**：executor 提示词强制首个工具 load_analysis_guide，guide 全文 385 行
   （stock），模块 A-L；子代理简报须按框架适用维度组织。
2. **验收在 3 条 required_dimensions 手里**：gate 与报告质量评分只认 required_dimensions；
   guide 模块 E/G/H/J 等即使未采集，gate 无感知。
3. **主代理在 chat 侧零工具**：tools_allowlist=[]；automation 的 report writer 却允许补取少量数据
   （两链路不一致）。
4. **派发与预算/时间无关**：initial_child_count 由决策模式定，不是「主代理干不完」的评估结果；
   预算对象是 child 与成稿预留，不是「单干 vs 外援」的决策输入。
5. 267 实际：required_dimensions=3（估值、资金/事件两维被 focused 裁剪）→ 1 个 child 覆盖 3 维 →
   gate pass → 无 wave2 → harness 写 3 章 → 质量评分全绿（goal_reached=true）。

### 2.4 现状与用户设定的差距（结论）

| 差距 | 说明 |
|---|---|
| 角色颠倒 | 子代理是默认主力，主代理是被架空执行权的写手（chat 成稿零工具） |
| 触发条件错位 | 派发由模式/depth 规则决定，与「主代理预算/时间是否足够」无关 |
| 外包范围过大 | 全部证据面默认外包；没有「主代理先干、干不完再外援」的路径 |
| 框架与验收脱节 | guide 全模块只在子代理简报里，验收只数 3 条 required_dimensions；无框架完整性复核 |
| 两链路不一致 | automation report writer 有只读工具，chat 成稿 harness 零工具 |

---

## 3. 用户期望（目标模型）

### 3.1 主代理（分析主体）职责

1. **读框架**：任务涉及资产类型时，主代理加载对应 guide（load_analysis_guide），以 guide 适用模块
   为组织骨架与自检清单；
2. **拆解与评估**：基于用户需求拆证据面；用规则+历史统计估算「主代理单干」的 token/时长 vs
   「派外援」的收益，决定单干或点名派发；
3. **执行**：能做就自己做（取数、换源、推断、缺口声明）；需要并行/超载部分才派子代理；
4. **核验与补研**：子代理返回后核验（对照 guide 模块与必答维度），缺口可自补或再派 follow-up；
5. **成稿**：按 guide 适用模块组织最终回答；缺口模块明示，不冒充完整。

### 3.2 子代理（外援）定位

- 只承接主代理**点名**的任务包（某维度/某源/某交叉验证），不做全覆盖默认取数；
- 保留现有价值：context 隔离（guide+多源数据不塞爆主代理）、并行省时、证据溯源（结构化 claims）；
- 产出回主代理核验合并，不直接对用户成稿。

### 3.3 自动化同构

- automation 的执行主体（executor / report writer 链路）承担「主代理」角色：读契约+guide、评估、
  取数成文、核验补研；child 仅在 executor 判定任务超载/需要并行时被点名派发；
- 现状的「plan 全覆盖 child + deterministic gate 拍板」降级为底线校验，框架完整性由 executor 复核。

---

## 4. 问题清单（需解决，按严重度）

| # | 问题 | 证据/锚点 | 影响 |
|---|---|---|---|
| P1 | chat 成稿主代理零工具（tools_allowlist=[]），无任何补数/补研/自查能力 | agent_orchestrator.py:2790-2810 | 主代理无法履行「主体」职责；框架判断无从落地（267 现象根因） |
| P2 | focused 深度裁剪资产维度（5→3），完整框架进不了验收 | orchestration_core.py:1278-1280 | 估值/资金/事件等模块系统性缺席，且 gate/质量评分全绿（267） |
| P3 | gate 只认 required_dimensions，无 guide 模块覆盖率概念 | agent_orchestrator.py:2150 | 框架完整性无人复核；子代理读 385 行 guide 只为 3 条交差 |
| P4 | 派发与预算/时间评估无关；focused 单标的也必派 child | orchestration_core.py:1472-1482 | 低复杂度任务被强制外包，主代理空转（用户设定直接违背） |
| P5 | planner 拆全覆盖任务 → 无「主代理单干快路径」 | agent_orchestrator.py:1619 | 简单问答也被拉进 orchestrator 流水线 |
| P6 | automation 无「主体 executor」概念：plan/gate/verdict 确定性流程，executor 角色被 child 取代 | automation_runner.py | 同 P1-P4 的 automation 版；report writer 有工具但只在 finalize 出现 |
| P7 | 两链路工具面不一致（chat harness=[] vs automation report writer=只读工具） | 2.1-5 / 2.2-5 | 同一引擎两套行为，复核与维护成本高 |
| P8 | 框架与必答语义未分层：required_dimensions 既是「最小必答」又被当「验收全集」 | 多环节 | 无法表达「必答完成但框架缺章」的状态 |

---

## 5. 解决方案（总览）

### 5.1 目标架构（一次执行 = 主代理驱动，子代理可选加速）

```
用户请求
  → 主代理（分析主体）
      1. 读 guide（资产类型适用模块 = 组织骨架 + 自检清单）
      2. 拆证据面 + 预算/时间估算（规则 + 历史统计）
      3. 决策：单干快路径 或 点名派发子代理（并行任务包）
      4. 取数/核验（自己或回收子代理结果，对照 guide 模块与必答维度）
      5. 缺口处理：自补 → 或再派 follow-up child → 或明示缺口
      6. 成稿：按 guide 适用模块组织，必答维度必须覆盖，缺口明示
  → 底线校验（确定性 gate 保留：事实可追溯、无编造、必答覆盖）
```

### 5.2 核心设计决策

| 决策 | 内容 | 理由 |
|---|---|---|
| D1 | 主代理（chat 成稿 harness / automation executor+writer）开放只读工具面：load_analysis_guide、金融查询、news/web_search（含双源约束）；仍禁写/通知/任务类工具 | 主代理要能自补与核验；只读边界保持安全 |
| D2 | guide 模块 = 框架全集与成稿骨架；required_dimensions = 最小必答底线；两者分层，验收分开算 | P8：可表达「必答完成但框架缺章」 |
| D3 | 派发决策 = 规则估算（维度数×源数×历史 token/时长分位数），LLM 自评仅作补充信号 | 稳 > 灵活；引擎已有 usage_ledger 可沉淀历史 |
| D4 | focused 不再裁剪维度，只降执行档位（预算/是否并行/成稿详略）；完整维度进契约 | P2/P3 根除；「分析个股 600570」类请求默认 5 维 |
| D5 | 子代理 = 主代理点名任务包协议（维度/源/交叉验证，含换源与双源约束），产出结构化包回主代理 | 3.2 定位落地 |
| D6 | automation 同构：executor 承担主体角色，plan/gate/verdict 保留但降为「契约编译 + 底线校验 + 终局判定」，child 仅超载/并行时点名派发 | 用户明确「automation 的 executor 就是主代理」 |

---

## 6. 需要删减的内容

| # | 删减项 | 位置 | 理由 |
|---|---|---|---|
| R1 | chat 成稿 harness 的 `tools_allowlist=[]` 与「不得再次调用工具」成稿约束 | agent_orchestrator.py:2790-2810、204-214 | 主代理需自补/核验（P1） |
| R2 | FOCUSED 深度的维度裁剪分支（baseline=[0,1,-1]） | orchestration_core.py:1278-1280 | 完整框架必须进契约（P2） |
| R3 | planner「按必答拆全覆盖子任务」的默认路径（focused 单标的直接拆 1 child 派发） | agent_orchestrator.py:1619、wave 循环 | 改为「主代理单干 or 点名派发」决策（P4/P5） |
| R4 | gate/质量评分把 required_dimensions 当验收全集的做法 | agent_orchestrator.py:2150、3250-3290 | 语义分层（D2/P8） |
| R5 | automation「每轮 child 全覆盖 + verdict 不取数」的纯确定性流程作为唯一路径 | automation_runner.py、verdict prompt | executor 主体化后降为底线校验（D6） |
| R6 | 两链路主代理工具面不一致的特殊处理（chat=[] 特例） | 2.1-5 | 统一只读工具面（P7） |

## 7. 需要增加的内容

| # | 增加项 | 说明 | 优先级 |
|---|---|---|---|
| A1 | 主代理只读工具面（chat harness 与 automation executor/writer 统一） | guide + 金融查询 + news/web_search（双源约束保留）；禁写/通知/任务工具 | P0 |
| A2 | 框架自检清单：主代理成稿前对照 guide 适用模块核对材料覆盖，缺模块 → 自补/外援/明示 | 把 385 行 guide 变成主代理的验收心智 | P0 |
| A3 | 预算/时间可行性估算器：按维度×源×历史分位数估算单干 vs 外援 | 数据来源：usage_ledger/events 历史记账；先规则后统计 | P0 |
| A4 | 单干快路径：低复杂度（单标的、维度少、源少）任务由主代理直接执行 | 复用 executor/invest 单 agent 能力，跳过 planner 外包 | P0 |
| A5 | 点名派发协议：主代理产出子代理任务包（objective/维度/源/guide_type/换源与双源要求） | 替代 planner 全覆盖拆解 | P1 |
| A6 | 缺口处理协议：主代理对 gate/自检缺口 → 自补（有工具）或派 follow-up child | chat 补上 automation 已有的「verdict→retry」能力 | P1 |
| A7 | guide 模块覆盖率评估：report/材料 vs guide 适用模块（stock 等） | 与 required_dimensions 覆盖率分开呈现（D2） | P1 |
| A8 | automation executor 主体化改造：executor 读契约+guide、可点名派 child、核验补研后成稿 | D6 | P1 |

## 8. 需要修改的内容

| # | 修改项 | 现状 → 目标 | 位置 |
|---|---|---|---|
| M1 | adaptive 决策语义 | 模式/depth 决定档位（预算、并行度、成稿详略）→ 不再裁剪 required_dimensions；完整资产维度进契约 | orchestration_core.py:1278-1280 |
| M2 | 成稿 harness | 零工具 → 只读工具面 + 框架自检 + 缺口处理 | agent_orchestrator.py:2711-2840 |
| M3 | gate | required 全覆盖 → required（最小必答）+ guide 模块覆盖率（框架完整度）双输出 | agent_orchestrator.py:2150 |
| M4 | planner | 全覆盖拆解 → 证据面清单 + 估算输出（供主代理决策单干/派发） | agent_orchestrator.py:1619 |
| M5 | wave/follow-up | gate 触发 → 主代理缺口决策触发（自补 or 点名外援） | agent_orchestrator.py:3180-3240 |
| M6 | 质量评估 | 只对 required 打分 → required + guide 模块两维评分；goal_reached 需两者达标或缺口明示 | agent_orchestrator.py:3250-3290 |
| M7 | automation executor 角色 | 现状 child 全覆盖执行 → executor 主体化（A8），child 点名派发 | automation_runner.py、automation_policy.py |
| M8 | verdict/finalize 职责 | verdict 不取数 → 允许在主代理主体模型下复核缺口（或保持确定性，交由 executor 主体） | automation_policy.py（verdict prompt）、finalize |
| M9 | 双源约束与换源阶梯 | 保留 executor 已有实现，同步到主代理工具面（chat harness 侧当前缺失） | agent_prompts.py、主代理 prompt |

---

## 9. 复核要求（程序员动手前必读）

> 用户明确要求：**希望程序编写者对现有逻辑做一轮复核，确认对现状的理解无误后再动手。**
> 本文第 2 节现状梳理与第 4 节问题清单均附代码锚点，但可能随近期改动（含其他并行工作）漂移。
> 动手前请完成以下复核并以批注/简短报告确认：

1. 复核 chat 成稿 harness 工具面确为 `tools_allowlist=[]`、且系统提示词含「不得再次调用工具」
   （agent_orchestrator.py 锚点是否仍准确，行号可能漂移）；
2. 复核 FOCUSED 深度裁剪确为 baseline=[0,1,-1]（stock 裁掉估值与资金/事件两维）；
3. 复核 gate 的 required 集合来源（assignments 维度并集）与质量评分口径（对 required_dimensions）；
4. 复核 automation 侧 executor/child/gate/verdict/finalize 各环节角色与工具面（report writer 只读
   工具现状），确认「automation executor 即主代理」的改造落点；
5. 复核 load_analysis_guide 全链路（executor 首工具强制、guide 文件全集、GUIDES 映射、25000 封顶）；
6. 复核 usage_ledger/events 是否有历史 token 与时长记账可供估算器使用；
7. 复核与并行工作（codex P1-1 等）的文件冲突面，确认串行计划；
8. 用 session 267 输入（「分析个股 600570」）走一遍现状代码路径，确认 2.1 表描述与实际一致
   （复现 required_dimensions=3、单 child、gate pass、成稿 3 章）。

复核通过（或修正本文后通过）方可进入设计/实施；本文任何与现状冲突的表述以复核后的修正为准。

---

## 10. 分期建议（待复核后细化）

| 期 | 内容 | 预估 | 验收样例 |
|---|---|---|---|
| P0（止血） | M1（维度不再裁剪）、M2/M3/M6（主代理工具面+自检+双维评分）、A1/A2 | 3-5 工作日 | 267 输入重跑：成稿含估值、资金/事件等 guide 模块；gate 与质量评分区分 required 与 guide 覆盖率 |
| P1（主体化） | A3/A4/A5/A6（估算器、单干快路径、点名派发、缺口协议）、M4/M5 | 1-2 周 | 简单单标的问答走单干快路径不派 child；复杂任务主代理点名派发且能自补缺口 |
| P2（automation 同构） | A7/A8、M7/M8/M9 | 待 P0/P1 验证 | automation run：executor 主体读契约+guide、点名派 child、核验后成稿 |

金标准验收（P0 完成后）：
1. 「分析个股 600570」类请求成稿覆盖 guide 适用模块（至少含估值、资金/筹码、催化剂），不再只有 3 章；
2. 任一环节不再以「required_dimensions 全覆盖」冒充「框架完整」（状态语义分层可见）；
3. chat 与 automation 主代理工具面一致（只读）；
4. 简单任务不派子代理（预算/时间估算支持单干快路径），子代理只在主代理判定需要并行/超载时出现；
5. 事实可追溯性不倒退：主代理自补的数据仍按证据定位要求落材料，禁止无源编造。

---

## 11. 风险与约束

- **事实可追溯风险**：主代理开放工具后自行取数，必须沿用 claims/facts 的证据定位纪律
  （evidence 可回证、无源数字不得当事实），否则 gate 底线校验失效；本设计保留 deterministic gate
  作为底线（D1/5.1）。
- **上下文膨胀**：主代理单干会把 guide 全文+多源数据装入单上下文，需按资产类型控制材料量
  （guide 25000 封顶已存在）；超限场景应倾向点名派发而非硬塞。
- **改动面大**：涉及 chat 与 automation 双链路核心流程，与 codex P1-1（策略双真源）等工作需串行；
  第 9 节复核清单是改动前置。
- **成本**：单干快路径省子代理开销，但主代理上下文可能变长；以 A3 估算器数据回测校准。
- **既有需求书关系**：creator 侧（A1-A7）、执行预算（C1-C3）、双源约束（F1）等既有条目不受本模型
  否定，本模型主要改变「执行主体与子代理分工」；F1（新闻双源硬约束）已在 executor 落地，需同步进
  主代理工具面（M9）。
