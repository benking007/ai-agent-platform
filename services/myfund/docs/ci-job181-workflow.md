# job181 跨服务复跑与 CI workflow 设计

- 文档版本：v1.1（2026-09-09，排序/标签契约一致性修订）

## 1. 目标与边界

job181 是 `breakout_20d` 的确定性 `screen_only` 场景。固定请求日为
`2026-09-07`，fin-data 行情只落到 `2026-09-04`；C2 必须回退到后者，并且
三条 AND 谓词只允许 `600010.SH` 命中。

本场景的主契约是按 `volume_ratio desc` 排序，确定性报告包含“标签”列且每条候选标注
“次日开盘关注”。当前 job181 fixture 对前者只固定了请求字段，对后者尚未覆盖；详见
§2.4，不能把现有黑盒联调误报为排序行为与标签均已验收。

本方案只使用测试临时目录和临时 SQLite，不连接或写入 myfund/fin-data 业务库；
不依赖外部行情、LLM 或子 Agent。仓库当前没有 `.github/workflows`，本阶段仅落地
fixture、myfund 单测和本设计文档，不创建 workflow 文件。

## 2. Fixture 所有权与复跑分层

### 2.1 选择的方案

- fin-data 拥有唯一的数据层 fixture：
  `services/fin_data/tests/fixtures/screen/job181_breakout_20d.sql` 及其 loader。
- myfund 拥有消费侧契约 fixture：
  `services/myfund/tests/fixtures/screen/job181/`。它只保存模板/任务输入、C1 规范输出、
  C2 期望回执和最终结果摘要，不复制 SQL，也不 import fin-data Python 包。
- myfund 快速单测 mock C2 回执，复用 D2 barrier 的临时 run root，验证
  `template/task -> ScreenSpec -> CandidateSnapshot -> deterministic result`。
- 跨服务联调以 fin-data SQL 为源启动真实 C2，再让 myfund 用同一份模板 fixture
  请求 C2；联调必须精确比对 myfund 的 `expected_screen_spec.json` 和
  `expected_receipt.json`，用于发现两边契约漂移。

这样两服务的单测可以独立收集和运行，跨服务依赖只出现在单独的 integration job。

### 2.2 未选择的方案

- 仓库级共享样本目录：会模糊 SQL/回执的服务所有权，并使两个服务的独立 checkout、
  发布和测试收集更困难。当前样本只有一个，不值得新增第三个公共包。
- 在 barrier 测试中内联大段 dict：可运行，但无法单独 diff/复用，且容易与 fin-data
  fixture 静默漂移。
- myfund 单测直接 import `services/fin_data/tests`：两个服务都有顶层 Python 包，测试
  收集顺序和 `sys.path` 会变得脆弱，也把快速单测升级成隐式集成测试。

### 2.3 myfund fixture 内容

| 文件 | 用途 |
| --- | --- |
| `template.json` | job181 任务、`ExecutionProfileV1`、三谓词、`volume_ratio desc` 排序、limit、请求日；当前缺 labels |
| `expected_screen_spec.json` | myfund C1 编译后的完整 `ScreenSpecV1` |
| `expected_receipt.json` | fin-data fixture 的真实 C2 回执语义 |
| `expected_result.json` | 唯一名单、排除名单、快照日期、零 child、确定性终结方式；当前不校验标签列 |

### 2.4 v1.1 契约核对结论

- myfund `template.json` 和 `expected_screen_spec.json` 均为 `volume_ratio desc`，这是跨服务
  主口径；fin-data `test_screen_fixture_job181.py` 仍为 `close_vs_high desc`，待测试代码
  同步。SQL 当前只有一个最终命中样本，即使字段错误也不会暴露顺序差异。
- job181 的 `template.json`、`expected_receipt.json`、`expected_result.json` 和
  `expected_screen_spec.json` 均未断言“次日开盘关注”。独立用例
  `test_declared_sort_orders_mock_receipt_and_labels_candidate_rows` 已覆盖运行时排序和标签列，
  但它不能替代 job181 跨服务证明；job181 labels fixture/断言仍待同步。
- 在上述两项同步并增加至少两个命中候选的顺序断言前，CI 可证明三谓词、日期回退、唯一
  名单与零 LLM/child，但不可声称已完整证明排序行为或标签契约。

## 3. 已落地的 myfund 单测

入口：
`app/tests/test_automation_stage_barrier.py::AutomationStageBarrierTests::test_job181_fixture_replays_barrier_without_llm_or_children`

该用例通过模板 allowlist 打开 barrier，并断言：

1. C1 发给 C2 的请求精确等于 `expected_screen_spec.json`，请求日仍为
   `2026-09-07`，三条谓词都存在且保持 AND 语义，sort 字段为
   `volume_ratio desc`；
2. mock C2 使用真实 fin-data fixture 对应的回执语义，`as_of`、
   `resolved_as_of` 和 `coverage.data_as_of` 均为 `2026-09-04`；
3. typed `CandidateSnapshot` 只含 `600010.SH`，明确排除 `000011.SZ`、
   `000012.SZ`，并冻结 screen spec 与 candidate snapshot；
4. `finalization.method=deterministic_screen`、模型标识为
   `deterministic-screen`、执行 child 数为 0、无 child workspace、无 LLM round；
5. parent/child runner 都是 forbidden stub，任何空转都会立即使测试失败。

该用例当前不读取 labels，也不检查最终表格的“标签”列；标签证据仍来自独立
sort/labels 单测，不能并入 job181 通过结论。

本地安全运行命令：

```bash
cd services/myfund
DB_ENGINE=sqlite ./run_tests.sh \
  app/tests/test_screen_client.py \
  app/tests/test_automation_stage_barrier.py
```

`run_tests.sh` 在 SQLite 模式下为每个测试模块创建独立临时库；本场景自身只写
`TemporaryDirectory` 下的运行产物。

## 4. 真实 C2 跨服务联调脚本

已落地脚本：`services/myfund/scripts/screen_job181_integration.sh`。它是黑盒联调，
不 monkeypatch myfund 的 `execute_screen_spec_sync`。执行步骤如下：

1. 用 fin-data 的 `load_screen_fixture()` 把
   `job181_breakout_20d.sql` 加载到 `mktemp` 临时目录；loader 会拒绝覆盖非空文件。
2. 构建只挂载 `screen_routes.router` 的最小 FastAPI app，并把 route executor 指向
   `ScreenExecutor(ScreenDataStore(tmp_db))`。
3. fin-data 用自身 `.venv` 在预绑定的随机 loopback 端口启动临时 Uvicorn；myfund
   使用自身 `.venv`，并通过 `FIN_DATA_BASE_URL=http://127.0.0.1:<port>` 指向它。
   两进程均强制注入测试 SQLite 配置，不开放公网端口，不读取业务库作为目标。
4. 用 myfund `template.json` 跑 D2 `orchestrate_async`，走真实
   `screen_client -> HTTP POST /api/v1/screen/execute -> fin-data C2`。
5. 服务端记录请求体并与 `expected_screen_spec.json` 精确比较；C2 回执与
   `expected_receipt.json` 精确比较；最终快照/名单/零 LLM、零 child 断言与 myfund
   单测相同。
6. shell `EXIT` trap 停止 Uvicorn 并回收 SQLite 和运行产物。排障时可设
   `JOB181_KEEP_TMP=1` 保留已脱敏的 request/receipt/snapshot/finalization 和服务日志。

仓库根目录运行：

```bash
services/myfund/scripts/screen_job181_integration.sh
```

若未使用仓库内 `.venv`，可通过 `FIN_DATA_PYTHON`、`MYFUND_PYTHON` 分别指定已安装
对应 `requirements.txt` 的解释器。脚本不安装依赖。

## 5. 建议的 GitHub Actions workflow

仓库根目录可引入
`.github/workflows/job181-cross-service.yml`，但应由仓库 CI owner 确认 Python 版本、
依赖缓存和 required check 命名后单独提交。本次不创建该文件。

### 5.1 触发与最小权限

```yaml
name: job181-cross-service
on:
  workflow_dispatch:
  pull_request:
    paths:
      - services/myfund/**
      - services/fin_data/**
      - .github/workflows/job181-cross-service.yml
permissions:
  contents: read
concurrency:
  group: job181-${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true
```

先用 `workflow_dispatch` 验证 runner 与依赖安装；稳定后把聚合 check
`job181 / gate` 设为 PR required check。paths 必须同时覆盖两个服务，避免只改一侧时
跳过契约验证。

### 5.2 Job 拆分

| Job | 工作目录与命令 | 隔离要求 |
| --- | --- | --- |
| `fin-data-unit` | `services/fin_data`；安装自身 requirements；`python -m pytest -p no:cacheprovider tests/test_screen_fixture_job181.py tests/test_screen_execute.py -q` | fixture 只写 pytest `tmp_path` SQLite；不得配置生产 DB |
| `myfund-unit` | `services/myfund`；安装自身 requirements；运行第 3 节 `DB_ENGINE=sqlite ./run_tests.sh ...` | 每模块独立临时 SQLite；不读取 `.env` 中业务 DB 配置 |
| `job181-integration` | 仓库根目录；安装两服务运行/测试依赖；`services/myfund/scripts/screen_job181_integration.sh` | `needs: [fin-data-unit, myfund-unit]`；随机 loopback 端口；临时 SQLite；禁用 LLM/子 Agent |
| `gate` | 仅汇总前三个 job 的 result | 固定 check 名，供 branch protection 使用 |

每个 job 使用独立虚拟环境或独立 GitHub job，缓存键包含对应 requirements 文件 hash。
不共享可写数据库或 pytest workspace。integration job 只通过已 checkout 的 fixture 与
loopback HTTP 连接两个服务。

### 5.3 门禁断言与失败产物

PR 门禁至少包含：

- 三谓词请求精确匹配且全部 `executed=true`，不能因 unsupported 放宽 AND 条件；
- C1 请求排序固定为 `volume_ratio desc`，fin-data replay 用例同步相同字段；job181 仍
  固定唯一候选，真实排序行为由独立的多候选 sort 用例承担；
- requested `2026-09-07` 与 resolved/data `2026-09-04` 分开且稳定；
- 候选严格等于 `600010.SH`，coverage 为 scanned=3、matched=1、returned=1；
- 快照已落盘并登记 manifest，finalization 为 `deterministic_screen`；
- LLM 调用数、执行 child 数、child workspace 数均为 0；
- 两个排除样本不会出现在名单或最终报告。
- job181 模板/结果 fixture 明确携带 `labels=[次日开盘关注]`，最终报告含“标签”列并逐行
  出现该标签；在 fixture 同步前，此项只由独立单测覆盖，job181 gate 不得宣称通过。

失败时上传脱敏后的四个 JSON 产物和测试日志，保留期建议 7 天；不得上传 `.env`、
数据库凭据或整个工作目录。正常通过不上传 SQLite，降低 CI 数据残留。

## 6. 落地顺序

1. 当前阶段：先把 fin-data replay 排序同步为 `volume_ratio desc`，并给 job181 消费侧
   fixture/断言补齐“次日开盘关注”标签列；再合入两服务 fixture、各自单测、黑盒联调
   脚本与本文档。
2. CI owner 确认后：新增根 workflow，先仅 `workflow_dispatch`，integration job
   直接调用第 4 节脚本。
3. 手动与 `workflow_dispatch` 连续稳定后：打开 PR paths 触发，并将 `job181 / gate` 加入 branch
   protection。
4. 后续扩模板时每个模板使用独立场景 id/fixture，不修改 job181 的固定数据与期望。
