# Run 934 父代理补充修复与验证

## 定位

依据原始 `data/workspaces/15/automation/76/934/manifest.json`、
`derived/orchestration/round_01_gate.json`、`derived/orchestration/finalization.json`，
将实际配置、逐阶段 usage 和六条 blocking gaps 提取到
`app/tests/fixtures/parent_supplement_run_934.json`。未修改原运行产物。

旧逻辑命中 `input_limit < 20_000 or output_limit < 1024` 中的 output 分支，
即新增诊断名 `insufficient_regular_budget`，发生在 reserve/invoke 之前。

| 补充入口的量 | 按实际 usage 复算 |
| --- | ---: |
| regular input 上限 | 400,000 − 60,000 − 20,000 = 320,000 |
| plan 计费 input（50% 缓存折扣） | 2,288 − 256 × 50% = 2,160 |
| 两子代理计费 input | 387,261 − 308,864 × 50% = 232,829 |
| input allowance | 320,000 − 2,160 − 232,829 = **85,011** |
| regular output 上限 | 24,000 − 6,144 − 4,096 = 13,760 |
| plan + 两子代理 output | 662 + 6,549 + 6,549 = **13,760** |
| output allowance / limit | **0** |
| gate 时距 deadline | 12:57:35 − 12:45:01 = 754 秒 |
| 旧补充 seconds 上限 | min(45, 754 − 90) = 45 秒 |
| blocking / partial | 6 / 2 |

原 finalization 没有 parent_supplement usage stage，且整个补充对象是初始值，
与预算门槛处返回吻合。顶层 read_run_file 来自 harness 工具合并，不能证明补充执行。

另一个独立缺陷：runtime 原先不为 read_run_file/read_child_result 写补充 observation
evidence，即使补充成功复用文件，也可能没有可核验路径和保底小节。此次一并修复。

## 修复与阈值

- 编排初始化时从 regular 层预留 30,000 input / 4,096 output，所有
  plan/child/verdict 工作结算后释放给补充步骤。只有 regular 初始容量达到
  60,000 / 8,192 才预留，给规划和子代理至少留下同量 input 和 4,096 output。
  不从 final/fallback 层借用，也不追溯回收已经消耗的 token。
- 在 run 934 的计划 usage 下，新子代理 output 上限各为 **4,501**，即使两者
  全部耗尽，补充仍有 **4,096**。这是新的配额执行情景，不伪称历史 run 已重新执行。
- 补充仍要求至少 20,000 input / 1,024 output，单次最多 80,000 / 4,096，
  最多四次模型迭代；最低额度给工具 schema、上下文和结构化响应留空间。
  runtime 继续按请求实际大小检查预算，并保留调用失败前已获得的证据。
- 时间预留使用 `min(config.final_reserve_sec, remaining / 2)`，最低留 5 秒给报告。
  补充最多 45 秒、最少 5 秒。剩余 60 秒且默认 final reserve 90 秒时，
  补充最多 30 秒，成稿仍留 30 秒。
- 所有提前返回和结束分支都有 skip_reason/diagnostic；完成时 skip_reason 为 null。
  diagnostic 包括预算快照、allowance、input/output limit、seconds、blocking 和工具数、
  是否 invoke、answer/error 标志、提议/核验/拒绝 facts 数、证据数和小节状态。
- prompt 带入实际 gaps 和 parent/child 已落盘证据文件目录，要求先读已有文件，
  再逐维度调用行情/新闻/数据工具，明确 D 的实际利率/美元指数/金银比，以及 L 的
  产品报价/价差费率/交易规则。核验失败仍保留待核验证据，原缺口不因此消失。
- finalization 全量透传 parent_supplement；harness 工具单列 report_tools，
  supplement_tools 仅来自真正的补充步骤。

## 验证

在 myfund 目录执行：

```sh
DB_ENGINE=sqlite ./run_tests.sh app/tests/test_automation_parent_supplement.py app/tests/test_automation_orchestrator.py tests/test_agent_runtime.py app/tests/test_orchestrator_run_isolate.py
```

最终输出：

```text
OK:   app.tests.test_automation_parent_supplement  11s
OK:   app.tests.test_automation_orchestrator  7s
OK:   tests.test_agent_runtime  6s
OK:   app.tests.test_orchestrator_run_isolate  3s
----
modules: 4, failed: 0, elapsed: 27s
```

补充测试模块共 20 个测试。关键新增/调整用例：

- `test_run_934_replay_locates_output_exhaustion_and_protects_recovery`
- `test_every_early_return_has_reason_and_quantities`
- `test_terminal_response_diagnostics`
- `test_default_time_reserve_allows_sixty_seconds_remaining`
- `test_regular_thirty_thousand_with_production_tools_executes`
- `test_real_read_run_file_is_persisted_and_verified`
- `test_reuses_file_then_calls_market_handler_and_keeps_both_sources`
- `test_wait_for_timeout_keeps_observed_evidence`
- `test_task_cancellation_returns_already_observed_evidence`
- `test_timeout_cancel_and_exception_after_tools_keep_evidence`
- `test_unverified_parent_claim_keeps_gaps_and_raw_evidence`
- `test_harness_tools_are_not_parent_supplement_tools`
- `test_parent_supplements_two_partial_children_with_one_orchestration_round`

最后一个集成用例让两名 partial 子代理耗尽自身 output 配额，再由父代理通过真实
read_run_file handler 读取实际测试文件，核验 facts，生成 section 并写入最终报告。
测试断言编排恰为一轮、两子代理、budget 未超额，以及落盘 parent_supplement 与
补充返回对象完全相等（包括嵌套的未知扩展字段）。

行情链路测试运行真实 registry、参数校验、web_quote handler、文件 reader、工具循环、
落盘和 facts gate，仅模拟 LLM 与远端行情响应；没有宣称完成真实模型线上重跑。
异常测试覆盖真正的 wait_for 超时、Task.cancel，以及取得证据后的 provider 异常。

```sh
.venv/bin/ruff check app/automation_parent_supplement.py app/tests/test_automation_parent_supplement.py
.venv/bin/ruff format --check app/automation_parent_supplement.py app/tests/test_automation_parent_supplement.py
```

输出 `All checks passed!` / `2 files already formatted`。
对三个已有大型文件也执行了 Ruff 检查；它们分别存在 14、88、3 个基线告警及既有
格式差异。与修改前备份比较，此次没有新增 lint 告警，未批量格式化并行工作。

## 父代理后续

在正常发布窗口加载改动后新建 task 76 的验证 run；检查 parent_supplement.diagnostic
的 invoked、output allowance，以及 evidence/section 和最终报告；确认线上模型确实针对
D/L 选取所需工具。已结束的 run 934 保持原样，旧 run 耗尽的 output 不能凭空恢复。
本次没有重启服务、commit/push，也没有修改前端、fin-data 或约定排除的因子文件。
