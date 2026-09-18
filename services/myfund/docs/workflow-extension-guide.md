# 工作流扩展开发指南

> 面向：要给自动化工作流「加东西」的开发者/运维——加一个脚本、一个因子、一个数据接口、一种节点类型，或改一条契约。
> 基线：`main@bc134b5`（2026-09-18）。每节先给**现在怎么做**（含必须触碰的文件清单与验收命令），再给**目标态怎么做**（对应 [架构评估](workflow-architecture-review-2026-09-18.md) §6/§7 的阶段）。
> 通用规则：任何改动都跑 `./run_tests.sh tests/test_workflow_contract_parity.py`；触碰冻结契约（`automation-architecture.md` §14）必须同时补断言与 ADR。

---

## 0. 先判断你要加的是什么

| 你想加的 | 类别 | 现状难度 | 看第几节 |
|---|---|---|---|
| 一段取数/计算逻辑，供监听源或脚本节点调用 | 脚本（Capability: script） | 低：两个文件，不改代码 | §1 |
| 一个可读数的因子 | 因子（Capability: factor） | 中：改目录 JSON + fin-data 支持 | §2 |
| 一个可全市场筛选的因子 | 因子（screenable） | 中高：目录 + 代码注册表 + 前端快照 | §2 |
| 让 `data_api` 节点能调某个 fin-data GET 接口 | 数据接口 | 低：目录再生 | §3 |
| 让 `data_api` 节点能调某个 fin-data POST 接口 | 数据接口 + 策略 | 中：白名单/环境放行 | §3 |
| 一种新的节点类型 | 节点 | 高：约 10–12 个文件跨前后端 | §4 |
| 改条件操作符/字段角色/端口类型 | 契约 | 高：契约 + 两端 + ADR | §5 |

---

## 1. 新增脚本（现状：L2+，推荐入口）

### 1.1 现在怎么做

1. **放文件**（二选一）：
   - 模板脚本：`services/myfund/templates/task_scripts/<key>.py` + `<key>.json`；
   - 运维覆盖：`services/myfund/data/scripts/<key>/main.py` + `metadata.json`（优先级更高，`workflow_sentinels.resolve_library_script`）。
   `<key>` 只允许 `[A-Za-z0-9][A-Za-z0-9_-]{0,127}`。
2. **遵守运行协议**（`templates/task_scripts/README.md`、`workflow-sentinels.md` §脚本库）：
   - `python <script>.py --task-id N --params '<JSON>'`（旧轨还会传 `--date`，用 `_common.add_common_args` 兼容）；
   - stdout **只输出一行** JSON：`{"ok": true, "data": {...}}` 或 `{"ok": false, "error": "..."}`；日志走 stderr；
   - 只能依赖 `tasksdk` + 标准库；环境变量只有白名单（`FIN_DATA_BASE_URL`、`MYFUND_TASK_*`、`PYTHONPATH` 等，见 `app/script_subprocess.py`）；不要读 `.env`；
   - 默认 60 秒超时，可被节点 `timeoutSec` 覆盖但受哨兵总预算限制；
   - `params.user_id` 会被强制改写为任务所有者（`scoped_script_params`），不要依赖调用方传入。
3. **写元数据**（`<key>.json`）：

```json
{
  "title": "…", "titleEn": "…",
  "description": "…", "descriptionEn": "…",
  "paramsSchema": {
    "type": "object", "additionalProperties": false,
    "properties": {
      "symbol": {"type": "string", "format": "security", "title": "标的", "titleEn": "Symbol"},
      "market": {"type": "string", "enum": ["A", "HK", "US"], "autoFrom": "symbol"},
      "days":   {"type": "integer", "default": 60, "minimum": 1, "maximum": 2000}
    },
    "required": ["symbol"]
  },
  "outputs": [
    {"path": "last",  "type": "number", "label": "最新价", "labelEn": "Last", "unit": "元", "example": 1272.75, "role": "threshold"},
    {"path": "ma20",  "type": "number", "label": "二十日均线", "labelEn": "MA20", "unit": "元", "example": 1297.56, "role": "base"},
    {"path": "macd_cross", "type": "string", "label": "MACD交叉", "labelEn": "MACD cross", "role": "state",
     "options": [{"value": "golden", "label": "金叉", "labelEn": "Golden cross"}, {"value": "dead", "label": "死叉", "labelEn": "Dead cross"}]},
    {"path": "as_of", "type": "string", "label": "数据日期", "labelEn": "As of", "role": "meta"}
  ],
  "watchVisible": false,
  "internal": false
}
```

   **契约要点**（由 `tests/test_workflow_contract_parity.py` 守护）：
   - `role ∈ {threshold, base, state, meta}`；`state` 必须带双语 `options`；`object/array` 类型必须是 `meta`；
   - `watchVisible: true` 的脚本必须有 `paramsSchema` 与非空 `outputs`；`internal: true` 不得 `watchVisible`；
   - 数值参数给 `maximum`，并在脚本内 clamp（P2-2 教训：超大参数会把快照撑爆）。
4. **可选**：`notify: {"modes": ["direct", "harness"], "template": "…", "actionLine": "…"}` 声明直接通知模板（参考 `redk_guard.json`，机制见 `workflow-dual-trigger.md` §5）。
5. **验收**：
   - `./run_tests.sh app/tests/test_script_library_metadata.py app/tests/test_script_fields.py tests/test_workflow_contract_parity.py`
   - 手工：`GET /api/automations/script-library` 能看到条目；建一个含 `watch` 的任务后 `POST /api/automations/{id}/watch/test` 返回 `scriptFields`；
   - 若脚本需要出现在监听源下拉，把 `watchVisible` 改为 `true`（无需改代码）。
6. **同步文档**：`automation-architecture.md` §7.1 脚本计数；若新增字段角色/枚举，§6.2。

### 1.2 目标态（Phase 2 后）

- 元数据多一个 `version`，内容 hash 自动进 run 快照；
- `watchVisible/internal` 合并为 `exposure`，服务端保存期强制；
- 脚本以 `script:<key>` 出现在能力目录，前端不再内置任何脚本清单。

---

## 2. 新增因子

### 2.1 现在怎么做

**只读数（`data_factor` 节点直接读）**

1. 在 `services/myfund/data/factors/factor_catalog.json` 加一条，必填字段见 `app/factor_catalog.py` `_REQUIRED_FIELDS`（`factor_key/display_name/display_name_en/category/subcategory/scope/coverage/source/enabled…`）。`factor_key` 一旦发布不可改名。
2. 保证 fin-data 能提供：Tushare 因子走 `/api/v1/tushare/factor/value`；本地/复合因子按 `source` 走对应路径（`app/factor_insight.py` `build_factor_insight`）。
3. 想让对话/子代理也能「#因子」召回：补 `intent_keywords`、`aliases`；分组按 `category/subcategory` 自动归入 `factor_group:*`（`factor-library-taxonomy.md` §2）。
4. **前端**：同步 `apps/myfund-web/src/data/dataFactors.js`（仓内无生成脚本，手工加条目：`labelZh/labelEn` = `display_name*` 去 `#` 前缀，`source` = `factor_catalog/<source>`）。漏同步会被 `tests/test_workflow_catalog_drift.py` 抓住（前端键集必须等于目录 ∪ 谓词注册表）。
5. 验收：`./run_tests.sh tests/test_factor_catalog_taxonomy.py tests/test_factor_insight.py app/tests/test_workflow_runner.py`；画布 `data_factor` 选到该因子并试跑。

**可筛选（`data_factor` 带 `condition` → 全市场筛选）**

6. 在 `app/screen_spec.py` `PREDICATE_FIELD_REGISTRY` 注册谓词字段（`source/windows/units/ops`），并确认 fin-data `POST /api/v1/screen/execute` 支持（`services/fin_data/services/screen_executor.py` 同源副本需同步）。
7. `dataFactors.js` 同步为 `source: screen_spec/<registry.source>` 条目并填 `ops/units/window/valueType/enumOptions`（手工）。同一个键同时在目录与注册表时**以注册表为准**（`rsi` 曾因此丢失筛选能力）；漂移守护会逐项比对 ops/windows/units。
8. 验收：`tests/test_factor_screen.py`、`app/tests/test_workflow_runner.py`（screen 分支）、`tests/test_workflow_catalog_drift.py`。

**注意**：读数键与筛选键可能不同（如 `roe_ttm` / `roe`），文档里要把两者都写清。

### 2.2 目标态（Phase 2 后）

- 谓词注册并入目录条目（`screenable/windows/ops/units`），`PREDICATE_FIELD_REGISTRY` 由目录派生或有一致性测试；
- 目录条目带 `version`；前端目录由生成器产出或运行时拉取 `capability-catalog?kind=factor`；
- 节点上的标的显式绑定（图级 `inputs.symbol`），不再从 prompt 正则抽码。

---

## 3. 让 `data_api` 节点用上一个 fin-data 接口

### 3.1 现在怎么做

**GET 数据面接口**

1. 路径必须满足 `/api/v1/` 前缀、每段只含 `[A-Za-z0-9_.-]`、不含 `admin/cron/jobs/mirror/data-mirror/quality/internal/debug` 段（`app/workflow_runner.py` `fin_request_policy_error`）。满足即可运行，不需改代码。
2. 让它「可选」：
   - 后端目录：`python scripts/generate_fin_data_index.py`（更新 `FIN_DATA_CATALOG.json`，供代理工具与策略用）；
   - 前端目录：更新 `apps/myfund-web/src/data/dataInterfaces.js`（`key/labelZh/labelEn/keywords/method/path/note`；仓内无生成脚本）。`method` 必须写对：画布会把目录里的 `POST` 持久化到节点 `data.method`，后端据此选 `_fin_post_json`；写成 GET 的 POST 端点运行期会 405。参数控件来自 `dataInterfaceParams.js`（`apps/myfund-web/scripts/extract-interface-params.mjs` 从 OpenAPI 生成）。
   - 该路由必须存在于 `scripts/fin_data_openapi_baseline.json`（fin-data 路由快照；新路由先刷新基线），否则 `tests/test_workflow_catalog_drift.py` 判为虚构条目。反过来，策略放行的路由若不在前端目录，同一测试也会失败。
3. 缺参行为：fin-data 返回 422 缺 `ts_code/symbol/date` 等时，运行时会从 prompt 抽码/取当日重试一次（`_infer_data_api_params`）；**不要依赖它**，在节点 `params` 里显式填。

**POST 查询型接口**

4. 只读、不改 fin-data 状态的 POST 才可放行。方式：
   - 临时：生产 env 加 `MYFUND_WORKFLOW_FIN_POST_ALLOW=/api/v1/xxx,/api/v1/yyy`；
   - 长期：加入 `_FIN_POST_ALLOW_EXACT`/`_FIN_POST_ALLOW_PREFIXES` 并补 `app/tests/test_workflow_fin_path_policy.py` 用例。
5. 验收：`./run_tests.sh app/tests/test_workflow_fin_path_policy.py app/tests/test_workflow_data_api_params.py tests/test_workflow_catalog_drift.py`。若新增的是**运行期必拒**的条目（路径模板、非查询 POST、非 `/api/v1/` 前缀），漂移测试的账本 `KNOWN_UNCALLABLE` 会报数量变化——这是有意的：先想清楚为什么要让用户选一个跑不通的接口。

### 3.2 目标态（Phase 2 后）

- 一份目录、一个生成器、两端消费；条目带 `method/params_schema/allowlisted/side_effect/freshness`；
- 前端按 `allowlisted` 置灰 POST 端点，「能选不能跑」归零；
- 参数绑定走 Harness/图级变量，不再正则推断。

---

## 4. 新增一种节点类型（现状：L1，慎重）

先问三个问题：能否用现有节点组合表达？能否作为脚本（§1）表达？是否必须让它在执行期有独立语义？只有第三个答案为「是」才加节点。

### 4.1 现在必须触碰的文件（Phase 0/1-A 之后）

**起点是契约**：在 `services/myfund/contracts/workflow-node-contract.json` 的 `node_types` 加一条（`category/singleton/palette/ports/accepts_from`；键顺序即面板顺序），然后 `cd apps/myfund-web && node scripts/sync-workflow-contract.mjs` 重新生成前端副本。类型集合、端口、连线合法性、面板/单例属性从此自动跟随，**不再改任何字面量表或边矩阵**。

| 层 | 文件 | 改什么 |
|---|---|---|
| 契约 | `contracts/workflow-node-contract.json` + 同步生成 `apps/myfund-web/src/lib/workflowContract.js` | 类型条目；若类哨兵还要进 `sentinel.types` |
| 后端 | `app/workflow_runner.py` | `parse_workflow` 中该类型特有的结构约束（如「必须连到 prompt」）与执行阶段（`run_workflow_task`，新增收集/执行函数）。类型集合与边合法性已由契约派生，不用碰 |
| 后端 | `app/workflow_sentinels.py` | 若类哨兵：`validate_node` 字段白名单、`evaluate_sentinels` 分支 |
| 后端 | `app/workflow_signals.py` / `workflow_notifications.py` | 若参与轮询/通知 |
| 前端 | `lib/workflowGraph.js` | `NODE_LABEL_KEYS`、`dataOf`（默认 data 形状，唯一一处）、`nodeSummary` |
| 前端 | `components/WorkflowNodeInspector.jsx` | 新增 `node.type === '<type>'` 分支 |
| 前端 | `lib/workflowReadiness.js`（及 `workflowScheduler.js` 若类哨兵） | 就绪原因 |
| 前端 | `lib/i18n.js` | 中英两份 `workflowNode.*`/`autoEditor.*` 键（注意几处测试钉住了 `autoEditor.*` 键数） |
| 测试 | `tests/test_workflow_node_registry.py` | `LEGACY_INLINE_MATRIX`/`PORT_ONLY_PAIRS` 是 8×8 基准：新增类型后按新契约更新期望，并在样例图里覆盖新配对 |
| 测试 | `app/tests/test_workflow_runner.py`、`lib/workflowGraph.test.js`（`allowedPairs`/`portOnlyPairs`）、`lib/workflowReadiness.test.js` | 行为用例 |
| 文档 | `automation-architecture.md` §3/§14、ADR | 节点表、冻结契约、决策记录（新增类型**必须**有 ADR） |

### 4.2 验收

- `node scripts/sync-workflow-contract.mjs --check` 退出码 0；`tests/test_workflow_contract_parity.py`、`tests/test_workflow_node_registry.py`、`workflowContract.test.js` 通过；
- `parse_workflow` 对含新节点的最小合法图返回正确 5 元组，对每种非法连线返回明确 422 文案；
- 前端 `npm test`、`npm run build`；
- 一条样例任务 JSON 放入 `docs/examples/`。

### 4.3 目标态（Phase 1-C 后）

新增节点＝契约 JSON 一条（已实现）+ `app/workflow/nodes/<type>.py`（在 `NodeSpec` 上实现 `validate/plan/execute`，`parse_workflow` 与执行器按类型分派，不再在中心函数加分支）+ 前端 `lib/workflow/nodes/<type>.js`（配置表单 schema/摘要）+ ADR。

---

## 5. 修改契约（操作符、字段角色、端口类型、图版本）

1. 先写 ADR（`docs/adr/`，状态「提议」），说明动机、兼容策略、回退。
2. 改 `contracts/workflow-node-contract.json` 一处，然后 `node apps/myfund-web/scripts/sync-workflow-contract.mjs` 重新生成前端副本并一并提交。两端常量都是派生的，不要再去改 `workflow_sentinels.OPS`、`workflowScheduler.GATE_OPS` 之类——那些名字还在，但只是契约的投影。例外：新增操作符若需要运算实现，还要在 `workflow_sentinels.NUMERIC_OPS` 补运算（启动期会与 `compare_field_ops` 互检）。
3. 更新 `tests/test_workflow_node_registry.py` 的基准矩阵与 `workflowGraph.test.js` 的 `allowedPairs`（它们是「冻结」的机器表述）；`test_workflow_contract_parity.py` 无需改，它只比对两端与 JSON 是否同源。
4. 图版本变更：在迁移器落地（Phase 3）之前**不要**改 `version`；只能做向后兼容的可选字段新增，并在 `deserializeGraph`/`validate_node` 同步容忍。
5. 同步 `automation-architecture.md` §6/§14 与 `workflow-sentinels.md`。

---

## 6. 常见误区

- **把路由写进 prompt**：现状只能如此（见评估 §4.5），但要意识到这是权宜；Phase 3 提供 `branch` 节点。
- **依赖正则抽码**：`data_factor`/`data_api` 缺标的时会从 prompt 抽第一个 6 位码，多标的或港美股会静默出错；节点上显式填 `symbol/ts_code`。
- **只改前端目录**：前端能选的 POST 端点后端可能拒绝；先看 `fin_request_policy_error`。`tests/test_workflow_catalog_drift.py` 的账本会把「能选不能跑」的数量钉死。
- **直接改 `workflowContract.js`**：它是生成文件，测试会逐字节比对；只改 JSON 再跑同步脚本。
- **前端 `canConnect` 放行了、后端 422**：Phase 1-B 起两端同读契约 `accepts_from`，若再出现说明有人在一端硬编码了规则。
- **给 `object` 字段标 `state`**：契约测试会拒绝；数组/字典一律 `meta`。
- **直接改 `automation_task.definition` 列**：绑定 strategy revision 的任务运行时以 revision 为准，必须走保存 API 或 `sync_automation_strategy_from_task`。
