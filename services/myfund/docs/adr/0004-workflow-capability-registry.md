# ADR-0004：脚本 / 因子 / 数据接口统一为 Capability，run 快照记录 stamp

- 状态：采纳（已落地）
- 日期：2026-09-18
- 关联：[架构评估](../workflow-architecture-review-2026-09-18.md) §4.3 / §6.2(b) / §7 Phase 2；[ADR-0002](0002-workflow-data-api-visible-face-equals-runnable-face.md)

## 背景

三类能力形态相似（key、参数 schema、输出字段、来源、权限、时效），却是三套目录、三种节点、三套加载代码。脚本元数据没有 `version`，run 无法解释「同一 revision 在能力升级后为何结果不同」；`watchVisible` 只在前端下拉过滤，保存期不强制；谓词字段写在 `screen_spec.py` 代码里，新增可筛选因子要改代码。

## 决策

1. **统一形状** `Capability{key, kind, version, content_hash, title, input_schema, output_schema, side_effect, exposure, stamp}`。`stamp` 形如 `key@version#hash`。
2. **三个只读 Provider**（`app/workflow/capabilities/`）：
   - 脚本：`templates/task_scripts/<key>.json` 与 `data/scripts/<key>/metadata.json`，缺省 `version=1.0.0`；`exposure.watch` 来自 `watchVisible`。
   - 因子：`factor_catalog.json` ∪ `data/factors/screenable_fields.json`；`PREDICATE_FIELD_REGISTRY` **由可筛选目录派生**。
   - 数据接口：OpenAPI 基线 × `fin_policy`；`side_effect` 由方法与策略派生（GET=read；策略拒绝的 POST=write）；`exposure.canvas` = 策略可运行（ADR-0002）。**不放行** `/flash/*`、`/onepage`。
3. **目录 API**：`GET /api/automations/workflow/capability-catalog?kind=script|factor|data_api` 与 `GET /api/automations/workflow/node-catalog`。前端因子快照改由仓内 `scripts/generate-data-factors.mjs` 生成，CI `--check`。
4. **保存期强制** `watch` 只能引用 `exposure.watch=true` 的脚本。
5. **run 快照**：`NodeResult.capability` 写入 stamp；解析失败不阻断 run。
6. **不改** `FIN_DATA_CATALOG.json` 结构（`side_effect` 运行期派生，不回写目录）。

## 备选方案

- **运行时拉取前端目录**：减少快照漂移，但首屏依赖 API。本阶段因子仍用生成器快照 + 漂移守护；接口清单仍是 OpenAPI 基线。
- **把谓词并进 `factor_catalog.json`**：会把筛选专用字段（ops/windows/units）塞进读数目录。否决；独立 `screenable_fields.json`，同一 key 以可筛选表为准。

## 后果

- 正面：新增可筛选因子只改 JSON；manifest 能解释能力版本；画布可运行面仍由 ADR-0002 守护。
- 负面：前端因子快照仍需生成器；脚本 `version` 缺省 1.0.0，旧元数据升级后 hash 才会变。
- 兼容：既有任务零变化；非 `watchVisible` 的 watch 节点下次保存 422（保存期强制，运行中的旧任务不受影响直到被打开保存）。

## 验收

- `./run_tests.sh tests/test_workflow_phase23.py tests/test_workflow_catalog_drift.py tests/test_workflow_contract_parity.py`
- `cd apps/myfund-web && node scripts/generate-data-factors.mjs --check && npm test`

## 回退

revert 本分支即可。Provider 只读适配现有文件；删掉后 `PREDICATE_FIELD_REGISTRY` 需回到代码内表。manifest 多出的 `capability` 键无消费者时被忽略。
