# 普通对话主/子代理升级：M0/M1 合同

## M0 共享边界

`app/orchestration_core.py` 是不执行 I/O 的共享合同层。Chat 与 Automation
继续拥有各自的路由、workspace、工具策略和运行时适配器。

- `PlannerRequest` / `PlannerPlan`：原始问题、必答维度、child/并行上限和总预算。
- `AssignmentContract` / `ToolScopeRequest` / `ToolScopeResult`：子任务公开名、目标、
  gap、允许/拒绝工具和独立预算；工具收缩结果必须是 allowlist，不接受子代理扩权。
- `ChildResultContract`：`success` 是完整终态；`partial` 是有可用材料但仍有缺口的
  终态；`failed|timeout|cancelled` 也是必须 settle 的终态，不能让 parent 无限等待。
- `GateVerdictContract`：只接受结构化 facts/claims，coverage 由确定性函数计算；
  未覆盖维度、冲突和违规项直接进入 gap，不信任模型自行宣称 complete。
- `HarnessWriterContract`：只给 gate 已接受材料、证据字典和只读工具；输出只允许最终
  正文。`report_body_contains_internal_reference` 阻止 child id、`derived/`、
  `evidence_path`、`result.json` 等审计路径泄漏给读者。
- `UsageAccumulator` / `TokenBudget` / `BudgetEnvelope`：统一 reported、cached、
  billable token 与 final reserve 语义。

为 M2 预留的普通对话默认预算是 child 2、硬上限 3、并行 2、单 child 软 120 秒/
硬 150 秒；这些值只存在于 `allocate_child_budget` 合同，本阶段没有接入现有路由。
当前 Chat 对外 600 秒主墙钟加 300 秒收尾窗口不变。

## M1 影子判定

`evaluate_research_mode(request_text, symbols, context)` 返回
`(recommended_mode, score, reasons)`：

- 全面/深度 `+2`
- 至少两个标的 `+2`
- 多源/交叉核验 `+2`
- 比较/产业链 `+1`
- 长报告 `+1`
- 分数至少 3 才建议 `orchestrated`

明确快查和明确单一来源请求有 precision 优先的硬护栏，即使原始加分达到阈值也保持
`single`。旧 `should_deep_research` 和显式 `single|deep_research` 仍唯一决定
`effective_mode`。

每个 chat job 会写一条无 `text` 的隐藏 audit event：

```json
{
  "kind": "research_shadow",
  "research_shadow": {
    "recommended_mode": "single",
    "score": 2,
    "reasons": ["depth_intent:+2", "threshold:2/3:single"],
    "effective_mode": "deep_research"
  }
}
```

它不会进入 `status.events` 的可见 trace；运行中和终态状态响应只在顶层附加
`research_shadow`。无需新增 RDS 表或字段。

### 标注语料基线

`tests/fixtures/research_mode_shadow_corpus.jsonl` 是从 2026-09-04 查询到的最近
生产 `chat_job.prompt` 中抽取并去除会话附加上下文后的匿名化人工标注快照。
`scripts/evaluate_research_shadow.py` 只读该 JSONL，不连接数据库、不启动 Agent。

当前 32 条（single 20、orchestrated 12；其中快查 13 条）的结果：

| actual \\ predicted | single | orchestrated |
|---|---:|---:|
| single | 20 | 0 |
| orchestrated | 0 | 12 |

orchestrated precision 100%，快查误升级率 0%，深度集合识别率 100%；5 条报告请求中
建议 single 1 条、orchestrated 4 条。可复跑命令：

```bash
.venv/bin/python scripts/evaluate_research_shadow.py --format markdown --fail-on-quick-upgrade
```

## child_complete 效果卡片事件

事件 schema 定稿如下：

```json
{
  "kind": "child_complete",
  "schema_version": 1,
  "card_type": "research_child_result",
  "child_label": "资金与交易结构",
  "objective_summary": "完成资金与交易结构分项研究",
  "key_findings": [
    "主力净流入 1.2 亿元",
    "成交额 30 亿元",
    "换手率 2.1%"
  ],
  "confidence": "high",
  "status": "success",
  "duration_ms": 1250,
  "tool_calls": ["moneyflow", "quote_a_realtime"],
  "token_usage": {
    "input_tokens": 100,
    "output_tokens": 20,
    "cached_input_tokens": 0
  },
  "evidence_note": "数字来自两个只读数据工具。"
}
```

约束：

- `child_label` 只能是公开分项名，构造器会剔除 `child_02` 一类内部编号。
- `key_findings` 目标为 3–5 条，优先数字事实；材料不足时允许少于 3 条并通过
  `partial|timeout` 与 `evidence_note` 如实说明，禁止为凑数编造。
- `status` 仅为 `success|partial|timeout`；失败但有材料映射为 `partial`，无材料时
  仍用 `partial` 并在 evidence note 说明。
- 原型发出端位于 `agent_orchestrator.run_deep_research` 的每个 child settle 点，只有
  内部 context 明确设置 `_child_complete_events_enabled=True` 才发出，默认关闭。

## M2 前端兼容与组件落点

现有 `apps/myfund-web/src/lib/todoPlan.js` 只消费 `todo` / `todo_step`，无需改变。
现有 `traceEvents.js` 会把未知 kind 降级为 reason，`liveEvents.pickEventFields` 又会
丢弃卡片扩展字段，因此 M2 开启开关前需要：

1. 在 `liveEvents.pickEventFields` 保留 `child_complete` 的上述字段。
2. 在 `traceEvents.js` 增加 `extractChildCompleteCards(events)`，并从普通
   `classifyEvents` 中排除 `child_complete`，避免同一事件同时显示成推理行。
3. 在 `components/ChatStream.jsx` 的 `AssistantTrace` 内、`TodoPlan` 下方增加
   `ChildResultCards` / `ChildResultCard`；按事件 `seq` 原位展示，live 与 history
   复用同一组件。
4. feature flag 开启后再补 i18n、窄屏布局和 success/partial/timeout 视觉状态测试。

这样 `todo/thinking/op` 协议和历史消息保持兼容，本阶段不改 UI。
