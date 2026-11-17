# Run 935 补充取证闭环与报告回归

## 定位与修法

- 预算：`supplement_parent` 的 80,000 input 上限本身未借用 final/fallback 预留，但 runtime 在每轮用 UTF-8 字节上界估算整个 messages + 47 个工具定义。首轮实际 input 37,857 后，下轮估算超剩余额度就抛 LLMError，没有 facts 整理阶段。现在保留硬上限和预留不变量，使用专用 facts system prompt；有落盘材料时仅挂载 read_run_file，优先提供报价/工具输出路径，最多 12 个文件入口。取得材料后优先保留 6,000 input 的精简整理空间、1,024 output；触边切换为无工具、最多 12,000 字节的整理请求。连整理调用也放不下时正常结束，由调用方从已经观察的文件生成候选并确定性核验，不再预算报错空手退出。
- 本地核验：支持 run 935 实际出现的 Tencent A 股行情结构。保留每条报价自身的 time、last、source 和 `/items/i/last` 定位符，重新走安全路径、原始值一致性与 freshness 检查。未知结构或过期数据进入 `fact_candidates`，带 `verification_reason`。单个成交价的 `coverage_complete=false`，不会清除 L 的价差、费率和交易规则缺口。
- 报告：原实现将 10 条证据的 JSON 预览逐条追加到正文，再把完整 supplement（包括预览和诊断）注入成稿提示词。现在 facts 和材料清单二选一，最多六条，去重；待核验材料条目不超过 120 字符，不输出 JSON 或未核验数字。成稿只接收 facts、精简小节与状态，完整审计仍保存。追加操作幂等；可选小节若破坏原本有效的产物，则保留原产物和审计，不因此降到 emergency。
- 数字追溯：原来 `force_finalize` 局部增加的 parent facts 未进入编排器后续质量评估。现在传入质量评估的材料也包含这些已核验事实，不修改评分公式或阈值。
- 成稿路径证据边界：run 935 的实际记录是 `invalid harness report`、`invalid distill report`，两个阶段都有模型 usage，不是 final/fallback token 预留耗尽。落盘事件没有保存这两个被拒绝的完整候选正文，因此不能精确断言各自命中了哪一条有效性规则。修复通过真实材料回放、幂等追加及产物有效性保护覆盖该退化风险；真实模型仍需父代理真跑验收。

## 回放证据

Fixture `app/tests/fixtures/parent_supplement_run_935.json` 保留 run 935 的真实首份报价、预算快照和原小节，以及 run 934 原报告和质量评估上下文。时钟固定在当次运行日；模型响应受控，文件读取、runtime 工具循环、落盘、定位符核验、finalizer 和质量评估执行真实代码，不调用在线模型或行情服务。

- 原始证据：`data/workspaces/15/automation/76/935/derived/tool_outputs/1789045168886511040_read_run_file.json`。
- 核验 4 条 facts；首条黄金ETF华安最新成交价 **9.083 元**，时点 `2026-09-10T16:14:42+08:00`，定位 `/items/0/last`。
- 重放 allowance input **155,064**、首轮 input **37,857**，补充上限仍为 **80,000**；两个受控模型调用合计 input **37,957**，预算不超限。
- 更苛刻场景：20,000 input 容量已消耗 19,900，仅余 100 时，不再发模型请求，仍从实际读到的文件核验 4 条 facts。缺少元数据的普通材料保留非空候选和原因；过期报价不得进入 facts。
- 同一完整评估上下文：无补充 **66/pass** → 有补充 **71/pass**；data_presentation **10.1 → 11.2**；method 为 **distill**。
- 补充小节单独评估没有 repeated_content、numeric_metadata_incomplete、numeric_traceability_low 告警。旧报告的整体 metadata/traceability 告警仍然存在且比例改善，不能称整份旧报告已消除所有告警。

## 测试

原 20 个补充用例全部保留；调整“正文包含原始预览”的旧断言为“审计保留材料，正文只展示核验事实或简短清单”，预算触边断言改为候选与原因。单轮双 partial 子代理用例额外确认 parent facts 进入质量评估。

新增 8 个测试：

- `test_budget_boundary_uses_small_facts_only_request`
- `test_run_935_recorded_allowance_and_usage_close_with_file_only_tools`
- `test_run_935_real_material_verifies_facts_when_no_request_fits`
- `test_run_935_section_is_bounded_deduplicated_and_has_complete_metadata`
- `test_run_935_distill_quality_beats_run_934_baseline_and_appends_once`
- `test_facts_only_provider_cannot_reopen_tool_loop`
- `test_optional_section_cannot_force_emergency_on_valid_distill`
- `test_recovered_stale_quotes_remain_candidates_with_reason`

在仓库根目录使用隔离 SQLite：

```bash
DB_ENGINE=sqlite ./run_tests.sh \
  app/tests/test_automation_parent_supplement.py \
  app/tests/test_automation_orchestrator.py \
  tests/test_agent_runtime.py \
  app/tests/test_report_quality.py \
  tests/test_orchestration_core.py \
  app/tests/test_orchestrator_run_isolate.py \
  app/tests/test_automation_stage_barrier.py
```

最终输出：

```text
OK:   app.tests.test_automation_parent_supplement  12s
OK:   app.tests.test_automation_orchestrator  7s
OK:   tests.test_agent_runtime  6s
OK:   app.tests.test_report_quality  1s
OK:   tests.test_orchestration_core  0s
OK:   app.tests.test_orchestrator_run_isolate  3s
OK:   app.tests.test_automation_stage_barrier  1s
modules: 7, failed: 0, elapsed: 30s
```

关键回放的独立命令：

```bash
DB_ENGINE=sqlite DB_PATH=/tmp/myfund-parent-supplement-replay.sqlite \
  .venv/bin/python -m unittest -q \
  app.tests.test_automation_parent_supplement.ParentSupplementTests.test_run_935_recorded_allowance_and_usage_close_with_file_only_tools \
  app.tests.test_automation_parent_supplement.ParentSupplementTests.test_run_935_real_material_verifies_facts_when_no_request_fits \
  app.tests.test_automation_parent_supplement.ParentSupplementTests.test_run_935_distill_quality_beats_run_934_baseline_and_appends_once
```

输出：

```text
Ran 3 tests in 0.791s
OK
run935 replay: verified_facts=4, first_value=9.083, errors=[]
quality replay: baseline=66/pass, supplemented=71/pass, method=distill
```

Ruff：补充模块及补充测试的 check、format --check 通过；四个实现模块语法检查及 git diff --check 通过。三个既有大模块整文件 Ruff 有 105 条历史诊断，新增行诊断为零，未为消除此历史债务批量改动其他代码。

## 父代理执行

本次未重启服务、未 commit/push，未修改前端、fin-data 或指定并行因子文件。

父代理审阅后按现有流程重启 myfund，真跑 task 76 的双 partial 场景，检查新 run 的 finalization.json：至少一条已核验 fact、真实 evidence_path/locator、无预算 LLMError、budget.overrun=false、仍仅一轮编排；报告补充无 JSON 预览，质量至少 66/pass，成稿为 harness_llm 或 distill。完整 D 历史参照以及 L 费率/价差缺失应继续如实保留。
