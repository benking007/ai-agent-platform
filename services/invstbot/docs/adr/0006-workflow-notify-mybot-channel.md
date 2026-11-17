# ADR-0006：工作流通知渠道增加 mybot

- 状态：采纳
- 日期：2026-10-28
- 关联：到价提醒编译工作流；`contracts/workflow-node-contract.json` 的 `notify_channels`

## 背景

到价提醒要在命中后把短摘要送进创建它的 bot 会话。契约里的通知渠道只有 wechat / feishu / dingtalk / email / qq，没有 bot。任务 153 的 `notify_channel` 为空，提醒可能发不出去。把摘要再送进 ExpertCall 会把一次命中变成另一次专家调用。

## 决策

`notify_channels` 增加 `mybot`。渠道 `mybot` 不写入 `notification_channel`，也不走 IM 适配器。

命中后向任务 `bot_id` 插入一条已完成的 `mybot_run`：`origin=workflow_notify`，`answer` 为摘要，`user_message` 为空。不调用 ExpertCall，不执行 `execute_mybot_run`。

未挂靠 `bot_id` 时通知节点失败并写明原因，不静默跳过。编译到价提醒时默认渠道就是 `mybot`；用户点名的外部渠道未启用时拒绝创建。

本决策不改变 `trigger_run` / `notify_only` 的含义，也不把深度走势分析改成 watch。

## 备选方案

- 复用 `create_bot_schedule` 的到点唤醒：每次唤醒都跑模型，未命中也会烧一次调用。不选。
- 命中后再 ExpertCall：和「提醒」语义相反，而且会冒充研报。不选。

## 后果

- 正面：bot 会话能看到到价摘要；侧栏终态事件仍走现有 `run_finished`。
- 负面：画布通知下拉要单独列出「当前 bot」，设置页不因此多一个 IM 渠道。
- 兼容：旧图没有 `mybot`，行为不变。`coerce_notify_channel` 接受 `mybot`。

## 验收

- `tests/test_price_alert_compile.py`：伦敦金 `not_between` 4000/4200 展示图可 `lower_graph`；`mybot` 投递不调用 `send_notification`。
- `tests/test_workflow_contract_parity.py` 与 `node scripts/sync-workflow-contract.mjs --check`。

## 回退

从 `notify_channels` 去掉 `mybot`，重新生成前端副本。已保存的 `channel=mybot` 任务在回退后会被当成空渠道跳过，需要改渠道或停用。
