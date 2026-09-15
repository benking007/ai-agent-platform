# 工作流哨兵、脚本库与因子 SDK

## 运行契约

仅定义中含 `params.workflow` 图的任务进入新增逻辑。保留现有图版本 `version=1, mode=workflow` 与 `parse_workflow` 的五元素返回契约。保存、修改或启用含图任务均校验节点配置、拓扑及边；未知节点返回明确的“不支持的节点类型”。图仍需提示词节点与一个输出节点。

- `data_script.data = {scriptKey, params, timeoutSec?, note?}`：先执行脚本，再执行既有因子和 data_api 取数。脚本 `data` 加入优先采纳材料；失败/缺失/超时作为材料失败说明，不单独阻断成稿。成功节点的 `hit=null`（没有判定条件）。
- `gate.data = {field, op, value, onMiss:"silent"}`：按反向最短路径找最近的 data_script；同距离多个来源拒绝保存。字段路径 `a.b.c` 按字典键读取，不做字符串/数字强制转换。`op` 支持 eq/ne/gt/gte/lt/lte/contains/truthy；truthy 不要求 value。缺字段、类型不可比较、上游脚本失败都标记 `ok=false,hit=false`，理由明确为“无法判定”。
- `watch.data = {scriptKey, params, intervalSec, field, op, value, cooldownSec?, action}`：intervalSec ≥60，cooldownSec 默认1800，可设0。action 为 trigger_run 或 notify_only。scriptLabel/scriptLabelEn 仅为可选展示信息，不执行、不参与信号身份。
- run 内所有 gate/watch 判定须命中才能进入成稿段；遇到第一个不命中立即收束，后面的哨兵节点记录“已跳过”、durationMs=0。watch 调度轮询仅判定该监听源，命中后 trigger_run 重新执行完整图，因此行情变化或后续 gate 不命中仍可产生 no_hit。
- `no_hit` 原样存入 automation_run.status，finished_at 正常更新，error=NULL，outcome_status=NULL，publishable=false，无 writer、计费、报告文件、artifact 或任何任务通知。审计目录/manifest/events 保留。GET runs / runs/lookup 与执行返回的 `sentinel_results` 包含 `{nodeId,ok,hit,reason,durationMs}`。
- 含 watch 的任务由 watch interval 驱动，不再额外按任务级 schedule_value 起报告；多个 watch 各自轮询并各自冷却。共享 scheduler 的全局/用户并发额度，无新增常驻进程。watch 任务不因一次完整 run 完成而关闭。

## 脚本库

解析优先级：`data/scripts/<scriptKey>/main.py`，缺失时回退 `templates/task_scripts/<scriptKey>.py`。scriptKey 只允许字母数字、下划线和连字符；拒绝路径越界；禁止节点内联代码。

协议：`python main.py --task-id N --params '<JSON>'`；stdout 只能有一行 JSON `{ "ok": true, "data": ... }` 或 `{ "ok": false, "error": "..." }`。日志放 stderr。复用 run_script 的重试、超时与进程组取消。data_script 默认单次超时60秒，watch 固定60秒；重试受总哨兵墙钟预算限制。

环境复用 `_script_base_env` 白名单；FIN_DATA_BASE_URL / MYFUND_FIN_DATA_BASE 在已有白名单内并经回归验证。固定 PYTHONPATH 包含服务根与 app，保证 `import tasksdk`；强制 MYFUND_DISABLE_DOTENV=1，脚本参数不能覆盖环境或导入路径。

可选元数据：库脚本相邻 `metadata.json`，模板脚本同名 `.json`：`{description, paramsSchema}`。缺省 schema 是 object，说明标明未提供参数说明。现有旧协议模板需自行适配 --params，否则按脚本协议失败降级。

提供 `market_quote` 模板及参数 schema；[可直接用于 POST /api/automations 的样例](examples/watch-workflow.json) 使用它。`last>0` 仅作链路冒烟条件，可替换为业务阈值。

## SDK（同一口径）

```python
factor_catalog(query: str = "") -> list[dict]
factor_readings(symbol: str, factors: list[str], *, trade_date: str | None = None,
                window=None, client: FinDataClient | None = None) -> dict
screen_execute(conditions: dict | list, *, universe: dict | None = None,
               sort: dict | None = None, limit: int = 100, as_of: str | None = None,
               client: FinDataClient | None = None) -> dict
```

- 目录直接复用 myfund `load_factor_catalog`，无独立 HTTP 目录端点。
- 单标的读数直接复用工作流 `build_factor_insight`，注入 SDK HTTP 客户端。主端点 GET `/api/v1/tushare/factor/value`；沿用既有日期解析、市场分位及回退路径，返回 factor_insight/v1、insights、gaps 与来源。PEG5Y 的规范键为 `pegh5`，ROE 为 `roe_ttm`（输入 roe 会解析别名）。不会将单期 PEG 冒充 PEG5Y。
- 全市场筛选直接复用工作流 `compile_screen_spec` / `PREDICATE_FIELD_REGISTRY`，POST `/api/v1/screen/execute`。FinDataClient.post 只允许此只读计算端点。目录读数与筛选字段是现有两种注册口径：并非目录中的每个因子都可筛选，例如 ROE 读数键 roe_ttm，而筛选键为 roe；不支持的筛选字段由编译器拒绝。
- 默认/测试 Base URL 为 `http://127.0.0.1:8000`，支持白名单环境覆盖。未修改 fin-data。

## 冷却与 API

signal_state 主键 `(task_id,node_id,signal_key)`；signal_key 是 scriptKey/params/field/op/value 的稳定 SHA256，不含展示信息、轮询间隔、冷却设置或动作。last_fired_at/last_checked_at/fired_at 均为 Unix 时间秒（UTC）。冷却在 `now >= last_fired_at + cooldownSec` 时结束。数据库事务先原子抢占、增加 fire_count，再写 signal_history；并发重复命中仅一个请求有动作资格。冷却内不写命中历史、不起 run、不通知。

动作资格在派发前持久化。通知或 run 派发失败记录在 signal_history.result，冷却仍保留；进程在抢占后、派发前崩溃，也需等冷却结束再命中。这是防重复优先的行为，不承诺跨进程崩溃后恰好一次派发。

- GET `/api/automations/script-library` → `{scripts:[{scriptKey,description,paramsSchema,source}]}`，需登录。
- GET `/api/automations/{task_id}/signals?limit=50&offset=0` → `{signals,total,limit,offset,states}`，仅任务所有者；limit 1–200。
- POST `/api/automations/{task_id}/watch/test` → `{hit,results,materials}`，仅任务所有者；执行完整哨兵段，不建 run、不写信号状态/历史、不成稿、不通知。
- notify_only 直接使用 send_notification 与可达 notify 节点渠道；无该节点时使用任务默认渠道。通知 idempotency_key 包含命中历史 ID，不调用 LLM 摘要。

## 数据库上线与验证

MYSQL_SCHEMA / SQLite SCHEMA 已增加 signal_state、signal_history 和 automation_run.sentinel_results；init_db 接入幂等迁移，包括旧 automation_run.status CHECK 增补 no_hit。MariaDB 列内联 CHECK 使用 MODIFY COLUMN；MySQL 使用替换具名 CHECK。服务启动迁移需对应 DDL 权限，由父代理统一部署；本次只在 myfund_test_local 执行，未重启服务。

定向测试命令见交付消息。SDK 因子验证使用 mock HTTP 与现有真实形状的因子 payload；没有修改或验证 fin-data 生产服务。真实脚本子进程、超时、固定 SDK 路径、白名单环境与本地 MariaDB 冷却并发均有测试。
