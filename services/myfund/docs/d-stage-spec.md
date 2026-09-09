# myfund D 阶段实施规格：D2 stage barrier 与 D3 chat 候选绑定

> **状态：已退役，仅作历史设计归档（2026-09-09）。** D2 automation screen
> stage barrier 与 D3 chat 候选绑定均不再进入产品执行链；旧 screen execution
> kind 只在 automation runner 边界返回 `execution_kind_screen_retired`，不会规划、
> 调用筛选服务或创建候选资产。下文描述的是退役前方案，不代表当前实现。

> 规格版本：v1（2026-09-08）
>
> 侦察基线：`main` HEAD `c39e811a9e7e69c88bd2ec41121f0c94a1352a6e`
>
> 本文范围：只定义 D2/D3 的实现边界、契约、落盘、失败语义和测试；不包含业务代码改动。

## 0. 侦察结论

1. automation 当前只有“先规划、再按轮次并发执行”的单阶段模型：`orchestrate_async()` 在 `app/automation_orchestrator.py:1784-1832` 构造/校验并落盘 `plan.json`，随后在 `:1865-1938` 对本轮 assignment 一次性 `create_task`，最终 `gather(return_exceptions=True)`。现状没有筛选阶段、候选快照或跨阶段依赖门。
2. chat 当前也只有单阶段模型：`run_orchestrated_chat()` 在 `app/agent_orchestrator.py:2080-2109` 先观察 GuideSnapshot、再调用 planner，在 `:2176-2188` 给每个 child 传同一个外层 `symbols`，并在 `:2224-2226` 并发整波 assignment。该处正是 D3 的全局标的泄漏点。
3. D1 并行工作已经出现在当前 worktree，但尚未进入给定 HEAD：新增 `app/assignment_contract.py`、`app/candidate_snapshot.py`，并修改 automation/chat normalizer 与 assignment scope hash。D2/D3 应消费这些共享定义，不应复制一套私有字段。
4. D1 当前仍有两处必须在合并前对齐：
   - `CandidateSnapshotCoverage.truncated` 当前是严格非负整数（`app/candidate_snapshot.py:54-62`），而 C2 返回 `truncated: bool`、`truncated_count: int`，并额外返回 `returned`（`../fin_data/services/screen_executor.py:976-984,1024-1034`）。直接校验会失败。
   - C2 目前只返回 A 股 `symbol/name/score/evidence`，不返回行业/主题 `group_keys`（`:1002-1022`）。因此 asset TopK 可以直接绑定；sector/group 在没有确定性分组数据前必须返回 typed unsupported，不能让 planner 猜分组。
5. C3a 目前仅为 observation-only hook；它位于 chat 初始 planner 之前，并使用原始 `symbols`（`app/agent_orchestrator.py:2080-2098`）。对于 `screen_then_analyze`，该 hook 必须改为“快照冻结后、第二阶段 planner 前”，非筛选路由保持现位置和输入不变。
6. `scripts_runner._invoke_orchestrated_with_fallback()` 已经 fail-closed（`app/scripts_runner.py:213-262`），但 `run_task` 对所有无 answer 的非基础设施错误仍统一转成 contract partial（`:2399-2407`）。若 D2 要完整保留 `screen_spec_compile_rejected`、`all_predicates_unsupported` 等 typed terminal，需增加一个很窄的结果透传分支。

## 1. D2：automation stage barrier

### 1.1 当前调用链与插入点

当前链路：

`scripts_runner.run_task` → `run_orchestrated_agent_phase()`（`app/automation_orchestrator.py:2418-2476`）→ `orchestrate_async()`（`:1650-2415`）→ parent planner → assignment rounds → finalizer。

目标链路仅在 authoritative routing 判定为 `screen_only`、`screen_then_analyze` 或 `screen_then_aggregate` 且 D2 flag 生效时启用：

1. `orchestrate_async()` 完成 root/context、trace、deadline、manifest、retrieval ledger 初始化。
2. 在现有 `plan_prompt` 构造前（当前 `app/automation_orchestrator.py:1784` 前）解析 `resolve_execution_profile(task, pkg)`。
3. 用 task/package 中已冻结的 `universe`、`conditions`、`as_of/sort/limit` 调 `compile_screen_spec()`。
4. 由 myfund 的专用 async client 单次 POST fin-data `/api/v1/screen/execute`。
5. 校验 C2 receipt，构造并原子冻结 `CandidateSnapshot`；只有落盘和 manifest 更新都成功后，才把 `snapshot_id` 记为已满足依赖。
6. `screen_only` 直接由 receipt/snapshot 生成确定性结果，不启动 parent planner/child。
7. `screen_then_analyze|aggregate` 以冻结快照创建第二阶段 `StagePlanV1`，再进入现有 child round。阶段二同一 wave 内仍可并发，但不得与阶段一并发，也不得在快照冻结前创建任何 child task。
8. 阶段二 planner、retry 和 finalizer 都只能看到候选引用及必要摘要；候选全集保留在 artifact 中。

非筛选 execution kind、缺失 execution profile、或所有 D-stage flags 关闭时，必须直接走当前 `:1784-2415` 分支，不能改变已有计划 prompt、assignment 数量、scope hash、fallback 或输出。

### 1.2 建议新增函数及职责

建议把网络和 schema 逻辑放到共享模块，`automation_orchestrator.py` 只负责状态机：

| 建议函数 | 文件 | 单一职责 |
|---|---|---|
| `is_screen_execution(profile) -> bool` | `app/execution_profile.py` 或共享 routing 模块 | 仅识别三类 screen execution kind，不从自然语言二次猜测。 |
| `execute_screen_spec(spec, *, timeout, client=None) -> ScreenExecutionReceipt` | 新建 `app/screen_execution.py` | POST C2、校验 JSON、保留上游 status/error code；不得调用模型或通用 agent tool。 |
| `build_candidate_snapshot(spec, receipt, *, run_id, snapshot_id) -> CandidateSnapshot` | `app/candidate_snapshot.py` | 纯函数映射，不落盘。 |
| `freeze_candidate_snapshot(run_root, snapshot) -> FrozenSnapshotRef` | `app/candidate_snapshot.py` 或 `automation_orchestrator.py` | 原子写文件、计算 SHA-256、返回 opaque ref；禁止覆盖已有不同内容。 |
| `_prepare_screen_stage(...)` | `app/automation_orchestrator.py` | 解析 profile → compile → execute → freeze → manifest；返回快照或 typed terminal。 |
| `_plan_candidate_stage(...)` | `app/automation_orchestrator.py` | 快照后构造/校验 StagePlan；planner 失败时只能生成 candidate-bound deterministic plan。 |
| `_validate_stage_barrier(plan, snapshot)` | 共享 `app/stage_plan.py`（推荐） | 校验 stage、depends_on、ref、TopK/group 边界；拒绝混合阶段和候选外扩。 |

不要复用 `agent_tools._fin_get`、`proxy._proxy_get` 或 `tasksdk.FinDataClient`：前两者仅有 GET 且 `proxy._proxy_get` 会把所有上游非 2xx 压成 502（`app/proxy.py:57-78`）；后者是同步只读 GET client（`app/tasksdk/fin_data_client.py:1-6,59-89`）。D2 需要 async POST，并必须保留 C2 的 422 typed payload。

专用 client 应复用 `config.FIN_DATA_BASE_URL`（`app/config.py:68-69`）和 `LoopBoundPool[httpx.AsyncClient]` 模式（参照 `app/proxy.py:37-46`），避免跨 event loop 复用 client。请求体必须是 `ScreenSpecV1.model_dump(mode="json")`；禁止走 myfund 自身 HTTP 代理形成回环。

### 1.3 C1/C2 到 CandidateSnapshot 的确定性映射

输入编译点为 `app/screen_spec.py:615-657`。推荐映射：

```text
snapshot.kind             <- spec.kind
snapshot.as_of            <- receipt.as_of（交易日归一后的真实日期，不用请求日期覆盖）
snapshot.universe         <- spec.universe
snapshot.conditions_ast   <- {"logic": spec.logic, "predicates": spec.predicates}
candidate.subject_key     <- result.symbol
candidate.subject_type    <- "asset"
candidate.name/score/...  <- result.name/result.score/result.evidence
coverage                  <- C2 coverage 的完整、经 schema 校验的投影
empty_reason              <- receipt.empty_reason（candidates 为空时必填）
```

在 D1 合并前，coverage 应统一为：

```json
{
  "scanned": 0,
  "matched": 0,
  "truncated": false,
  "truncated_count": 0,
  "per_predicate": []
}
```

`returned` 由 C2 receipt 校验，并由 snapshot 的 `len(candidates)` 唯一表达；
`partial_failures` 仍保留在 C2 receipt/consumer terminal 中，不混入 coverage。
builder 必须显式投影并保留 `truncated` 布尔含义与 `truncated_count`，不能把
布尔塞进 `StrictInt`。

`snapshot_id` 使用不可变 UUID/ULID；artifact manifest 另存序列化文件的 SHA-256。`depends_on` 必须等于 `snapshot.snapshot_id`，不能用文件路径替代。

### 1.4 落盘规格

automation 已有原子 JSON 写入 `_atomic_write_json()` 和 `_write_orchestration_file()`（`app/automation_orchestrator.py:304-341`），canonical run workspace 为 `data/workspaces/<user>/automation/<task>/<run>/`。建议：

- 快照：`derived/orchestration/candidate_snapshot.json`
- 第二阶段计划：继续使用 `derived/orchestration/plan.json`，避免破坏 `manifest.orchestration.plan_path`（`:1539`）；新计划顶层增加 `schema_version/stage/depends_on/candidate_snapshot_ref`，保留现有 `tasks` 键。
- manifest 新增：`screen_spec_path`（若决定留审计副本）、`candidate_snapshot_ref`、`candidate_snapshot_id`、`candidate_snapshot_sha256`、`stage_state`、`screen_receipt_status`。

写入顺序必须是 snapshot 临时文件 → fsync/replace → hash/回读校验 → manifest 原子更新。manifest 成功前依赖状态不能变为 ready。唯一 run 内固定文件名安全；已存在且 hash 不同应 fail closed，不能覆盖。

`candidate_snapshot_ref` 约定为 opaque locator，而非可任意拼接的绝对路径，例如 `automation:<run_id>:derived/orchestration/candidate_snapshot.json`。解析器必须把目标限制在该 run root 内。

### 1.5 StagePlanV1 与 dispatch barrier

推荐第二阶段最小形态：

```json
{
  "schema_version": 1,
  "stage": 2,
  "depends_on": "<snapshot_id>",
  "candidate_snapshot_ref": "automation:<run_id>:derived/orchestration/candidate_snapshot.json",
  "tasks": [
    {
      "stage": 2,
      "depends_on": "<snapshot_id>",
      "subject_type": "asset",
      "subject_scope": "candidate_ref",
      "analysis_topk": 10,
      "candidate_snapshot_ref": "...",
      "...legacy assignment fields...": "..."
    }
  ]
}
```

Barrier 不应靠 prompt 约束，而应由代码验证：

- stage 1 是 deterministic screen call，不作为 child assignment 塞进当前 `gather`。
- 进入 `app/automation_orchestrator.py:1881-1922` 前，所有 filtered assignment 必须满足 `stage == 2`、`depends_on == snapshot_id`、ref 指向同一冻结 artifact。
- asset 模式的 runtime symbols 由 snapshot 顺序取 `min(analysis_topk, len(candidates))`，planner 提供的自由文本 symbols 不具备授权效力。
- retry tasks 必须继承原 assignment 的 stage/ref/dependency/bound subjects；`_enrich_retry_assignments()` 后再次做 barrier 校验。补研不能重跑筛选，也不能扩大到快照外标的。
- 如果未来出现 stage 3，应按 stage 分桶串行推进，每个桶内部才可 `gather`；当前 D2 对未知 stage 直接拒绝，不提前泛化。

当前 D1 `assignment_stage_value()` 已让 automation normalizer 保留可选 stage 字段（`app/automation_orchestrator_contracts.py:512-550`），并让 scope hash 纳入这些字段（`app/orchestration_core.py:1114-1128`）。D2 仍需增加跨字段约束；“每个字段单独合法”不等于“依赖指向当前 snapshot”。

### 1.6 失败与空集语义

| 情况 | D2 行为 |
|---|---|
| C1 compile 拒绝 | terminal `unsupported`，保留 `screen_spec_compile_rejected` 与 unsupported clauses；不调 C2、planner、child。 |
| C2 422 `all_predicates_unsupported` / universe 无法解析 | terminal `unsupported`，原样保留 `coverage.per_predicate`；不进行模型重试或 legacy fallback。 |
| C2 503、timeout、网络错误、非法 JSON | terminal `screen_unavailable`，标注 retryable 供外层调度判断，但本次不自动重试、不启动模型。 |
| 部分谓词 unsupported 或 `partial_failures` | 可冻结 snapshot 并继续阶段二，但 orchestration/final answer 必须标 `partial` 并披露 coverage。 |
| 200 + 空 candidates | 成功的空筛选结果，冻结带 `empty_reason` 的 snapshot；不启动阶段二 planner/child。 |
| 阶段二 planner 失败 | 使用 deterministic candidate-bound plan，或返回带 snapshot ref 的 typed partial；禁止拿原始全市场 prompt 走 generic single fallback。 |
| 阶段二 child/finalizer 失败 | 返回 candidate-bound partial，保留 snapshot/ref/coverage；禁止重新筛选。 |

建议 D2 返回结构增加 `terminal_kind` 和 `error_code`，并在 `app/scripts_runner.py:2399-2407` 先识别 `unsupported|screen_unavailable|screen_empty` 再决定完成状态，避免 `_complete_contract_partial()` 抹平错误类型。该 consumer seam 是 D2 的次要文件，不属于 D3。

### 1.7 Feature flags

首版采用 `app/config.py:_env_bool()`（`:61-65`）的进程级 env 约定，默认全部 `false`，不改 DB schema：

- `MYFUND_SCREEN_EXECUTION_ENABLED=false`：共享 deterministic screen capability 总开关。
- `MYFUND_AUTOMATION_STAGE_BARRIER_ENABLED=false`：D2 surface 开关。
- `MYFUND_CHAT_CANDIDATE_BINDING_ENABLED=false`：D3 surface 开关。

可另加数值项 `MYFUND_SCREEN_EXECUTION_TIMEOUT_SEC`，默认复用 `config.HTTP_TIMEOUT`。命名与现有 `MYFUND_ROUTING_SHADOW_TIMEOUT_MS`（`app/intent_classifier.py:26`）一致。

开关真值表：

| authoritative screen route | shared capability | surface flag | 行为 |
|---|---|---|---|
| 否 | 任意 | 任意 | 现有路径，零行为变化。 |
| 是但仍处 shadow rollout | false | false | 只记录 shadow，不改变现有路径。 |
| 是 | false | 任意 | typed `screen_capability_disabled`，不得偷偷走 legacy agent。 |
| 是 | true | false | typed `surface_stage_barrier_disabled`。 |
| 是 | true | true | 启用 D2 或 D3 新路径。 |

flag 值应在 job/run 创建时写入 config snapshot/context；运行中环境变量变化不得改变已启动任务。未来需要后台灰度时，可迁入 `AutomationEngineConfig` / `chat_gate_config`，但那会扩大 schema/admin/test 面，不建议与首版 barrier 同批。

### 1.8 D2 测试清单

单元测试：

- execution profile 缺失、非 screen kind、flag false：断言 planner/assignment/answer 与 legacy fixture 完全一致。
- compile 成功时只 POST 一次，request body 与 `ScreenSpecV1` 完全相同。
- 422 all unsupported、compile rejected、503、timeout、非法 JSON：断言 parent invoke/child runner 调用次数均为 0。
- C2 receipt → CandidateSnapshot 字段、交易日 `as_of`、score/evidence、coverage/partial failures 映射正确。
- 空候选必须有 `empty_reason`，并且 planner/child 均不执行。
- snapshot 落盘失败或 manifest 更新失败时 barrier 不开放。
- snapshot 已存在同 hash 幂等；不同 hash fail closed。
- stage2 plan 的错误 depends_on/ref/stage、TopK 越界、快照外 symbols 被拒绝。
- retry assignment 保留 stage/ref/bound subjects；补研不触发 C2。
- stage2 同阶段可并发，screen 未完成时并发计数恒为 0。

集成/回归测试：

- 使用 fin-data C2 的 valid、partial unsupported、all unsupported、empty、truncated、dynamic watchlist 422 fixtures。
- `screen_only` 不产生 child workspace；`screen_then_analyze` 产生 snapshot 后才产生 child workspace。
- `scripts_runner` 保留 typed terminal，不进入通用 partial/fallback。
- 现有 `test_automation_orchestrator.py`、`test_scripts_runner.py` 全量通过，尤其 legacy deterministic planner fallback 和 all-settled 超时语义不变。

## 2. D3：chat 候选绑定

### 2.1 当前缺口与目标路径

当前 chat planner schema/normalizer 已能在 D1 worktree 中“保留”可选 stage 字段（`app/chat_orchestration_planning.py:527-556`），但尚未做 snapshot-aware 跨字段校验；`_planner_prompt()` 仍把外层关联标的作为全局 symbols（`:645-686`）。child 执行也继续收到同一份外层 `symbols`（`app/agent_orchestrator.py:538-652,2176-2188`）。

D3 目标路径：

1. `chat.py:_resolve_session_mode()` 在 AdaptiveResearchDecision 之外解析/继承独立的 `RoutingDecisionV1`；不得修改 AdaptiveResearchDecision 的 canonical JSON。
2. `start_chat_job()` / `_run_chat_agent_job()` 把 routing decision 放入 `ctx["_routing_decision"]`。
3. `run_orchestrated_chat()` 在 authoritative `screen_then_analyze` 且 flag 生效时先执行与 D2 相同的 C1 → C2 → freeze helper。
4. 快照冻结后，先构造候选视图并执行 C3a GuideSnapshot observation，再调用第二阶段 planner。
5. normalizer 校验 StagePlan 与 snapshot，binder 为每个 assignment 生成自己的 runtime subjects。
6. 同一阶段 assignments 可继续使用现有 wave `gather`；所有 child 和 report harness 只能拿绑定后的 subjects。

### 2.2 第二阶段 plan 的 authoritative normalizer

在 `_normalize_chat_plan()`（`app/chat_orchestration_planning.py:382-637`）增加可选 `candidate_snapshot` / `stage_context` 参数，或新建 `_normalize_candidate_stage_plan()` 后复用 legacy normalization。规则如下：

- 顶层和每个 task 都要求 `stage == 2`。
- `depends_on == snapshot.snapshot_id`。
- `candidate_snapshot_ref` 必须由运行时注入并与冻结 ref 相同；不能信任模型输出的路径。
- `analysis_topk` 上限取 execution profile 值，实际数为 `min(profile.analysis_topk, snapshot.coverage.returned)`。
- scope hash 在 runtime 注入 stage/ref/bound subjects 后再计算。
- planner 输出省略 stage 字段时，新路由不得降级为 legacy task；由 normalizer 注入权威字段或拒绝。
- follow-up assignment builder（`app/agent_orchestrator.py:_build_chat_followup_assignments()`）必须从来源 assignment 复制依赖和绑定，并再次校验；gap 补研不得扩大范围。

当前 D1 的 `subject_scope` 枚举没有字符串值 `symbols`。为避免两个 lane 各自解释，本文建议 canonical 形态为：

- asset：`subject_type="asset"`、`subject_scope="candidate_ref"`、`candidate_snapshot_ref`、`analysis_topk`；runtime binder 再产生 `bound_symbols`。
- sector：`subject_type="sector"`、`subject_scope="group"`、`candidate_snapshot_ref`、`group_keys`；runtime binder 产生该组内 `bound_symbols`。

若团队决定让 StagePlan 显式持久化 `symbols`，它只能由 binder 从 snapshot 产生，不能直接接受 planner 的 raw `symbols`，且必须纳入 scope hash。不要把未校验 `symbols` 补进当前 D1 optional field 列表。

### 2.3 assignment-local 绑定

建议在 `app/agent_orchestrator.py` 增加纯函数：

```text
resolve_assignment_subjects(assignment, snapshot) -> BoundSubjects
BoundSubjects = {symbols: [...], group_keys: [...], snapshot_id, snapshot_ref}
```

asset 规则：

1. 保持 snapshot candidates 原始排序。
2. 取前 `min(analysis_topk, returned)` 个唯一 `subject_key`。
3. 标准化代码格式后仍须逐个验证属于 snapshot；不允许添加外层 `symbols`、历史 symbols 或从 objective 再抽取新标的。
4. TopK 作为一份 batch assignment 交给 child，不按每只股票扩成 N 个 child。

sector 规则：

1. `group_keys` 必须来自 snapshot 冻结的确定性分组字段。
2. 每个 group 的 symbols 必须是该 snapshot candidates 的子集。
3. 当前 C2 不提供 group metadata；在共享 schema/数据适配未补齐前返回 `sector_group_binding_unavailable`，禁止 LLM 生成 group_keys。

调用点修改：

- `run_bounded_child()` 在 `app/agent_orchestrator.py:2176-2188` 调 binder，并把 `bound.symbols` 传给 `_run_orchestrated_child()`，不再传闭包外层 `symbols`。
- `_run_orchestrated_child()` 在 `:538-652` 只接收绑定结果；child prompt 明示 snapshot id、候选边界和“不得研究候选外标的”。
- `_run_report_harness()` 及 final synthesis 同样只能收到 candidate-bound symbols/摘要；完整候选证据通过只读 artifact/ref 获取。
- `app/agent_orchestrator.py:_fallback_single_after_planner_failure()` 当前会用原 prompt + 全局 symbols（调用点 `:2110-2131`）；screen route 下必须禁用该分支。允许的 fallback 只有 deterministic candidate-bound single，或带 snapshot ref 的 typed partial。

### 2.4 chat artifact 与引用

`ChatTraceWriter.run_root` 是 `<ARTIFACTS_ROOT>/<user>/chat/<job>/`（`app/chat_trace.py:47-60,150-151`），并已有安全的 run-relative file resolver（`:403-416`）。建议快照：

- 文件：`derived/orchestration/candidate_snapshot.json`
- ref：`chat:<job_id>:derived/orchestration/candidate_snapshot.json`
- trace event：`kind=candidate_snapshot_frozen`，仅记录 `snapshot_id/ref/sha256/as_of/coverage`，不把完整 candidates 写进 trace JSONL。

跨轮续聊时先用旧 job/trace ref 安全解析并校验 SHA-256；不得把旧文件复制后改写。新轮 routing decision 可以继续引用旧快照。

### 2.5 GuideSnapshot（C3a）顺序

非 screen route：保持当前 `app/agent_orchestrator.py:2080-2098` 的 hook 位置、参数和 observation-only 语义。

`screen_then_analyze`：

```text
freeze CandidateSnapshot
  -> resolve candidate-bound asset/group view
  -> observe_guide_snapshots(bound subjects)
  -> build/normalize StagePlanV1
  -> dispatch stage-2 children
```

C3a 失败继续保持 observation-only，不得改变候选集合；但未来真正启用 C3b assignment view 时，必须在每个 assignment dispatch 前完成 guide view。任何 guide 补全都不能扩大 snapshot 边界。

### 2.6 会话续聊与“不重筛”

现有 `_resolve_session_mode()`（`app/chat.py:1684-1773`）只继承 AdaptiveResearchDecision，并且 `_is_continue_message()` 主要识别“继续/接着”等词；“把刚才前三只深入分析”不一定进入该分支。D3 应增加独立 routing continuation 解析：

1. 新增 `_routing_decision_from_payload()` 与 `_load_previous_routing_decision()`，查找顺序沿用 `:1643-1681`：latest job → status payload → SessionStore assistant record → log fallback。
2. routing decision 持久化在现有 `orchestration` JSON 内，例如 `orchestration.routing_decision` 和 `orchestration.candidate_snapshot_ref`。`SessionStore.append_message()` 已接受任意 orchestration dict（`app/session_store.py:110-137`），因此首版不需要 DB schema，也不需要修改 AdaptiveResearchDecision。
3. 在 `_resolve_session_mode()` 内、调用 `retarget_research_decision()`（当前 `:1766`）之前执行 routing truth-table；函数返回值应增加独立 routing result，或改为明确的 session resolution 对象。
4. `start_chat_job` 的调用点（`app/chat.py:1979-2031`）把 routing result 传入 job context；终态 orchestration summary 再由现有 `_persist_assistant_if_needed(..., orchestration=...)`（`:2488-2496`）持久化。

truth-table：

| 新消息 | 快照行为 | 阶段二行为 |
|---|---|---|
| “把刚才前三只深入分析”/“分析上述前 3” | 复用上一轮 snapshot，不调 C1/C2 | `analysis_topk=3`，重新生成 candidate-bound StagePlan。 |
| “继续”/“接着分析” | 复用 snapshot | 继承上一轮 TopK/subject scope，仅补未完成 gap。 |
| “再看另一只 XX” | 不重筛 | 单标的 retarget；只有 XX 属于旧 snapshot 才允许 candidate-bound 分析，否则明确要求新问题/新筛选。 |
| “重新筛一下” | 丢弃旧引用，重新 C1/C2 | 新 snapshot 冻结后再计划。 |
| “再加一个条件……” | 条件改变，必须重筛 | 新 snapshot；旧 snapshot 只保留审计。 |
| “分析前 K” 且 K>N | 不重筛 | 只分析 N 个并明确披露不足 K。 |

分类必须使用用户原始 `stored_message`，不能使用注入 automation context 后的 `prompt_message`。旧 snapshot 不存在、hash 不匹配、路径越界或 schema 失败时返回 typed `candidate_snapshot_unavailable`，不能静默重筛。

### 2.7 D3 测试清单

- `_normalize_chat_plan` 保留并校验 D1 fields；错误 snapshot id/ref/stage 被拒绝。
- 两个 assignment 绑定不同 TopK/group 时，两个 child 收到各自 symbols，均不收到原全局 symbols。
- planner raw symbols 含快照外标的时被覆盖/拒绝，child 调用参数和 prompt 都不泄漏。
- TopK 去重、顺序、K>N、空 snapshot 行为固定。
- sector 缺确定性 group metadata 时 typed unsupported，planner 不执行。
- planner failure 不调用现有 full-prompt single fallback。
- follow-up/retry 保留 snapshot ref、depends_on、bound subjects。
- C3a 对 screen route 严格发生在 freeze 后、planner 前，并只收到 bound subjects；非 screen hook 顺序不变。
- “把刚才前三只深入分析”读取上一轮 snapshot，断言 C2 POST 次数为 0、TopK 为 3。
- “重新筛一下”与“追加条件”断言 C2 POST 次数为 1 且产生新 snapshot id。
- previous ref 缺失/hash 错误/跨 user 路径返回 typed unavailable，不自动重筛。
- 现有 comprehensive、single asset、portfolio、explicit subagent、planner fallback 测试在 flags false 时输出不变。

## 3. 共享依赖与合并门

### 3.1 当前 D1 worktree 状态

相对 `c39e811`，当前并行 worktree 已有：

- `app/assignment_contract.py`：可选 `stage/depends_on/subject_type/subject_scope/analysis_topk/candidate_snapshot_ref/group_keys`，legacy assignment 不补默认键。
- `app/candidate_snapshot.py`：frozen Pydantic schema 与 canonical JSON codec。
- `app/automation_orchestrator_contracts.py`、`app/chat_orchestration_planning.py`：normalizer 投影 stage fields。
- `app/orchestration_core.py`：scope hash 纳入 stage fields。
- 对应 `test_assignment_stage_contract.py`、`test_candidate_snapshot.py`。

这意味着本文不再按“D1 未落地”设计替代 schema；D2/D3 以这些文件合并后的接口为准。但以下项目是合并门：

1. 修正 CandidateSnapshot coverage 与 C2 receipt 的 bool/int/returned/truncated_count 对齐。
2. 明确 sector group metadata 放在 candidate 还是 snapshot root；没有确定性来源时保持 unsupported。
3. 定义 `candidate_snapshot_ref` 的 locator 格式和安全 resolver，不能只校验非空字符串。
4. 增加 StagePlanV1 的跨字段 validator；当前 AssignmentStageContract 只有单字段级验证。
5. 明确 asset canonical scope 为 `candidate_ref`，runtime symbols 由 binder 生成。
6. D1 测试合并通过后，D2/D3 再 rebase/消费；两条 lane 不各自改 shared contract。

### 3.2 共享模块建议

- `app/assignment_contract.py`：AssignmentStageContract；由共享 owner 维护。
- `app/candidate_snapshot.py`：CandidateSnapshot、receipt builder、serialize/deserialize；由共享 owner 维护。
- 新建 `app/stage_plan.py`：StagePlanV1、barrier validator、candidate binder 的无副作用部分。
- 新建 `app/screen_execution.py`：唯一 C2 async POST adapter 和 typed errors。
- `app/config.py`：三项 flags；一次合并，D2/D3 只引用。

共享 helper 必须允许注入 fake client/clock/id generator，避免测试依赖真实 fin-data、当前时间或随机值。

## 4. 风险与零变化边界

1. **legacy 路由污染**：`resolve_execution_profile()` 的字段虽然已经持久化，但文件注释明确 later flags 前 runtime 忽略（`app/execution_profile.py:1-4`）。所有新分支必须同时要求 authoritative routing + flags；不能仅凭 prompt 含“筛选”切换。
2. **comprehensive/asset_research 回归**：现有 chat planner、全局 symbols、single fallback 是这些路径的一部分。D3 只能在 `screen_then_analyze` 分支替换它们；普通 comprehensive、single_asset_research、portfolio_diagnosis 保持原函数参数和顺序。
3. **阶段混跑**：不能把 screen 当作一个普通 assignment 交给 `gather`。stage 1 必须先完成并持久化，stage 2 才能创建 tasks。
4. **候选越权**：planner/objective/tool 输出都不构成候选授权；唯一权威来源是 hash 校验后的 CandidateSnapshot。
5. **错误语义抹平**：myfund proxy 和 scripts_runner 的通用错误路径会丢失 422 语义。D-stage 使用专用 adapter，并在 consumer 边界透传 typed terminal。
6. **事件循环/连接池**：automation sync facade 内部建立异步执行环境；全局裸 AsyncClient 可能绑定错误 loop。使用 `LoopBoundPool`。
7. **artifact 可变/路径越界**：只接受 opaque ref，经 run-root resolver 检查；续聊必须校验 owner、schema、hash，不接收用户传入绝对路径。
8. **sector 虚构**：C2 当前没有 group metadata。缺数据时 unsupported 比模型猜行业安全。
9. **Guide 时序**：screen route 若沿用当前 C3a 位置，会用全局 symbols 选错 guide；必须按第 2.5 节后移。非 screen 不移动。
10. **pipeline 前置**：`scripts_runner.py:2146-2337` 的确定性 pipeline/judge 目前在 orchestration 前执行。若产品红线要求 screen unsupported 在任何业务 pipeline 之前终止，则需把 D2 route/compile 再前移到 `freeze_execution_package()` 后、pipeline 前；若红线只要求“不创建 planner/child AgentRunSpec”，则本规格在 `orchestrate_async()` 的插点已满足。实现前由产品/架构明确这一点，不能两条 lane 各自假设。
11. **历史契约**：不迁移/重写历史任务、旧 session、旧 run manifest；新字段全部 additive，reader 对无字段记录继续走 legacy。
12. **本阶段明确禁止**：不新增写数据库行为，不由 agent tool 执行筛选，不在失败时调用模型补条件，不自动重试/重筛，不按候选数量无限 fan-out。

## 5. 并行实施文件域划分

### Shared prerequisite（先合并或由单一 owner 串行维护）

- `app/assignment_contract.py`
- `app/candidate_snapshot.py`
- `app/stage_plan.py`（新）
- `app/screen_execution.py`（新）
- `app/config.py`
- 对应 shared contract/client tests

### D2 lane（automation）

主文件：

- `app/automation_orchestrator.py`
- `app/tests/test_automation_orchestrator.py`（或独立 `test_automation_stage_barrier.py`）

次要、D2 独占 consumer seam：

- `app/scripts_runner.py`
- `app/tests/test_scripts_runner.py`

### D3 lane（chat）

- `app/agent_orchestrator.py`
- `app/chat_orchestration_planning.py`
- `app/chat.py`
- chat orchestration、continuation、trace 对应 tests

### 文件域结论

D2 与 D3 的业务实现文件域**无直接重叠**：D2 以 `automation_orchestrator.py` 为主，D3 以 `agent_orchestrator.py + chat_orchestration_planning.py + chat.py` 为主。两条 lane 只共同依赖 Shared prerequisite；这些共享文件必须指定单一 owner、先合并或串行改动，禁止并行双写。`scripts_runner.py` 的 typed terminal 透传只归 D2，不与 D3 冲突。

## 6. 完成判据

D2/D3 各自完成不以“测试通过”单点判断，而须同时满足：

1. flags false 的 legacy 行为与基线等价。
2. screen route 的 C1/C2 发生在任何 stage-2 planner/child 之前。
3. CandidateSnapshot 已原子落盘、可校验、可在续聊中只读复用。
4. 每个 stage-2 assignment 的 depends_on/ref/subjects 都通过代码验证。
5. 所有 failure/empty/partial 路径保留 typed semantics，且不会回退到原始全市场 prompt。
6. C3a 在 screen route 的候选冻结后、stage-2 plan 前观察；非 screen 路径不变。
7. comprehensive、single asset、portfolio、automation legacy 回归套件全部通过。

## 7. Shared 实施补记 v0.2（2026-09-08）

### 7.1 Coverage 契约

`CandidateSnapshot` 保持预发布的 `schema_version=1`，并在生产落盘前原位修正
coverage，固定为
`scanned:int`、`matched:int`、`truncated:bool`、
`truncated_count:int`、`per_predicate:list`，与 C2 的截断语义一致。
C2 的 `returned` 仍由 screen client 校验，但不重复冻结进 snapshot coverage；
snapshot 的返回数量由 `len(candidates)` 唯一表达。此前 v1 的
`truncated:int` 形态没有生产实例，因此不提供兼容读取或迁移层；旧形态 artifact
即使同为 schema v1，也会因字段类型/缺失 `truncated_count` 被 reader 判为不可用。

### 7.2 Sector group_keys 的确定性来源

侦察确认 `core_instruments` 本表没有行业列；fin-data 内部通过
`core_instrument_industry_map` + `core_industry_classification` 维护当前申万 L1
映射，并已有只读接口
`GET /api/v1/tushare/index/member/sw?is_new=Y&limit=10000`，返回
`ts_code/l1_code/l1_name`。Shared 的 `resolve_sector_groups()` 一次拉取当前成分，
再由纯函数 `aggregate_sector_groups()` 将候选 symbols 完整映射为稳定排序的
`group_keys`、各组 symbols 和 count。任一候选缺失映射或存在多个 L1 归属时，
抛出 `SectorGroupMappingError(code=sector_group_binding_unavailable)`，不得丢弃
候选或让模型猜行业。

myfund `asset_registry` 仅负责资产类型/代码识别，不含行业归属；watchlist group
由 `(user_id, symbol)` 唯一约束提供用户域内的一对一自定义分组，可用于已经绑定
owner 的 watchlist universe，但只覆盖该用户自选标的，不能作为全市场行业真值。
D2/D3 接入行业 sector stage-2 时必须先成功调用上述 helper；接入自定义 group 时
必须同时校验 user 与 watchlist universe。在映射不可用的灰度环境中仅启用 asset
两阶段，并返回 typed unsupported。C2 receipt 仍保持 symbol-level，Shared 不要求
修改 fin-data。

### 7.3 Shared client、flags 与 artifact

- `app/screen_client.py` 直连 `{FIN_DATA_BASE_URL}/api/v1/screen/execute`，提供
  async/sync POST 封装；连接失败、非 2xx、2xx 非法回执分别为独立 typed
  exception。默认 HTTP 上限 120 秒，consumer 应传入不超过 run 剩余预算的值。
- `MYFUND_SCREEN_BARRIER_ENABLED` 与
  `MYFUND_SCREEN_CHAT_BINDING_ENABLED` 均按 myfund 既有 env bool 规则读取，默认
  false。本阶段不把它们接入 D2/D3 runtime。
- automation 与 chat 都以各自既有 run root 为基准，快照统一位于
  `derived/orchestration/candidate_snapshot.json`。`write_snapshot()` 使用同目录
  临时文件、`fsync`、`os.replace` 原子写入；`read_snapshot()` 对缺失、损坏或
  schema 不匹配返回 `None`，不抛异常。
