# ADR-0005：GraphSchema v2 迁移、branch 节点、HarnessBinding 与拓扑波次

- 状态：采纳（已落地）
- 日期：2026-09-18
- 关联：[架构评估](../workflow-architecture-review-2026-09-18.md) §6.2(c)(d)(e) / §7 Phase 3；[ADR-0001](0001-workflow-node-contract-single-source.md)；[ADR-0003](0003-workflow-node-results-in-manifest.md)

## 背景

图信封 `params.workflow.version` 钉死为 1，没有迁移器。Harness 是纯文本 prompt，双触发分派规则写在自然语言里。`gate` 只能读最近 `data_script`。执行是固定四段，材料无法先于依赖它的哨兵运行。评估文档把这些列为 Phase 3。

## 决策

1. **信封 `version` 仍为 1**（契约 `graph.version`）。新增实例字段 `graph_schema_version=2`、图级 `inputs`、节点 `spec_version`。`migrate_graph` 在读取处深拷贝升级，**不改调用方的 definition**；保存路径 `persist_migrated_graph` 写回。
2. **`branch` 节点**：按 `cases[].when.trigger` / 唯一 `default` 选择下游 prompt。`palette=false`（与 gate 相同，由模板/创建器写入）。契约 **`category=harness`**（执行记在成稿阶段），**不**列入 `sentinel.types`（不参与 `evaluate_sentinels`；`category==sentinel` 与 `sentinel.types` 必须一致）。允许对同类型（prompt）扇出。UI 单例仍禁止从面板再拖一个 prompt；保存/API 允许一张图多个 prompt。
3. **`gate` 任意上游 Material**：先 `nearest_script`（「不唯一」文案不变），否则 `nearest_material_ancestor`（data_api / data_factor / data_script）。两者都没有时仍报「gate 需要上游 data_script」。运行期可从 `material_payloads` 比较；缺脚本时失败文案仍是「上游脚本材料失败，无法判定」。
4. **HarnessBinding**：可选 `prompt.data.template`，只认 `{{materials.<id>.rendered}}` / `{{materials.<id>.payload.<path>}}` / `{{vars.<name>}}`。保存期解析失败 422。未声明 `template` 的节点保持原文拼接。`materials_policy` 未设置时**不**套默认 8000 字符预算（避免改变 v1 材料长度）。
5. **`output.schema`**：可选 JSON Schema 子集（type / required / properties / items）。有 schema 时允许纯 JSON 产物（`harness.validate_workflow_report`）。
6. **拓扑波次**：就绪集按 category 优先级拆波并塌缩连续同 category。v1 图顺序 ≡ sentinel → factor → data_api → render → notify。
7. **不做**：循环/迭代节点；用户自定义代码节点；`node_results` DB 表（仍按 ADR-0003 落 manifest / trace）；第二套 legacy kernel 开关；放行 `/flash/*`、`/onepage`。

## 备选方案

- **改信封 `version=2`**：会让所有未迁移客户端立刻 422。否决；用旁路字段 `graph_schema_version`。
- **把 branch 放进 `sentinel.types`**：会让 `evaluate_sentinels` 当脚本跑。否决。
- **本阶段建 `node_results` 表**：与 ADR-0003 及「既有任务零变化」冲突。否决，继续推迟。

## 后果

- 正面：任务 122 类「一张图两种触发」可用 branch 表达；gate 可读因子/接口；模板变量缺失在保存期暴露。
- 负面：前端检查器仍按类型分支；branch 不在面板；通用 DAG（节点级 retry/并行策略）未做完，波次仍按 category 而非沿边 payload。
- 兼容：v1 黄金样本与既有任务行为不变；`LINKED_RULE_PRECEDENCE` 只在第一组**追加** `branch`，不重排既有类型。

## 验收

- `./run_tests.sh tests/test_workflow_phase23.py tests/test_workflow_parse_golden.py tests/test_workflow_node_registry.py tests/test_workflow_kernel.py`
- `cd apps/myfund-web && node scripts/sync-workflow-contract.mjs --check && npm test`
- 样例：`docs/examples/branch-workflow.json`

## 回退

revert 本分支。已保存的 v2 图在旧代码里多出被忽略的 `graph_schema_version` / `inputs` / `spec_version`；`branch` 类型会被旧代码判为不支持节点。
