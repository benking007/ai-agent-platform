# Run 938：硬预留、fallback 补充与预算建议

## 精确定位

原始产物只读：`/root/workspace/ai-agent-platform/services/invstbot/data/workspaces/15/automation/76/938`。
`finalization.parent_supplement.diagnostic.budget_before` 的 actual 是 **310,418 input / 9,664 output**，不是最终总用量 386,505 / 11,868。regular 上限 320,000 / 13,760，因此补充入口尚余 **9,582 / 4,096**；命中的是 input < 20,000，regular input 并非严格为零。

预留确实在 `orchestrate_async` 初始化、计划执行之前建立；`allocate_children(2)` 也扣掉了它。实际路径为：

1. 初始 400,000 / 24,000，扣 final 60,000 / 6,144、fallback 20,000 / 4,096。
2. 持有补充 30,000 / 4,096；plan 实际计费 input = 2,288 − 256 × 50% = 2,160，output = 786。
3. 两 child 各分到 **143,920 / 4,439**。
4. child_01 实际 input = 274,184 − 233,856 × 50% = **157,256**，超 **13,336**。
5. child_02 实际 input = 263,322 − 224,640 × 50% = **151,002**，超 **7,082**。
6. `TokenBudget.commit()` 原先将实耗全部累加共享余额，仅增加 reservation_misses；两次超额合计 **20,418**，侵蚀补充预留，释放 hold 后只剩 **9,582**。

这是结算缺少配额隔离，不是漏扣预留或分配/结算先后次序出错。旧测试只限制模拟 child 的 output，没有覆盖 input 超支。runtime 的 input 检查发生在调用前仅检查「已经用完了吗」及响应之后，没有把下一次完整请求算入；child 收尾仅限制 output，允许再次提交高 input 请求。runner 的失败重试另会重置 runtime 计数，此次一起禁止有硬配额调用的这种重试。

run 936 中 child_01 也已超出 143,920 的 input 配额（实际 148,040），但另一个 child 花费较少，补充仍剩 34,888 input，故该漏洞没有阻止补充。run 934/935 的 output 耗尽路径同属需要独立预留与兜底覆盖的风险。

## 实现

以下文件均位于 `/root/workspace/ai-agent-platform/services/myfund/`：

- `app/orchestration_core.py`：显式 hard mode；reserve 不预测未来缓存命中，按完整请求额度准入；allocate_children 使用隔离后的 accounted；每个 reservation 结算只扣自身配额。**actual / reported_actual 保留全部真实计费量**，额外公开 accounted、isolated_overrun、supplement_fallback_borrowed，绝不把历史超支伪装为没有发生。half-fallback 在途占用和累计消耗均受控；未用借款归还；final cap 补偿已从 fallback 支出的部分，保证 final 自身容量不缩减。其他未启用 hard mode 的预算使用者保留原缓存估算行为。
- `app/automation_parent_supplement.py`：在计划前启用硬配额并持有 30,000 / 4,096；regular 不足时可使用 regular + fallback 一半，生产配置最多借 10,000 / 2,048。救援入口最低 6,000 / 1,024，已有 runtime 请求检查继续把守实际可执行性。诊断保留 regular_allowance、所用层和借用上限。
- `app/agent_runtime.py`：child 每次取证及收尾都检查 UTF-8 请求字节数 + 1,024 协议余量，包含消息和工具 schema，不预支缓存折扣；不够时停止派发或返回确定性 partial。plan/verdict 的 regular 配额同样检查下一请求并限制输出。
- `app/automation_orchestrator.py`：为 plan/verdict 传递其实际 reservation 对应的 runtime 配额。
- `app/automation_runner.py`：有 child、regular parent、supplement 硬配额时只允许一次 runner 调用，避免重试重置累计用量。
- `app/tests/test_automation_budget_reserve.py`、`app/tests/fixtures/parent_supplement_run_938.json`：11 项新增测试及原始快照/证据 fixture。
- `app/tests/test_automation_parent_supplement.py`：保留 28 用例；旧「剩 fallback 必须跳过」断言改成受限借用；单轮双 partial 用例同时耗尽 input/output，并模拟各超支 1,000 input / 100 output。
- `app/tests/test_orchestrator_run_isolate.py`：原硬配额用例 input 从不可能装下真实 prompt 的 100 调整到 100,000，首轮使用 80,000、收尾预留 20,000；原 output 40 + 10 与停止取证断言保留。

硬隔离是调度账本约束，不能撤销 provider 已经记账的历史 token。若 provider/替代 adapter 仍报告超出请求限额，实耗和 overrun 继续如实记录，超额不转嫁给补充/final 的调度份额。正常 runtime 通过请求前上界检查、max_tokens 和禁止重置计数的重试来防止这种物理超支。上界保守，因此实际 child 可能早于配置轮数收尾。

## 测试

新增 `HardReserveTests`：

1. `test_run_938_original_snapshot_borrows_fallback_and_reads_fact`
2. `test_run_938_concurrent_child_overruns_leave_full_parent_hold`
3. `test_plan_and_output_overruns_cannot_spend_other_reservations`
4. `test_half_fallback_is_cumulative_and_final_can_spend_full_reserve`
5. `test_hard_reservations_do_not_speculate_on_cache_hits`
6. `test_child_preflight_includes_tools_and_final_input_without_cache_credit`
7. `test_child_cannot_send_even_final_request_if_input_does_not_fit`
8. `test_empty_regular_fallback_can_still_read_original_material`
9. `test_concurrent_regular_release_does_not_double_borrow_fallback`
10. `test_bounded_runner_failure_does_not_retry_with_fresh_counters`
11. `test_plan_request_cannot_spend_beyond_its_reserved_input`

原补充模块调整的重要用例：`test_run_934_replay_locates_output_exhaustion_and_protects_recovery`、`test_parent_borrows_half_fallback_when_regular_is_empty`、`test_parent_supplements_two_partial_children_with_one_orchestration_round`。原 child 测试为 `test_child_token_allowance_stops_tools_and_returns_partial`。

回放保留 run 938 原始报价文本与 SHA-256，固定核验时钟 2026-09-10T13:40:00Z。使用真实 runtime、工具调用、read_run_file 和 facts 核验，只模拟模型响应；无在线模型/行情调用。核验价格为原文件中的 **4390.4**，coverage_complete=false，不能因此宣布完整 D/G/L 维度完成。

最终实际回归命令（工作目录为 myfund）：

```bash
DB_ENGINE=sqlite ./run_tests.sh \
  app/tests/test_automation_budget_reserve.py \
  app/tests/test_automation_parent_supplement.py \
  app/tests/test_automation_parent_verification.py \
  app/tests/test_automation_supplement.py \
  app/tests/test_automation_orchestrator.py \
  app/tests/test_orchestrator_run_isolate.py \
  tests/test_orchestration_core.py \
  tests/test_agent_runtime.py \
  app/tests/test_automation_runner.py
```

```text
TEST_TARGET: isolated SQLite (one temporary DB per module)
OK:   app.tests.test_automation_budget_reserve  2s
OK:   app.tests.test_automation_parent_supplement  13s
OK:   app.tests.test_automation_parent_verification  1s
OK:   app.tests.test_automation_supplement  2s
OK:   app.tests.test_automation_orchestrator  8s
OK:   app.tests.test_orchestrator_run_isolate  4s
OK:   tests.test_orchestration_core  0s
OK:   tests.test_agent_runtime  6s
OK:   app.tests.test_automation_runner  4s
----
modules: 9, failed: 0, elapsed: 40s
```

独立的详细回放命令：

```bash
.venv/bin/python - <<'PY_REPLAY'
import os, subprocess, tempfile
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='myfund-run938-replay-') as tmp:
    env = {**os.environ, 'DB_ENGINE':'sqlite', 'DB_PATH':str(Path(tmp)/'test.sqlite'), 'MYFUND_ALLOW_DEV_SECRET':'1', 'MYFUND_SCHEDULER_ENABLED':'0', 'JWT_SECRET':'myfund-test-only-hmac-secret-never-use-in-production'}
    result = subprocess.run(['.venv/bin/python','-m','unittest','app.tests.test_automation_budget_reserve','-v'], env=env, capture_output=True, text=True)
    output = result.stderr + result.stdout
    Path('/tmp/myfund-run938-replay.log').write_text(output)
    print('\n'.join(output.splitlines()[-8:]))
    raise SystemExit(result.returncode)
PY_REPLAY
```

```text
Ran 11 tests in 1.355s
OK
run938 hard reserve replay: actual=310418, accounted=290000, isolated_overrun=20418, hold=30000/4096, invoked=true, verified_fact_count=1
run938 snapshot replay: regular=9582/4096, allowance=19582/4096, invoked=true, verified_fact_count=1, original_price=4390.4, final=60000/6144 intact
```

`git diff --check` 通过。core、supplement、两个相关测试模块 Ruff check：`All checks passed!`；supplement、两个测试文件 format --check：`3 files already formatted`。core 格式检查只有未改区域的既有差异。

测试全用隔离 SQLite，不连接生产数据库。原 28 + 6 补充/核验用例继续通过。全仓 Ruff 有 2,272 条历史 lint、229 个历史待格式化文件；修改文件新增 lint 为 0，不扩散修复。原大型文件 lint 基线/当前：runtime 14/14、orchestrator 88/88、runner 135/135、isolate test 6/6；core 0/0。

## 预算/轮次建议（仅建议，不修改生产配置）

50% 缓存计费口径；两个子代理、一轮编排：

| Run | 配置 child_max_rounds | 每 child 实际 LLM 调用次数 | 两 child input / output | 全流程 input / output |
| --- | ---: | --- | --- | --- |
| 934 | 12 | 12 / 12 | 232,829 / 13,098 | 314,684 / 15,575 |
| 936 | 18 | 14 / 14 | 282,952 / 9,180 | 382,106 / 13,569 |
| 938 | 18 | 15 / 16 | 308,258 / 8,878 | 386,505 / 11,868 |

调用次数取 runtime.llm_round_ms 的条目数，包含收尾；usage.calls=5/6 是阶段聚合计数，不能当作 provider 调用次数。三个样本任务相近但请求内容、缓存情况不同，不应线性外推为保证。

| 建议 child_max_rounds / token_budget_input | plan 后每 child input（按 2,160 plan） | 理由 |
| --- | ---: | --- |
| **12 / 400,000（优先稳态）** | 143,920 | child 总容量 287,840，较 run 934 实耗 232,829 留约 23.6%；硬保留补充与成稿。允许遇 output 上限提前 partial。 |
| **14 / 450,000** | 168,920 | 总容量 337,840，较 run 936 的 14+14 次实耗留约 19.4%。 |
| **18 / 600,000（确需更多取证）** | 243,920 | 总容量 487,840；run 938 的 31 次调用粗推 36 次约 357,977，留约 36.3% 应对上下文增长、缓存下降和保守请求上界；不是保证执行满 18 轮。 |

上述计算统一扣 final 60,000、fallback 20,000、补充 30,000、plan 2,160。不建议把 18 / 400,000 当成「18 轮保证」：即使 run 938 未完成全部配置轮数，child 实耗已经高于可分配总额 287,840。

**output 也必须匹配**：保持 24,000 时，按 run 938 plan 后每 child 仅 4,439 output；run 934 每 child 已达 6,549。因此只提高 input 不能保证 12/14/18 轮运行满额。若父代理追求更多有效轮次，可另行评估 output **32,000**（每 child 8,439）与 14/450,000 或 18/600,000 的组合；本任务没有修改 input、output 或轮次生产配置。

## 待父代理执行

1. 按自己的发布流程接入本任务文件；协调并行会话的提交/重启。此次没有 commit/push、服务重启、前端/fin-data 或排除的因子文件改动。
2. 决定采用上述哪组配置；若保留 18/400,000，应接受硬限额触发的提前 partial，由主代理补充收尾。
3. 发布后新建 task 76 的真实 run，检查 assigned child allowance、actual/accounted/isolated_overrun、supplement invoked/facts/borrowed、final budget、report method/quality 和 orchestrator_rounds=1。离线回放不等于线上模型已重新执行，也不承诺模型一定给出满足所有维度的事实。
