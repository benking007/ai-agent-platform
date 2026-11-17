# 工作流「产品 / 指标 / 触发」节点设计

状态：Round 1 已收尾：共用读图入口、真实脚本/runner/watch 与历史图回归均通过（2026-09-18）。

三个节点直接加入常规节点库，与原有节点平级。用户手动连接
`产品 → 指标 → 触发 → 提示词 → 输出`，通知仍使用现有节点与渠道。
输出节点继续显示，继续要求恰好一个输出。提示词自动生成后续采用 **AI 生成**，
本轮没有生成接口、按钮或模板生成逻辑。

## 1. 契约与数据

单一事实源为 `contracts/workflow-node-contract.json`。三节点属于展示材料
（`category=material`，`lowering=tech_snapshot_chain`），不注册执行 Handler。
端口复用现有 `dataset`；连线约束来自 `accepts_from`，不增加端口类型。

| 节点 | 上游 | 下游 | data |
|---|---|---|---|
| product / 产品 / Product | 无 | indicator | `{symbol: string}` |
| indicator / 指标 / Indicator | product | trigger | `{field: string, op: string, value: any, value2?: any}` |
| trigger / 触发 / Trigger | indicator | prompt | `{intervalSec: int, dailyLimit: int, offHours: bool, cooldownSec?: int}` |

字段白名单、必填项和基本类型写在各节点的 `data_schema`，两端共同消费。
指标语义校验使用 `templates/task_scripts/tech_snapshot.json` 的 outputs。
`symbol` 使用既有证券搜索；后端沿用 `normalize_security` 推断市场，持久化不要求 market。

- 数值支持 `gt/gte/lt/lte/eq/ne/between/not_between`；常量必须是有限数字，不接受布尔值。
- `between` 为闭区间 `[value, value2]`；`not_between` 为其补集。两个边界必须是数值且下界不大于上界。
- 状态支持 `eq/ne`，值必须来自 outputs 中的枚举；元信息支持非空文本等值条件。
- `compare_field_ops` 保持六种二元比较；区间需要两个常量，不支持 compareField。
  后端互检 `NUMERIC_OPS - RANGE_OPS == compare_field_ops`，并检查区间属于 OPS。
- intervalSec 为整数且至少 60；dailyLimit 为 0–100 整数，0 表示不限；
  offHours 为布尔；cooldownSec 可省略或为非负整数，省略沿用 watch 默认 1800 秒。

## 2. 执行前归一化

`app/workflow/lowering.py::lower_graph` 在副本上操作。首先验证原图节点、契约连线、
重复引用和拓扑，再要求每个产品/指标/触发只有唯一完整链。
可有多条独立链进入同一个提示词，不允许两个产品合流到同一个指标。

```text
保存与展示：product(P) → indicator(I) → trigger(T) → prompt(H)
运行图：  data_script(P, tech_snapshot, params={symbol}) → prompt(H)
          watch(T, tech_snapshot, params={symbol}, I.data, T.data,
                action=trigger_run) → prompt(H)
```

- 产品和触发保留各自 ID；指标吸收到 watch。触发 ID 稳定，提醒历史与每日额度仍关联同一节点。
- 重用被移除的产品出边 ID，避免与用户边 ID 冲突；两条运行分支均连接原提示词。
- 两个源符合现有激活规则：手动/定时执行数据源，watch 命中执行相应 watch，再进入提示词。
  不创建现有契约禁止的 `data_script → watch` 连线。
- 不含展示节点的图直接原样返回；二次归一化不再添加节点或边。
- 保存迁移仍使用 `persist_migrated_graph`，不把运行图写回 definition。
- 已有九类节点的 Handler 与执行器保持原有机制；普通 data_script/watch 图不走转换。
- 区间信号标识包含 value2；旧非区间条件的 signal_key 算法不变。

编译入口 `graph.parse_graph_nodes` 和共用运行期入口
`workflow_sentinels.workflow_graph()` 均接入 lowering。后者覆盖 runner 激活、
哨兵执行、watch 轮询及调度读取，不需要修改 runner 或 signals。
用户于 2026-09-18 批准这处入口修改。

`workflow_graph()` 也被保存接口用作“是否存在图”的探测。lowering 对无效展示图
抛出 `ValueError/TypeError` 时，入口保留原图交由严格编译校验，确保保存仍返回
422，不在图存在性探测阶段变成 500。有效图返回运行副本；旧图保持对象身份；
已归一化图再次读取不增加节点/边。API 保存和执行后数据库中的三节点均保持原样。

## 3. 前端交互

所有新增文案使用 `flow.product.* / flow.indicator.* / flow.trigger.*` 中英键。

- 产品：复用现有证券搜索、键盘选择和防抖。提示为“输入代码或名称，如 600519 / 茅台”。
- 指标：先选择价格/均线/量能/摆动/通道/估值，再选择具体指标。
  outputs 共 39 项，包括 4 项元信息（价格来源、名称、数据时点、复权口径）；不遗漏字段。
  数值显示比较条件与数字输入；区间显示上下限；state 显示等于/不等于与枚举；元信息显示文本输入。
  切换指标重置不适用的条件和旧上界，摘要显示本地化名称及单位。
- 触发：检查间隔支持秒/分钟显示，但只持久化秒；每日次数 0–100；非交易时段开关；
  冷却放在默认收起的高级面板，清空表示沿用默认。
- 节点灯验证配置和完整链关系。序列化保留三节点，不在前端生成底层运行图。
- `sync-workflow-contract.mjs` 同时从 outputs 生成 `src/data/techSnapshotFields.js`，
  `--check` 检查契约和指标目录，防止手抄列表漂移。

## 4. Round 1 实现范围

已实现：契约三节点及 schema、纯函数 lowering、编译路径、区间比较/校验与信号标识、
前端 palette/拖放/契约连线/检查器/中英摘要、生成目录校验、相关测试。
已补齐：共用运行期读图入口、原始展示图的真实脚本/runner/watch 调度集成验收，
以及 122/125 本地历史定义的解析、计划和调度等价性回归。

本轮不做：AI 提示词生成、notify 链路强化、一键铺线、自选/持仓快捷入口。
现有 notify_only 的区间消息渲染不在本轮三节点链路内；新触发节点固定 trigger_run。

## 5. Round 1 收尾验证与证据

### 隔离与真实执行范围

所有后端验证使用本机 MariaDB `myfund_test_local`，测试脚本加锁、逐进程清理测试数据。
新集成模块在 `init_db()` 前强制检查本机地址、库名、MySQL 引擎和测试重置开关。
通知 `app.notify.send_notification` 全程 mock，模型成稿、摘要及计费也 mock；
未访问生产库/生产服务，未提交 Git 或重启服务。

真实执行链路为 TestClient 保存/回读 API → MariaDB →
`run_automation_task_async` / `poll_watches` → `evaluate_sentinels` →
真实 `tech_snapshot.py` 子进程 → 材料 → 报告与 manifest 落盘 → mock 通知。
行情由随机端口的 loopback HTTP 服务提供固定 OHLC/报价（last=112、ma5=111.8），
证券规范化真实推断 `600519.SH → sh600519`。不以市场当日价格或外部模型可用性为测试前提。
`execute_script` 仅 wraps 记录调用，不替换执行。测试结束停用测试任务、清理临时产物并关闭临时 HTTP 服务。

### a–e 定向命令

工作目录 `/root/workspace/ai-agent-platform/services/invstbot`。先固定测试目标：

```bash
export MYFUND_TEST_REMOTE=0 DB_ENGINE=mysql
export MYFUND_DB_HOST=127.0.0.1 MYFUND_DB_PORT=3306 MYFUND_DB_NAME=myfund_test_local
```

以下每个参数都是可单独执行的 unittest 方法；也可作为一次 `run_tests.sh` 的五个参数运行。

```bash
./run_tests.sh \
  tests.test_workflow_simple_runtime.SimpleRuntimeTests.test_a_save_read_preserves_display_nodes_and_invalid_save_is_422 \
  tests.test_workflow_simple_runtime.SimpleRuntimeTests.test_b_manual_real_script_material_report_and_mock_notification \
  tests.test_workflow_simple_runtime.SimpleRuntimeTests.test_c_watch_real_runner_interval_cooldown_quota_and_miss \
  tests.test_workflow_simple_runtime.SimpleRuntimeTests.test_d_between_and_not_between_boundaries_through_poll_and_runner \
  tests.test_workflow_simple_runtime.SimpleRuntimeTests.test_e_historical_122_125_parse_plan_scheduler_unchanged
```

独立执行结果：`modules: 5, failed: 0, elapsed: 17s`；a/b/c/d/e 分别为 3/2/5/5/2 秒。

| 组 | 断言与结果 |
|---|---|
| a | POST 201、GET 200；DB/API 保留 product/indicator/trigger/prompt/output/notify；执行视图为 data_script/watch/prompt/output/notify，幂等；无效指标 PATCH 422 且 DB 不变。通过。 |
| b | 手动运行 completed、DB success；只执行 product 的真实脚本，trigger skipped；材料/落盘报告包含 last=112、ma5=111.8，prompt/output/notify 均 ok，mock 钉钉调用一次；执行后定义不变。通过。 |
| c | `poll_watches` 找到原始展示图；首次命中写 signal_history，node_id=trigger、action=trigger_run，真实 runner 的 trigger=watch、eligible=[trigger]，product skipped。+30s 被 interval 拦截；+60s 判定命中但被 90s 冷却拦截；+120s 第二次运行；+240s 被 dailyLimit=2 拦截。编辑条件更换 signal_key 后仍共享 trigger 的额度。last > 1000 未命中不创建 run；直接 watch 重检返回 no_hit，不成稿、不通知。通过。 |
| d | 对 between/not_between 各跑 last=9/10/20/21，边界 [10,20]：between 为 F/T/T/F，not_between 为 T/F/F/T。8 个真实轮询子用例；4 个命中都进入 runner 并完成、4 个未命中均无 run/通知。通过。 |
| e | 122/125 历史定义完整复制入测试库（用新测试任务 ID，不写原任务）；回读相等。禁用 lowering 的补丁前基线与当前 parse_workflow、完整 WorkflowPlan、runner stages、手动/定时激活、collect_due_tasks、_watch_tasks 均相等；旧图对象身份保留。通过。 |

历史夹具为已有本地运行快照，不是从生产库新导出，也不声称代表生产任务的最新定义：

| 任务 | 快照来源 | definition SHA-256（排序键、UTF-8、紧凑 JSON） |
|---|---|---|
| 122 | `data/workspaces/15/automation/122/1088/manifest.json` | `263d02680d1063ecdfccf58baf6ef9ade5d6db6b50ec1f8ef03c52da835f05af` |
| 125 | `data/workspaces/15/automation/125/1110/manifest.json` | `1797659086da2fa5f68cc58a1dab5e2491f99ea503ee33b4333d190130953028` |

夹具保存在 `tests/fixtures/workflow/historical/task_122.json` 和 `task_125.json`，测试核对哈希。
e 验证解析/计划/调度，不执行历史 stock_meta/redk_guard/trend_scan 的外部行情查询。

### 回归命令

```bash
./run_tests.sh tests/test_workflow_lowering.py \
  tests/test_workflow_contract_parity.py tests/test_workflow_nodes_registry.py \
  tests/test_workflow_node_registry.py tests/test_workflow_catalog_drift.py \
  tests/test_workflow_graph_layer.py tests/test_workflow_parse_golden.py \
  tests/test_workflow_kernel.py tests/test_workflow_phase23.py \
  tests/test_workflow_dual_trigger.py app/tests/test_workflow_runner.py \
  app/tests/test_workflow_compare_fields.py app/tests/test_workflow_sentinels.py \
  tests/test_workflow_simple_runtime.py

.venv/bin/ruff check app/workflow/contract.py app/workflow/graph.py \
  app/workflow/lowering.py app/workflow/nodes/__init__.py \
  app/workflow/nodes/data_script.py app/workflow_sentinels.py \
  tests/test_workflow_lowering.py tests/test_workflow_contract_parity.py \
  tests/test_workflow_nodes_registry.py tests/test_workflow_node_registry.py \
  tests/test_workflow_simple_runtime.py
.venv/bin/ruff format --check app/workflow/contract.py app/workflow/graph.py \
  app/workflow/lowering.py app/workflow/nodes/__init__.py \
  app/workflow/nodes/data_script.py app/workflow_sentinels.py \
  tests/test_workflow_lowering.py tests/test_workflow_contract_parity.py \
  tests/test_workflow_nodes_registry.py tests/test_workflow_node_registry.py \
  tests/test_workflow_simple_runtime.py

cd /root/workspace/ai-agent-platform/apps/myfund-web
npm test
npm run build
node scripts/sync-workflow-contract.mjs --check
node scripts/generate-data-factors.mjs --check
```

结果：后端原 13 组 + 新增集成组 **14/14 通过，0 失败，37 秒**。
前端 **832/832**、build（1170 modules，12.09 秒）、两个生成脚本
`--check` 已通过；Ruff check + format --check（11 个相关 Python 文件）通过。
首轮新增集成测试仅因测试读取产物相对路径错误出现 2 个错误，修正测试后 5/5 通过（9 秒）。
本轮无前端代码修改。

## 6. 下轮

Round 2：接入 AI 提示词草稿接口及按钮，输入上游产品、指标条件与触发频率。
Round 3：通知链路体验、区间条件的旧 notify_only 格式化、一键铺线。
