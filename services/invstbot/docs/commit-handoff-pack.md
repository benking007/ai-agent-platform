# Screen lane 收尾就绪包

> **状态：已退役，仅作历史交接归档（2026-09-09）。** 本包列出的 screen
> rollout、canary 与候选资产已清理，不代表当前可部署内容。

## v1.1 — 2026-09-09（Asia/Shanghai，文档一致性修订）

### 1. 审计范围与结论

- 仓库：`/root/workspace/ai-agent-platform`
- 分支：`main`
- 基线：`27a65f7e2b9f453bcc4bbad71c99d73e36c9c459`，与约定短 SHA `27a65f7` 一致。
- 本包生成前的 overlay：14 个已跟踪修改 + 17 个未跟踪文件，共 **31 个既有在途文件**；本文件是第 32 个文件。
- tracked diff：2,024 insertions / 247 deletions；17 个原未跟踪文件合计 2,442 行。普通 `git diff --stat` 不包含未跟踪文件，收尾时不能只看该统计。
- 边界：v1 完成只读审计；v1.1 只修订文档事实。全程未 commit、未 stage、未重启、未修改 env、未触发任务、未运行写库脚本、未改业务代码或测试 fixture。
- 建议语义分组 7 组；其中 5 个文件含跨 lane hunk，不能按整文件机械拆成 7 个提交。

### 2. 分组摘要

| 组 | 语义 | 涉及文件数 | 核心变更 | 可审计测试证据 | commit message 草案 |
| --- | --- | ---: | --- | --- | --- |
| G1 | myfund 模板登记与投影 | 5 | 校验结构化 screen 声明，幂等补齐 3 个完整模板声明，并投影到 TaskDraft/strategy revision；保留 legacy 配置 | 2 个测试文件、6 个新增用例；当前 overlay 通过数 **0（未留存可信复跑汇总）** | `feat(myfund): register structured screen template declarations` |
| G2 | myfund task/kind allowlist | 7 | automation/chat 两消费者增加 fail-closed task/kind allowlist，并在 job/run 创建边界冻结配置 | 3 个测试文件、9 个新增用例；当前 overlay 通过数 **0** | `feat(myfund): gate screen consumers with task and kind allowlists` |
| G3 | myfund sort/labels 运行时 | 5 | 声明的 sort 进入 ScreenSpec/C2，labels 进入快照摘要与确定性报告 | 3 个测试文件、3 个交叉归属新增用例；当前 overlay 通过数 **0** | `feat(myfund): preserve screen sort and output labels end to end` |
| G4 | myfund job181 fixture/工具 | 7 | 固定 C1/C2/结果 JSON；增加临时 SQLite + loopback HTTP 联调和任务 80 canary 检查 | 1 个新增单测和 1 个黑盒场景未复跑；shell 语法 **2/2**、JSON 语法 **4/4** 通过 | `test(myfund): add job181 fixtures and canary tooling` |
| G5 | fin-data C2 | 2 | 回退实际数据日；增加 PE 分位及两个后续 screen-only 模板所需 4 字段 | 测试已随字段扩展，当前 overlay 通过数 **0（待最终复跑）** | `feat(fin-data): resolve screen as-of data and PE percentiles` |
| G6 | fin-data job181 fixture | 6 | 可寻址 SQL/loader 在临时 SQLite 复现三谓词、日期回退与唯一命中 | 1 个新增用例；当前 overlay 通过数 **0** | `test(fin-data): add deterministic job181 screen fixture` |
| G7 | 文档与收尾包 | 7 | E/F/G 路线、迁移表、PE/现金流方案、CI/联调、灰度/回退与本交接包 | 自动化测试不适用；v1.1 已修陈旧事实，仍须做 §5 静态复核 | `docs(screening): add rollout, CI, migration, and backfill plans` |

说明：表内“通过数 0”不是测试失败数，而是**当前最终 overlay 没有可追溯的完整 pytest PASS 汇总**。缓存只证明曾收集/执行过某些旧版本，不能替代最终复跑。

### 3. 每组文件与边界

#### G1 — myfund 模板登记与投影

本组主文件：

- `services/invstbot/app/screen_spec.py`
- `services/invstbot/app/templates.py`
- `services/invstbot/app/automation.py`
- `services/invstbot/app/tests/test_screen_spec.py`
- `services/invstbot/tests/test_templates.py`

核心变更：新增结构化模板字段投影、sort/labels 规范化，模板保存时拒绝非法字段；启动 seed 对 `breakout_20d`、`multi_ma_bullish`、`growth_accelerator` 只补缺失声明，不覆盖同名 operator 字段；当前 overlay 中三者均为完整 conditions/sort 声明，任务定义与 strategy revision 持久化这些结构化字段。

测试面：

- `app/tests/test_screen_spec.py`：1 个新增用例，覆盖 sort/labels 校验与去重。
- `tests/test_templates.py`：5 个新增用例，覆盖声明透传、非法声明拒绝、legacy byte golden、`breakout_20d` 回填、后续两个 screen-only 完整声明回填。
- 注意：`multi_ma_bullish` 和 `growth_accelerator` 已登记完整声明，但尚无最终 PASS/独立 canary 证据；本批生产 allowlist 仍只允许 `breakout_20d`。

#### G2 — myfund task/kind allowlist

本组文件：

- `services/invstbot/app/screen_flags.py`
- `services/invstbot/app/automation_orchestrator.py`（与 G3 交叉）
- `services/invstbot/app/agent_orchestrator.py`
- `services/invstbot/app/chat.py`
- `services/invstbot/app/tests/test_screen_flags.py`
- `services/invstbot/app/tests/test_automation_stage_barrier.py`（与 G3/G4 交叉）
- `services/invstbot/tests/test_chat_screen_binding.py`

核心变更：主 flag 只有在 task/kind allowlist 至少一个非空且当前任务命中时才生效；task 维度对 `task_type` 或 `template_id` 任一精确命中；两份 allowlist 同时存在时取 AND；job/run 创建时冻结 `ScreenGateSnapshot`，防止执行中 env 漂移。

测试面：

- `app/tests/test_screen_flags.py`：4 个新增用例。
- `app/tests/test_automation_stage_barrier.py`：3 个 allowlist 新增用例。
- `tests/test_chat_screen_binding.py`：2 个新增用例。

#### G3 — myfund sort/labels 运行时

本组关联文件：

- `services/invstbot/app/screen_spec.py`（声明/校验已在 G1）
- `services/invstbot/app/templates.py`（模板值已在 G1）
- `services/invstbot/app/automation.py`（TaskDraft 透传已在 G1）
- `services/invstbot/app/automation_orchestrator.py`（与 G2 交叉）
- `services/invstbot/app/tests/test_automation_stage_barrier.py`（与 G2/G4 交叉）

核心变更：模板 `sort={field_id: volume_ratio, direction: desc}` 进入 C1 请求；C2 返回顺序冻结为 CandidateSnapshot 顺序；`labels=[次日开盘关注]` 进入 screen summary，并在确定性名单每行或阶段二披露中出现。

测试面：sort/labels 相关断言分布于 G1 的 2 个测试文件，以及 stage barrier 的 1 个新增用例。三个用例与 G1/G3 有语义交叉，统计时不能重复宣称为独立通过数。

#### G4 — myfund job181 fixture/工具

本组文件：

- `services/invstbot/tests/fixtures/screen/job181/template.json`
- `services/invstbot/tests/fixtures/screen/job181/expected_screen_spec.json`
- `services/invstbot/tests/fixtures/screen/job181/expected_receipt.json`
- `services/invstbot/tests/fixtures/screen/job181/expected_result.json`
- `services/invstbot/app/tests/test_automation_stage_barrier.py`（job181 hunk；与 G2/G3 交叉）
- `services/myfund/scripts/screen_job181_integration.sh`
- `services/myfund/scripts/screen_canary_check.sh`

核心变更：固定 requested `2026-09-07`、resolved/data `2026-09-04`、scanned=3、matched=1、唯一候选 `600010.SH`、零 LLM/child；黑盒脚本只用随机 loopback 端口与临时 SQLite；canary 脚本除 `trigger` 外均为只读。

静态证据：两个 shell 文件 `bash -n` 通过，且 mode 均为 `0755`；四个 JSON `jq empty` 通过。黑盒脚本和 job181 单测尚无当前 overlay 的 PASS 汇总。

#### G5 — fin-data C2

本组文件：

- `services/fin_data/services/screen_executor.py`
- `services/fin_data/tests/test_screen_execute.py`

核心变更：`normalize_as_of()` 先按交易日历归一，再回退到不晚于该日的最新 K 线日；响应增加 `resolved_as_of`/`coverage.data_as_of`；历史 PE 以完整交易日窗口计算 0..1 inclusive empirical percentile，并在不完整窗口返回覆盖原因；同步实现 `ma_slope`、`ma5_vs_ma60`、`revenue_growth_acceleration`、`netprofit_growth_yoy@latest_quarter`。

测试面：4 个新增用例覆盖行情缺日回退、行情起点之前的 typed empty、PE 分位边界、5 年窗口不完整；已有用例追加 resolved/data-as-of 断言。最终实现文件在最近一次 pytest cache 之后仍有编辑，缓存不得计为通过。

#### G6 — fin-data job181 fixture

本组文件：

- `services/fin_data/tests/fixtures/__init__.py`
- `services/fin_data/tests/fixtures/screen/__init__.py`
- `services/fin_data/tests/fixtures/screen/README.md`
- `services/fin_data/tests/fixtures/screen/job181_breakout_20d.sql`
- `services/fin_data/tests/fixtures/screen/loader.py`
- `services/fin_data/tests/test_screen_fixture_job181.py`

核心变更：loader 只接受已登记 fixture，拒绝覆盖非空 DB；SQL 固定 22 个行情日和 3 个样本，覆盖严格/包含边界、AND 排除和实际数据日回退。

测试面：1 个新增 replay 用例；尚无当前 overlay 的可信通过数。

#### G7 — 文档与收尾包

本组文件：

- `services/invstbot/docs/efg-roadmap.md`
- `services/invstbot/docs/template-screen-migration-table.md`
- `services/fin_data/docs/pe_ttm_backfill-plan.md`
- `services/fin_data/docs/cashflow-schema-plan.md`
- `services/myfund/docs/ci-job181-workflow.md`
- `services/myfund/docs/screen-canary-runbook.md`
- `services/invstbot/docs/commit-handoff-pack.md`

核心变更：记录阶段缺口、15 模板迁移顺序、PE 历史补采与现金流结构化方案、job181 CI 分层、任务 80 灰度/回退，以及本次提交/部署交接。

G7 版本引用统一为：`efg-roadmap.md v1.1`、`template-screen-migration-table.md v1.1`、`pe_ttm_backfill-plan.md v1.1`、`cashflow-schema-plan.md v1.1`、`ci-job181-workflow.md v1.1`、`screen-canary-runbook.md v1.1`、本包 `v1.1`。陈旧事实已修订；提交前仍须做链接、命令、冲突标记和 whitespace 复核。

### 4. 提交顺序与依赖

建议顺序：

1. **G5 fin-data C2**：提供日期回退和 `pe_percentile` 实现。
2. **G6 fin-data fixture**：依赖 G5 的响应契约和回退逻辑。
3. **G1 myfund 模板登记**：建立结构化声明、sort/labels 投影和模板回填基础。
4. **G2 myfund allowlist**：接 automation/chat 消费者；不依赖 G5/G6 才能编译，但发布验证依赖它们。
5. **G3 myfund sort/labels 运行时**：依赖 G1 的字段规范化；与 G2 在 `automation_orchestrator.py` 交叉。
6. **G4 myfund job181 fixture/工具**：单测依赖 G1–G3，真实 HTTP 联调依赖 G5–G6。
7. **G7 文档**：依赖全部实现最终口径；v1.1 已修订陈旧事实，提交前做最终静态复核。

交叉文件及暂存要求：

| 文件 | lane | 暂存要求 |
| --- | --- | --- |
| `app/screen_spec.py` | G1/G3 | 建议整文件归 G1；G3 只把它列为前置依赖，避免拆 normalize/projection 细碎 hunk。 |
| `app/templates.py` | G1/G3 | 建议整文件归 G1；模板中 sort/labels 声明随登记机制一起提交。 |
| `app/automation.py` | G1/G3 | 建议整文件归 G1；TaskDraft 的 sort/labels 是登记投影的一部分。 |
| `app/automation_orchestrator.py` | G2/G3 | 必须 `git add -p`，必要时用交互式 `s`/`e` 拆开 gate 调用与 labels 渲染；若不希望手工编辑补丁，应合并 G2+G3。 |
| `app/tests/test_automation_stage_barrier.py` | G2/G3/G4 | 按测试名拆：3 个 allowlist 用例进 G2，sort/labels 用例进 G3，job181 用例及 fixture helper 进 G4。 |

提交前每组都执行：

```bash
git diff --cached --stat
git diff --cached --check
git diff --cached
```

确认 staged 文件/hunk 只属于当前组后再使用上表 message。不要对这 5 个交叉文件使用一次性的 `git add <file>` 后连续提交；否则后续组会被提前吞入。

用户确认后可按下列命令逐组暂存/提交；每个 `git commit` 前必须先执行上面的三条 cached 自审命令：

```bash
cd /root/workspace/ai-agent-platform

# G5
git add services/fin_data/services/screen_executor.py \
  services/fin_data/tests/test_screen_execute.py
git commit -m 'feat(fin-data): resolve screen as-of data and PE percentiles'

# G6
git add services/fin_data/tests/fixtures/__init__.py \
  services/fin_data/tests/fixtures/screen/__init__.py \
  services/fin_data/tests/fixtures/screen/README.md \
  services/fin_data/tests/fixtures/screen/job181_breakout_20d.sql \
  services/fin_data/tests/fixtures/screen/loader.py \
  services/fin_data/tests/test_screen_fixture_job181.py
git commit -m 'test(fin-data): add deterministic job181 screen fixture'

# G1：声明/校验/持久化整体归本组；G3 只提交运行时消费部分。
git add services/invstbot/app/screen_spec.py \
  services/invstbot/app/templates.py \
  services/invstbot/app/automation.py \
  services/invstbot/app/tests/test_screen_spec.py \
  services/invstbot/tests/test_templates.py
git commit -m 'feat(myfund): register structured screen template declarations'

# G2：先整文件加入无交叉文件，再交互加入 automation allowlist hunks。
git add services/invstbot/app/screen_flags.py \
  services/invstbot/app/agent_orchestrator.py \
  services/invstbot/app/chat.py \
  services/invstbot/app/tests/test_screen_flags.py \
  services/invstbot/tests/test_chat_screen_binding.py
git add -p services/invstbot/app/automation_orchestrator.py \
  services/invstbot/app/tests/test_automation_stage_barrier.py
git commit -m 'feat(myfund): gate screen consumers with task and kind allowlists'

# G3：加入上一步留下的 labels 渲染和 declared-sort stage 用例 hunks。
git add -p services/invstbot/app/automation_orchestrator.py \
  services/invstbot/app/tests/test_automation_stage_barrier.py
git commit -m 'feat(myfund): preserve screen sort and output labels end to end'

# G4：加入固定 fixture/脚本，再加入 stage test 剩余 job181 hunk。
git add services/invstbot/tests/fixtures/screen/job181/template.json \
  services/invstbot/tests/fixtures/screen/job181/expected_screen_spec.json \
  services/invstbot/tests/fixtures/screen/job181/expected_receipt.json \
  services/invstbot/tests/fixtures/screen/job181/expected_result.json \
  services/myfund/scripts/screen_job181_integration.sh \
  services/myfund/scripts/screen_canary_check.sh
git add -p services/invstbot/app/tests/test_automation_stage_barrier.py
git commit -m 'test(myfund): add job181 fixtures and canary tooling'

# G7：v1.1 文档一致性复核通过后执行。
git add services/invstbot/docs/efg-roadmap.md \
  services/invstbot/docs/template-screen-migration-table.md \
  services/fin_data/docs/pe_ttm_backfill-plan.md \
  services/fin_data/docs/cashflow-schema-plan.md \
  services/myfund/docs/ci-job181-workflow.md \
  services/myfund/docs/screen-canary-runbook.md \
  services/invstbot/docs/commit-handoff-pack.md
git commit -m 'docs(screening): add rollout, CI, migration, and backfill plans'
```

上述是操作模板，不应盲跑：G2/G3 的 `automation_orchestrator.py` 可能出现同一大 hunk，需在交互暂存时先 `s` 拆分，仍混合时用 `e` 精确保留当前组行；完成 G4 后，`git status --short` 中除 G7 文档外不应再有本范围业务/测试文件。

### 5. 测试与质量门清单

本次只读审计已通过：

- `git diff --check HEAD`：通过（tracked diff）。
- 31 个原在途文件冲突标记扫描：0 个。
- 17 个原未跟踪文件 SHA-256 重复内容：0 组。
- Python `ast.parse`：18/18 个修改/新增 Python 文件通过。
- shell `bash -n`：2/2 通过。
- JSON `jq empty`：4/4 通过。
- 常见私钥/AWS/OpenAI/GitHub token 形态的文件名级命中：0 个。

这些是静态检查，不替代测试。可信 pytest 证据缺口如下：

- myfund `.pytest_cache` 时间早于多个实现/测试文件的最终编辑，并保留 11 条 `tests/test_templates.py` 旧 `lastfailed`；无法判断当前状态。
- fin-data cache 虽收集过相关用例，但 `screen_executor.py` 又在 cache 之后编辑；无法判断当前状态。
- 当前最终 overlay 的可审计 pytest 通过数因此统一记为 **0，发布阻断**。

用户确认后，在 commit 前执行以下隔离复跑（禁用 pytest cache/pyc；测试只应写临时目录/测试 SQLite，不连接业务库）：

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider \
  tests/test_screen_execute.py \
  tests/test_screen_fixture_job181.py -q

cd /root/workspace/ai-agent-platform/services/myfund
DB_ENGINE=sqlite PYTHONDONTWRITEBYTECODE=1 ./run_tests.sh \
  app/tests/test_screen_spec.py \
  app/tests/test_screen_flags.py \
  app/tests/test_automation_stage_barrier.py \
  tests/test_chat_screen_binding.py \
  tests/test_templates.py

cd /root/workspace/ai-agent-platform
PYTHONDONTWRITEBYTECODE=1 services/myfund/scripts/screen_job181_integration.sh
```

通过标准：所有选择用例 100% pass，黑盒脚本打印 `PASS job181 integration: myfund barrier -> HTTP -> fin-data C2`；随后再跑仓库既有相关质量门。若出现失败，不使用 `--lf` 结果代替全选用例复跑。

### 6. 部署与灰度验证清单（待用户确认后执行）

#### 6.1 配置精确值

生产覆盖写入 `/etc/myfund-prod.env`，权限保持 `0600`：

```dotenv
MYFUND_SCREEN_BARRIER_ENABLED=1
MYFUND_SCREEN_TASK_ALLOWLIST=breakout_20d
MYFUND_SCREEN_KIND_ALLOWLIST=screen_only
MYFUND_SCREEN_CHAT_BINDING_ENABLED=0
```

有效范围是 `breakout_20d AND screen_only`，chat 明确关闭。不要把 `multi_ma_bullish`、`growth_accelerator` 或 `hist_valuation_cheap` 加入 allowlist。

#### 6.2 部署前只读检查

```bash
cd /root/workspace/ai-agent-platform
git rev-parse HEAD
git status --short
systemctl is-active fin-data myfund
curl -fsS http://127.0.0.1:8000/health | jq .

cd services/myfund
rg -n 'MYFUND_SCREEN_(TASK|KIND)_ALLOWLIST' app/screen_flags.py
stat -c '%y %n' app/screen_flags.py
systemctl show myfund -p MainPID -p ExecMainStartTimestamp
./scripts/screen_canary_check.sh config-files
./scripts/screen_canary_check.sh active-env
./scripts/screen_canary_check.sh health
```

当前审计时两服务均为 active，两个 health 均返回 `status=ok`；这只是部署前快照，不替代变更窗口复查。必须另行证明 myfund 进程加载了 allowlist 新代码；若进程启动早于部署，barrier=`1` 且空 allowlist 要按旧代码的广域开启语义处理。

#### 6.3 重启顺序：fin-data → myfund

先重启下游 C2，健康后才重启消费者：

```bash
sudo systemctl restart fin-data
systemctl is-active fin-data
curl -fsS http://127.0.0.1:8000/health | jq .

sudo systemctl restart myfund
systemctl is-active myfund
cd /root/workspace/ai-agent-platform/services/myfund
./scripts/screen_canary_check.sh active-env
./scripts/screen_canary_check.sh health
```

要求：fin-data `/health` 成功后才能继续 myfund；任一步不健康即停止，不循环重启，先看 `journalctl -u <unit> -n 100 --no-pager`。本批不改 unit/drop-in，无需 `daemon-reload`。

`active-env` 必须显示上述四个精确值。文件已改但进程值未变，不算配置生效。

#### 6.4 任务 80 预检、触发与观察

```bash
cd /root/workspace/ai-agent-platform/services/myfund
export MYFUND_TOKEN='<现有运维 JWT>'
./scripts/screen_canary_check.sh task
./scripts/screen_canary_check.sh runs 10
```

任务 80 必须为：`status=active`、`enabled=true`、`task_type=breakout_20d`、`definition_template_id=breakout_20d`、`execution_kind=screen_only`。

首次只触发 1 次；这是清单中唯一会经 API 创建业务 run 的步骤：

```bash
./scripts/screen_canary_check.sh trigger
./scripts/screen_canary_check.sh runs 10
```

期望 HTTP 202；409 表示已有 run，禁止重复触发。取得新 run id 后：

```bash
export RUN_ID='<新 run id>'
./scripts/screen_canary_check.sh db-run "$RUN_ID"
./scripts/screen_canary_check.sh inspect "$RUN_ID"
./scripts/screen_canary_check.sh metrics 20
```

必须同时满足：

- DB `status=success`；非空 run 的 `terminal_kind=null`、`screen_receipt_status=complete`、`final_action=accept`。
- `CandidateSnapshot` 的 run/ref/kind 正确，实际 SHA-256 与 manifest 两处声明一致。
- `scanned>0`；三谓词全为 `executed=true`/`unsupported=false`；matched/returned/truncated 数量守恒。
- 每个候选满足 `close_vs_high>=1.0`、`volume_ratio>1.5`、`amplitude_5d<=10.0`，代码无重复。
- 候选按 `volume_ratio` 降序；报告行数与候选数一致，并含“次日开盘关注”。
- `finalization.method=deterministic_screen`；无 child、模型调用、fallback 或 emergency/generic partial。
- `screen_empty` 仅算安全待复核，不算名单质量通过；换有效交易日再验。
- 首次通过后保持只灰度任务 80，至少再观察 3 次调度运行；`unsupported`、`screen_unavailable`、hash/谓词/数量错误、目标外任务命中或服务不健康均立即判失败。

#### 6.5 回退

仅门禁回退时在 `/etc/myfund-prod.env` 设：

```dotenv
MYFUND_SCREEN_BARRIER_ENABLED=0
MYFUND_SCREEN_CHAT_BINDING_ENABLED=0
MYFUND_SCREEN_TASK_ALLOWLIST=breakout_20d
MYFUND_SCREEN_KIND_ALLOWLIST=screen_only
```

然后只需重启并健康检查 myfund。若回退代码版本同时涉及 fin-data，则仍按 `fin-data → myfund` 顺序。保留 run/snapshot 作审计，不删数据、不直接改业务库。

### 7. 重复、冲突、遗漏与发布风险

#### 7.1 已排除

- 31 个原在途文件已全部进入 G1–G7 映射，无未列入的未跟踪文件。
- 未发现 Git 冲突标记。
- 未发现相同内容的未跟踪文件；两个 `__init__.py` 是不同目录的包标记，不是遗漏重复。
- tracked diff 无 whitespace error；两个脚本均有 executable bit。

#### 7.2 已处理或仍需确认

1. **当前运行进程可能仍是旧 flag 语义（高）**：`myfund.service` 进程启动于 2026-09-09 00:06:14，`screen_flags.py`/`chat.py`/`automation_orchestrator.py` 的在途修改均晚于进程启动。活动 env 是 barrier=`1`、两个 allowlist 未设置。新代码下这会 fail-closed，但已加载的基线代码只看主 flag，因而当前进程很可能仍是广域开启语义。不能依据新 runbook 宣称当前门禁已关闭；本轮未按红线重启或改 env。
2. **5 个交叉文件（高）**：见 §4。直接整文件 staging 会把 G1/G2/G3/G4 混在一起；若不愿手工拆 hunk，建议把 G2+G3 合成一个 commit，并把 stage-barrier 的 job181 hunk仍留给 G4。
3. **文档事实陈旧（已处理，不再阻断 G7）**：G7 v1.1 已刷新三模板声明、allowlist/job181/PE 状态、fin-data fixture README、`fin-data → myfund` 重启顺序和旧进程门禁风险；版本清单见 §3 G7。仍须以最终 diff 做静态复核。
4. **job181 契约漂移（中，仍需代码测试同步）**：主口径已选 `volume_ratio desc`，myfund `template.json`/`expected_screen_spec.json` 已一致；fin-data replay 单测仍按 `close_vs_high desc`。当前唯一候选掩盖差异。受“只改文档”边界约束，本轮只在 README/CI 文档标出，提交 G6/G4 前须同步测试并加入多候选顺序断言。
5. **job181 未覆盖标签（中，仍需 fixture 同步）**：主口径已选“标签”列 + `labels=[次日开盘关注]`，运行时独立 sort/labels 用例已有覆盖；但 job181 `template.json` 和 `expected_*.json` 尚未校验，黑盒联调仍不能证明该契约。受边界约束，本轮未改 JSON；提交 G4 前须补 fixture/断言。
6. **source freshness 口径冲突（高，阻断 G5 评审）**：C2 当前把所有 per-predicate `data_as_of` 统一写成 resolved 行情日，并移除 financial `ann_date`/realtime `fetched_at` 口径；`efg-roadmap.md` 则明确警告这会掩盖跨源真实新鲜度。需要在提交前决定 `resolved_as_of`（全局快照日）与 source freshness（各源日期）是否分字段保留。
7. **PE 分位数据门槛（高）**：执行器要求 3/5 年交易日窗口完整；生产历史补采尚未执行，IPO、停牌、合法空 PE 的语义也未封口。不得因代码可编译就开放 `hist_valuation_cheap`。
8. **测试证据缺失（高）**：22 个新增测试函数（myfund 17、fin-data 5）没有当前最终 overlay 的可信 PASS 汇总；旧 cache 含 myfund template 失败记录且早于后续编辑。完成 §5 后才可 commit/部署。
9. **CI workflow 尚未落地（中）**：`ci-job181-workflow.md` 只给设计，仓库没有 `.github/workflows/job181-cross-service.yml`；当前不会自动阻止两服务契约漂移。
10. **partial AND 风险（高）**：C2 仍可能在部分谓词 unsupported 时用剩余谓词产出 partial。`breakout_20d` 灰度必须坚持三谓词全部 executed；`multi_ma_bullish`/`growth_accelerator` 虽已完整声明，也必须先独立 fixture/canary，不能与首批一起进入 allowlist；不完整模板一律不得加入。

### 8. 最终确认门

只有以下全部完成后才进入 commit/部署：

- 用户确认 7 组（或确认合并 G2+G3）的提交边界与 message。
- G7 v1.1 静态复核通过；另完成 job181 测试/fixture 的 `volume_ratio desc` 与标签列同步，并作出 source freshness 决策。
- §5 三条测试命令及相关项目质量门全绿，保存每条命令的 passed 数与输出摘要。
- 每个 staged commit 自审文件集、diff、敏感信息和 whitespace。
- 部署窗口再次确认两服务基线健康、任务 80 身份和精确 env，再按 fin-data → myfund 顺序执行。

本包只提供可执行清单，不代表上述门槛已经通过。
