# ADR-0001：工作流节点契约以单一事实源表述并由测试守护

- 状态：采纳（Phase 0 部分落地：守护测试 + 元数据修正；契约 JSON 与前端去重为后续 PR）
- 日期：2026-09-18
- 关联：[架构评估](../workflow-architecture-review-2026-09-18.md) §3.2、§4.1、§7 Phase 0、§8.1

## 背景

工作流节点契约（类型集合、哨兵子集、条件操作符、字段角色、端口类型、连线规则）在基线 `main@bc134b5` 分布于：

- 后端 `app/workflow_runner.py:49-60`（`_ALLOWED_WORKFLOW_TYPES`）、`:739-765`（类型对边矩阵）、`app/workflow_sentinels.py:22-31`（`SENTINEL_TYPES/OPS/NUMERIC_OPS`）、`:56-81`（哨兵字段白名单）；
- 前端 `lib/workflowGraph.js:13-37`（`NODE_TYPES/PALETTE/PORTS`）、`lib/automationCreatePayload.js:19-28, 106-118`（重复类型表与默认数据）、`lib/workflowScheduler.js:3-14`（`SENTINEL_NODE_TYPES/GATE_OPS/WATCH_ACTIONS/FIELD_ROLES`）。

已观测到的漂移：

1. 两套前端节点工厂对 `data_api` 默认数据不一致（`endpoint/endpointParams` vs `apiKey/params`）。
2. 脚本元数据 `trend_scan.json` 的 `picks`（`object`）标 `state` 且无 `options`，违反 `automation-architecture.md` §14 第 5 条，无测试发现。
3. 连线合法性前端按端口类型、后端按类型对矩阵，两套规则无一致性证明。

## 决策

1. **契约必须有机器表述**：凡进入 `automation-architecture.md` §14「冻结契约清单」的条目，都要在 `tests/test_workflow_contract_parity.py`（或同类文件）有断言；无断言不得称「冻结」。
2. **单一事实源分两步**：
   - 第一步（本 PR）：测试直接比对前后端常量与脚本元数据，止住漂移；
   - 第二步（Phase 0 后续 PR）：落 `docs/contracts/workflow-node-contract.json`（类型、端口、哨兵子集、操作符、角色、连线规则），后端启动期加载校验、前端构建期生成常量或测试比对，删除 `automationCreatePayload.js` 中的重复类型表与默认数据。
3. **连线规则最终只以端口类型 + `NodeSpec.validate` 表达**（Phase 1）；在此之前不新增类型对矩阵条目，只允许删。
4. 脚本元数据契约补充明文：`object/array` 类型字段必须 `role = meta`；`state` 必须带双语 `options`；`watchVisible` 脚本必须有 `paramsSchema` 与非空 `outputs`；`internal` 与 `watchVisible` 互斥。

## 备选方案

- **只写文档不加测试**：过去的做法，已证明会漂移。
- **前端运行时从后端拉契约**：更彻底，但引入首屏依赖与离线构建复杂度，留待 Phase 2 与能力目录一并评估。
- **直接重构为 NodeSpec 注册表**：改动面大，需先有守护测试作为安全网，故排在 Phase 1。

## 后果

- 正面：任何一端单改契约会在 `run_tests.sh` 全量中立即失败；脚本元数据质量有底线。
- 负面：测试用正则解析前端 JS 常量，要求常量保持 `Object.freeze([...])` 字面量形式（多行允许）；第二步落 JSON 后此脆弱性消失。
- 兼容：无运行时行为变化；`trend_scan.json` 的 `picks` 角色改为 `meta` 后，仅影响前端条件字段下拉（该字段本就不应出现在条件选项中）。

## 验收

- `./run_tests.sh tests/test_workflow_contract_parity.py` 通过；全量 `run_tests.sh` 纳入该文件。
- 文档同步：`automation-architecture.md` §14 增加「契约需有断言」的脚注；`workflow-docs-index.md` 登记本 ADR。

## 回退

删除测试文件与本 ADR 即回到无守护状态；`trend_scan.json` 角色改动可单独 revert，无数据迁移。
