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
| 一个可全市场筛选的因子 | 因子（screenable） | 中：`screenable_fields.json` + fin-data 支持 + 再生前端快照 | §2 |
| 让 `data_api` 节点能调某个 fin-data GET 接口 | 数据接口 | 低：目录再生 | §3 |
| 让 `data_api` 节点能调某个 fin-data POST 接口 | 数据接口 + 策略 | 中：白名单/环境放行 | §3 |
| 一种新的节点类型 | 节点 | 中高：契约 + 后端 1 模块 + 前端检查器/文案 | §4 |
| 改条件操作符/字段角色/端口类型 | 契约 | 高：契约 + 两端 + ADR | §5 |

---

## 1. 新增脚本（现状：L2+，推荐入口）

### 1.1 现在怎么做

1. **放文件**（二选一）：
   - 模板脚本：`services/invstbot/templates/task_scripts/<key>.py` + `<key>.json`；
   - 运维覆盖：`services/invstbot/data/scripts/<key>/main.py` + `metadata.json`（优先级更高，`workflow_sentinels.resolve_library_script`）。
   `<key>` 只允许 `[A-Za-z0-9][A-Za-z0-9_-]{0,127}`。
2. **遵守运行协议**（`templates/task_scripts/README.md`、`workflow-sentinels.md` §脚本库）：
   - `python <script>.py --task-id N --params '<JSON>'`（旧轨还会传 `--date`，用 `_common.add_common_args` 兼容）；
   - stdout **只输出一行** JSON：`{"ok": true, "data": {...}}` 或 `{"ok": false, "error": "..."}`；日志走 stderr；
   - 只能依赖 `tasksdk` + 标准库；环境变量只有白名单（见 `app/script_subprocess.py`）。其它脚本仍可继承 `FIN_DATA_BASE_URL`；`tech_snapshot` 和 `metals_snapshot` 会去掉它。不要读 `.env`；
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
   - 建议写 `"version": "1.0.0"`（缺省亦为 1.0.0）；内容 hash 自动进 run 的 `NodeResult.capability`；
   - 数值参数给 `maximum`，并在脚本内 clamp（P2-2 教训：超大参数会把快照撑爆）。
4. **可选**：`notify: {"modes": ["direct", "harness"], "template": "…", "actionLine": "…"}` 声明直接通知模板（参考 `redk_guard.json`，机制见 `workflow-dual-trigger.md` §5）。
5. **验收**：
   - `./run_tests.sh app/tests/test_script_library_metadata.py app/tests/test_script_fields.py tests/test_workflow_contract_parity.py tests/test_workflow_phase23.py`
   - 手工：`GET /api/automations/script-library` 与 `GET /api/automations/workflow/capability-catalog?kind=script` 能看到条目；建一个含 `watch` 的任务后 `POST /api/automations/{id}/watch/test` 返回 `scriptFields`；
   - 若脚本需要出现在监听源下拉，把 `watchVisible` 改为 `true`（无需改代码）。**保存期强制**：非 `watchVisible` 的脚本不能配在 `watch` 节点上（422）。
6. **同步文档**：`automation-architecture.md` §7.1 脚本计数；若新增字段角色/枚举，§6.2。

### 1.2 目标态（Phase 2 后，已落地部分）

- ✅ 元数据 `version`，内容 hash 自动进 run 快照（`capability@version#hash`）；
- ✅ 保存期强制 `exposure.watch`（由 `watchVisible` 派生）；`internal` 仍是独立字段；
- ✅ 脚本以 `script:<key>` 出现在 `capability-catalog`；前端脚本下拉仍走 `script-library`（不是内置清单）。
- 仍待：元数据 JSON Schema 化、旧轨进入维护态。

---

## 2. 新增因子

### 2.1 现在怎么做

**只读数（`data_factor` 节点直接读）**

1. 在 `services/invstbot/data/factors/factor_catalog.json` 加一条，必填字段见 `app/factor_catalog.py` `_REQUIRED_FIELDS`（`factor_key/display_name/display_name_en/category/subcategory/scope/coverage/source/enabled…`）。`factor_key` 一旦发布不可改名。
2. 保证 fin-data 能提供：Tushare 因子走 `/api/v1/tushare/factor/value`；本地/复合因子按 `source` 走对应路径（`app/factor_insight.py` `build_factor_insight`）。
3. 想让对话/子代理也能「#因子」召回：补 `intent_keywords`、`aliases`；分组按 `category/subcategory` 自动归入 `factor_group:*`（`factor-library-taxonomy.md` §2）。
4. **前端**：`cd apps/myfund-web && node scripts/generate-data-factors.mjs`（由 `factor_catalog.json ∪ screenable_fields.json` 生成 `src/data/dataFactors.js`）。漏同步会被 `tests/test_workflow_catalog_drift.py` 的 `--check` 抓住（前端键集必须等于目录 ∪ 谓词注册表）。
5. 验收：`./run_tests.sh tests/test_factor_catalog_taxonomy.py tests/test_factor_insight.py app/tests/test_workflow_runner.py tests/test_workflow_catalog_drift.py`；画布 `data_factor` 选到该因子并试跑。

**可筛选（`data_factor` 带 `condition` → 全市场筛选）**

6. 在 `services/invstbot/data/factors/screenable_fields.json` 加一条（`factor_key/source/windows/units/ops`），`PREDICATE_FIELD_REGISTRY` 由此派生，不必改 `screen_spec.py`。并确认 fin-data `POST /api/v1/screen/execute` 支持（`services/fin_data/services/screen_executor.py` 同源副本需同步）。
7. 再跑 `node scripts/generate-data-factors.mjs`。同一个键同时在目录与可筛选表时**以可筛选表为准**（`rsi` 曾因此丢失筛选能力）；漂移守护会逐项比对 ops/windows/units。
8. 验收：`tests/test_factor_screen.py`、`app/tests/test_workflow_runner.py`（screen 分支）、`tests/test_workflow_catalog_drift.py`、`tests/test_workflow_phase23.py`。

**注意**：读数键与筛选键可能不同（如 `roe_ttm` / `roe`），文档里要把两者都写清。

### 2.2 目标态（Phase 2 后，已落地部分）

- ✅ 谓词注册独立为 `screenable_fields.json`，`PREDICATE_FIELD_REGISTRY` 由目录派生；
- ◐ 目录条目 `version` 缺省 1.0.0（Capability stamp）；前端因子目录由生成器产出，亦可 `capability-catalog?kind=factor`；
- 仍待：节点上的标的显式绑定（图级 `inputs.symbol` 已可声明，缺省仍从 prompt 正则抽码）。

---

## 3. 让 `data_api` 节点用上一个 fin-data 接口

### 3.1 现在怎么做（Phase 2-A 之后，见 [ADR-0002](adr/0002-workflow-data-api-visible-face-equals-runnable-face.md)）

**心智模型**：`dataInterfaces.js` 是 fin-data 的**全量清单**；画布上能选的是清单里**通过请求策略**的子集（`src/lib/finRequestPolicy.js` 的 `WORKFLOW_DATA_INTERFACES`），策略参数来自契约 `contracts/workflow-node-contract.json` 的 `data_api` 节，后端 `app/workflow/fin_policy.py` 用同一份参数判定。所以「能选」与「能跑」是同一个集合，你只需让路由进入清单并满足策略。

**GET 数据面接口**

1. 路径满足契约 `data_api`：`/api/v1/` 前缀、每段匹配 `path_segment_pattern`、不含 `deny_segments`（`admin/cron/jobs/mirror/data-mirror/quality/internal/debug`）。满足即可运行，不需改代码。
2. 让它「可选」：
   - 后端目录：`python scripts/generate_fin_data_index.py`（更新 `FIN_DATA_CATALOG.json`，供代理工具与策略用）；
   - 前端清单：更新 `apps/myfund-web/src/data/dataInterfaces.js`（`key/labelZh/labelEn/keywords/method/path/note`；仓内无生成脚本）。`method` 必须写对：画布会把清单里的 `POST` 持久化到节点 `data.method`，后端据此选 `_fin_post_json`。参数控件来自 `dataInterfaceParams.js`（`apps/myfund-web/scripts/extract-interface-params.mjs` 从 OpenAPI 生成），**路径参数（`in=path`）也在其中**，检查器会把它们渲染为必填项。
   - 该路由必须存在于 `scripts/fin_data_openapi_baseline.json`（fin-data 路由快照；新路由先刷新基线），否则 `tests/test_workflow_catalog_drift.py` 判为虚构条目。反过来，策略可运行的路由若不在清单，同一测试也会失败。
3. **模板路径**（`/api/v1/kline/stock/{code}`）：直接可用。运行期 `bind_fin_path_template` 用节点 `params.code` 替换 `{code}`，并把 `code` 从查询串里拿掉；实参必须是合法路径段。缺 `ts_code/symbol/code/stock_code` 时从任务目标抽码、缺 `date/trade_date/start_date/end_date` 时取当日（名字表在契约 `path_param_inference`）；其它槽位（`source_id/leader_id/tool_name/filename/…`）必须显式填，否则前端亮 `missingPathParam`、运行期一行「缺少必填参数」说明且不发请求。
4. 查询串缺参：fin-data 返回 422 缺 `ts_code/…` 时运行时同样推断并重试一次（`_infer_data_api_params`）；**不要依赖它**，在节点 `params` 里显式填。

**POST 查询型接口**

5. 只读、不改 fin-data 状态的 POST 才可放行：写入契约 `data_api.post_allow_exact`（或 `post_allow_prefixes`），`node apps/myfund-web/scripts/sync-workflow-contract.mjs` 重新生成前端副本，补 `app/tests/test_workflow_fin_path_policy.py` 用例。生产应急可用 `MYFUND_WORKFLOW_FIN_POST_ALLOW=/api/v1/xxx,/api/v1/yyy`，但前端目录**不会**因此显示它——应急阀不是产品配置。
6. 验收：`./run_tests.sh app/tests/test_workflow_fin_path_policy.py app/tests/test_workflow_fin_path_binding.py app/tests/test_workflow_data_api_params.py tests/test_workflow_catalog_drift.py tests/test_workflow_contract_parity.py` + `cd apps/myfund-web && npm test`。漂移测试会把两端策略对 fin-data 全部路由逐条比对——任何一端单独改规则都会在这里失败。

**不要做的事**

- 不要为 `/flash/*`、`/onepage` 之类 `/api/v1/` 之外的路由开前缀例外（ADR-0002 第 4 条）：快讯走 `GET /api/v1/composite/a-share-news` 或 `GET /api/v1/sources/{source_id}/latest`；一页纸数据走 `POST /api/v1/composite/onepage/interpret`。
- 不要手工从 `dataInterfaces.js` 删条目来「隐藏」接口：隐藏由策略派生；删条目会让「策略可运行的路由必须可选」测试失败。

### 3.2 目标态（Phase 2 后续）

- ✅ Capability 适配：`data_api:<METHOD>:<path>`，`side_effect` 运行期派生（GET=read；策略拒绝的 POST=write），`exposure.canvas` = 策略可运行；
- 仍待：一份目录、一个生成器、两端消费；参数绑定走 Harness/图级变量（`{{vars.symbol}}` 已可在 template 里用）。

---

## 4. 新增一种节点类型（现状：后端 L2 / 前端 L1，慎重）

先问三个问题：能否用现有节点组合表达？能否作为脚本（§1）表达？是否必须让它在执行期有独立语义？只有第三个答案为「是」才加节点。

### 4.1 现在必须触碰的文件（Phase 1-C 之后）

**起点是契约**：在 `services/invstbot/contracts/workflow-node-contract.json` 的 `node_types` 加一条（`category/singleton/palette/ports/accepts_from`；键顺序即面板顺序），然后 `cd apps/myfund-web && node scripts/sync-workflow-contract.mjs` 重新生成前端副本。类型集合、端口、连线合法性、面板/单例属性从此自动跟随，**不再改任何字面量表或边矩阵**。

| 层 | 文件 | 改什么 |
|---|---|---|
| 契约 | `contracts/workflow-node-contract.json` + 同步生成 `apps/myfund-web/src/lib/workflowContract.js` | 类型条目；若类哨兵还要进 `sentinel.types`；材料类设 `category: material` |
| 后端 | `app/workflow/nodes/<type>.py` | **必做**：定义 `HANDLER`（`NodeHandler` 子类实例，`type` 与文件名一致）。覆盖需要的钩子：`validate_node`（连线前字段）、`validate_linked`（图内位置）、`compile`（→ 运行期 spec）、材料类再覆盖 `collect`/`join` 与 `material_prefix`/`material_system_extra`/`material_order`。`nodes/__init__.py` 按契约自动发现，缺模块或 `type` 不匹配在导入期报错。图结构层 `graph.py` 不用碰；产品规则不要写回 `plan.py`/`workflow_runner.py` |
| 后端 | `app/workflow/plan.py` 的 `LINKED_RULE_PRECEDENCE` | 仅当新类型的图内约束必须插进既有报错优先级时改（会改变多缺陷图的首条 422，需重写黄金样本） |
| 后端 | `app/workflow_sentinels.py` | 若类哨兵且需要新的字段白名单 / 求值语义（现有三种哨兵已委托 `validate_node`） |
| 后端 | `app/workflow_signals.py` / `workflow_notifications.py` | 若参与轮询/通知 |
| 前端 | `lib/workflowGraph.js` | `NODE_LABEL_KEYS`、`dataOf`（默认 data 形状，唯一一处）、`nodeSummary` |
| 前端 | `components/WorkflowNodeInspector.jsx` | 新增 `node.type === '<type>'` 分支（schema 驱动检查器尚未落地） |
| 前端 | `lib/workflowReadiness.js`（及 `workflowScheduler.js` 若类哨兵） | 就绪原因 |
| 前端 | `lib/i18n.js` | 中英两份 `workflowNode.*`/`autoEditor.*` 键（注意几处测试钉住了 `autoEditor.*` 键数） |
| 测试 | `tests/test_workflow_node_registry.py` | `LEGACY_INLINE_MATRIX`/`PORT_ONLY_PAIRS` 是全类型对基准：新增类型后按新契约更新期望，并在样例图里覆盖新配对。改 `LINKED_RULE_PRECEDENCE` 的既有组顺序会改黄金样本，只允许往第一组**追加** |
| 测试 | `tests/test_workflow_nodes_registry.py`、`tests/test_workflow_parse_golden.py`（有意变更用 `MYFUND_REGEN_GOLDEN=1` 重写并在 PR 解释 diff）、`tests/test_workflow_kernel.py`、`app/tests/test_workflow_runner.py`、`lib/workflowGraph.test.js`、`lib/workflowReadiness.test.js` | 发现 / 黄金样本 / 内核 / 行为 |
| 文档 | `automation-architecture.md` §3/§14、ADR | 节点表、冻结契约、决策记录（新增类型**必须**有 ADR） |

打桩请指向定义模块（`app.workflow.nodes.<type>`、`app.workflow.fin_client`、`app.workflow.harness`），不要打 `app.workflow_runner` 上已搬走的名字。

### 4.2 验收

- `node scripts/sync-workflow-contract.mjs --check` 退出码 0；`tests/test_workflow_contract_parity.py`、`tests/test_workflow_node_registry.py`、`tests/test_workflow_nodes_registry.py`、`workflowContract.test.js` 通过；
- `parse_workflow` 对含新节点的最小合法图返回正确 5 元组，对每种非法连线返回明确 422 文案；黄金样本全绿；
- 一次 run 的 `manifest.json` / 返回值里该节点有 `NodeResult`（[ADR-0003](adr/0003-workflow-node-results-in-manifest.md)）；
- 前端 `npm test`、`npm run build`；
- 一条样例任务 JSON 放入 `docs/examples/`。

### 4.3 目标态（前端 schema 化之后）

新增节点＝契约 JSON 一条 + `app/workflow/nodes/<type>.py`（**已实现**）+ 前端 `lib/workflow/nodes/<type>.js`（配置表单 schema/摘要，待做）+ ADR。`branch` 已按「面板隐藏、不进 sentinel.types」落地。沿边 payload 与 `note` 这类无执行节点仍待。

---

## 5. 修改契约（操作符、字段角色、端口类型、图版本）

1. 先写 ADR（`docs/adr/`，状态「提议」），说明动机、兼容策略、回退。
2. 改 `contracts/workflow-node-contract.json` 一处，然后 `node apps/myfund-web/scripts/sync-workflow-contract.mjs` 重新生成前端副本并一并提交。两端常量都是派生的，不要再去改 `workflow_sentinels.OPS`、`workflowScheduler.GATE_OPS` 之类——那些名字还在，但只是契约的投影。例外：新增操作符若需要运算实现，还要在 `workflow_sentinels.NUMERIC_OPS` 补运算（启动期会与 `compare_field_ops` 互检）。
3. 更新 `tests/test_workflow_node_registry.py` 的基准矩阵与 `workflowGraph.test.js` 的 `allowedPairs`（它们是「冻结」的机器表述）；`test_workflow_contract_parity.py` 无需改，它只比对两端与 JSON 是否同源。
4. 图版本变更：信封 `params.workflow.version` **不要**改（仍为 1）。图演进走 `graph_schema_version` + `migrate_graph`（[ADR-0005](adr/0005-workflow-graph-v2-branch-binding.md)）；前端 `deserializeGraph` 容忍 `graph_schema_version` / `inputs`。
5. 同步 `automation-architecture.md` §6/§14 与 `workflow-sentinels.md`。

---

## 6. 常见误区

- **把路由写进 prompt**：可用隐藏的 `branch` 节点按 trigger 选择下游 Harness（见 `docs/examples/branch-workflow.json`）；检查器只读展示 cases。
- **依赖正则抽码**：`data_factor`/`data_api` 缺标的时会从 prompt 抽第一个 6 位码，多标的或港美股会静默出错；节点上显式填 `symbol/ts_code`，或声明图级 `inputs`。
- **只改前端目录**：画布可选集合由策略派生（`WORKFLOW_DATA_INTERFACES`），改清单不会让被策略拒绝的端点出现；要放行请改契约 `data_api` 节。`tests/test_workflow_catalog_drift.py` 会对两端策略逐路由比对并要求「可选 == 可运行」。
- **在前端或后端单独改 fin-data 请求策略**：两端都是契约 `data_api` 节的投影；单边改动会被漂移测试的逐路由比对抓住。
- **直接改 `workflowContract.js`**：它是生成文件，测试会逐字节比对；只改 JSON 再跑同步脚本。
- **前端 `canConnect` 放行了、后端 422**：Phase 1-B 起两端同读契约 `accepts_from`，若再出现说明有人在一端硬编码了规则。
- **给 `object` 字段标 `state`**：契约测试会拒绝；数组/字典一律 `meta`。
- **在 `workflow_runner` 上打桩已搬走的名字**：`_fin_get_json` / `build_factor_insight` / `render_workflow_report` 等定义已在 `app.workflow.*`；兼容导出只给 import，patch 必须指向定义模块。
- **直接改 `automation_task.definition` 列**：绑定 strategy revision 的任务运行时以 revision 为准，必须走保存 API 或 `sync_automation_strategy_from_task`。
