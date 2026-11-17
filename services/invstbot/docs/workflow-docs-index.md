# 自动化工作流文档地图

> 目的：工作流相关文档散在十余个文件里，且有历史稿、设计稿、现状稿混杂。本页是唯一入口：按「读什么、状态、负责回答的问题」组织，并固化术语与版本号族谱。
> 维护规则：新增/退役任何工作流相关文档，必须在本页登记；状态变化（设计 → 已实现 → 归档）同步更新。

---

## 1. 阅读路径

| 你是谁 | 先读 | 再读 |
|---|---|---|
| 想了解现状怎么跑 | [automation-architecture.md](automation-architecture.md)（现状事实，含节点表/冻结契约） | [workflow-sentinels.md](workflow-sentinels.md)（哨兵/脚本库实现级契约） |
| 想判断架构能不能撑住未来 | [workflow-architecture-review-2026-09-18.md](workflow-architecture-review-2026-09-18.md)（评估 + 目标架构 + 路线） | [strategy-platform-architecture.md](strategy-platform-architecture.md)（平台级领域模型） |
| 要加脚本/因子/接口/节点 | [workflow-extension-guide.md](workflow-extension-guide.md) | [templates/task_scripts/README.md](../templates/task_scripts/README.md)、[factor-library-taxonomy.md](factor-library-taxonomy.md) |
| 要改契约 | [adr/README.md](adr/README.md) → 写 ADR | `contracts/workflow-node-contract.json`（契约本体，改后运行 `apps/myfund-web/scripts/sync-workflow-contract.mjs`）；`tests/test_workflow_contract_parity.py`、`tests/test_workflow_node_registry.py`、`tests/test_workflow_catalog_drift.py`（机器表述） |
| 要改 `parse_workflow` / 图结构层 | [workflow-extension-guide.md](workflow-extension-guide.md) §4 | `app/workflow/graph.py`（信封/节点/连线/拓扑）、`app/workflow/plan.py`（产品规则分派）、`tests/test_workflow_parse_golden.py` + `tests/fixtures/workflow/golden/`（49 份黄金样本，有意变更用 `MYFUND_REGEN_GOLDEN=1` 重写）、`tests/test_workflow_graph_layer.py` |
| 要改节点行为 / 执行阶段 | [workflow-extension-guide.md](workflow-extension-guide.md) §4 | `app/workflow/nodes/<type>.py`、`app/workflow/kernel.py`、`tests/test_workflow_kernel.py`、`tests/test_workflow_nodes_registry.py`；打桩指向定义模块而非 `workflow_runner` |
| 要放行/下架一个 fin-data 接口 | [adr/0002](adr/0002-workflow-data-api-visible-face-equals-runnable-face.md) → [workflow-extension-guide.md](workflow-extension-guide.md) §3 | 契约 `data_api` 节 → `app/workflow/fin_policy.py` / `src/lib/finRequestPolicy.js`（两端派生）；`tests/test_workflow_catalog_drift.py`（逐路由同判）、`app/tests/test_workflow_fin_path_binding.py`（模板绑定） |
| 要排查一次 run | [automation-observability.md](automation-observability.md) | `automation_run.sentinel_results`（哨兵契约不变）、run 工作区 `manifest.json` 的 `node_results`、trace `workflow_node` 事件（[ADR-0003](adr/0003-workflow-node-results-in-manifest.md)） |

---

## 2. 文档清单与状态

状态：**现行**＝描述当前代码；**设计**＝已定稿待实现或部分实现；**评估**＝判断与路线；**旧轨**＝任务包轨道（仍在运行，维护态）；**归档**＝历史，不再对应代码。

### 2.1 工作流新轨道（图）

| 文档 | 状态 | 回答什么 | 备注 |
|---|---|---|---|
| [automation-architecture.md](automation-architecture.md) | 现行 | 节点体系、执行链路、监听源、条件模型、脚本库、通知、数据模型、冻结契约 | 2026-09-15 阶段总结；§4 补内核/node_results；§14 第 11、12 条 |
| [workflow-sentinels.md](workflow-sentinels.md) | 现行 | 哨兵三节点运行契约、脚本协议、字段发现、比较语义、冷却、时段守卫、API | 实现级；含验证命令 |
| [workflow-dual-trigger.md](workflow-dual-trigger.md) | 现行（已实现） | 激活集合、`plan_type=manual`、脚本 `notify.modes` 直接通知模板 | 头部状态 2026-09-18 已改为「已实现」并标位置 |
| [workflow-architecture-review-2026-09-18.md](workflow-architecture-review-2026-09-18.md) | 评估 | 设想 vs 现状、逐维成熟度、目标架构（NodeSpec/Capability/Material/HarnessBinding/GraphSchema v2）、Phase 0–4 路线、治理 | §7：Phase 0 / 1 / 2 / 3 完成；`node_results` 表按 ADR-0003 推迟 |
| [workflow-extension-guide.md](workflow-extension-guide.md) | 现行 | 加脚本/因子/接口/节点/改契约的一站式步骤与验收 | §4 已改为契约 + `nodes/<type>.py` |
| [examples/watch-workflow.json](examples/watch-workflow.json) 等 | 现行 | 可直接 POST 的样例、脚本库返回样例、实测记录 | 含 [examples/branch-workflow.json](examples/branch-workflow.json)（双触发分支） |
| [artifact-output-contract.md](artifact-output-contract.md) | 现行 | 成稿输出与 chart 块契约 | Harness 节点输出侧 |
| [adr/](adr/README.md) | 现行 | 架构决策记录 | ADR-0001 节点契约；ADR-0002 可见面=可运行面；ADR-0003 节点结果先落 manifest；ADR-0004 能力注册表；ADR-0005 Graph v2 / branch / 绑定；ADR-0006 notify 渠道 mybot；ADR-0007 纯提醒 notify_only 与到价句不进 ExpertCall |
| `../contracts/workflow-node-contract.json` | 现行（运行时输入） | 节点类型/端口/连线规则/哨兵词表/默认值/渠道/格式/`data_api` 请求策略的唯一真相 | 后端导入期加载（`app/workflow/contract.py`、`fin_policy.py`）；前端由脚本生成副本 `src/lib/workflowContract.js`，`finRequestPolicy.js` 再由副本派生 |

### 2.2 能力层（脚本 / 因子 / 数据接口）

| 文档 | 状态 | 回答什么 |
|---|---|---|
| [templates/task_scripts/README.md](../templates/task_scripts/README.md) | 现行 | 脚本运行协议、环境变量、内置脚本说明 |
| [factor-system.md](factor-system.md) | 现行（v0.1 设计已多数落地） | 因子链路（Tushare → fin-data → myfund）、清洗规范、`#因子` 协议、管理页 |
| [factor-library-taxonomy.md](factor-library-taxonomy.md) | 现行 | 因子四维分类、分组、检索、工作流/子代理引用 |
| [myfund-factor-library.md](myfund-factor-library.md) | 现行 | 因子库清单 |
| [factor-vs-conditions-review.md](factor-vs-conditions-review.md) | 评估 | 因子与条件筛选的边界 |
| [fin-data-endpoints.md](fin-data-endpoints.md) | 现行 | fin-data 端点说明 |
| `FIN_DATA_CATALOG.json` + `scripts/generate_fin_data_index.py` | 现行 | 后端数据接口目录与生成器 |
| `apps/myfund-web/src/data/dataInterfaces.js` / `dataFactors.js` / `dataInterfaceParams.js` | 现行（快照） | 前端目录；`dataFactors.js` 由 `apps/myfund-web/scripts/generate-data-factors.mjs` 从 `factor_catalog.json ∪ screenable_fields.json` 生成（CI `--check`）；`dataInterfaceParams.js` 由 `extract-interface-params.mjs` 生成。`dataInterfaces.js` 是 fin-data **全量清单**，画布可选的是 `src/lib/finRequestPolicy.js` 按策略派生的 `WORKFLOW_DATA_INTERFACES` |

### 2.3 旧轨（任务包）

| 文档 | 状态 | 说明 |
|---|---|---|
| [automation-task-schema-v2.md](automation-task-schema-v2.md) | 旧轨 | `data/tasks/<id>/task.json` 契约（`pipeline/judge/needs_harness`）。**不是工作流图的 v2**；与 `params.workflow.version` 无关 |
| `app/build_planner.py TYPE_SPECS` | 旧轨 | 10 种任务类型的默认管线 |
| [automation-creator-optimization-requirements.md](automation-creator-optimization-requirements.md) | 旧轨/创建器 | 创建器（prompt → 任务包）质量要求 |

### 2.4 代理运行与「Harness 配置」（与画布 Harness 节点同名异义）

| 文档 | 状态 | 说明 |
|---|---|---|
| [harness-config-design-20260906.md](harness-config-design-20260906.md) | 现行 | 管理页「Harness 配置」：主/子代理运行参数、工具组 |
| [harness-automation-stability.md](harness-automation-stability.md) | 现行 | 代理运行守卫与双轨风险 |
| [harness-intent-keywords-audit.md](harness-intent-keywords-audit.md) | 归档（部分） | 对话意图关键词审计；screen 路径已退役 |
| [agent-harness-architecture-review.md](agent-harness-architecture-review.md) | 评估 | `agent_harness.py` 控制面评审 |
| [orchestrator-design.md](orchestrator-design.md)、[main-agent-led-orchestration-requirements.md](main-agent-led-orchestration-requirements.md) | 现行 | 主/子代理编排（旧轨成稿段与对话共用） |

### 2.5 归档

| 文档 | 说明 |
|---|---|
| [efg-roadmap.md](efg-roadmap.md) | screen 路线已退役；保留其「阶段名漂移」教训（PR/flag 双标签） |
| [screen-routing-guide-dedup-design.md](screen-routing-guide-dedup-design.md)、[d-stage-spec.md](d-stage-spec.md)、[conditions-screen-product-plan.md](conditions-screen-product-plan.md) | 与 efg 同族的历史设计 |

---

## 3. 术语表

| 术语 | 含义 | 代码位置 |
|---|---|---|
| 工作流 / 图 | `definition.params.workflow = {version: 1, mode: "workflow", nodes, edges}` | `app.workflow.plan.parse_workflow`（`workflow_runner` 再导出） |
| 节点类型 | `prompt / output / data_api / data_factor / data_script / gate / watch / branch / notify` | `contracts/workflow-node-contract.json` → 后端 `app/workflow/contract.NODE_TYPES`、前端 `workflowGraph.NODE_TYPES`（均派生）；`gate`/`branch` 的 `palette=false` |
| 端口类型 | `dataset / factor / text / report`（画布落线的视觉语义；能否运行看 `accepts_from`） | 契约 `port_types` / `node_types.*.ports` → `workflowGraph.nodePorts` |
| 连线规则 | 目标节点 `accepts_from` 声明接受哪些上游类型；23 组合法、15 组仅端口兼容（含 branch） | 契约 `accepts_from` → 后端 `app/workflow/registry.edge_allowed`、前端 `workflowGraph.edgeAllowed` |
| 节点注册表 | 契约实例化的 `NodeSpec`（身份/类别/端口/上游） | `app/workflow/registry.REGISTRY` |
| 节点处理器 | 每种类型一个 `NodeHandler`（校验 / 编译 spec / 材料收集），按契约自动发现 | `app/workflow/nodes/<type>.py` 的 `HANDLER` |
| 工作流计划 | 编译后的可执行图：拓扑序上的 `NodePlan` + objective + 成稿契约 | `app.workflow.plan.WorkflowPlan` |
| 图结构层 | 信封解析、节点/连线形状、契约判边、邻接、拓扑序（全仓唯一 Kahn）；产品规则不在此层 | `app/workflow/graph.parse_graph_nodes / link_graph_edges / topological_order` |
| 阶段内核 | 拓扑波次执行器；v1 图塌缩为四段；每个节点一条 `NodeResult`（含 capability stamp） | `app/workflow/kernel.WorkflowKernel`、`app/workflow/schedule.py` |
| 黄金样本 | `parse_workflow` 对 49 份定义的 5 元组 / 异常逐字节记录，重构等价性护栏 | `tests/fixtures/workflow/golden/*.json`、`tests/test_workflow_parse_golden.py` |
| 请求策略 / 可运行面 | `data_api` 路径与方法的放行判定（违规码 `prefix/traversal/template/segment/normalize/deny/post`）；「可运行面」= 具体路径过策略，或可绑定模板按占位值过策略 | 契约 `data_api` 节 → `app/workflow/fin_policy.py`、`src/lib/finRequestPolicy.js` |
| 路径模板绑定 | `{code}` 等整段模板由节点 `params` 同名值替换，绑定名从查询串剔除，缺失可推断（标的码 / 当日） | `fin_policy.bind_fin_path_template`、`nodes/data_api.py` 的 `bind_path` |
| 哨兵 | `data_script / gate / watch`，不调 LLM，决定 run 是否进入成稿 | 契约 `sentinel.types` → `workflow_sentinels.SENTINEL_TYPES` |
| 激活集合 | 按触发源（watch/schedule/manual）决定本次 run 参与的哨兵与材料节点 | `app.workflow.activation.workflow_activation` |
| 材料 | 因子/接口/脚本结果注入 Harness 节点的内容；默认为文本行，声明 template 时按绑定引用 | `NodeHandler.collect` → `MaterialOutcome`；内核按 `material_types()` 装配；`app/workflow/binding.py` |
| 节点结果 | 每个节点每次 run 的结构化结论（status/stage/payload…），权威快照在 manifest | `manifest.json` 的 `node_results` + trace `workflow_node`（ADR-0003）；DB 仍用 `sentinel_results` |
| **Harness 节点** | 画布 `prompt` 节点，UI 名「Harness」，成稿指令载体 | `i18n autoEditor.nodePrompt` |
| **Harness 配置** | 管理页：主/子代理运行参数（墙钟/轮次/预算）与工具组开关；与画布无关 | `harness_admin.py`、`HarnessConfig.jsx` |
| **AgentHarness** | 代理运行控制面：身份、执行模式、事件相关 | `agent_harness.py` |
| 能力（Capability） | 脚本/因子/数据接口的统一抽象：`key@version#hash` | `app/workflow/capabilities/`；`GET /api/automations/workflow/capability-catalog` |
| 字段角色 | 脚本输出字段用途：`threshold / base / state / meta` | 脚本 `outputs[].role` |
| 冷却 / 信号身份 | `signal_state` 按 `(task, node, signal_key)` 的 CAS 触发限制 | `workflow_signals` |
| 旧轨 / 任务包 | `data/tasks/<id>/task.json` + `TYPE_SPECS`，`run_task_with_scripts` 执行 | `scripts_runner.py`、`build_planner.py` |
| strategy revision | 任务定义的不可变修订，`definition_hash = content_fingerprint(definition)`；绑定后运行时以 revision 为准 | `strategy_platform.py` |

---

## 4. 版本号族谱（谁管什么）

| 版本号 | 位置 | 管什么 | 谁校验 | 迁移方式 |
|---|---|---|---|---|
| `definition.schema_version = 1` | `automation_task.definition` 顶层 | 定义信封（`source/plan_type/params/output_contract/…`） | `automation.py` 建定义时写入 | 无迁移器（只增字段） |
| `definition.lifecycle_schema_version = 1` | 同上 | 完成策略（`completion_policy`） | `automation.py` | 无 |
| `params.workflow.version = 1` | 图信封 | 节点/边结构最低版本 | `parse_workflow`（`!= contract.graph.version` 拒绝） | **不递增**；用旁路 `graph_schema_version` |
| `graph_schema_version = 2` | 图实例 | v2 字段：`inputs`、节点 `spec_version` | `app/workflow/migrate.migrate_graph`（读取处深拷贝升级，保存写回） | v1 读取即升级；幂等 |
| `workflow-node-contract.json schema_version = 1` | `contracts/` | 节点契约文件自身的结构版本 | `app/workflow/contract.validate_contract`（不在支持集即 `ContractError`） | 结构变更时递增，加载器按版本分支 |
| `task.json schema_version = 2` | `data/tasks/<id>/task.json` | 旧轨任务包 | `scripts_runner` 读取器 | v1 字段被显式忽略 |
| `AUTOMATION_VERSION_SCHEMA = 1` | `automation_task_version` 表 | 任务定义快照 | `automation_versions.py` | — |
| `strategy_revision.definition_hash` | `strategy_revision` 表 | 不可变修订身份 | `strategy_platform.content_fingerprint` | 内容变则新 revision |
| `FIN_DATA_CATALOG.json schema_version = 3` + `inventory_hash` | 后端数据接口目录 | 目录结构与内容 | `fin_data_catalog.load_catalog` | 生成器再生 |
| `AgentRun/v1`、`SubagentRun/v1` | `agent_harness.py` | 代理运行事件/身份 | — | — |

目标态已部分落地：`graph_schema_version`（图）、`Capability.version + content_hash`（能力实例）。`NodeSpec.schema_version` 仍随类型走（节点 `spec_version` 缺省 1）。上表收敛方向见评估 §6.2(e)。

---

## 5. 关键 API 速查（工作流相关）

| 方法 | 路径 | 用途 | 文档 |
|---|---|---|---|
| GET | `/api/automations/script-library` | 脚本库（元数据 + 字段发现） | workflow-sentinels §冷却与 API |
| GET | `/api/automations/{id}/signals` | 命中信号状态与历史 | 同上 |
| POST | `/api/automations/{id}/watch/test` | 监听试跑（不建 run/不通知/不占冷却/不受时段限制） | 同上 |
| POST | `/api/mybots/{bot_id}/schedules/{task_id}/watch-test` | 同一试跑，挂在 bot 定时下，便于到价提醒一键确认 | ADR-0007 |
| POST | `/api/mybots/{bot_id}/price-alerts/preview` | 到价编译预览，不落库 | ADR-0007 |
| GET | `/api/mybots/{bot_id}/price-alert-migrations` | 检测类 153 的提示词盯盘，不改任务 | ADR-0007 |
| POST | `/api/mybots/{bot_id}/price-alert-migrations/{task_id}` | `confirm=true` 时换成到价工作流并停用原任务 | ADR-0007 |
| POST | `/api/automations` / PUT `/api/automations/{id}` | 保存含图任务（保存期 `parse_workflow` 校验，422 文案见节点模块与 `plan.py`） | automation-architecture §12 |
| POST | `/api/automations/{id}/run` · `/cancel` | 手动运行 / 终止 | 同上 |
| GET | `/api/automations/runs` · `/runs/{run_id}/strategy` | 运行列表 / 冻结策略快照 | automation-observability |
| GET | `/api/automations/workflow/node-catalog` | 节点类型契约投影（含 palette/ports） | ADR-0001 / automation-architecture §12 |
| GET | `/api/automations/workflow/capability-catalog?kind=` | 脚本/因子/数据接口能力目录 | ADR-0004 |
| GET | `/api/admin/factors` | 因子目录（管理） | factor-library-taxonomy §3 |
| GET | `/api/admin/harness-config` | 「Harness 配置」聚合（代理运行参数，非画布） | harness-config-design |
