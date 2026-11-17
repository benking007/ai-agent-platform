# ADR-0001：工作流节点契约以单一事实源表述并由测试守护

- 状态：采纳，**已完整落地**（2026-09-18：第一步守护测试 + 元数据修正；第二步契约 JSON、两端派生、前端去重、按契约判边）
- 日期：2026-09-18
- 关联：[架构评估](../workflow-architecture-review-2026-09-18.md) §3.2、§4.1、§7 Phase 0 / Phase 1-A / 1-B、§8.1

## 背景

工作流节点契约（类型集合、哨兵子集、条件操作符、字段角色、端口类型、连线规则）在基线 `main@bc134b5` 分布于：

- 后端 `app/workflow_runner.py:49-60`（`_ALLOWED_WORKFLOW_TYPES`）、`:739-765`（类型对边矩阵）、`app/workflow_sentinels.py:22-31`（`SENTINEL_TYPES/OPS/NUMERIC_OPS`）、`:56-81`（哨兵字段白名单）；
- 前端 `lib/workflowGraph.js:13-37`（`NODE_TYPES/PALETTE/PORTS`）、`lib/automationCreatePayload.js:19-28, 106-118`（重复类型表与默认数据）、`lib/workflowScheduler.js:3-14`（`SENTINEL_NODE_TYPES/GATE_OPS/WATCH_ACTIONS/FIELD_ROLES`）。

已观测到的漂移：

1. 两套前端节点工厂对 `data_api` 默认数据不一致（`endpoint/endpointParams` vs `apiKey/params`）。
2. 脚本元数据 `trend_scan.json` 的 `picks`（`object`）标 `state` 且无 `options`，违反 `automation-architecture.md` §14 第 5 条，无测试发现。
3. 连线合法性前端按端口类型、后端按类型对矩阵，两套规则无一致性证明：端口规则放行 24 组配对、后端矩阵只放行 15 组，其中 9 组「前端能连、保存 422」。

## 决策

1. **契约必须有机器表述**：凡进入 `automation-architecture.md` §14「冻结契约清单」的条目，都要在 `tests/test_workflow_contract_parity.py`（或同类文件）有断言；无断言不得称「冻结」。
2. **单一事实源** = `services/invstbot/contracts/workflow-node-contract.json`（放服务根而非 `docs/`，因为它是运行时输入）。内容：`graph.version/mode`、`port_types`、每种 `node_types.<type>` 的 `category/singleton/palette/ports/accepts_from`、`sentinel`（types/ops/compare_field_ops/ops_by_value_type/field_roles/watch_actions/gate_on_miss/watch 默认值与上限/脚本默认超时）、`notify_channels`、`output_formats`。键顺序即前端面板顺序。
   - 后端：`app/workflow/contract.py` 导入期加载并做结构自检（未知上游、未声明端口、哨兵类别不符、默认值越界等直接 `ContractError`，宁可启动失败不带病运行）；`app/workflow/registry.py` 把契约实例化为 `NodeSpec`。`workflow_runner.py` / `workflow_sentinels.py` 的常量全部改为派生，`NUMERIC_OPS` 与 `compare_field_ops` 启动期互检。
   - 前端：`apps/myfund-web/scripts/sync-workflow-contract.mjs` 生成 `src/lib/workflowContract.js`（深冻结；`--check` 供 CI）；`workflowGraph.js` / `workflowScheduler.js` 的常量全部派生自副本。**改 JSON 后必须重新生成并一并提交。**
3. **连线规则只以契约 `accepts_from` 表达**：后端 `edge_allowed()` 是唯一判边点（内联矩阵已删除）；前端 `canConnect` 同时要求端口兼容与 `edgeAllowed()`，`validateGraph` 对历史图中的违规边报 `edge_not_allowed`。端口规则保留为画布视觉语义（同形才能落线），契约规则决定「这对能不能跑」。
4. 脚本元数据契约补充明文：`object/array` 类型字段必须 `role = meta`；`state` 必须带双语 `options`；`watchVisible` 脚本必须有 `paramsSchema` 与非空 `outputs`；`internal` 与 `watchVisible` 互斥。

## 备选方案

- **只写文档不加测试**：过去的做法，已证明会漂移。
- **前端运行时从后端拉契约**：更彻底，但引入首屏依赖与离线构建复杂度，留待 Phase 2 与能力目录一并评估。生成副本 + 逐字节比对在离线构建下已达到同等一致性。
- **前端只用端口规则、后端放宽矩阵到 24 组**：会让 `data_api → gate` 这类没有执行语义的边进入运行期；否决。

## 后果

- 正面：任何一端单改契约会在 `run_tests.sh` 全量与 `npm test` 中立即失败；脚本元数据质量有底线；「前端能连、保存 422」归零；新增节点类型的改动面从 6 处字面量收敛为「契约 1 条 + 前后端各 1 个模块」。
- 负面：多一步生成（`sync-workflow-contract.mjs`）；契约加载失败会让后端进程无法启动（这是有意的）。
- 兼容：无运行时行为变化。`parse_workflow` 对全部 8×8 类型对的放行/拒绝结论与旧矩阵逐对相等（`tests/test_workflow_node_registry.py` 穷举证明）；已保存图不需迁移；`trend_scan.json` 的 `picks` 角色改为 `meta` 仅影响前端条件字段下拉。

## 验收

- `./run_tests.sh tests/test_workflow_contract_parity.py tests/test_workflow_node_registry.py` 通过；全量 `run_tests.sh` 纳入两文件。✅
- `npm test` 中 `workflowContract.test.js` 通过；`node scripts/sync-workflow-contract.mjs --check` 退出码 0。✅
- 文档同步：`automation-architecture.md` §14 增加「契约需有断言」的脚注；`workflow-docs-index.md` 登记本 ADR；`workflow-extension-guide.md` 「新增节点类型」步骤改为以契约 JSON 为起点。✅

## 回退

- 第二步：revert 对应提交即回到内联常量（等价替换，无数据迁移）。前端 `linkNotAllowed` 文案键随之删除。
- 第一步：删除测试文件与本 ADR 即回到无守护状态；`trend_scan.json` 角色改动可单独 revert。
