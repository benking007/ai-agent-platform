# Creator 质量指标口径

Creator 每个逻辑请求写一行 `observability/creator_quality.jsonl`。构建事件沿用计费调用的
`request_ref`（`build:<task_id>:<build_started_at>:prompt`），因此可与
`user_point_transaction.ref_id` 对照；事件只含标识、计数和布尔结果，不保存用户提示词或
LLM 原文。

看板的“近 7 日”指 Asia/Shanghai 时区内包含今天在内的 7 个自然日，并固定返回 7 个逐日
桶。任务类别筛选同时作用于 Creator 指标，成员接口只聚合当前用户事件。

- LLM 输出格式失败率 = TaskDraft JSON 解析失败的 LLM 输出数 / 非空 LLM 输出数。一次请求
  若首轮失败、修复轮成功，分子为 1、分母为 2。
- Fallback 命中率 = 采用确定性 fallback 的 Creator 请求数 / Creator 请求数。
- 万金油维度率 = 必答问题命中受控万金油模板的成稿数 / 有 TaskDraft 成稿数。
- 平均必答问题数 = 有 TaskDraft 成稿的必答问题总数 / 成稿数。

汇总及最近 20 条可追溯事件由自动化统计接口的 `creator_quality_7d` 字段返回；原始 JSONL
是审计落点。写指标失败只记日志，不影响建任务主流程。
