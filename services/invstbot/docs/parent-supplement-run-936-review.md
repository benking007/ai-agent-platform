# Run 936：父代理候选事实全拒定位与回放

## 结论

原始目录：`/root/workspace/ai-agent-platform/services/invstbot/data/workspaces/15/automation/76/936`。
依据 `derived/orchestration/finalization.json` 的 10 条 rejected facts、14 条 evidence，以及对应 4 份未改写的工具响应。

原核验首先拒绝 **10/10 的 as_of**：8 条为十位 Unix 秒字符串，原 `_parse_as_of` 不支持；另 2 条拼接了两个时间戳，本身不可解析。
这 10 条的 evidence_path 均在原 14 条 evidence 中，维度均与 blocking 维度完全相同，JSON Pointer 均能定位；因此路径、维度和 locator 缺失的实际命中数均为 0。

后续独立检查发现：4 条 `/price` 候选的 value 是数字字符串，落盘值是 JSON number，旧 `!=` 会继续拒绝；其余 6 条把多个值拼接成字符串，和定位符所指的单个数值并不相等。

| 候选序号（从 1 起） | 原值 | 定位符 | 修复后结果 |
| --- | --- | --- | --- |
| 1 | `4390.4` | `/price` | 核验通过 |
| 2 | `5586.2/3618.4` | `/week52_high` | value_mismatch |
| 3 | `65.09` | `/price` | 核验通过 |
| 4 | `121.3/41.35` | `/week52_high` | value_mismatch |
| 5 | `99.101` | `/price` | 核验通过 |
| 6 | `101.8/95.55` | `/week52_high` | value_mismatch |
| 7 | `4.91` | `/price` | 核验通过 |
| 8 | `4.92/3.947` | `/week52_high` | value_mismatch |
| 9 | `GC 4365.4-4479.9; SI 64.455-68.585` | `/day_low` | value_mismatch + as_of_unparsable |
| 10 | `DXY +0.287%; TNX +1.509%` | `/change_pct` | value_mismatch + as_of_unparsable |

时钟固定在当次运行的 `2026-09-10T13:22:30Z`。8 条可解析报价时点在当日 13:06–13:11 UTC，均在默认 7 天内，陈旧拒绝 0 条。不能用未来回放当天的系统时间判断历史运行是否陈旧；另有推进到 10 月的测试，确认过期报价全部拒绝。

修复后 **verified_fact_count=4、rejected_fact_count=6**。`rejected_reason_counts` 为 `value_mismatch:6, as_of_unparsable:2`，这是多原因计数，后者与前者重叠，不代表拒绝 8 条。
原模型另外主动提交的 2 条 `fact_candidates` 保持待核验，不计入上述 10 条 proposed facts。

## 实现与边界

- `app/automation_parent_verification.py`：父代理专用核验辅助模块，避免改变子代理共享 gate。支持 ISO、十位 Unix 秒、十三位 Unix 毫秒；数字仅做有限 Decimal 精确等价比较，无误差容忍、不剥单位、不拆复合值；支持 JSON Pointer、点号路径、简单 JSONPath 数组下标，拒绝通配查找。
- `app/agent_runtime.py`：补充阶段成功的 `read_run_file` 将实际调用参数 path 保存为 `reused_path`。核验前将根目录内的成功复用路径并入 evidence；不从模型 facts、文件正文或未执行的 run_files 列表自行授信。不允许跨运行目录或越界软链接，失败读取不登记。
- `app/automation_parent_supplement.py`：接入核验，保存 `diagnostic.rejected_details`（最多 32 条，动态字符串/大值最多 240 字符）、`rejected_reason_counts`、`rejected_details_omitted`。明细含零基候选 index、首要 reason_code、全部 reason_codes、路径、locator、时点、缺失字段、实际/预期值、age_days/freshness_days 等适用信息。超出 32 条核验上限以 fact_limit_exceeded 汇总。常规和预算末端 facts-only 提示均要求一个定位符对应一个原值和单独时点。
- 核验通过仍不代表复合维度全部完成：仅显式 `coverage_complete=true` 才有资格清除维度；存在 conflicts 时一律不自动清除。本次原候选无完整覆盖声明，故 `resolved_dimensions=[]`。
- 未重启服务、未 commit/push、未改前端或 fin-data，也未改用户列出的并行因子文件。原 run 936 的产物只读，回放使用临时工作区。

## Fixture 与测试

`app/tests/fixtures/parent_supplement_run_936.json` 保存原 10 条事实（仅去掉旧核验附加的 verification_reason）、原 2 条主动候选、原诊断和证据索引、4 份原始 JSON 响应文本及逐文件 SHA-256。每次测试写入临时工作区并检查 SHA-256。

新增 `app/tests/test_automation_parent_verification.py` 的 6 个测试：

1. `test_run_936_original_rejections_and_verbatim_replay`：原路径/维度匹配、原 10 次时间解析失败，修复后 4 通过、6 拒绝及全部原因。
2. `test_run_936_runtime_reads_reused_files_and_verifies_original_candidates`：模型响应受控，实际 runtime、工具注册/参数校验、read_run_file、落盘及核验均走真实代码；4 个原文件读取并登记，仍核验 4 条，拒绝 6 条。不调用在线模型/行情源。
3. `test_every_rejection_reason_has_bounded_details_and_quantities`：覆盖 dimension_not_in_blocking、missing_required_field、evidence_path_not_in_evidence_set、locator_not_found、value_mismatch、as_of_unparsable、stale_beyond_freshness、as_of_in_future、evidence_file_unavailable，以及超限/畸形候选和明细长度。
4. `test_reused_evidence_still_rejects_wrong_value_failed_reads_and_escape`：复用材料被登记后，错误值仍拒绝；失败读取、非读取工具、越界路径/软链接不得授信。
5. `test_locator_syntax_and_exact_numeric_encoding_only`：Pointer 转义、点号/JSONPath/数组下标、数值字符串等价，以及单位、复合值、不同值、布尔混同、NaN/Infinity 拒绝。
6. `test_unix_time_timezone_freshness_and_conflict_boundaries`：Unix 秒/毫秒、时区换算、拼接时点拒绝、零天 freshness 不再误回退为七天、过期回放、冲突保留。

原 `app/tests/test_automation_parent_supplement.py` 的 28 个测试全部保留。调整成功完整覆盖模拟响应显式给出 coverage_complete=true；复用路径增加后的 evidence 数量断言；陈旧原因码断言；原排除价格 40 的断言限定为 `：40 元`，防止误中时间戳中的 40。单轮双 partial 子代理、预算预留、报告质量/落盘等原断言继续通过。

## 实际执行与输出

工作目录 `/root/workspace/ai-agent-platform/services/invstbot`，6 模块回归命令：

```bash
DB_ENGINE=sqlite ./run_tests.sh \
  app/tests/test_automation_parent_verification.py \
  app/tests/test_automation_parent_supplement.py \
  app/tests/test_automation_supplement.py \
  app/tests/test_automation_orchestrator.py \
  tests/test_agent_runtime.py \
  app/tests/test_orchestrator_run_isolate.py
```

```text
OK:   app.tests.test_automation_parent_verification  1s
OK:   app.tests.test_automation_parent_supplement  12s
OK:   app.tests.test_automation_supplement  2s
OK:   app.tests.test_automation_orchestrator  18s
OK:   tests.test_agent_runtime  6s
OK:   app.tests.test_orchestrator_run_isolate  3s
----
modules: 6, failed: 0, elapsed: 42s
```

最终 facts-only 提示及诊断长度调整后，再跑原补充模块（28 用例）仍通过（13 秒），并通过下面的隔离 SQLite 命令直接打印真实回放结果：

```bash
.venv/bin/python - <<'PY'
import os, subprocess, tempfile
from pathlib import Path
with tempfile.TemporaryDirectory(prefix='myfund-run936-test-') as tmp:
    env={**os.environ, 'DB_ENGINE':'sqlite', 'DB_PATH':str(Path(tmp)/'test.sqlite'), 'MYFUND_ALLOW_DEV_SECRET':'1', 'MYFUND_SCHEDULER_ENABLED':'0', 'JWT_SECRET':'myfund-test-only-hmac-secret-never-use-in-production'}
    result=subprocess.run(['.venv/bin/python','-m','unittest','app.tests.test_automation_parent_verification','-v'],env=env,capture_output=True,text=True)
    output=result.stderr+result.stdout
    Path('/tmp/myfund-run936-replay.log').write_text(output)
    print('\n'.join(output.splitlines()[-15:]))
    raise SystemExit(result.returncode)
PY
```

```text
Ran 6 tests in 0.422s
OK
run936 replay: proposed=10, verified_fact_count=4, rejected=6, reasons={'value_mismatch': 6, 'as_of_unparsable': 2}, resolved_dimensions=[]
run936 runtime replay: read_run_file=4, reused_paths=4, verified_fact_count=4, rejected=6
```

隔离库未建 automation_config 表时，会打印使用安全默认配置的既有日志；测试退出码为 0。

Ruff 对 `app/automation_parent_supplement.py`、`app/automation_parent_verification.py`、两个 parent 测试文件执行 check 和 format --check：`All checks passed!`、`4 files already formatted`。
也执行了全仓 check/format：存在 2,272 条历史 lint 发现、229 个待格式化文件，未扩散修复。单独比较 `app/agent_runtime.py` 的 HEAD 与修改后 lint：14 → 14，新增 0 条。其修改仅为登记 reused_path 的 5 行。

## 待父代理执行

按自身发布流程接入当前未提交改动，并重新触发 task 76 的一次真实模型运行，检查落盘的 verified_fact_count、逐条 rejected_details、报告 method/quality 和原单轮约束。当前验收是原材料与真实 runtime 的离线回放，不等同于已完成新的线上模型运行。
若需消除 D/G/L 的其余缺口，应将复合值拆成各自可定位事实，并继续取实际利率/历史参照、异动原因、产品费率/规则等缺失材料；不能凭本次 4 个报价直接宣布全维度完成。
