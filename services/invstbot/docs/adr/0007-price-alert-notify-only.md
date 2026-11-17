# ADR-0007：纯到价提醒编译为 notify_only，并在 ExpertCall 之前本地编译

- 状态：采纳（历史）
- 日期：2026-10-28
- 关联：ADR-0006；到价提醒 P1；真机「盯伦敦金低于4000高于4200提醒我」「茅台跌破1300提醒我」误入 ExpertCall
- 注（2026-11）：专家链 / `MYBOT_DECISION_ROUTING` / `CUTOVER` / ExpertCall 运行时已下线；下文保留决策当时语境。现网到价写入走 `mybot_task_gate` 用户确认，不经决策路由。

## 背景

P0 已能把到价原话编成展示图，并由 `lower_graph` 收成 `metals_snapshot` / `tech_snapshot` + `watch`。触发节点当时固定 `action=trigger_run`，命中仍跑极短 Harness。

2026-10-28 牛马 bot 上，上述两句没有调用 `create_bot_price_alert`：一句因点数不足停在 ExpertCall，一句落成专家研报卡和「不自动执行」的提示词提案。关键词表里的「提醒 / 盯着」仍会把到价句标成专家。`MYBOT_DECISION_ROUTING` / `CUTOVER` 不该为此改默认值。

task 153 是半小时 cron 的提示词壳，没有 workflow 图。

## 决策

展示触发节点 `data.action` 可选，取 `trigger_run` 或 `notify_only`。省略时 `lower_graph` 仍写成 `trigger_run`。保存的 definition 仍是展示图，不把运行图写回。

纯提醒（没有「写几句 / 研报 / 走势」）编译为 `notify_only`，命中只发结构化提醒，不调模型。双向纯提醒拆成 lt / gt 两条链，汇入同一提示词。`lower_graph` 本来允许多链；命中文案用现成的「小于 / 大于」，方向读得出来。用户要短文时仍用一条 `not_between` 加 `trigger_run`。

`execute_mybot_run` 在调度唤醒之外、进入决策路由和 `create_expert_call` 之前，对能本地处理的到价句调用与 bot 工具相同的 `create_bot_price_alert`。这不是路由开关的改动：关键词分类保持原样。没有到价阈值的深度走势分析仍走原来的分流。点数不足时不应先打开 ExpertCall。

已有 `POST /api/automations/{id}/watch/test` 接到 bot：`POST /api/mybots/{bot_id}/schedules/{task_id}/watch-test`。创建结果带这条路径。`POST /api/mybots/{bot_id}/price-alerts/preview` 只预览、不落库。

类 153 的半小时提示词盯盘，以及能映射的 W3/W1/W2 条件提醒：`GET /api/mybots/{bot_id}/price-alert-migrations` 只检测。`POST .../price-alert-migrations/{task_id}` 在 `confirm=true` 时新建工作流并停用原任务。未确认不改生产任务，也不做批量迁移。提案落库时，带 `bot_id` 且能编译的条件提案直接建成工作流，不再落待批准提示词壳。

## 备选方案

- 改 `MYBOT_DECISION_ROUTING` / `CUTOVER` 默认，或从关键词表删掉「提醒」：会把喝水、定时等句子一并改道。不选。
- 双向继续用一条 `not_between` 再改通知文案：`format_watch_message` 的数值分支没有 `not_between`，命中会在取操作符时失败。拆链复用已有「小于 / 大于」文案。不选单链 notify_only。
- 手写运行图存进 definition：违反「展示图必须能被 `lower_graph` 接受」。不选。

## 后果

- 正面：纯提醒不烧模型；到价句在点数检查之前就建成 watch；类 153 有检测和一键替换。
- 负面：双向纯提醒每次轮询两条 watch。触发节点多一个可选字段，旧图不写 `action` 时行为不变。
- 兼容：深度分析、喝水提醒、定时唤醒仍走原路径。bot 通知投递仍不调用 ExpertCall（ADR-0006）。

## 验收

- `tests/test_price_alert_compile.py`：伦敦金 notify_only 双链可 `lower_graph`；茅台 `last` `lt`；要短文时仍是 `not_between` + `trigger_run`。
- `tests/test_mybot_expert_gate.py`：两句真机样例以及「帮我盯着贵州茅台，跌破1300提醒我」不调用 `create_expert_call`，且在路由记录之前返回。
- `tests/test_workflow_contract_parity.py` 与 `node scripts/sync-workflow-contract.mjs --check`。

## 回退

从触发 schema 去掉 `action`，`lower_graph` 恢复固定 `trigger_run`，并删掉 `execute_mybot_run` 里的到价短路。已保存的 `notify_only` 展示图在回退后无法通过契约校验，需要改回 `trigger_run` 或停用。已迁移的新工作流可单独停用，原提示词任务处于 paused。
