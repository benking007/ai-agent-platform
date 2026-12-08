# 工作流哨兵、脚本库与因子 SDK

## 运行契约

仅定义中含 `params.workflow` 图的任务进入新增逻辑。保留现有图版本 `version=1, mode=workflow` 与 `parse_workflow` 的五元素返回契约。保存、修改或启用含图任务均校验节点配置、拓扑及边；未知节点返回明确的“不支持的节点类型”。图仍需提示词节点与一个输出节点。

- `data_script.data = {scriptKey, params, timeoutSec?, note?}`：先执行脚本，再执行既有因子和 data_api 取数。脚本 `data` 加入优先采纳材料；失败/缺失/超时作为材料失败说明，不单独阻断成稿。成功节点的 `hit=null`（没有判定条件）。
- `gate.data = {field, op, value?, compareField?, onMiss:"silent"}`：按反向最短路径找最近的 data_script；同距离多个来源拒绝保存。字段路径 `a.b.c` 按字典键读取。常量比较保留原有类型，不强制转换；`op` 支持 eq/ne/gt/gte/lt/lte/contains/truthy，除 truthy 外需要 value 或 compareField。缺字段、类型不可比较、上游脚本失败都标记 `ok=false,hit=false`，附具体原因。字段比较规则见下节。
- `watch.data = {scriptKey, params, intervalSec, field, op, value?, compareField?, cooldownSec?, offHours?, action}`：intervalSec ≥60，cooldownSec 默认1800，可设0。action 为 trigger_run 或 notify_only。offHours 必须为布尔值，默认 false（仅交易时段执行），true 允许非交易时段执行。scriptLabel/scriptLabelEn 仅为可选展示信息，不执行、不参与信号身份。
- run 内所有 gate/watch 判定须命中才能进入成稿段；遇到第一个不命中立即收束，后面的哨兵节点记录“已跳过”、durationMs=0。watch 调度轮询仅判定该监听源，命中后 trigger_run 重新执行完整图，因此行情变化或后续 gate 不命中仍可产生 no_hit。
- `no_hit` 原样存入 automation_run.status，finished_at 正常更新，error=NULL，outcome_status=NULL，publishable=false，无 writer、计费、报告文件、artifact 或任何任务通知。审计目录/manifest/events 保留。GET runs / runs/lookup 与执行返回的 `sentinel_results` 包含 `{nodeId,ok,hit,reason,durationMs}`。
- 含 watch 的任务由 watch interval 驱动，不再额外按任务级 schedule_value 起报告；多个 watch 各自轮询并各自冷却。共享 scheduler 的全局/用户并发额度，无新增常驻进程。watch 任务不因一次完整 run 完成而关闭。

## 脚本库

解析优先级：`data/scripts/<scriptKey>/main.py`，缺失时回退 `templates/task_scripts/<scriptKey>.py`。scriptKey 只允许字母数字、下划线和连字符；拒绝路径越界；禁止节点内联代码。

协议：`python main.py --task-id N --params '<JSON>'`；stdout 只能有一行 JSON `{ "ok": true, "data": ... }` 或 `{ "ok": false, "error": "..." }`。日志放 stderr。复用 run_script 的重试、超时与进程组取消。data_script 默认单次超时60秒，watch 固定60秒；重试受总哨兵墙钟预算限制。

环境复用 `_script_base_env` 白名单。其它任务脚本仍可继承 `FIN_DATA_BASE_URL` / `MYFUND_FIN_DATA_BASE`。例行脚本 `tech_snapshot`、`metals_snapshot` 启动时去掉这两项，只保留 `FINANCEDB_BASE_URL` / `FINANCEDB_API_KEY`。固定 PYTHONPATH 包含服务根与 app，保证 `import tasksdk`；强制 MYFUND_DISABLE_DOTENV=1，脚本参数不能覆盖环境或导入路径。

可选元数据：库脚本相邻 `metadata.json`，模板脚本同名 `.json`：`{description, paramsSchema, outputs}`。缺省 schema 是 object，说明标明未提供参数说明。共用 `_common.add_common_args` 的模板以及 `fetch_quote` 同时接受 `--param` 和 `--params`，`--date` 可省略；原有任务包调用方式保持兼容。

提供 `market_quote` 模板及参数 schema；[可直接用于 POST /api/automations 的样例](examples/watch-workflow.json) 使用它。`last>0` 仅作链路冒烟条件，可替换为业务阈值。

### 输出声明与字段发现

`tech_snapshot`、`market_quote`、`fetch_quote`、`fetch_kline`、`fetch_moneyflow`、`fetch_news`、`fetch_industry`、`fetch_multi` 均提供 `paramsSchema` 和 `outputs`。输出声明格式为 `{path,type,label,labelEn,unit,example,role,options?}`，相对脚本成功结果的 `data`，例如 `last`，不含 `data.` 前缀。

### 字段比较与语义分类

watch 和 gate 共用 `compare` 求值，保存、修改、启用和 `POST /api/automations/{task_id}/watch/test` 均接受可选字符串 `compareField`。存在该键时只允许 gt/gte/lt/lte/eq/ne，不再要求 value。两侧均从同一份脚本结果 `data` 读取；gate 使用最近上游 data_script 的结果，watch 使用自身脚本结果，不读取缓存或其他节点读数。两侧允许数字及可转换的数值字符串，使用有限浮点数比较；布尔值、非数值、NaN、无穷、缺失、null 和空串均降级为 `ok=false,hit=false`，不抛出求值异常。有效但不满足条件时为 `ok=true,hit=false`。

```json
{"field":"last","op":"lt","compareField":"ma20","onMiss":"silent"}
```

reason 样例：

- `last lt ma20：命中（1272.75 < 1297.563）`
- `last lt ma20：未命中（1300 < 1297.563）`
- `last lt ma20：读数缺失（ma20 为空）`
- `last lt ma20：读数无效（last 不可转为有限数值）`
- 二者共存：`last lt ma20：命中（1272.75 < 1297.563）；compareField 优先，已忽略 value`。即使比较字段缺失也不回退 value，原因仍附优先级说明。

role 表示前端选项语义，不限制后端字段路径：threshold 可作为左侧阈值判定字段，base 只作为右侧比较对象，state 使用 options 选择枚举常量，meta 不进入选项。旧配置及字段发现缓存无 role 时，前端按 threshold 处理。script-library 已完整透传声明中的 role/options，缓存字段仍不补造这些元数据。前端合并试跑字段时应保留声明的 role/options；不得用无 role 的发现结果覆盖声明语义。

| tech_snapshot role | 字段 |
| --- | --- |
| threshold（18） | last、change_percent、macd_dif、macd_dea、macd_hist、kdj_k、kdj_d、kdj_j、rsi6、rsi14、turnover_rate、volume_ratio、pe_ttm、pe、pb、total_mv、vol、vol_ratio_5d |
| base（9） | ma5、ma10、ma20、ma60、vol_ma5、boll_upper、boll_mid、boll_lower、prev_close |
| state（8） | price_vs_ma20、ma_align、ma5_cross_ma20、macd_cross、kdj_cross、boll_pos、boll_break、vol_state |
| meta（4） | name、as_of、adj、price_source |

8 个 state 字段均提供 `{value,label,labelEn}` 枚举。其它 7 个脚本：数值字段标 threshold，`prev_close`（含 `quote.prev_close`）标 base；标识、时间、来源、对象/数组和执行配置标 meta，没有封闭枚举的不添加 options。共 119 个声明字段（threshold 39、base 12、state 8、meta 60）。

前端构建器实际位于 `apps/myfund-web`，超出本次 `services/myfund/**` 修改边界。此处交付后端契约与元数据，前端负责角色过滤、枚举显示、比较对象选择以及无 role 默认 threshold；本次不修改或验证前端实现。

字段比较定向验证（服务目录执行，仅本地 `myfund_test_local`）：

```bash
MYFUND_TEST_REMOTE=0 DB_ENGINE=mysql MYFUND_DB_HOST=127.0.0.1 \
MYFUND_DB_PORT=3306 MYFUND_DB_NAME=myfund_test_local ./run_tests.sh \
  app/tests/test_workflow_compare_fields.py app/tests/test_workflow_sentinels.py \
  app/tests/test_script_library_metadata.py app/tests/test_script_fields.py \
  app/tests/test_workflow_runner.py tests/test_tech_snapshot.py \
  app/tests/test_fetch_multi_script.py
```

覆盖 7 个模块、175 个测试方法，其中新增 12 个方法。首轮两个测试契约问题修正后，使用同一环境参数重跑 `app/tests/test_workflow_compare_fields.py app/tests/test_workflow_sentinels.py tests/test_tech_snapshot.py`，3 个模块 / 53 个方法全部通过，耗时 7 秒；其余 4 个模块 / 122 个方法首轮通过。Ruff check 和 format --check 在 4 个修改的 Python 文件上均通过。未 commit、push 或重启服务。

哨兵段每个成功执行的 data_script/watch 直接从本次结果发现字段，不额外运行脚本。支持顶层与一层嵌套字典（`quote` 和 `quote.last`）；数组整体、字典和 null 归为 object，布尔值优先识别为 bool，其余为 number/string。样例为字符串，最多 200 字符；数组下标和更深层字段不展开，含点号或空白的字典键不作为可选路径。

发现结果 upsert 至 `script_field_cache`，主键 `(script_key, path)`，更新 `type/sample/updated_at`，保留历史发现但本次未出现的路径。路径最长 128 字符；既有 65–128 字符 scriptKey 仍可执行并返回本次字段，但不写入限定为 64 字符的缓存，避免截断键发生碰撞。MySQL 使用大小写敏感排序规则。缓存读写异常记日志，不改变脚本结果和闸门判定。

脚本库 `outputs` 先保留声明顺序和声明内容，再按路径排序追加未声明的发现字段；同一路径只保留首项。`metadataMissing` 仅根据原始元数据是否同时缺少有效的 paramsSchema 和 outputs 判断，缓存不改变该标记。试跑的 `scriptFields` 只取本次成功执行节点的真实字段，不合并声明或历史缓存；失败、跳过、被 watch_ids 过滤的节点不出现，成功但没有可发现字段的节点返回空数组。

每项另返回布尔值 `internal`，仅元数据显式声明 `internal: true` 时为 true，缺省 false。该标记独立于 `metadataMissing` 和发现缓存；仅有内部标记与说明的脚本仍为 `metadataMissing: true`。API 保留内部条目供识别存量引用；画布选择器应过滤 `internal === true`。元数据随实际解析到的脚本读取，因此 `data/scripts/<key>/metadata.json` 与同名本地脚本优先于模板。此字段无需 DDL，未改变 `script_field_cache` 的任何语义。

2026-09-15 对缺元数据的 14 个脚本逐个使用哨兵 `--task-id 0 --params JSON` 协议实测：`fetch_industry`、`fetch_multi` 可独立获取行情，补齐 paramsSchema 与实测 outputs；其余 12 个标记为 internal。完整参数、结果及理由见 [实测记录](examples/script-library-audit.json)。`fetch_multi` 的画布参数要求显式 `symbols`；自选数据库模式及扩展 data_plan 依然属于任务包能力。`fetch_fund_profiles` 虽支持显式代码，但当前依赖的应用模块在无数据库环境的哨兵中加载失败，暂作为内部脚本。

[脚本库完整返回样例](examples/script-library.json) 由 API 处理函数生成，字段发现缓存使用空值以展示纯元数据契约：共 19 项，12 项 internal；fetch_industry 声明 27 个输出，fetch_multi 声明 25 个输出。两者的 --params 已由共用解析器支持，未修改脚本或任务包调用协议。

定向验证（服务目录执行，4 个模块 / 55 个测试方法通过）：

```bash
MYFUND_TEST_REMOTE=0 DB_ENGINE=mysql MYFUND_DB_HOST=127.0.0.1 \
MYFUND_DB_PORT=3306 MYFUND_DB_NAME=myfund_test_local ./run_tests.sh \
  app/tests/test_script_library_metadata.py app/tests/test_script_fields.py \
  app/tests/test_workflow_sentinels.py app/tests/test_fetch_multi_script.py
```

新增用例覆盖 14 项分类、实测字段类型与样例、完整 API 字段集合、缺省标记、缓存及本地脚本覆盖语义、12 个内部脚本的沙箱限制，以及 2 个公开脚本通过真实子进程和 SDK 重放 HTTP 数据的 --params 调用。Ruff check 与 format --check 在 3 个修改的 Python 文件上通过。

边界：前端选择器位于 `apps/myfund-web`，不在此次修改范围内。此轮只修改 `services/myfund/**`，API 仍返回全部脚本，所以后端标记就绪不等于画布已经隐藏内部脚本；隐藏行为需要前端消费 internal。工作区中其他前端改动不属于本次交付。

[真实接口返回样例](examples/script-field-discovery.json) 来自本地测试库及 `market_quote` 实际行情调用。scriptLibrary 节选该脚本一个条目，watchTest 保留完整响应。声明样例采自 2026-09-15 14:30:04，试跑采自 14:36:16，因此 last 分别为 1273.2 和 1271.9；这也体现了声明优先与试跑实时样例的区别。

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

## 可读通知与试跑预览

`compare()` 仍返回 `(ok, hit, reason)`，技术 reason 字符串、signal_history.reason 及冷却身份保持原契约。求值结果中的 watch/gate 另带 `detail`（实际取得脚本读数后生成）：`field,label,op,value,compareField,current,unit,kind`；kind 为 number/state/compare/contains/truthy。另外包含 options、compareLabel、compareCurrent、compareUnit、name，字段比较的两侧来自同一次脚本结果；gate 元数据来自最近上游 data_script。

watch 结果额外提供 `notificationText`，`POST /api/automations/{task_id}/watch/test` 的 `results[]` 可直接用于前端预览；未命中时标题为“监控未命中”，失败/跳过且未取得读数时没有文案。notify_only 使用同一格式化函数生成纯文本正文，历史与日志保留技术 reason，不调用 LLM。

标题优先用本次读数的 name，加上原样的 params.symbol；缺 name 时通过 security_master 精确查询规范化代码，不触发同步；查不到只显示原代码。fetch_multi、有 symbols 或无单个 symbol 时显示任务名。字段中文名、单位和枚举 options.label 按实际脚本的 outputs 读取：库 metadata.json 优先，模板同名 .json 回退；按路径与文件修改时间缓存，最多 256 项，文件修改自动失效。缺 label 回退字段名。数字（包括阈值整数）统一保留两位小数并追加单位；元数据“报价币种”映射为 A 股元、港股港元、美股美元。

```text
【监控命中】贵州茅台（600519.SH）
指标：涨跌幅
条件：小于 1.00%
当前：-7.05%

【监控命中】贵州茅台（600519.SH）
指标：最新价
条件：低于 二十日均线
当前：1272.75元（二十日均线：1297.56元）

【监控命中】贵州茅台（600519.SH）
指标：MACD交叉
条件：等于 金叉
当前：金叉

【监控命中】贵州茅台（600519.SH）
指标：证券名称
条件：包含 “茅台”
当前：贵州茅台
```

## 交易时段守卫

默认 `offHours=false`，在 evaluate_sentinels 的 watch 分支执行脚本之前检查，轮询及完整工作流调度均生效。`offHours=true` 绕过时段和交易日检查；此开关不改变信号身份、不清除原有冷却。试跑接口始终绕过守卫，无需打开开关，且仍不发通知或写信号历史。

市场优先取 params.market（A/HK/US），否则复用脚本的 `_common.normalize_security` 从 params.symbol 推断；无法推断按 A 股处理。以下时间均为 Asia/Shanghai，包含精确开收盘时刻：

| 市场 | 时段 |
| --- | --- |
| A 股 | 09:30–11:30 / 13:00–15:00 |
| 港股 | 09:30–12:00 / 13:00–16:00 |
| 美股 | 21:30–次日 04:00 |

美股固定上述时段，简化不处理夏令时切换；午夜到 04:00 用前一日（开盘日）查交易日历，因此周六凌晨可属于周五交易日，周一凌晨属于周日。

交易日历直接读开放库：A 股 `trade_cal`，港股 `hk_tradecal`，美股 `us_tradecal`。查询当天 `cal_date` 与 `is_open`。贵金属 `GLOBAL` 不查日历。进程内按 `(market,date)` 缓存，最长 24 小时；每次查询清除早于昨天的日期，保留跨日美股需要的前一天。接口失败、空数据或格式无效时记录日志，降级按对应交易日期的周一至周五判断，仍遵循盘中时段，失败结果仅缓存 60 秒再重试。

非交易时段返回 `ok=true,hit=false,reason="非交易时段，已跳过（A 股 09:30-11:30 / 13:00-15:00）"`（其他市场替换括号说明），不执行该 watch 脚本、不比较、不通知。轮询可更新 last_checked_at，继续遵守轮询间隔；不更新 last_fired_at/fire_count、不新增 signal_history、不占用命中冷却。完整工作流沿用 no_hit 收束行为。

## 冷却与 API

signal_state 主键 `(task_id,node_id,signal_key)`；常量比较的 signal_key 保留 scriptKey/params/field/op/value 的稳定 SHA256；字段比较使用 scriptKey/params/field/op/compareField，忽略被覆盖的 value，切换比较字段会生成新身份。不含展示信息、轮询间隔、冷却设置或动作。last_fired_at/last_checked_at/fired_at 均为 Unix 时间秒（UTC）。冷却在 `now >= last_fired_at + cooldownSec` 时结束。数据库事务先原子抢占、增加 fire_count，再写 signal_history；并发重复命中仅一个请求有动作资格。冷却内不写命中历史、不起 run、不通知。

动作资格在派发前持久化。通知或 run 派发失败记录在 signal_history.result，冷却仍保留；进程在抢占后、派发前崩溃，也需等冷却结束再命中。这是防重复优先的行为，不承诺跨进程崩溃后恰好一次派发。

- GET `/api/automations/script-library` → `{scripts:[{scriptKey,description,paramsSchema,source,outputs,metadataMissing,internal}]}`，需登录。
- GET `/api/automations/{task_id}/signals?limit=50&offset=0` → `{signals,total,limit,offset,states}`，仅任务所有者；limit 1–200。
- POST `/api/automations/{task_id}/watch/test` → `{hit,results,materials,scriptFields}`，仅任务所有者；执行完整哨兵段并更新字段发现缓存，不建 run、不写信号状态/历史、不成稿、不通知。
- notify_only 直接使用 send_notification 与可达 notify 节点渠道；无该节点时使用任务默认渠道。通知 idempotency_key 包含命中历史 ID，不调用 LLM 摘要。

## 数据库上线与验证

MYSQL_SCHEMA / SQLite SCHEMA 已增加 signal_state、signal_history 和 automation_run.sentinel_results；init_db 接入幂等迁移，包括旧 automation_run.status CHECK 增补 no_hit。MariaDB 列内联 CHECK 使用 MODIFY COLUMN；MySQL 使用替换具名 CHECK。服务启动迁移需对应 DDL 权限，由父代理统一部署；本次只在 myfund_test_local 执行，未重启服务。

`script_field_schema.py` 按相同模式向两份 SCHEMA 追加 `CREATE TABLE IF NOT EXISTS script_field_cache`；MySQL 同时登记 MYSQL_TABLES，使现有库缺表时经 init_db 自动补建。两库均验证补建后重复 init_db 保留缓存，SQLite 验证使用临时文件，不访问业务库。

定向测试命令见交付消息。SDK 因子验证使用 mock HTTP 与现有真实形状的因子 payload；没有修改或验证 fin-data 生产服务。真实脚本子进程、超时、固定 SDK 路径、白名单环境与本地 MariaDB 冷却并发均有测试。
