# 自动化工作流架构评估与进阶体系（2026-09-18）

> 状态：架构评估 + 目标架构 + 分阶段路线（评审稿）。
> 基线：`main@bc134b5`（2026-09-18）。后端 `services/invstbot/app`，前端 `apps/myfund-web/src`。
> 读者：产品/架构决策者、工作流与脚本库维护者、前端编辑器维护者。
> 配套文档：[工作流文档地图](workflow-docs-index.md) · [扩展开发指南](workflow-extension-guide.md) · [ADR 目录](adr/README.md)。
> 现状事实描述以 `automation-architecture.md`（2026-09-15）为准；本文只记录**它没有覆盖的架构判断**和**与它冲突的过期点**（见附录 A）。

---

## 0. 结论先行

设想中的架构是「**把各个节点连接起来、让其自动化运作**」：节点模块化可插拔，算法脚本、因子、API 数据可即插即用，Harness（提示词/成稿）层能灵活解析材料并产出。对照代码，结论是：

| 维度 | 一句话判断 | 成熟度（现状 → 目标） |
|---|---|---|
| 模块化可插拔节点 | **后端 SPI 已落地，前端检查器仍硬编码**。契约驱动 `nodes/<type>.py` 自动发现；第 9 种 `branch` 已按「契约 + 一模块、面板隐藏」接入。执行是拓扑波次（v1 图 ≡ 四段），不是沿边 payload | L2 → L3 |
| 算法脚本接入 | **基本满足且已版本化**。文件即插件、JSON 元数据、`version` + content hash 进 run 快照、保存期强制 `exposure.watch`。双轨（旧任务包）仍并存 | L2+ → L3 |
| 因子接入 | **目录化可筛选字段已落地**。`PREDICATE_FIELD_REGISTRY` 由 `screenable_fields.json` 派生；前端 `dataFactors.js` 由仓内生成器产出。读数与筛选仍是两套口径，标的仍可从 prompt 抽码 | L2+ → L3 |
| API 数据接入 | **可见面 = 可运行面（2-A）+ Capability 适配**。`side_effect`/`exposure.canvas` 运行期派生，不改 `FIN_DATA_CATALOG.json`。前端接口清单仍是快照，参数缺失仍可正则推断 | L2 → L3 |
| Harness 解析机制 | **绑定层与分支已落地，检查器仍文本**。可选 `{{materials.*}}`/`{{vars.*}}`、`output.schema`、隐藏 `branch`；未声明 template 的节点保持原文拼接 | L2 → L3 |
| 图契约与版本演进 | **v2 迁移器已落地**。信封 `version` 仍为 1；`graph_schema_version=2` + `inputs` + `spec_version` 读取处升级、保存写回。版本族谱已写入文档地图 | L2 → L3 |
| 执行内核与可观测 | **拓扑波次 + 节点级结果已落地，仍非通用 DAG**。v1 顺序 ≡ 四段；材料→gate 时材料波前移。`NodeResult` 含 capability stamp，落 manifest / trace（[ADR-0003](adr/0003-workflow-node-results-in-manifest.md)），DB 表仍推迟 | L2+ → L3 |

**核心判断**：当前系统是一条**面向「盯数据 → 判条件 → 成稿 → 推送」这一种形态高度优化的固定管线**，节点是这条管线上的**配置槽位**而不是可组合的执行单元。它把这一形态做得很扎实（降级不阻断、成本可控、冷却/时段守卫齐全），但**不具备**「任意节点相连即可运作」的组合能力。要走向设想中的架构，需要补的不是更多节点类型，而是三样底座：**节点 SPI + 能力注册表 + 类型化数据流**，再在其上把 Harness 从「一段提示词」升级为「有显式绑定和结构化输出的成稿节点」。

**推荐路线**：先做零行为变化的「契约固化」（Phase 0），再抽节点内核（Phase 1），再统一能力注册表（Phase 2），最后做类型化数据流与 Harness 绑定层（Phase 3）。每阶段都有可验证的验收标准与回退方式，详见 §7。

**进度（2026-09-18）**：Phase 0 / 1 / **2 / 3 全部完成**（能力注册表 + GraphSchema v2 / `branch` / HarnessBinding / 拓扑波次）。`node_results` 表按 [ADR-0003](adr/0003-workflow-node-results-in-manifest.md) 在 Phase 3 之后仍推迟。契约本体在 `services/invstbot/contracts/workflow-node-contract.json`，改它先写 ADR。`/flash/*`、`/onepage` 仍不放行。

---

## 1. 评估范围、方法与证据基线

- **范围**：工作流新轨道（`definition.params.workflow` 图 + `workflow_runner`/`workflow_sentinels`/`workflow_signals`）、脚本库（`templates/task_scripts` + `data/scripts`）、因子目录（`data/factors` + `factor_catalog`/`screen_spec`）、数据接口目录（`FIN_DATA_CATALOG.json`/`fin_data_catalog`/`fin_data_openapi`）、前端编辑器（`lib/workflowGraph.js` 等 6 个模块 + `WorkflowNodeInspector.jsx`）。
- **不在范围**：主/子代理编排（`automation_orchestrator*`）、创建器（`automation_creator`）、旧任务包轨道细节（仅作为双轨对照）。
- **方法**：代码通读 + 结构统计 + 契约一致性抽检。所有判断附 `文件:行` 证据（基线提交下有效；行号漂移时以符号名检索）。
- **规模**：工作流/自动化相关后端约 3.3 万行（`automation_runner.py` 2858、`automation.py` 2696、`scripts_runner.py` 2553、`workflow_runner.py` 1995、`factor_catalog.py` 1589……），前端约 1.9 万行；工作流/脚本相关后端测试方法 404 个。

---

## 2. 设想 vs 现状：一张对照表

| 设想 | 现状实现 | 满足程度 |
|---|---|---|
| 节点可以自由连接、连上就能运作 | 边由**类型对白名单**决定（`workflow_runner.py:740-765`）：5 个具名组合（`data_factor/data_api→prompt`、`prompt→output/notify`、`output→notify`）+ 10 个哨兵组合，共 15 种；前端另用**端口类型兼容**判连线（`workflowGraph.js:26-37, 365-372`），两套规则并存 | 低：连线本质是「把节点放进固定阶段」 |
| 节点执行结果沿边流向下游 | 没有端口级数据流。脚本输出存 `outputs[nodeId]`，仅 `gate` 通过 `nearest_script` 读「最近上游 data_script」（`workflow_sentinels.py:172-184, 473-479`）；因子/接口结果被压成**文本行**注入 writer（`workflow_runner.py:1471-1479`），每节点 2000 字符截断（`:92, :96`） | 低 |
| 节点模块化、可插拔 | 类型集合硬编码：后端 `_ALLOWED_WORKFLOW_TYPES`（`workflow_runner.py:49-60`）、前端 `NODE_TYPES`（`workflowGraph.js:13-15`）、又一份 `WORKFLOW_NODE_TYPES`（`automationCreatePayload.js:19-28`）；执行是 `run_workflow_task` 里的固定阶段序列（`:1741-1887`） | 低 |
| 算法脚本可接入 | ✅ 文件即插件、双根解析（`workflow_sentinels.py:187-201`）、JSON 元数据 + 字段发现缓存（`:204-245`）、环境白名单/进程组超时（`script_subprocess.py`） | 高 |
| 因子可接入 | 目录 JSON（131 条）+ 谓词注册表（代码内 26 条，`screen_spec.py:119`）两套口径；节点只有 `data_factor` 一种；符号缺失时回退到从 prompt 抽 6 位代码（`workflow_runner.py:183-192, 969, 994-1000`） | 中 |
| API 数据可接入 | GET 数据面全放开 + POST 白名单（`workflow_runner.py:65-80, 1040-1074`）；目录三份（后端 JSON 243 条/2026-09-07、前端 JS 481 条/2026-09-14、运行时 OpenAPI）；前端快照「仓内无生成脚本」 | 中 |
| Harness 灵活解析 | Harness 节点＝`prompt.data.text`；多 prompt 被 `"\n\n".join` 成同一 objective（`:807-821`）；材料→输出分派规则由用户写在 prose 里（`workflow-dual-trigger.md` §3.4）；前端保留的 `templateId/variables` 后端不消费（`workflowGraph.js:259-260`，后端无引用） | 低 |

---

## 3. 现状架构画像

### 3.1 运行时：固定四段管线（Phase 1-C 后由内核执行）

```
run_workflow_task(...)                                          workflow_runner.py（编排壳）
 ├─ compile_workflow(definition) → WorkflowPlan                     plan.py
 │     图结构 graph.py；产品规则按 NodeHandler 分派到 nodes/<type>.py
 ├─ workflow_activation(trigger)                                    activation.py
 ├─ WorkflowKernel                                                  kernel.py
 │     ① 哨兵   evaluate_sentinels → NodeResult(stage=sentinel)
 │     ② 材料   按 material_types() 逐类 handler.collect → NodeResult(stage=material)
 │     ③ 成稿   harness.render_workflow_report → NodeResult(stage=harness)
 │     ④ 通知   notify.send_outcomes → NodeResult(stage=notify)
 ├─ persist / charge / 旧轨通知                                     runner 副作用
 └─ finally   sentinel_results 落库（形状不变）
              + manifest.node_results + workflow_node trace          ADR-0003
              + 未跑到的节点补 skipped/unreached
```

**相对评估基线的变化**：Phase 3 后执行顺序由拓扑波次决定；无材料→哨兵边的 v1 图塌缩后仍是四段（哨兵 → 材料 → 成稿 → 通知）。材料→gate 时材料波插到依赖它的哨兵之前；`branch` 是 harness，材料→branch 不拆哨兵波。`evaluate_sentinels` 仍是一次调用。图在执行期仍不沿边流动 payload。

**仍成立的特征**：

1. 阶段内节点顺序（拓扑序）由代码决定；波次按契约 `category` 优先级拆分。
2. `parse_workflow` 仍把图投影成 5 元组给旧调用方；执行期消费的是 `WorkflowPlan`（每节点一份 spec），不再回头读原始节点。读取处 `migrate_graph` 升级到 `graph_schema_version=2`，不改调用方 definition。
3. 默认材料仍为文本投影；声明了 `prompt.data.template` 时按白名单变量绑定。`gate` 可读最近脚本，否则任意上游 Material。`NodeResult.payload` 主要用于可观测，gate 比较时会读它。
4. 双轨并存：`automation_runner.py` 按 `task_type == "workflow"` 或存在图选择 `run_workflow_task`，否则走旧的 `run_task_with_scripts`。

### 3.2 控制面：节点知识的分布

| 知识 | 后端 | 前端 |
|---|---|---|
| 节点类型集合 | `workflow_runner.py:49-60` | `workflowGraph.js:13`、`automationCreatePayload.js:19-28` |
| 哨兵子集 | `workflow_sentinels.py:22` | `workflowScheduler.js:3` |
| 节点配置字段白名单 | `workflow_sentinels.py:56-81`（仅哨兵三类） | `workflowGraph.js:233-262 dataOf`、`workflowScheduler.js normalize*`、`automationCreatePayload.js:104-118 defaultNodeData` |
| 连线合法性 | 类型对白名单 `workflow_runner.py:740-765` + 结构约束 `:774-806` | 端口兼容 `workflowGraph.js:26-37, 365-372` |
| 条件操作符 | `workflow_sentinels.py:23-31` | `workflowScheduler.js:4, 494-497` |
| 就绪/校验提示 | 422 错误文案 | `workflowReadiness.js:55-70` + `schedulerOwnReasons` |
| 检查器 UI | — | `WorkflowNodeInspector.jsx:560-833` 按 `node.type ===` 分支 |
| 节点摘要/标签 | — | `workflowGraph.js:197-231`、`i18n.js`（`workflowNode.*` 288 键） |
| 图 → 文本投影 | — | `automationCreatePayload.js:142-228 assembleWorkflowPrompt`（写入 `task.prompt`） |

结论（基线）：**同一份知识平均散布在 3–5 处**，没有单一事实源。Phase 0–1 之后：类型/端口/连线/哨兵词表以契约 JSON 为唯一真相；节点行为在 `app/workflow/nodes/<type>.py`；检查器 UI 仍按类型分支。守护见 §8.1。

### 3.3 数据面：三类能力、三种接法

| 能力 | 目录/注册表 | 节点 | 运行时入口 | 版本/指纹 |
|---|---|---|---|---|
| 脚本 | 文件系统扫描 + `<key>.json`/`metadata.json`（`workflow_sentinels.py`）；字段发现 `script_field_cache`；Capability `script:<key>` | `data_script` / `watch` | 子进程 `run_script` | `version`（缺省 1.0.0）+ content hash；stamp 进 NodeResult |
| 因子 | `data/factors/factor_catalog.json` ∪ `screenable_fields.json`；`PREDICATE_FIELD_REGISTRY` 由后者派生 | `data_factor`（带 `condition` 时转全市场筛选） | `build_factor_insight` / `POST /api/v1/screen/execute` | `factor_key` + 缺省 version 1.0.0；目录级 fingerprint 仍用于管理页 |
| 数据接口 | OpenAPI 基线 × `fin_policy`；`FIN_DATA_CATALOG.json` 不改结构 | `data_api` | `app.workflow.fin_client` + `fin_policy` | `side_effect`/`exposure.canvas` 运行期派生；version = `1.0.0+inventory_hash` |

三类能力**形态相似**（key、参数 schema、输出字段、来源、权限、时效）但被三套代码、三种目录、三种节点分别处理——这是 `strategy-platform-architecture.md` §4.3 已经预见的「能力注册表」尚未落地的直接体现。

---

## 4. 逐维评估

评分口径见 §5 成熟度模型。每维给出：现状证据 → 满足度 → 差距 → 风险。

### 4.1 模块化可插拔节点 —— L2（基线 L1；Phase 1-C 后）

**证据（基线）**

- 类型集合三处硬编码（§3.2）；`gate` 已从面板隐藏但仍在类型集合中「二等公民」式存在（`workflowGraph.js:17-19 PALETTE_NODE_TYPES`）。
- 执行期没有按类型分派的注册表：哨兵段是 `if kind == "gate": … else: …`（`workflow_sentinels.py:473-520`），材料段是两个专用收集函数，成稿/通知是固定调用。
- 新增一种节点类型的改动面（基线盘点）：后端 `workflow_runner.py` + `workflow_sentinels.py`；前端约 10–12 个文件，无注册钩子。
- 两套前端节点工厂已经漂移（Phase 0 已删 `automationCreatePayload` 的第二份类型表）。

**本轮进展（Phase 1-C）**：后端 SPI 已落地。`nodes/__init__.py` 按契约 `node_types` 自动导入 `nodes/<type>.py` 的 `HANDLER`（`type` 必须与文件名一致，缺模块/类型不匹配在导入期报错）。`plan.compile_workflow` 只通过 `validate_node / validate_linked / compile` 与节点打交道；`kernel` 按 `category == material` 自动纳入取数，不再点名因子/数据接口。前端检查器仍是 `WorkflowNodeInspector` 的类型分支，schema 驱动 UI 仍待。

**满足度**：中。可以「插」第 9 种**后端**节点（契约 + 一个模块 + 黄金样本），还不能「连上就沿边运作」，也不能只加 JSON 就出现在检查器里。

**差距**：前端 `lib/workflow/nodes/<type>.js`（配置 schema/摘要）；执行期沿边的端口数据流（Phase 3）；试验节点 `note` 尚未落地（1-C 验收第 3 条，前端未跟上故本轮不做）。

**风险**：前端检查器与后端 SPI 不同步时，新类型能保存/运行但画布无法配置。新增类型的清单以扩展指南 §4 为准。

### 4.2 算法脚本接入 —— L2+

**证据**

- 插件发现：`data/scripts/<key>/main.py` 优先、`templates/task_scripts/<key>.py` 回退，路径越界防护（`workflow_sentinels.py:187-201`）。
- 元数据契约：`title/titleEn/description/descriptionEn/paramsSchema/outputs[{path,type,label,labelEn,unit,example,role,options}]/internal/watchVisible/notify`；`role ∈ {threshold,base,state,meta}`（`automation-architecture.md` §6.2/§14）。
- 运行契约：`--task-id/--params` + 单行 JSON stdout；环境白名单与进程组超时统一在 `script_subprocess.py`；字段自动发现 upsert 到 `script_field_cache`（`workflow-sentinels.md`）。
- 库存：23 个脚本（11 个公开、12 个 `internal`），`watchVisible` 4 个（`market_quote`/`tech_snapshot`/`trend_scan`/`redk_guard`）—— **比 `automation-architecture.md` §7.1 记录的「20 个/2 个」多了 3 个/2 个，文档已过期**。

**满足度**：高。加一个脚本＝放两个文件，不改代码。

**差距**

1. **无版本/指纹**：脚本变更不可追溯到 run（run manifest 记录了策略/配置哈希，但不含脚本内容哈希）。
2. **契约无守护**：`trend_scan.json` 的 `picks` 为 `object` 却标 `state` 且无 `options`，违反冻结契约第 5 条而未被任何测试发现（本 PR 修正并加守护）。
3. **`watchVisible`/`internal` 仅前端过滤**，服务端保存时不校验（`validate_node` 只查字段名与类型）。
4. **`notify.modes/template`** 目前只有 `redk_guard` 声明；直接通知模板机制尚未成为脚本 SPI 的正式部分。
5. **双轨**：旧任务包（`TYPE_SPECS` 10 种、`*.task.json`、`schema_version 2`）与工作流共用脚本，但脚本在两轨的调用约定（`--date` vs `--params`、快照文件）不同，靠 `_common.py` 兼容。

**风险**：低到中。主要是「元数据即契约，但契约只在文档里」，随脚本增多会持续漂移。

### 4.3 因子接入 —— L2

**证据**

- 目录：131 条 JSON，字段齐全（`factor_key/display_name*/aliases*/intent_keywords/category/subcategory/tier/scope/coverage/source/sources/enabled…`），分组按规则自动归组（`factor_catalog.py:99+`）。
- 节点：仅 `data_factor`；`factorKey ∈ PREDICATE_FIELD_REGISTRY` 且带 `condition` 时转为全市场筛选（`workflow_runner.py:336-377` 判定，`:557-565` 编译并 POST `/api/v1/screen/execute`）。
- **两套口径**：读数键与筛选键不同（文档明示 `roe_ttm` vs `roe`），谓词注册表在代码里而非目录里。
- **标的解析靠正则**：`data_factor` 未填 `symbol` 时从 objective 抽第一个 6 位 A 股代码（`workflow_runner.py:183-192, 994-1000`）；港/美股无此回退。
- 前端目录 `dataFactors.js` 156 条＝目录 131 + 谓词 26 的合并快照，`ops/units` 「手工补齐（仓内无生成脚本）」。
- 特例分支：贵金属/市场因子前缀判断（`:161-162, 194-202`），贵金属日期缺失重试（`:1284-1322`）。

**满足度**：中。加一个可读数因子＝改目录 JSON + fin-data 支持；加一个可筛选因子＝再改代码注册表 + 前端手工同步。

**差距**：谓词注册表应并入目录（同一 `factor_key` 声明 `readable/screenable/windows/units/ops`）；目录需要 `version`；前端目录需要生成脚本或改为运行时拉取；标的应显式绑定而非从 prose 猜。

**风险**：中。口径分裂是用户「目录里有、筛选却拒绝」困惑的根源；正则抽码在多标的/港美股图里会静默给错标的。

### 4.4 API 数据接入 —— L2-

**证据**

- 策略：`/api/v1/` 数据面 GET 全放开，段级字符校验 + 运维族拒绝段（`workflow_runner.py:64-69`）；POST 仅白名单 4 条精确 + 1 个前缀，可用 `MYFUND_WORKFLOW_FIN_POST_ALLOW` 放行（`:72-80, 1040-1044`）。这是 2026-09-16 代码审查后的产物，业务无影响已验证。
- 目录**三份事实源**：后端 `FIN_DATA_CATALOG.json`（243 endpoints，2026-09-07，`generate_fin_data_index.py` 可再生）、前端 `dataInterfaces.js`（481 条，2026-09-14，头注释称 AST 抽取但仓内无脚本）、运行时 OpenAPI（参数边界，`fin_data_openapi.py:73`）。三者条目数、生成时间、字段都不同。
- 参数缺失处理：解析 fin-data 422 的 `loc`，对 `ts_code/symbol/date` 等从 prompt 正则推断后重试一次（`:1137-1195, 1249-1282`）。
- 前端可选到后端会拒绝的 POST 端点（前端目录不知道 POST 白名单）。

**满足度**：中。GET 数据接口「选即可用」；POST 需要运维介入；目录一致性靠人。

**差距**：一份目录、一个生成器、两端消费（或前端运行时拉取 `GET /api/automations/data-catalog`）；目录条目应带 `method/params schema/allowlist 状态/时效/side_effect`；参数绑定显式化（见 4.5）。

**风险**：中。目录漂移直接表现为「前端能选、运行报 422/403」；正则猜参数在多标的场景下的错误是静默的。

### 4.5 Harness 解析机制 —— L1

先厘清命名：本仓库里「Harness」有三个含义——① 画布上的 `prompt` 节点在 UI 里叫「Harness」（`i18n.js:2138`）；② 管理页「Harness 配置」＝主/子代理运行参数与工具组（`harness_admin.py`、`harness-config-design-20260906.md`）；③ `agent_harness.py` 是代理运行控制面（身份/模式/事件相关）。用户设想中的「harness 解析机制」对应 ①：**成稿节点如何解析材料与指令并产出**。

**证据**

- Harness 节点的输入＝`prompt.data.text` 纯文本；多个 prompt 节点被拼接成一个 objective（`workflow_runner.py:807-821`），因此**无法用多 prompt 做分支**（`workflow-dual-trigger.md` §2 第 6 条已明确）。
- 材料注入＝固定前缀 + 文本行（`:86-96, 1471-1479`），并配 system 附加语「优先采纳材料，不得虚构」；每节点截断 2000 字符。
- 输出契约仅 `format ∈ {markdown, html}` + 自由文本 `supplement`，由程序校验格式（`validate_workflow_report`），无结构化 schema。
- 「材料→输出」的路由规则由用户写进 prose（dual-trigger §3.4：「材料含 actions → 出风控提醒；含 selected/dropped → 出选股清单」）—— **控制流活在自然语言里**，不可测、不可静态检查。
- `templateId/variables` 在前端反序列化时保留（`workflowGraph.js:259-260`），后端无任何消费者。
- 成稿固定两段：writer（带只读工具、可修复一轮）→ humanizer（去 AI 味）；预算与收尾窗口由 `get_workflow_config()` 提供。这是**产品级**优化，做得好，但它是「唯一的 Harness 实现」而非可替换策略。

**满足度**：低。它是一个高质量的「单 prompt 成稿器」，不是「解析机制」。

**差距**

1. **绑定层**：prompt 模板需要显式变量绑定（如 `{{nodes.api_1.data.last}}`、`{{materials}}`），材料以清单（manifest）形式给模型并在模板里可引用，而不是前缀拼接。
2. **结构化输出**：`output_contract` 支持可选 JSON Schema（如信号列表/评分表），程序校验后可被下游节点消费。
3. **显式分支**：新增 `branch/switch` 节点（按材料字段/哨兵结果路由到不同 Harness），把路由从 prose 挪到图里。
4. **可替换策略**：writer/humanizer/repair 组合抽成 `HarnessStrategy`（策略键 + 预算档），节点上可选。
5. **命名治理**：术语表中固化三义，UI 与文档加限定词（见 §8.4）。

**风险**：高（相对设想）。现状下「一张图两种触发」只能靠 prompt 自适应，模型偶发把风控材料写成选股清单是结构性风险，不是提示词问题。

### 4.6 图契约与版本演进 —— L1

**证据**

- 图版本：`graph.version != 1 → 拒绝`（`workflow_runner.py:682`）；前端始终写 `version: 1`，克隆时**无论输入是什么都强制为 1**（`automationCreatePayload.js:97`）。没有 `migrate_graph()`。
- 四套版本号互不关联：`definition.schema_version: 1`（`automation.py:702`）、`lifecycle_schema_version`、`params.workflow.version: 1`、任务包 `task.json schema_version: 2`、快照 `AUTOMATION_VERSION_SCHEMA = 1`（`automation_versions.py`）；另有 `strategy_revision.definition_hash = content_fingerprint(definition)`（`strategy_platform.py:310`）。
- 双真相：图之外还有 `assembleWorkflowPrompt(graph)` 生成的文本投影写进 `task.prompt`（`automationCreatePayload.js:392`），工作流轨道不消费它，但列表/搜索/旧接口会展示。
- 前端 `deserializeGraph` 宽容接受 `kind/links/config` 等旧字段（`workflowGraph.js:277-318`），这是隐式迁移，无版本标记、无测试固定。

**满足度**：低。「不变」很稳，「演进」没有路。

**差距**：`GraphSchema v2` + 迁移器（两端）+ v1 黄金样本回归；一个版本号族谱表（哪个号管什么、谁校验、谁迁移）；去掉或标注文本投影为派生字段。

**风险**：高。任何契约演进（新端口类型、新节点字段）今天都只能「兼容地塞进 v1」，兼容分支会持续累积在 `dataOf`/`deserializeGraph`/`validate_node` 里。

### 4.7 执行内核与可观测 —— L2（基线 L1+；Phase 1-C 后）

**证据（基线）**

- 执行是固定阶段序列（§3.1）；节点级没有通用重试策略（脚本 / data_api / 贵金属各有专用逻辑）；材料节点顺序执行，无并行；无节点级缓存。
- 哨兵段单一 `proceed`；激活集合已把「定时 run 被 watch 掐断」绕过，未改变线性模型。
- 可观测：`automation_run.sentinel_results`、run 工作区 `manifest.json` 与 trace（`workflow_activation` / `workflow_sentinel` / `workflow_stage` / `workflow_finished`）。材料节点的成功/失败只在文本里。

**本轮进展**：`app/workflow/kernel.py` 是阶段执行器（仍四段）。每个节点每次 run 一条 `NodeResult`，即时写 `workflow_node` trace，run 结束写入 `manifest.json` 的 `node_results` 与返回值；未跑到的节点补 `skipped/unreached`。[ADR-0003](adr/0003-workflow-node-results-in-manifest.md) 明确**不**新增 DB 表，`sentinel_results` 形状不变。payload 超 4000 字符省略。

**满足度**：中。可靠、可按节点追溯，但仍不可组合（无沿边数据流、无并行、无通用拓扑）。

**差距**：通用拓扑执行器（节点级 `timeout/retry/on_error/skip`、独立材料并行）；`node_results` 表（列表过滤 / 重放，Phase 3）；从 manifest 可确定性重放。

---

## 5. 成熟度模型（进阶体系的尺子）

| 级别 | 定义 | 判定标准（可检验） |
|---|---|---|
| **L0 无** | 能力不存在 | — |
| **L1 硬编码可用** | 功能可用，扩展靠改多处代码 | 新增一个实例需要改 ≥3 个文件；无注册表 |
| **L2 元数据驱动** | 实例由数据/元数据描述，扫描或注册加载 | 新增实例只改数据文件；有列表 API；有元数据校验测试 |
| **L3 契约化可插拔** | 有版本化 SPI 契约，前后端消费同一事实源，实例可独立发布、可回滚 | 契约 JSON Schema 化并有守护测试；实例带 `version`/hash 并记录进 run 快照；两端零重复表；有迁移器 |
| **L4 生态化** | 第三方/运维可安全提交实例，有审批、隔离、度量与退役流程 | 插件包签名/审批；能力级用量与失败率度量；退役与替代路径 |

**现状打分与目标**（目标为 12 个月内的合理终点，不含 L4）：

| 维度 | 现状 | 目标 | 关键跃迁动作 |
|---|---|---|---|
| 节点 | L2 | L3 | 前端 schema 驱动检查器；试验节点验证「契约 + 一模块」；端口级数据流 |
| 脚本 | L2+（version + stamp + 保存期 watch 强制已落地） | L3 | 元数据 JSON Schema 化；旧轨进入维护态 |
| 因子 | L2+（谓词目录 + 生成器已落地） | L3 | 读数/筛选口径合一；图级 `inputs.symbol` 取代 prompt 抽码 |
| 数据接口 | L2（Capability 适配 + 可见面=可运行面） | L3 | 单一目录生成器；前端运行时拉取 |
| Harness | L2（绑定 / schema / branch 已落地） | L3 | 检查器可编辑 template；策略可选 |
| 契约版本 | L2（v2 迁移器已落地，信封 version 仍为 1） | L3 | 信封与图版本收敛；NodeSpec.schema_version 随类型走 |
| 执行内核 | L2+（拓扑波次；ADR-0003 表仍推迟） | L3 | 节点级 retry/并行策略；`node_results` 表 |

---

## 6. 目标架构

### 6.1 分层

```
┌─ 编辑面（apps/myfund-web）────────────────────────────────────────┐
│  画布/检查器/就绪灯 —— 全部由 Node Catalog + Capability Catalog 驱动    │
│  （GET /api/automations/workflow/node-catalog, /capability-catalog）  │
└──────────────────────────────┬─────────────────────────────────────┘
                               │ GraphSchema v2（JSON Schema，两端同一份）
┌─ 控制面（services/invstbot/app/workflow/）──────────────────────────┐
│  NodeRegistry     NodeSpec{type, ports, config_schema, validate, plan, execute, ui}  │
│  GraphValidator   仅依据端口类型 + NodeSpec.validate 判合法（无类型对矩阵）        │
│  GraphMigrator    v1→v2（幂等，黄金样本回归）                                        │
└──────────────────────────────┬─────────────────────────────────────┘
┌─ 能力面（Capability Registry）──────────────────────────────────────┐
│  Capability{key, kind: script|factor|data_api|tool, version, input_schema,          │
│             output_schema(fields+role/unit/options), side_effect, permission,      │
│             freshness, source, status: active|deprecated}                          │
│  Providers: ScriptProvider(文件+metadata) · FactorProvider(目录+谓词) · DataApiProvider(生成目录+OpenAPI)│
└──────────────────────────────┬─────────────────────────────────────┘
┌─ 执行面（Workflow Kernel）──────────────────────────────────────────┐
│  TopologicalExecutor  激活集合 → 节点级 timeout/retry/on_error → 独立节点并行       │
│  RunContext           Material{node_id, capability@version, as_of, schema, payload, rendered}│
│  NodeResults          结构化落库（替代文本拼接作为事实；文本仅为投影）                │
│  HarnessBinding       模板变量绑定 + materials manifest + 结构化输出校验 + 策略选择     │
└────────────────────────────────────────────────────────────────────┘
```

设计原则：**图是唯一事实源；能力靠注册表；数据以类型化材料流动；文本只是投影**。与 `strategy-platform-architecture.md` 的 Capability/Execution 聚合一致，是它在工作流轨道上的具体化。

### 6.2 扩展点契约草案

以下为契约**形状**。NodeSpec 的身份/端口/连线部分已作为 `contracts/workflow-node-contract.json` 落地（Phase 0/1-A）；`validate/plan/compile/collect` 钩子（Phase 1-C）、Capability（Phase 2，[ADR-0004](adr/0004-workflow-capability-registry.md)）、HarnessBinding / GraphSchema v2 / `branch`（Phase 3，[ADR-0005](adr/0005-workflow-graph-v2-branch-binding.md)）已落地。仍待：前端 schema 驱动检查器、沿边 payload、`node_results` 表。

**(a) NodeSpec —— 节点 SPI**

```json
{
  "type": "data_api",
  "schema_version": 2,
  "category": "material | sentinel | harness | sink",
  "ports": {
    "inputs":  [{"name": "in",  "type": "dataset", "cardinality": "0..n"}],
    "outputs": [{"name": "out", "type": "dataset", "schema_ref": "capability.output_schema"}]
  },
  "config_schema": {"$ref": "#/definitions/DataApiConfig"},
  "singleton": false,
  "palette": {"visible": true, "group": "materials", "i18n": "workflowNode.nodeDataApi"},
  "execution": {"stage": "material", "parallelizable": true, "default_timeout_sec": 120,
                "retry": {"max": 1, "on": ["timeout", "http_5xx"]}, "on_error": "degrade"}
}
```

后端实现类实现 `validate(config, graph_ctx)`、`plan(config) -> CapabilityRef[]`、`execute(inputs, ctx) -> NodeResult`。**连线合法性只看端口类型**（`dataset/factor/text/report/signal`），不再维护类型对矩阵；今天矩阵里的结构约束（恰好 1 个 output、gate 需上游脚本）改由 `NodeSpec.validate` 表达。

**(b) Capability —— 统一能力契约（脚本/因子/数据接口）**

```json
{
  "key": "script:tech_snapshot", "kind": "script", "version": "1.3.0",
  "content_hash": "sha256:…",
  "title": {"zh": "技术指标快照", "en": "Technical snapshot"},
  "input_schema": {"type": "object", "properties": {"symbol": {"type": "string", "format": "security"}}},
  "output_schema": {"fields": [{"path": "rsi14", "type": "number", "role": "threshold", "unit": "", "label": {"zh": "RSI14", "en": "RSI14"}}]},
  "side_effect": "read", "permission": "market:read", "freshness": "realtime|T+0|T+1",
  "source": "fin-data", "status": "active", "exposure": {"watch": true, "canvas": true}
}
```

映射：脚本 `metadata.json` → Capability（`watchVisible/internal` → `exposure`）；因子目录条目 + 谓词注册 → `factor:<key>`（`screenable`、`windows`、`ops` 合并进同一条目）；数据接口目录条目 + OpenAPI 参数 → `data_api:<key>`（含 `method` 与 `allowlisted` 状态）。run 快照记录每个节点实际命中的 `capability@version#hash`。

**(c) Material / NodeResult —— 类型化数据流**

```json
{
  "node_id": "wf-…", "capability": "data_api:tushare_stock_daily@1.0.0",
  "status": "ok | degraded | failed | skipped",
  "as_of": "2026-09-18", "produced_at": "…", "duration_ms": 812,
  "schema_ref": "capability.output_schema",
  "payload": {"…": "结构化 JSON，受大小上限约束"},
  "rendered": {"text": "供 Harness 使用的投影（可裁剪）", "tokens": 640},
  "reason": "失败/降级原因（可空）"
}
```

`gate` 读任意上游 Material 的字段路径（不限于最近脚本）；Harness 通过 manifest 引用材料；`node_results` 表落库替代 `sentinel_results` 中的文本。

**(d) HarnessBinding —— 成稿节点的解析层**

```json
{
  "template": "请基于 {{materials.api_1.rendered}} 与 {{materials.factor_2.payload.roe_ttm}} 分析 {{vars.symbol}} …",
  "vars": {"symbol": {"from": "graph.inputs.symbol", "required": true}},
  "materials_policy": {"max_tokens": 8000, "order": ["sentinel", "factor", "data_api"], "truncate": "tail"},
  "output": {"format": "markdown", "schema": {"$ref": "…可选 JSON Schema…"}, "supplement": "…"},
  "strategy": "writer_humanizer | writer_only | structured_extract",
  "budget_profile": "default | brief | deep"
}
```

模板变量解析失败＝保存期 422（而不是运行期靠模型猜）；结构化输出通过校验后成为可被 `notify`/`gate`/未来 `signal` 节点消费的 Material。

**(e) GraphSchema v2 —— 图契约与迁移**

- 新增顶层 `graph_schema_version: 2`、`inputs`（图级变量声明，如 `symbol`）、节点 `spec_version`；边只保留 `source/sourceHandle/target/targetHandle`。
- `migrate_graph_v1_to_v2()` 两端各一份、同一份黄金样本（`tests/fixtures/workflow/v1/*.json`）；保存时自动升级并写回；运行时只接受 v2（v1 在读取处即迁移）。
- 版本族谱表（放入 `workflow-docs-index.md`）：`definition.schema_version`（定义信封）/ `graph_schema_version`（图）/ `NodeSpec.schema_version`（节点类型）/ `Capability.version`（能力实例）/ `automation_task_version`（快照）/ `strategy_revision.definition_hash`（不可变修订）。

---

## 7. 进阶路线（按依赖分阶段，不给日历）

每阶段：**目标 → 改动面 → 验收标准（可测）→ 兼容与回退 → 明确不做**。原则：任一阶段结束时，既有任务（含样例 115/116/117/121/122）行为零变化或有黄金样本证明等价。

### Phase 0 契约固化（零行为变化）— **已完成**（2026-09-18，分支 `cursor/workflow-phase0-6d3f`）

- **目标**：把散落的契约变成可检的事实源，先止住漂移。
- **改动面**（✅ = 已落地）：
  1. ✅ `tests/test_workflow_contract_parity.py`：两端各自对照 JSON 契约；脚本元数据角色-类型-枚举约束。
  2. ✅ 修正已发现的元数据漂移（`trend_scan.json picks → meta`）。
  3. ✅ 文档地图 + ADR 流程 + 术语表。
  4. ◐ 目录生成器仍不在仓内（生成器属 fin-data 侧工具链）；改为**漂移守护**兜底：`tests/test_workflow_catalog_drift.py` 把 `dataFactors.js` 钉在 `factor_catalog.json ∪ PREDICATE_FIELD_REGISTRY`、把 `dataInterfaces.js` 钉在 `fin_data_openapi_baseline.json`，并把「前端可选、运行期必拒」的 43 条记入账本（只能减少）。守护立即抓到两处漂移并已修正：`rsi` 在前端丢失了后端已支持的 14d 筛选能力；`data_api` 节点不持久化 `method`，目录中的 POST 端点会被后端按 GET 调用。
  5. ✅ 删除 `automationCreatePayload.js` 的 `WORKFLOW_NODE_TYPES`/`defaultNodeData`，`createWorkflowNode` 复用画布 schema；节点默认值只剩 `workflowGraph.dataOf` 一处。
  6. ✅ `contracts/workflow-node-contract.json`（位置从 `docs/contracts/` 调整为服务根 `contracts/`，因为它是运行时输入而非文档）。后端 `app/workflow/contract.py` 导入期加载并做结构自检；前端 `scripts/sync-workflow-contract.mjs` 生成 `src/lib/workflowContract.js`（`--check` 供 CI），`workflowContract.test.js` 逐字节比对。`workflowGraph.js`/`workflowScheduler.js`/`workflow_runner.py`/`workflow_sentinels.py` 的类型、端口、操作符、动作、默认值、通知渠道、输出格式全部改为派生。
- **验收**：契约测试进入 `run_tests.sh` 全量 ✅；`automation-architecture.md` §3/§7 数字与代码一致 ✅；目录再生 diff 为空 → 改为漂移守护全绿 ✅。
- **回退**：纯测试/文档/去重，直接 revert。
- **不做**：不改运行时分支、不改 API 响应（`data_api.method` 持久化只影响目录标为 POST 的端点，此前它们必然 405）。

### Phase 1 节点内核抽取 — **已完成**（1-A / 1-B / 1-C；`node_results` 表按 ADR-0003 推迟）

- **目标**：后端出现 `NodeRegistry`，`parse_workflow`/`evaluate_sentinels`/材料收集改为按 `NodeSpec` 分派；行为等价。
- **改动面**：
  - ✅ **1-A** `app/workflow/registry.py`：契约实例化为 `NodeSpec`（身份/类别/端口/`accepts_from`），`edge_allowed()` 成为后端唯一判边点；`parse_workflow` 的 15 对内联矩阵已删除。`tests/test_workflow_node_registry.py` 以被替换的内联矩阵为基准做 8×8 穷举等价，并钉住 9 组「端口兼容但契约拒绝」配对。
  - ✅ **1-B** 前端 `canConnect` 同时遵守端口兼容与 `edgeAllowed()`；`validateGraph` 对历史图中的此类边给出 `edge_not_allowed`/`autoEditor.linkNotAllowed`；`workflowReadiness` 将其视为坏边。「前端能连、保存 422」的 9 组配对归零。
  - ✅ **1-C 第一刀（图结构层）** `app/workflow/graph.py`：`parse_graph_nodes` → 产品层只看节点的规则 → `link_graph_edges` 两步解析，报错先后次序与旧实现一致；`topological_order` 成为全仓唯一 Kahn 实现。**黄金样本**：49 份，`tests/test_workflow_parse_golden.py` 逐字节比对。
  - ✅ **1-C 顺带（策略层）** `app/workflow/fin_policy.py`：data_api 请求策略与路径模板绑定从 runner 抽出（见 Phase 2-A）。
  - ✅ **1-C 第二刀（节点模块 + 内核壳）** `app/workflow/nodes/<type>.py`：契约驱动自动发现 `HANDLER`（`validate_node` / `validate_linked` / `compile` / `collect`）；`plan.compile_workflow` 产出 `WorkflowPlan`；`kernel.WorkflowKernel` 按固定四段执行并记录 `NodeResult`；`workflow_runner.py` 缩为 I/O 编排壳（兼容导出保留旧名字）。`node_results` **先落 manifest.json + `workflow_node` trace + 返回值**，不新增 DB 表（[ADR-0003](adr/0003-workflow-node-results-in-manifest.md)）。
- **验收**：
  1. 现有工作流/脚本测试全绿；`parse_workflow` 5 元组黄金样本 49 份 ✅；材料文本 / `sentinel_results` 既有断言 ✅；`node_results` 三处一致（返回值 / manifest / trace）✅（`tests/test_workflow_kernel.py`、`app/tests/test_workflow_runner.py`、`tests/test_workflow_dual_trigger.py`）。
  2. ✅ 边合法性由契约 `accepts_from` 判定，与旧矩阵在全部 8×8 类型对上结论一致。
  3. ◐ 新增试验节点（如 `note`）只需后端 1 个模块 + 契约 JSON 一条——**后端已具备**（导入期发现 + kernel 按 category 纳入）；前端检查器尚未 schema 化，本轮不做试验节点，避免画布无法配置。
- **回退**：节点/内核为等价抽取，直接 revert；manifest 多出的 `node_results` 键无消费者时被忽略。未做 `MYFUND_WORKFLOW_KERNEL=legacy` 开关（抽取后旧路径已不存在，开关会变成第二份实现）。
- **不做**：不改数据流形态（材料仍为文本投影），不改前端检查器结构，不建 `node_results` 表。

### Phase 2 能力注册表 — **已完成**（2-A + registry；[ADR-0004](adr/0004-workflow-capability-registry.md)）

- **目标**：脚本/因子/数据接口统一为 `Capability`；前端目录改为运行时拉取或由同一生成器产出；run 快照记录能力版本与 hash。
- **改动面**：
  - ✅ **2-A 数据接口：可见面 = 可运行面**（[ADR-0002](adr/0002-workflow-data-api-visible-face-equals-runnable-face.md)）。请求策略参数（前缀 / 拒绝段 / POST 白名单 / 段与模板正则 / 可推断参数名）进入契约 `data_api` 节；后端 `app/workflow/fin_policy.py` 与前端 `src/lib/finRequestPolicy.js` 由同一 JSON 派生同构判定（违规码对齐）；`WORKFLOW_DATA_INTERFACES` = 清单中可运行子集，检查器选择列表只展示它。**路径模板绑定**：`{code}` 等整段模板由节点 `params` 同名值替换（绑定名不再进查询串），缺 `ts_code/symbol/code/stock_code` 从任务目标抽码、缺日期取当日，绑定后的具体路径再过一遍策略。结果：清单 481 → 画布可选 454（下架 27 = 写操作 POST 19 + `/flash/*`、`/onepage` 8，用户决策不放行），18 条模板路由中 16 条可运行（另 2 条本身就是写操作 POST / `/flash/` 路由）；就绪灯新增 `apiNotRunnable`（历史图指向下架接口）与 `missingPathParam`（槽位缺且不可推断）。Phase 0-C 的「已知不可调用账本」删除，改为 `tests/test_workflow_catalog_drift.py` 对 fin-data 全部路由 × {GET, POST} + 对抗样本做两端逐条同判。
  - ✅ `app/workflow/capabilities/{registry,script_provider,factor_provider,data_api_provider}.py`；`GET /api/automations/workflow/capability-catalog?kind=` 与 `GET /api/automations/workflow/node-catalog`；脚本元数据加 `version`（缺省 1.0.0）；`PREDICATE_FIELD_REGISTRY` 由 `data/factors/screenable_fields.json` 派生；前端 `scripts/generate-data-factors.mjs`（CI `--check`）；`side_effect` 由方法与策略运行期派生（**不回写** `FIN_DATA_CATALOG.json`）；保存期强制 `exposure.watch`。
- **验收**：
  1. ✅ 因子快照由仓内生成器产出且 CI `--check`；接口清单仍是 OpenAPI 基线快照（有意保留，避免本阶段重写 fin-data 目录）。
  2. ✅ `NodeResult.capability` 为 `key@version#hash`；解析失败不阻断 run。
  3. ✅ 「前端能选、后端拒绝」的端点数为 0——不是靠「目录带状态置灰」，而是可选集合直接由策略派生，并由逐路由同判测试守护。
  4. ✅ 新增一个可筛选因子只改 `screenable_fields.json`（谓词注册从目录派生）。
- **回退**：Provider 层只读适配现有文件，删掉即回到 Phase 1；2-A 的 `fin_policy.py` 是纯函数层，runner 以旧名再导出，revert 即回到账本状态。
- **不做**：不引入插件签名/审批（L4）；不为 `/api/v1/` 之外的路由开前缀例外；不放行 `/flash/*`、`/onepage`。

### Phase 3 类型化数据流 + Harness 绑定 — **已完成**（[ADR-0005](adr/0005-workflow-graph-v2-branch-binding.md)；`node_results` 表仍按 ADR-0003 推迟）

- **目标**：材料成为结构化 `Material`，`gate` 可读任意上游，Harness 有显式绑定与结构化输出，新增 `branch` 节点承载路由。
- **改动面**：
  - ✅ 拓扑波次：就绪集按 category 优先级拆波；v1 图顺序 ≡ sentinel → factor → data_api → render → notify；材料→gate 时材料波前移。`evaluate_sentinels` 仍一次调用。
  - ✅ `HarnessBinding`：可选 `prompt.data.template`，白名单 `{{materials.<id>.rendered}}` / `{{materials.<id>.payload.<path>}}` / `{{vars.<name>}}`，保存期解析失败 422。未声明 template 保持原文拼接。`materials_policy` 未设置时不套默认预算。
  - ✅ 可选 `output.schema`（JSON Schema 子集）；有 schema 时允许纯 JSON 产物。
  - ✅ `branch` 节点（`palette=false`，`category=harness`，不进 `sentinel.types`），按 `cases[].when.trigger` / 唯一 `default` 选择下游 prompt。允许对 prompt 扇出。UI 单例仍禁止从面板再拖一个 prompt。
  - ✅ GraphSchema v2：信封 `version` 仍为 1；`graph_schema_version=2` + `inputs` + `spec_version`；读取处深拷贝升级，保存写回。
  - ✅ `gate`：先 `nearest_script`（「不唯一」文案不变），否则任意上游 Material；两者都没有时仍报「gate 需要上游 data_script」。
- **验收**：
  1. ✅ 任务 122 类「一张图两种触发」可用 `branch` 表达（`docs/examples/branch-workflow.json`）；`select_prompt_id` 按 trigger 测通。
  2. ✅ 模板变量缺失在保存期 422；材料超预算时按策略裁剪并在 trace 记录（仅当声明了 `materials_policy`）。
  3. ✅ 通用执行器对旧 v1 图输出与 Phase 1 黄金样本等价（`tests/test_workflow_parse_golden.py`）；信封不被 migrate 就地改写。
- **回退**：revert 本分支。已保存的 v2 图在旧代码里多出被忽略的旁路字段；`branch` 会被旧代码判为不支持节点。
- **不做**：不做循环/迭代节点；不做用户自定义代码节点（安全边界见 2026-09-16 代码审查 P1-6/P2-16）；不建 `node_results` 表；不引入第二套 legacy kernel 开关。

### Phase 4 生态化（方向，不在本轮承诺）

运维/第三方能力包（签名、审批、隔离执行）、能力级用量与失败率度量、退役与替代路径、模板市场。对应 `strategy-platform-architecture.md` Phase 4。

---

## 8. 治理机制（让体系可持续）

### 8.1 契约守护测试（已落地）

契约本体：`services/invstbot/contracts/workflow-node-contract.json`（ADR-0001）。守护分四层：

| 文件 | 守什么 |
|---|---|
| `tests/test_workflow_contract_parity.py` | 后端模块常量 == JSON；前端生成副本 `workflowContract.js` == JSON；前端模块必须 import 副本而非字面量；`automationCreatePayload.js` 不得再有第二份类型表；脚本元数据：`role` 合法、`state` 必有双语 `options`、`object/array` 必为 `meta`、`watchVisible` 必有 `paramsSchema`/`outputs`、`internal` 不得 `watchVisible` |
| `tests/test_workflow_node_registry.py` | 契约结构自检（未知上游/端口、哨兵类别必须与 `sentinel.types` 互逆、默认值越界等缺陷必报错）；`edge_allowed` 与被替换的内联矩阵逐对等价；端口兼容但契约拒绝的配对钉死；`parse_workflow` 对全部合法配对的样例图放行 |
| `tests/test_workflow_phase23.py` | 能力 stamp / 谓词目录派生 / watch 保存期强制；v2 迁移不改入参；HarnessBinding 保存期 422；branch 为 harness 并与 prompt 塌缩成稿波；v1 波次 ≡ 四段；gate 任意上游材料 |
| `tests/test_workflow_catalog_drift.py` | `dataFactors.js` == `factor_catalog ∪ PREDICATE_FIELD_REGISTRY`（含可筛选字段 ops/windows/units 逐项）且与 `generate-data-factors.mjs --check` 一致；`dataInterfaces.js` ⊆ fin-data 路由基线；前端 `finRequestPolicy.js` 与后端 `fin_policy` 对全部路由 × {GET, POST} + 对抗样本逐条同判；画布可选集合 == 后端可运行子集，隐藏项只能是 `prefix/post/deny`；策略可运行的路由全部可选；可选模板路由的槽位都在参数表里声明为 `in=path` |
| `tests/test_workflow_parse_golden.py` + `tests/fixtures/workflow/golden/` | `parse_workflow` 对 49 份样本（合法 5 元组 / 非法异常类型与文案）逐字节等价；图结构层任何重构都必须过这一关 |
| `tests/test_workflow_graph_layer.py` | 图层自身：拓扑序与两份历史 Kahn 实现在随机 DAG 上逐位一致；两步解析的报错次序；邻接不可变 |
| `tests/test_workflow_nodes_registry.py` | 契约每种类型都有 `nodes/<type>.py` 且 `HANDLER.type` 匹配；缺模块 / 类型不匹配导入期失败；`material_types()` 顺序；`compile_workflow` 投影 == `parse_workflow` |
| `tests/test_workflow_kernel.py` | 阶段执行器：未激活 / 少返回 / 未跑到三种补记；payload 上限；材料装配顺序；trace 失败不阻断 |
| `app/tests/test_workflow_fin_path_binding.py` | 路径模板绑定：缺失 / 非法值 / 推断 / 绑定值过策略 / POST 请求体去除绑定名 / 绑定后查询串 422 仍走既有重试 |
| `apps/myfund-web/src/lib/workflowContract.test.js` + `workflowGraph.test.js` + `finRequestPolicy.test.js` | 生成副本逐字节 == 同步脚本输出；前端全部常量派生自副本；`canConnect`/`edgeAllowed` 15 允 9 拒矩阵；策略镜像与可运行面派生 |

规则：**任何进入 `automation-architecture.md` §14「冻结契约清单」的条目，必须在上述文件或同类文件有对应断言**；无断言不得称「冻结」。改契约 JSON 后必须 `node scripts/sync-workflow-contract.mjs` 再提交，否则 parity 测试与 `--check` 都会失败。

### 8.2 ADR（架构决策记录）

`docs/adr/`：编号 + 状态（提议/采纳/废弃/被替代）+ 背景/决策/后果/验收。首条 [ADR-0001](adr/0001-workflow-node-contract-single-source.md) 记录「节点契约单一事实源」决策。**触发条件**：新增/删除节点类型、修改端口类型集合、修改能力契约字段、修改图版本、修改冻结契约。

### 8.3 文档同步规则

- `automation-architecture.md`：现状事实（节点表、脚本数、冻结契约）；每次改动节点/脚本元数据契约必须同步 §3/§7/§14。
- `workflow-sentinels.md`：哨兵/脚本/字段发现运行契约（实现级）。
- `workflow-dual-trigger.md`：设计定稿后改「已实现」并标注实现位置（本次已标）。
- 本文：目标架构与路线；每完成一个 Phase 更新 §5 打分与 §7 状态。
- `workflow-docs-index.md`：文档地图与状态（现行/设计/历史归档），新增工作流文档必须登记。

### 8.4 命名规范

- 「Harness」三义在术语表固化；UI 文案保留「Harness」但文档中写「Harness 节点（成稿）」「Harness 配置（代理运行参数）」「AgentHarness（控制面）」。
- 节点类型标识用 `snake_case` 且与端口类型词表分离；能力 key 形如 `<kind>:<name>`。
- 阶段命名参考 `efg-roadmap.md` §2 的教训：PR/flag/看板同时标注 `Phase-N / 组件名`，禁止只写字母。

---

## 9. 风险与决策点

| # | 风险/决策 | 说明 | 建议 |
|---|---|---|---|
| 1 | 内核重构与业务迭代冲突 | `workflow_runner.py` 曾是热点文件 | Phase 1-C 后 runner 已是编排壳（~370 行），节点/阶段改动落在 `app/workflow/`；功能性改动不再往 runner 堆 |
| 2 | 是否保留旧任务包轨道 | 双轨共用脚本库，旧轨 `TYPE_SPECS` 10 类仍有存量任务 | 不迁移旧轨；Phase 2 后新脚本只保证工作流轨契约，旧轨进入维护态并在文档标注 |
| 3 | 前端目录改运行时拉取 vs 生成器 | 运行时拉取减少漂移但增加首屏依赖；目录生成器不在仓内 | Phase 0 以漂移守护 + 账本兜底（已落地）；Phase 2 决定「收生成器进仓」或「运行时拉取」 |
| 4 | `branch` 节点会不会重新引入复杂度 | 面向小白的产品定位与「隐藏 gate」的既有决策 | `branch` 默认从面板隐藏、由模板/创建器生成；进阶用户可开 |
| 5 | 结构化输出对 LLM 成本的影响 | schema 校验失败会触发修复轮 | 仅在 `output.schema` 显式声明时启用；默认仍 markdown/html |
| 6 | 能力版本与 fin-data 的耦合 | 数据接口版本实际由 fin-data 决定 | `data_api` 能力版本 = 目录 `inventory_hash` 片段 + OpenAPI 参数 hash，不要求 fin-data 配合 |
| 7 | 契约测试读取前端源码的脆弱性 | 曾靠正则解析 JS 常量 | **已解决**：两端读同一 JSON；前端副本由脚本生成并逐字节比对，parity 测试只断言「模块 import 了副本、不再有字面量表」 |

---

## 附录 A. 文档缺口与过期点清单

| 文档 | 问题 | 处置 |
|---|---|---|
| `automation-architecture.md` §7.1 | 「20 个脚本 / 可用 8 / 内部 12」「watchVisible 仅 2 个」已过期：现为 23 / 11 / 12，`watchVisible` 4 个（新增 `trend_scan`、`redk_guard`、`stock_meta` 公开脚本） | 本 PR 已修正 |
| `automation-architecture.md` §3 | 只描述类型对白名单，未提前端端口规则与后端矩阵是两套 | 本文 §3.2/§4.1 记录；Phase 1 合并为端口规则后再改 |
| `automation-architecture.md` §14 | 冻结契约无对应测试（第 5 条已被 `trend_scan.json` 违反） | 本 PR 加守护测试；规则见 §8.1 |
| `automation-architecture.md` §15 | 「组合条件」「多标的」等后续路线与本文路线未关联 | 本 PR 加交叉引用 |
| `workflow-dual-trigger.md` | 头部仍写「待实现」，实际已落地（`workflow_activation`、`plan_type=manual`、`redk_guard notify.modes`） | 本 PR 标注实现状态与位置 |
| `automation-task-schema-v2.md` | 是旧任务包轨道契约，与工作流图无关，但标题易被当作「工作流 v2」 | 文档地图中归入「旧轨」并加说明 |
| `efg-roadmap.md` | 已声明退役，但其「阶段名漂移」教训应被吸收 | 文档地图归档；本文 §8.4 吸收 |
| `harness-*.md` 三份 | 「Harness」指代理运行参数，与画布 Harness 节点同名异义 | 术语表（文档地图）固化三义 |
| `myfund-architecture.md` §3.4 | 只画了旧轨（scripts_runner → orchestrator），未提工作流轨道 | 本 PR 加一段指向 |
| 缺失 | 没有「如何新增节点/脚本/因子/数据接口」的一站式指南 | 本 PR 新增 `workflow-extension-guide.md` |
| 缺失 | 没有 ADR 机制、没有文档地图 | 本 PR 新增 `adr/` 与 `workflow-docs-index.md` |
| 缺失 | 前端 `dataInterfaces.js` 生成脚本不在仓内 | 以 `tests/test_workflow_catalog_drift.py` 兜底；`dataFactors.js` 生成器已收进仓（Phase 2） |

## 附录 B. 术语表（摘录，完整见文档地图）

- **工作流 / 图**：`definition.params.workflow`，`version: 1, mode: "workflow", nodes, edges`。
- **哨兵**：`data_script/gate/watch`，不调 LLM、决定 run 是否进入成稿。
- **材料**：因子/接口/脚本结果注入 Harness 的内容，现为文本，目标为类型化 `Material`。
- **Harness 节点**：画布 `prompt` 节点（UI 名「Harness」），成稿指令载体。
- **Harness 配置**：管理页，主/子代理运行参数与工具组，与画布无关。
- **AgentHarness**：`agent_harness.py`，代理运行身份/模式/事件相关控制面。
- **能力（Capability）**：脚本/因子/数据接口/工具的统一抽象（目标态）。
- **激活集合**：按触发源决定本次 run 参与的哨兵与材料节点（已实现）。
- **旧轨 / 任务包**：`data/tasks/<id>/task.json` + `TYPE_SPECS`，`run_task_with_scripts` 执行。

---

*维护约定：完成任一 Phase 或修改任一 SPI 契约时，同步更新 §5 打分、§7 状态与对应 ADR。*
