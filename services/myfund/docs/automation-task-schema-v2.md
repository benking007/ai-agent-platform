# Automation task.json schema v2

运行时事实源仍是 `data/tasks/<id>/task.json`。`task_type` 只用于 API 白名单和分类展示；执行器直接读取 `pipeline`、`judge`、`needs_harness`、`harness_role`、`params` 与 `notify`，不再按类型推导执行分支。

```json
{
  "schema_version": 2,
  "name": "价格条件监控",
  "task_type": "W3_CONDITION",
  "pipeline": ["fetch_quote.py", "compute_threshold.py"],
  "judge": null,
  "needs_harness": false,
  "harness_role": "executor",
  "retry": 1,
  "params": {
    "symbol": "600519.SH",
    "operator": "below",
    "threshold": 1200
  },
  "notify": {"enabled": true, "channel": "wechat"},
  "classification": {"type": "W3_CONDITION", "display_name": "条件触发"},
  "script_sources": {
    "fetch_quote.py": "templates/task_scripts/fetch_quote.py",
    "compute_threshold.py": "templates/task_scripts/compute_threshold.py"
  }
}
```

兼容映射：v1 的 `timeout_sec`、`max_iter`、顶层 `emit`、`on_no_trigger` 会被读取器明确忽略；`timeout_sec` 不会覆盖全局 600 秒墙钟，`max_iter`/`emit` 不会压缩全局 100 轮。`judge` 是 Agent 前的确定性 stage：可指向显式脚本（v2 脚本输出 `continue/reason/evidence`），旧包写了不存在的 `judge.py` 时兼容读取前序 pipeline 的 `hit/detail`，并转换为统一结构。`continue=false` 直接 silent，不调用 Agent、不通知。缺少 `notify.enabled` 时默认 `true`。`needs_harness=false` 仅作存量元数据，命中后仍会调用统一 Task Agent。

每次运行的数据契约为 `data/workspaces/<user>/automation/<task_id>/<run_id>/manifest.json`，阶段数据分别登记到 `inputs/`、`derived/`，最终报告固定写入 `final/report.md`。旧 `.last_output.json` 仍会被复制到本次运行的 `inputs/` 并登记到 manifest。

## 成稿图表输出规范

报告正文允许使用 `chart` JSON 围栏表达 `line`、`bar`、`pie`、`candlestick` 四类图表；字段、格式示例及校验/降级行为见[成稿输出契约](artifact-output-contract.md)。所有数值必须来自材料；数据不足或不确定就不出图，单篇建议 0–3 张，不得用图表替代结论文字。HTML 输出也允许独立成行的 chart 块，后端转换并内联本地运行时；模型不得输出图表脚本或引用外部资源。
