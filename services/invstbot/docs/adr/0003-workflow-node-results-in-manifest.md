# ADR-0003：节点级结果先落 manifest / trace，不新增 DB 表

- 状态：采纳（已落地）
- 日期：2026-09-18
- 关联：[架构评估](../workflow-architecture-review-2026-09-18.md) §4.7 / §7 Phase 1-C、Phase 3；`app/workflow/kernel.py`、`app/workflow_runner.py`

## 背景

Phase 1-C 把执行从 `workflow_runner.run_workflow_task` 抽成阶段内核后，每种节点在每次 run 都应留下一条结构化 `NodeResult`（`status` / `duration_ms` / `reason` / `rendered` / `payload` / `as_of`），否则前端与排障只能从材料文本反推。

评估文档 §7 Phase 1-C 原计划同步建 `node_results` 表（双 DDL + `migrations/*.sql`）。那会：

- 改 `automation_run` 的对外形状或新增表，牵动查询 API、旧 run 兼容、SQLite/MySQL 双路径；
- `payload` 可能达数千字符（材料原始 JSON），进关系库需要另定截断/外置策略；
- 与「先搬后改、既有任务行为零变化」冲突：`automation_run.sentinel_results` 已被调度、前端运行列表、激活摘要使用。

## 决策

1. **每个节点每次 run 至少一条 `NodeResult`**。内核按阶段即时 `record()`；run 收尾时对没留下任何结果的节点补 `stage=unreached, status=skipped`（说明停在哪个阶段），保证集合 = 图上全部节点。
2. **落盘位置（本阶段）**：
   - run 工作区 `manifest.json` 的 `node_results` 数组（与 `sentinel_results` 并列）；
   - trace `events.jsonl` 的 `kind=workflow_node` 事件（与 `workflow_sentinel` 并列，即时写入）；
   - `run_workflow_task` 返回值的 `node_results`（便于单测，不改变其它字段）。
3. **`automation_run.sentinel_results` 的 DB 契约不变**：仍是哨兵阶段的 `{nodeId, ok, hit, reason, durationMs, …}` 列表，首条可挂 `activation`。材料 / 成稿 / 通知的结构化结果**不**写入该列。
4. **payload 上限**：序列化后超过 4000 字符则 `payload` 置空并写 `payload_omitted` 说明；不可序列化同样省略。文本投影仍走既有 2000 字符材料截断。
5. **专用 DB 表推迟到 Phase 3**（类型化材料流、重放、列表页按节点着色需要服务端过滤时再加）。到时以 manifest 为迁移源，不改本 ADR 的对外语义。

`NodeResult` 形状：

```json
{
  "node_id": "a",
  "type": "data_api",
  "stage": "material",
  "status": "ok",
  "duration_ms": 12.5,
  "reason": "",
  "rendered": "数据接口 通达信实时盘口（/api/v1/…）：{…}",
  "payload": {"last": 1688},
  "as_of": null,
  "produced_at": "2026-09-18T00:00:00.000+00:00"
}
```

`status ∈ {ok, failed, skipped}`；`stage ∈ {sentinel, material, harness, notify, unreached}`。额外字段（`path` / `inferred` / `merged_into` / `channel` / `share_url` / `hit` / `payload_omitted`）按节点类型扁平并入同一对象。

## 备选方案

- **本阶段就加 `automation_node_result` 表**：可查询，但要双 DDL、API、旧 run 回填；payload 策略未定。否决，留给 Phase 3。
- **把材料结果塞进 `sentinel_results`**：破坏该列的哨兵语义与前端折叠 `no_hit` 的假设。否决。
- **只写 trace、不写 manifest**：trace 是追加日志，列表/分享路径读 manifest 更稳；两条都写，manifest 为权威快照。

## 后果

- 正面：排障可以按节点看成功/失败/跳过与结构化 payload，而不必解析材料文本；新增材料类型自动进入 `node_results`；DB 与调度契约零变化。
- 负面：列表 API 暂不能按节点状态过滤（仍要读工作区）；超限 payload 只留说明；`unreached` 是补记，不是真实执行。
- 兼容：已保存任务与 `sentinel_results` 消费者不受影响；manifest 多一个被忽略的键，旧代码继续工作。

## 验收

- `./run_tests.sh tests/test_workflow_kernel.py tests/test_workflow_nodes_registry.py app/tests/test_workflow_runner.py tests/test_workflow_dual_trigger.py`
  - 内核：未激活 / handler 少返回 / 未跑到 三种补记；payload 上限；trace 失败不阻断。
  - 集成：`assert_completed` 要求返回值、manifest、`workflow_node` 事件三处一致，且集合 = 图上全部节点；材料失败带 `reason`、成功带 `payload`、通知带 `channel`；成稿失败时通知节点为 `unreached`。
- `automation_run.sentinel_results` 既有断言（双触发、哨兵 `no_hit`）仍全绿。
- 文档：`automation-architecture.md` §4/§14、`workflow-docs-index.md` 术语、评估 §4.7/§7。

## 回退

revert 本分支即可。manifest 多出的 `node_results` 键无消费者时被忽略；DB 无迁移可回滚。若 Phase 3 已建表，回退本 ADR 不影响表，只是内核不再写入。
