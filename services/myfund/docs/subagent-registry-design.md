# myfund 专职子代理注册表（Subagent Registry）设计需求文档

- 版本：v0.1（讨论稿，未排期、未实施）
- 日期：2026-09-06
- 状态：设计需求说明，供程序编写者复核现状后实施
- 决策记录：用户已拍板——**专职子代理方案可落地，管理后台支持自定义、增加、删除**
- 关联文档：`docs/main-agent-led-orchestration-requirements.md`（主代理主体化，本设计为其 P1 补充能力）、
  `docs/automation-run864-review.md`、`docs/automation-creator-optimization-requirements.md`；
  参考文档：《金融智能子代理系统需求规格说明书（PRD）》（Cursor 子代理模式，全文见附录 A）

---

## 1. 背景与决策

### 1.1 触发

对照 Cursor 子代理设计模式（附录 A）逐项检查 myfund 后，确认四条主要差距：
1. **无专职子代理概念**：myfund 只有泛型 executor/child（按 assignment 干活），没有"具名、可路由、
   带专属职责/工具面/模型策略"的子代理类型；
2. **无显式委派入口**：主代理无法点名"用某类子代理"；自动路由存在（adaptive→planner）但按任务拆，
   不按工种；
3. **chat 侧审计零落盘**：events 仅内存推送，无 run 目录/表持久化，事后复盘只能靠 DB 残片；
4. **无断点续传**：长任务中断只能重跑。

### 1.2 决策（用户 2026-09-06 拍板）

- **专职子代理方案可落地**：建立"子代理注册表"，支持预置与自定义；
- **管理后台支持增/删/改/启停**：运维可在 UI 管理，不依赖代码发版；
- 与《主代理主体化》文档的关系：**主代理仍是分析主体**；专职子代理是主代理可点名的"工种化任务包"
  ——当主代理评估某部分任务需要专门工具面/模型策略/并行加速时，按工种实例化专职子代理并派发；
  两文档不冲突，本设计实现"主代理点名派发"的落地载体。

### 1.3 范围

- 新增：子代理注册表（存储/CRUD API/管理页）、运行时实例化与路由（chat + automation）、
  审计轨迹落盘（chat 补齐）、trace_id；
- 修改：主代理（成稿/executor）工具面接入注册表；automation executor 主体化后的派发目标；
- 不含：fin-data 上游、creator 创建期、前端对话 UI 的 @ 语法（可后续演进）。

---

## 2. 参考文档（Cursor 模式）要点与 myfund 映射

（PRD 全文见附录 A，此处为设计采纳表）

| Cursor PRD 要点 | myfund 采纳方式 | 采纳度 |
|---|---|---|
| 专职子代理类型（DataFetcher/QuantAnalyzer/ComplianceGuard/NewsSentinel…） | 注册表内置种子类型 + 用户自定义；不限于 PRD 四类，按 myfund 数据能力定义 | 采纳（用户拍板） |
| description 驱动自动路由 | 注册表 description 进主代理派发决策（点名或自动匹配） | 采纳 |
| 显式委派（手动点名） | 对话/任务层支持点名子代理（后端 API 参数 + 可选 @ 语法演进） | 采纳（先 API，后 UI） |
| 上下文隔离（只传摘要+结构化结果） | 复用 child 既有隔离（独立 workspace、结构化 result JSON、证据定位） | 已有，沿用 |
| ReAct 闭环与最大步数 | executor 工具迭代已有上限；注册表加 per-subagent max_react_steps | 已有+补字段 |
| Token 配额隔离 | TokenBudget 已有；注册表可指定配额档位 | 已有+补字段 |
| 审计留痕（Thought 轨迹持久化） | **chat 侧补轨迹落盘**（run 目录/表）；trace_id 贯通 | 新增（最大差距） |
| 断点续传 resume | 列为 P2 演进，不阻塞 v1 | 暂缓 |
| YAML frontmatter 声明式定义 | 注册表存储为 DB（真源）+ 管理页编辑；导出 YAML 视图供审阅 | 采纳（DB 优先） |
| 只读/沙箱/工具白名单 | 复用 tool_groups/白名单机制，per-subagent 覆盖 | 已有+补字段 |
| 熔断与降级（缓存估算+标注） | 复用换源阶梯；注册表可配 fallback 策略 | 部分采纳 |
| SLA 验收（并行提速/1 分钟审计可查） | 写入验收标准 | 采纳 |

---

## 3. 现状与差距（浓缩结论）

| # | 差距 | 现状证据 | 本设计落点 |
|---|---|---|---|
| G1 | 无注册表：子代理=代码内泛型 executor | agent_orchestrator.py（executor role）、agent_prompts.py | 第 5 节数据模型 |
| G2 | 无管理入口：增删改靠代码 | 管理区仅 /admin/{models,automations,automation-engine,chat-gates,agents-files,guides,hard-rules,index-files,users}（myfund-web App.jsx） | 第 6 节 /admin/subagents |
| G3 | chat 审计零落盘 | chat_message 空、无 run/event 表；automation 有 run 目录 | 第 8 节轨迹落盘 |
| G4 | 无 trace_id 贯通 | child result 无 trace_id | 第 8 节 |
| G5 | 无显式委派 | 无按工种点名 API/参数 | 第 7 节 |
| G6 | 约束文件与角色绑定在代码 | AGENTS.*.md 由 load_agents_constraints(role) 注入，role 集合代码内 | 第 5.3 节：注册表引用约束文件 |
| G7 | automation executor 主体化未完成 | 见主代理主体化需求书 M7/M8 | 第 7.4 节衔接 |

---

## 4. 设计目标与原则

1. **声明式**：一个子代理 = 一条注册记录（职责/触发条件/工具面/模型/约束/配额/审计档），
   运行时不写死类型；
2. **可管理**：管理后台增删改查 + 启停 + 试运行（dry-run 冒烟），配置热生效（对齐 AGENTS 文件/
   automation_config 的实时读取模式，改动需冒烟）；
3. **主代理驱动**：专职子代理不自动抢占任务；由主代理按需求点名或按 description 匹配选用；
4. **只读与安全默认**：所有专职子代理默认只读（金融取数面），写/通知/任务类工具默认禁；
   工具面=注册表白名单 ∩ 全局 tool_groups ∩ 系统 deny 表；
5. **可审计**：一次专职子代理执行 = 一个 trace_id，Thought/工具调用/入参出参/token 全量落盘，
   chat 与 automation 同标准；
6. **与现有 child 复用**：专职子代理实例化后走与 child 相同的执行内核（结构化 result、
   coverage/claims/gaps、证据降级阶梯、双源约束），只替换"角色提示词+工具面+模型+配额"。

---

## 5. 数据模型

### 5.1 注册表存储（DB 真源，新表 `subagent_registry`）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | int PK | |
| name | varchar(64) UNIQUE | 子代理名（路由点名用，如 news_sentinel / quant_analyst） |
| display_name | varchar(128) | 展示名（中文） |
| description | varchar(512) | **路由关键**：职责与适用场景；主代理据此点名/自动匹配；不得宽泛 |
| enabled | tinyint | 启停 |
| agent_type | varchar(32) | executor（默认，走现有 child 内核） |
| model_alias | varchar(64) NULL | 模型策略（如 deepseek-v4-pro/flash）；空=跟随主代理 |
| constraint_file | varchar(255) NULL | 额外约束文件（可选，AGENTS.<name>.md 或内联 prompt 文本） |
| prompt_override | text NULL | 角色提示词覆盖/追加（与 constraint_file 二选一或叠加） |
| tool_whitelist | json | 允许工具名列表（空=沿用全局 tool_groups 默认面） |
| tool_groups_override | json NULL | 覆盖全局 tool_groups 开关（如只开 research_news+general_data_web） |
| readonly | tinyint 默认 1 | 强制只读 |
| max_react_steps | int 默认 8 | 工具迭代上限 |
| token_quota | json NULL | 单次配额档（input/output 上限；空=沿用全局分配） |
| timeout_seconds | int 默认 120 | 硬超时 |
| audit_level | varchar(16) 默认 strict | strict/trace（轨迹全量）/summary |
| fallback_policy | json NULL | 源不可用时的降级策略（沿用全局换源阶梯，可覆盖） |
| params_schema | json NULL | 入参声明（主代理点名时传参校验） |
| created_at / updated_at | | |
| version | int | 配置版本（管理页修改留痕，可回滚到历史版本） |

### 5.2 内置种子（首批，可在后台增删改）

| name | 职责描述（description 示例） | 工具面 | 模型 |
|---|---|---|---|
| data_fetcher | 批量/多源行情与财务数据拉取；当主代理需并行拉取多标的多源数据时点名 | 行情+财务+快照组 | flash |
| news_sentinel | 新闻/快讯/公告采集与当日事件核验；遵循内部源优先+web 必须双源约束 | research_news+general_data_web | pro |
| quant_analyst | 数值计算/指标加工/历史样本统计（基于已取数据，不新增外部取数） | 计算类（如有）+只读数据 | pro |
| compliance_guard | 合规/风险红线核查（集中度、流动性、涨跌幅异动等规则检查） | 持仓/行情只读+规则 | 规则优先 |
| data_verifier | 对主代理结论/子代理产物做独立数据回证（evidence 复查） | 只读全数据面 | flash |

> 种子仅作起点；任何业务方可后台新增自定义专职子代理。删除=软删（enabled=0 + 保留审计），
> 物理删除需先确认无运行中引用。

### 5.3 与约束文件机制的关系

- 现状：`load_agents_constraints(role)` 实时读 `AGENTS.<role>.md`，缺失抛 AgentsConstraintsError；
  role 集合在代码内（agent_prompts.py）。
- 目标：注册表的 constraint_file 字段可指向 `AGENTS.<name>.md`（管理员可在 /admin/agents-files 维护），
  或直接用 prompt_override 内联；**路由 name 不再写死在代码**，注册表动态解析。
- 热生效：每次执行实时读注册表（对齐 automation_config 缓存失效模式：改后 invalidate 缓存），
  避免改配置需重启。

---

## 6. 管理后台功能（myfund-web /admin/subagents）

与现有 /admin/guides、/admin/automation-engine、/admin/agents-files 同区并列，复用其配置管理 UI 模式。

| 功能 | 说明 |
|---|---|
| 列表 | 名称/职责/启停/模型/工具面摘要/最近运行 trace_id 数 |
| 新建/编辑 | 表单编辑 5.1 各字段；description 质量提示（禁止"处理金融问题"式宽泛描述） |
| 删除 | 软删优先；运行中引用提示 |
| 启停 | enabled 开关；停用后主代理路由不再命中 |
| 版本历史 | 每次保存留 version，可回滚（对齐 A6 策略版本化思路） |
| 试运行 | dry-run：用固定样例输入实例化一次，展示结构化输出与工具轨迹，供改后冒烟 |
| 审计查看 | 按 trace_id 查看该子代理最近执行全轨迹（第 8 节） |

后端：新增 `subagent_registry` CRUD API（app/ 内 admin 路由，模式对齐现有 automation-engine 类管理 API）；
写入后 invalidate 缓存。

---

## 7. 运行时接入

### 7.1 三种选用方式（主代理驱动）

1. **主代理点名**：主代理（chat 成稿/主体、automation executor）在其工具面看到
   `dispatch_subagent`（只读工具：点名 name + params），由主代理判断何时派、派给谁；
   —— 与"主代理主体化"一致：派发是主代理的决策，不是注册表的自动抢占；
2. **description 自动路由**：主代理收到用户需求后，评估器可先按注册表 description 做候选匹配
   （相似度/关键词），作为点名的建议列表；最终仍由主代理确认（防误路由）；
3. **显式委派（演进）**：对话层 `@subagent_name 参数` 语法 → 解析为强制点名（需前端配合，列 P2）。

### 7.2 实例化与执行

```
主代理 dispatch_subagent(name, params)
  → 校验注册表 enabled + 参数(params_schema)
  → 组装：约束(prompt_override/constraint_file) + 工具面(tool_whitelist ∩ tool_groups) + 模型 + 配额
  → 走现有 child 执行内核（与 automation_child/chat child 相同）：
      结构化 result(schema_version/status/coverage/claims|facts/gaps/summary)
      证据定位（evidence locator）、换源阶梯、双源约束(F1)、只读边界
  → 回传主代理核验（不入用户对话，只有摘要/结构化结果进主代理上下文）
```

### 7.3 隔离与配额

- 独立 child workspace（复用现有）；
- per-subagent token 配额（token_quota）叠加全局 TokenBudget，超限截断返回 partial；
- 只读强制（readonly=1 时写/通知/任务工具从工具面剔除，运行期二次校验防提权）；
- 超时熔断（timeout_seconds）与 max_react_steps 防死循环。

### 7.4 与 automation executor 主体化衔接

- 主代理主体化（M7/M8）完成后，automation executor 作为主体可点名专职子代理承担超载/并行部分；
- 现状 automation 的 child 全覆盖执行（未改造前）**不自动改走注册表**——注册表接入与主体化分期
  绑定：chat 先落地（P0-P1），automation 随主体化（P2）接入，避免双轨混乱。

---

## 8. 审计与可观测（chat 补齐）

### 8.1 trace_id

- 每次 orchestrated 执行（含每个专职子代理实例）生成 trace_id（复用/关联 run/job id）；
- 主代理 result、子代理 result、events 全部带 trace_id，贯通端到端。

### 8.2 chat 轨迹落盘（G3 修复）

- 新增 run 轨迹存储：chat orchestrated 执行（planner/child/harness/专职子代理）的
  events（todo/thinking/工具调用入参出参/token/耗时/终态）落盘；
  - 形式建议：与 automation 对齐的 run 目录（data/workspaces/{user}/chat/{job_id}/）或新表
    `chat_run_trace`（JSONL：每事件一行，含 trace_id/role/tool/input/output_hash/token）；
  - 参考：automation run 目录已具备同构能力，chat 复用其结构成本最低；
- 审计视图：/admin/subagents 或 /admin 区提供按 trace_id 检索（1 分钟内可查到该次完整轨迹——
  对齐 PRD 验收 3）。

### 8.3 留痕内容（per-subagent）

Thought 摘要（如有）、Action（工具名+入参，出参可截断或存 hash+原文文件）、Observation 摘要、
token 计数、状态、耗时、错误。默认 audit_level=strict 全量；summary 级只留工具名与结论。

---

## 9. 与既有需求书关系

| 本设计 | 关联条目 | 说明 |
|---|---|---|
| 主代理 dispatch_subagent | main-agent-led 需求书 A5（点名派发协议） | 注册表是其载体 |
| 轨迹落盘 trace_id | main-agent-led 需求书（审计可观测待补） | 本设计补齐该缺口 |
| 配额隔离 | creator 需求书 C2 | 注册表字段叠加全局配额 |
| 双源约束 | creator 需求书 F1 | 专职子代理继承 executor 双源要求（news_sentinel 等） |
| 版本/回滚 | creator 需求书 A6 | 注册表 version 同思路 |
| description 质量 | creator 需求书 A2/A3 | 反模式：宽泛 description 不路由（PRD 8 节） |

---

## 10. 分期与验收

| 期 | 内容 | 验收 |
|---|---|---|
| P0 | 注册表表+CRUD API+管理页 /admin/subagents+热生效；chat 轨迹落盘+trace_id | 后台新增一个自定义专职子代理→保存→试运行 dry-run 出结构化结果；一次 chat orchestrated 执行可在审计视图查到全轨迹 |
| P1 | dispatch_subagent 接入 chat 主代理（点名+description 建议）；内置种子 5 个；只读/配额/超时校验 | 267 类任务由主代理点名 data_fetcher/news_sentinel 并行，成稿含 guide 全模块；子代理超限返回 partial 不拖垮主流程 |
| P2 | automation executor 主体化后接入；显式委派 @ 语法；断点续传 resume | automation run 中 executor 点名专职子代理并核验后成稿；中断可 resume |

金标准验收（对齐 PRD 第 9 节，取适用于 myfund 的条目）：
1. 并行验收：并发 3 个专职子代理各取不同源/标的，总耗时 < 串行 1/2（按 myfund 数据面现实校准，
   不照搬 1/3 绝对指标）；
2. 审计验收：任一次执行结束 1 分钟内，可在 /admin 检索到完整轨迹（含工具入参/出参与 token）；
3. 隔离验收：子代理超 token 配额或超时，返回 partial 且主代理流程不中断；
4. 只读验收：专职子代理工具面不含任何写/通知/任务类工具（代码级二次校验）。

---

## 11. 风险与约束

- **复用而非另起炉灶**：专职子代理必须走现有 child 执行内核与证据纪律，否则审计/可追溯倒退；
- **与主代理主体化串行**：automation 接入依赖 M7/M8（executor 主体化）完成；避免在 child 全覆盖
  模型上叠加注册表造成双轨；
- **热生效冒烟**：注册表改动实时生效，P0 需 dry-run 冒烟（对齐 AGENTS 文件热生效教训）；
- **模型成本**：pro 类专职子代理（news_sentinel/quant_analyst）单次成本高于 flash，需配额与
  description 路由节制（默认 flash，仅点名/必要场景升 pro）；
- **前端改动面**：/admin/subagents 与审计视图属新增页面，遵循既有 tokens.css/简洁 UI 规范；
  对话 UI 的 @ 语法属 P2，不阻塞后端先行。

---

## 附录 A：参考文档《金融智能子代理系统需求规格说明书（PRD）》（Cursor 子代理模式，用户提供，全文收录）

（原文如下，作为设计参考基线；myfund 的采纳与映射见第 2 节与正文各节。）

---

# 金融智能子代理系统需求规格说明书 (PRD)

| 文档版本 | V1.0 | 创建日期 | 2026-09-06 |
| :--- | :--- | :--- | :--- |
| 产品类型 | 后端架构/AI中间件 | 关联系统 | 主控Agent、数据中台、风控系统 |

## 1. 项目背景与目标

### 1.1 痛点分析
- **上下文过载**：金融投研查询涉及数百页研报、数百张SQL表格和实时行情数据，极易撑爆LLM上下文窗口。
- **长链推理失效**：单一Agent在处理多步推理（检索→计算→归因→预测）时，极易在中间步骤产生"遗忘"或逻辑漂移。
- **合规审计难**：金融决策链需要留痕，传统AI黑盒无法追溯每一步数据来源。

### 1.2 建设目标
构建**基于ReAct模式的金融子代理系统**，将复杂金融任务拆解为独立子任务，由专属子代理（Subagents）在独立上下文中执行，实现**并行加速**、**专业分工**及**全链路可审计**。

## 2. 设计架构原则（参考Cursor模式）

| 原则 | 金融领域具体阐释 |
| :--- | :--- |
| **上下文严格隔离** | 数据拉取子代理产生的50万行DataFrame不进入主控对话，只传递**聚合摘要**与**异常标记**。 |
| **专业化分工** | 设立专职子代理：`量化计算员`、`公告解读员`、`合规风控员`、`舆情监控员`。 |
| **显式委派与自动委派并存** | 用户手动 `@量化分析` 或主控Agent根据`description`特征自动路由。 |
| **审计留痕** | 每个子代理的ReAct轨迹（Thought-Action-Observation）必须持久化，供事后归因。 |

## 3. 核心工作流：金融版 ReAct 模式设计

每个子代理严格遵循 **ReAct（Reasoning + Acting）** 闭环运行，直至达成子目标：
1. **Thought（推理）**：思考当前需要什么数据？是否需要调用工具？
2. **Action（行动）**：调用金融工具（SQL查询、Wind/Bloomberg API、估值模型、新闻检索）。
3. **Observation（观察）**：接收工具返回的原始金融数据。
4. **循环终止**：当推理得出明确结论或达到最大迭代次数（如5次）时，返回最终结构化结果给父Agent。

> 示例闭环：
> *Thought: 需要获取贵州茅台近3年毛利率，并对比行业均值。*
> *Action: 调用 `query_financial_data` (Ticker:600519, Indicators:毛利率, Period:3Y)*
> *Observation: {2023: 91.6%, 2022: 92.0%, 2021: 91.5%} ...*
> *Thought: 数据稳定，高于白酒行业均值(80.2%)，无需再查，可返回结论。*

## 4. 功能需求详情

### 4.1 子代理类型定义（内置+自定义）

系统预置以下金融专用子代理，支持用户按项目扩展：

| 子代理名称 | 职责描述 | 挂载工具/权限 | 默认模型策略 |
| :--- | :--- | :--- | :--- |
| **DataFetcher** | 执行复杂SQL及API数据拉取。**只读模式**，防止误写数据库。 | 读权限SQL、Wind API | 轻量级快速模型 |
| **QuantAnalyzer** | 执行因子计算、回归分析、蒙特卡洛模拟。 | Python计算引擎、矩阵库 | 高算力推理模型 |
| **ComplianceGuard** | 核查持仓集中度、流动性指标是否触犯监管红线。 | 风控规则库、持仓快照 | 确定性规则优先，LLM辅助解释 |
| **NewsSentinel** | 抓取并分析非结构化新闻/公告，判断事件利好/利空等级。 | 爬虫/新闻API、向量检索 | 长上下文模型 |

### 4.2 启动与调度模式

| 模式 | 触发方式 | 金融适用场景 |
| :--- | :--- | :--- |
| **前台同步（阻塞）** | `!run DataFetcher --params ...` | 高频交易决策链，必须拿到实时净值才能进行下一步买卖判断。 |
| **后台异步（非阻塞）** | `!background QuantAnalyzer ...` | 当日收盘后的批量归因分析，耗时较长，父Agent可继续处理其他用户请求。 |
| **并行扇出** | 单条指令启动多个子代理 | 并行启动28个量化子代理分析全市场行业估值水位，极大缩短总体耗时。 |

### 4.3 隔离机制（重要）

- **Git Worktree / 容器快照**：针对金融回测场景，每个子代理启动时克隆当前代码/策略文件副本，避免并发写入冲突。
- **Token配额隔离**：每个子代理拥有独立的Token计数器，超出限额自动截断并返回已处理部分，防止单个高消耗任务影响系统整体稳定性。

## 5. 配置规范（YAML Frontmatter）

参照Cursor，子代理通过Markdown+YAML声明式定义。新增金融专有字段：

```yaml
---
name: risk-assessor
description: 信用风险评估专员。当涉及债券评级、违约概率计算或授信额度审查时主动使用。
model: gpt-5-finance[context=500k]   # 支持超大上下文读取财报PDF
readonly: true                       # 强制只读，防止篡改底层数据
is_background: false
# ---- 新增金融专有配置 ----
audit_level: strict                  # 开启全链路审计日志记录
max_react_steps: 6                   # ReAct最大循环次数，防止死循环消耗额度
timeout_seconds: 120                 # 金融API超时熔断
tool_whitelist:                      # 精细化权限管控
  - wind_api_query
  - sql_read_only
  - pandas_calc
---
你的核心任务是执行债券发行人基本面的多维度核查。
你必须严格遵守合规边界，若发现数据缺失，不要猜测，直接标记为 `DATA_GAP` 并返回。
```

## 6. 数据流与状态管理

### 6.1 上下文传递机制
- **入参（Input）**：主控Agent传递**结构化参数**（如股票池列表、时间区间、目标指标），而非长篇大论的文本叙述。
- **出参（Output）**：子代理必须返回标准化JSON，包含：
  - `status`: success / partial / failed
  - `summary`: 不超过500字的结论摘要
  - `trace_id`: 本次执行的唯一ID（用于审计回溯）
  - `artifacts`: 附件引用（如生成的图表链接、CSV数据文件地址）

### 6.2 恢复机制（Resume）
- **长链任务中断恢复**：子代理执行ID存入Redis。若因金融数据源抖动超时断开，可通过 `!resume <trace_id>` 传入相同的ReAct历史上下文，从中断点继续（无需重算已完成的Observation）。

## 7. 非功能性需求（NFR）

| 维度 | 具体指标 |
| :--- | :--- |
| **审计合规** | 所有子代理的ReAct完整轨迹（含Thought日志）必须存入ElasticSearch，保留期限不少于7年。 |
| **性能** | 单个子代理冷启动耗时 ≤ 3s；普通查询类任务（ReAct循环≤3次）总耗时 ≤ 15s。 |
| **安全** | 子代理运行在**隔离沙箱**中，禁止访问内网非授权IP；所有SQL查询自动添加 `LIMIT 10000` 防止拖库。 |
| **降级策略** | 若第三方金融API大面积超时，子代理必须触发熔断，返回基于缓存数据的估算结果并明确标注"估算值"。 |

## 8. 反模式警示与最佳实践（针对开发团队）

### 应避免的反模式
- ❌ 让单个子代理既做数据清洗、又做深度学习和舆情分析——**职责过重**，违背单一职责。
- ❌ 在 `description` 中写"处理金融问题"——过于宽泛，主控Agent无法准确路由。
- ❌ 提示词（System Prompt）超过3000字——ReAct模式要求推理清晰简洁。

### 推荐最佳实践
- ✅ **先规划后执行**：主控Agent先启动 `Planner` 子代理拆解任务，再并行委派给具体执行子代理（规划-执行分离）。
- ✅ **显式标记数据口径**：在ReAct的Action参数中强制带入口径标签，避免金融数据歧义。
- ✅ **模拟测试**：使用历史行情切片数据作为Mock，离线验证子代理ReAct逻辑的正确性，再上线实盘环境。

## 9. 验收标准（Acceptance Criteria）

1. **并行查询验收**：并发启动5个DataFetcher分别查询不同板块龙头的L2行情，总耗时小于单个串行查询总耗时的 **1/3**。
2. **断点续传验收**：模拟API在第3次Action时超时，使用Resume机制恢复后，能够不重复执行前2次Action直接得出最终结果。
3. **审计验收**：任意一次调用结束后，运营后台能在 **1分钟内** 查询到该次调用的完整Thought链及每次Action的入参与返回值。
