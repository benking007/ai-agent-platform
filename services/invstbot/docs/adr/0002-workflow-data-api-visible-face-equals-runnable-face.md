# ADR-0002：工作流数据接口的可见面等于策略可运行面；策略参数入契约，模板路径按节点参数绑定

- 状态：采纳，**已落地**（2026-09-18，分支 `cursor/workflow-phase2a-6d3f`）
- 日期：2026-09-18
- 关联：[ADR-0001](0001-workflow-node-contract-single-source.md)；[架构评估](../workflow-architecture-review-2026-09-18.md) §4.3、§7 Phase 2；[代码审查 2026-09-16](../code-review-2026-09-16.md) P1-1

## 背景

Phase 0-C 的目录漂移守护（`tests/test_workflow_catalog_drift.py`）把前端 `dataInterfaces.js` 钉在 fin-data 路由基线上后，记下了一份「前端能选、运行期必拒」的账本：481 条里 43 条——

| 类别 | 数量 | 例子 | 根因 |
|---|---|---|---|
| 路径模板未替换 | 17 | `GET /api/v1/kline/stock/{code}` | 后端不替换 `{code}`，参数只会进查询串 |
| 非查询型 POST | 18 | `POST /api/v1/paper-trade/runs/execute` | 写操作，策略白名单拒绝（正确） |
| `/api/v1/` 之外 | 8 | `GET /flash/latest`、`GET /onepage` | fin-data 挂在数据面前缀之外的路由 |

其中 `/flash/*` 是「同花顺快讯」原始表的直读接口，`/onepage` 是一页纸 **HTML 页面**（不是数据）。快讯已经由 `GET /api/v1/composite/a-share-news`（聚合 `ths_flash` + ASPD）与 `GET /api/v1/sources/{source_id}/*` 覆盖；一页纸的数据面是 `POST /api/v1/composite/onepage/interpret`（已在白名单）。

同时，策略参数（前缀、拒绝段、POST 白名单）只存在于后端 `workflow_runner.py`，前端无从得知，目录只能「全量展示、运行期再拒」。

## 决策

1. **可见面 = 可运行面**。画布 `data_api` 节点可选的接口集合，定义为 fin-data 全量清单中**通过后端请求策略**的子集；不再有「点得到、跑不通」的条目，账本删除。
2. **策略参数进契约**。`contracts/workflow-node-contract.json` 新增 `data_api` 节：`path_prefix`、`path_segment_pattern`、`path_param_pattern`、`deny_segments`、`post_allow_exact`、`post_allow_prefixes`、`path_param_inference`。后端 `app/workflow/fin_policy.py` 与前端 `src/lib/finRequestPolicy.js` 各自从同一份 JSON 派生**同构判定**，以违规码（`prefix/traversal/template/segment/normalize/deny/post`）对齐；中文文案只在后端一处。
3. **模板路径可运行**。`{name}` / `{name:conv}` 整段模板由节点 `params` 的同名值绑定（`bind_fin_path_template`），绑定进路径的名字不再进查询串 / 请求体；绑定后的具体路径**再过一遍策略**（拒绝段、POST 白名单对实参同样生效）。缺失时按契约 `path_param_inference` 从任务目标（`ts_code/symbol/code/stock_code`）或当日（`date/…`）推断；仍缺则与既有「缺少必填参数」降级路径一致，一行材料说明、不发请求。实参不是合法路径段（含 `/`、`..`、空白等）→「路径参数值非法」，不发请求。
4. **不放行 `/flash/*` 与 `/onepage`**（用户决策 2026-09-18）：前者有等价的 `/api/v1/` 数据面，后者不是数据。策略前缀保持 `/api/v1/`，不为它们开例外。
5. **写操作 POST 不进画布**。19 条（含 `POST /api/v1/paper-trade/positions/{position_id}/close`）继续由白名单拒绝，并因第 1 条从画布消失。
6. **前端就绪灯反映可运行面**：历史图里指向已下架接口的节点显示 `apiNotRunnable`（不静默失败）；模板槽位缺失且不可推断显示 `missingPathParam`；只缺可推断槽位仍为绿灯。

## 后果

- 目录 481 → 画布可选 **454**（下架 27 = 写操作 POST 19 + 前缀外 8）；清单里 18 条模板路由中 **16 条可运行**（`kline/stock/{code}`、`decision/score/{stock_code}`、`sources/{source_id}/*`、`qieman/tools/{tool_name}` 等），其余 2 条（`POST …/positions/{position_id}/close`、`GET /flash/{flash_id:int}`）按第 4/5 条下架；路径参数在检查器里作为必填参数出现（来自 `dataInterfaceParams.js` 的 `in=path` 条目）。
- `dataInterfaces.js` 回归为「fin-data 清单」的角色，不再手工删条目；fin-data 新增数据面路由进入清单后自动可选，新增运维 / 写操作路由自动隐藏。
- 前端目录**不体现** `MYFUND_WORKFLOW_FIN_POST_ALLOW` 环境变量放行的 POST（那是运维应急阀）。要让某个查询型 POST 可选，写入契约 `post_allow_exact` 并重新生成前端副本。
- 保存期行为不变：模板端点仍可保存（历史定义可打开可保存），运行期才要求实参。

## 验收

- `tests/test_workflow_catalog_drift.py`：前端 `finRequestPolicy.js` 与后端 `fin_policy` 对 fin-data **全部路由 × {GET, POST} + 对抗样本**逐条同判；`WORKFLOW_DATA_INTERFACES` == 清单中后端可运行子集；隐藏项只能是 `prefix/post/deny` 三类；每条策略可运行的基线路由都可选；每条可选模板路由的槽位都在参数表里声明为 `in=path, required`。
- `app/tests/test_workflow_fin_path_binding.py`：绑定 / 缺失 / 非法值 / 推断 / 绑定值过策略 / POST 请求体去除绑定名 / 绑定后查询串 422 仍走既有重试。
- `app/tests/test_workflow_fin_path_policy.py`、`app/tests/test_workflow_data_api_params.py`：既有策略与缺参重试行为不变。
- `tests/test_workflow_contract_parity.py`：后端策略常量 == JSON；前端镜像 import 契约副本而非再抄一份白名单。
- `tests/test_workflow_node_registry.py`：契约 `data_api` 节 9 类结构缺陷启动期即 `ContractError`。
- 前端 `finRequestPolicy.test.js`、`workflowReadiness.test.js`。

## 回退

`fin_policy.py` 是纯函数层，`workflow_runner.py` 以旧名（`_FIN_DATA_PREFIX`、`fin_request_policy_error` …）再导出；revert 本分支即回到 Phase 0 状态（账本重新出现）。契约 `data_api` 节删除会让后端启动失败（有意），回退时需同时回退 `contract.py`。
