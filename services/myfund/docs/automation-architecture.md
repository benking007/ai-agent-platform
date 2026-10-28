# myfund 自动化（工作流）架构方案

> 阶段性总结文档。记录截至 2026-09-15 的自动化体系设计、冻结契约、实现位置与运维要点。
> 读者：项目协作者、后续维护者。
> 代码位置：`services/myfund`（后端，FastAPI，systemd `myfund.service`，127.0.0.1:8010）、`apps/myfund-web`（前端，构建产物由后端直接读取）。
> 本文描述**现状事实**；架构评估、目标架构与分阶段路线见 [workflow-architecture-review-2026-09-18.md](workflow-architecture-review-2026-09-18.md)，扩展步骤见 [workflow-extension-guide.md](workflow-extension-guide.md)，全部工作流文档入口见 [workflow-docs-index.md](workflow-docs-index.md)。

---

## 1. 目的与设计原则

myfund 自动化的目标：**让用户用"搭积木"的方式，把"盯什么数据 → 什么条件算命中 → 命中后做什么（提醒 / 出稿）"配置成一个可长期运行的监控与分析任务。**

设计原则：

1. **一条链只做一件事**：取数（脚本/接口/因子）、判断（判定闸门）、成稿（提示词 + 输出）、推送（通知）各自独立成节点，可增可减。
2. **对小白友好、对高级可扩展**：默认只暴露「监听源」（自带脚本选择 + 条件 + 提醒动作）等少数节点；脚本、判定闸门这类进阶节点从节点面板隐藏，但仍保留在运行时与老任务中。
3. **显式优于隐式**：通知渠道、命中动作、冷却时间都必须显式配置；缺配置时宁可跳过并给出原因，也不静默猜。
4. **失败降级、不阻断**：取数失败、基准字段缺失、日历接口异常等一律降级为"本次不命中 + 记录原因"，不抛错、不中断任务。
5. **成本可控**：所有"便宜的先做"——脚本与判定不消耗 LLM；LLM 只在命中之后、且确实需要成稿时才调用。

---

## 2. 整体架构（一张图）

```
┌──────────────────────── 调度器 scheduler（30s 扫描） ────────────────────────┐
│  daily(HH:MM) / interval(30m 等) / 手动触发                                   │
│                                                                              │
│   ① 到期的定时任务 → 直接起 run                                                │
│   ② 带监听源(watch)的任务 → 按节点 intervalSec 轮询：                          │
│        · 交易时段守卫（offHours=false 时跳过非交易时段）                        │
│        · 跑脚本 → 判定条件 → 命中且过冷却 → 按 action 分派：                    │
│            trigger_run → 起一次 run        notify_only → 只发一条提醒           │
└──────────────────────────────────┬───────────────────────────────────────────┘
                                   ▼ 一次 run（工作流运行）
┌──────────────────────────────────────────────────────────────────────────────┐
│  哨兵阶段（不调 LLM）                                                          │
│    data_script（脚本取数） → gate（判定闸门）→ 未命中即 no_hit 收尾             │
│                                                                              │
│  取数阶段（不调 LLM）                                                          │
│    data_api（数据接口）/ data_factor（因子读数，最先执行、优先采纳）             │
│                                                                              │
│  写作阶段（调 LLM）                                                            │
│    prompt（Harness 提示词） → output（产物，Markdown/报告 + 图表）              │
│    · 预算：24 轮 / input 400k / output 50k / wall 1500s / 收尾窗口 300s        │
│                                                                              │
│  收尾阶段                                                                     │
│    notify（通知）→ 摘要 ~200 字 + 完整产物链接                                 │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. 节点体系

节点类型共 9 种（契约 `node_types`；前端 `workflowGraph.NODE_TYPES`、后端 `app.workflow.contract.NODE_TYPES` 均派生）。行为在 `app/workflow/nodes/<type>.py`。`gate` 与 `branch` 的 `palette=false`。

| 节点 | 语义 | 输入端口 | 输出端口 | 消耗 LLM | 对小白开放 |
|---|---|---|---|---|---|
| `prompt`（Harness 提示词） | 写作指令与目标；图至少 1 个（UI 单例，API 允许多个） | dataset / factor | text | — | 是 |
| `output`（输出） | 产物契约（格式、报告、可选 schema），**恰好 1 个** | text | report | — | 是 |
| `data_api`（数据接口） | 调 fin-data 接口取数，作为优先材料 | — | dataset | 否 | 是 |
| `data_factor`（数据因子） | 读因子读数，**最先执行、优先采纳** | — | factor | 否 | 是 |
| `data_script`（脚本） | 运行脚本库脚本，stdout JSON 注入材料 | dataset | dataset | 否 | 是（面板可见） |
| `gate`（判定闸门） | run 内条件判定，未命中 → `no_hit`；可读最近脚本或任意上游材料 | dataset / factor | dataset / text | 否 | **否（隐藏）** |
| `watch`（监听源） | 调度器轮询 + 条件判定 + 命中动作 | dataset | dataset / text | 否 | 是 |
| `branch`（分支） | 按 trigger / default 选择下游 Harness | dataset / factor | dataset / text | 否 | **否（隐藏）** |
| `notify`（通知） | 成稿后推送（摘要 + 链接 / 仅摘要） | text / report | — | 否 | 是 |

**图级硬约束**（保存/建任务校验，违反直接拒绝）：

- 必须有至少 1 个 `prompt` 节点、**恰好 1 个 `output` 节点**；
- `gate` 必须有上游脚本或材料节点（先判最近 `data_script`，「不唯一」文案不变；否则任意 `data_api` / `data_factor` / `data_script`；都没有时仍报「gate 需要上游 data_script」）；
- 合法边以契约 `accepts_from` 为准（含 `data_api/data_factor→gate`、`*→branch`、`branch→prompt`）；
- 同一节点到同一类型节点只能有一条出边（**`branch` 除外**，可扇出到多个 prompt）；所有提示词节点必须连到输出节点；哨兵节点必须有下游；不能有环；边按四元组签名去重。
- `watch` 只能引用 `exposure.watch=true`（`watchVisible`）的脚本。

**小白视角**：节点面板显示 7 项——Harness（提示词）、数据接口、数据因子、计算引擎（脚本）、监听源、输出、通知。`gate` 与 `branch` 从面板、拖放、复制入口全部隐藏（`PALETTE_NODE_TYPES`），但运行时与老任务不受影响。

---

## 4. 执行链路与状态机

### 4.1 调度

- 扫描节拍：`SCHEDULER_INTERVAL_SEC = 30`。
- 任务调度类型：`daily`（`HH:MM`）、`interval`（`30m`、`1h`、`300s` 等）；interval 且从未跑过的任务在重启后有一段冷静期，避免全量立即触发。
- run 触发来源（`automation_run.trigger`）：`schedule`（默认）、`manual`、`watch`（监听命中）。

### 4.2 哨兵阶段（run 内，最先执行）

`evaluate_sentinels()`（`app/workflow_sentinels.py`）按拓扑顺序处理三类节点，由 `WorkflowKernel.run_sentinels` 调用：

1. `data_script`：执行脚本 → 输出 JSON 作为该节点的读数集；
2. `gate`：读取**上游最近 data_script**（若有），否则比较上游材料 payload；
3. `watch`：仅在轮询路径执行（run 内不重复触发）。

未命中时：`gate` 返回 `hit=false` → 该 run 直接进入 `no_hit`，**不调用 writer、不产生产物、不发通知**；前端运行列表默认折叠这类记录。

编排：`app/workflow_runner.run_workflow_task` 只负责装载任务、工作区、计费、落盘；执行在 `app/workflow/kernel.py` 按拓扑波次进行（v1 图 ≡ 哨兵 → 材料 → 成稿 → 通知；材料→gate 时材料波前移）。材料类按契约 `category == material` 自动纳入（因子先于数据接口）。每个节点每次 run 至少一条 `NodeResult`（可含 `capability` stamp），写入 `manifest.json` 的 `node_results` 与 trace `workflow_node`；`automation_run.sentinel_results` 形状不变（[ADR-0003](adr/0003-workflow-node-results-in-manifest.md)）。`gate` 读取最近上游脚本，否则任意上游材料 payload。

### 4.3 run 状态（`automation_run.status`）

```
success / partial / failed / running / waiting_user
waiting_proposal / confirmed / silent / no_hit
```

- `no_hit`：判定未命中（静默收尾，不调 LLM）；
- `silent`：未达成（无有效产出时的静默结束，如输出未通过有效性校验/未达成任务目标，中文标签「未达成」）；
- `partial`：部分完成（成稿成功但存在告警，如通知发送失败）；
- 终态集合（`completion_policy: any_terminal`）：`success / partial / silent / failed / no_hit`；
- 通知节点缺失渠道、取数失败等都以 warning 形式附加，不改变主流程。

### 4.4 写作与预算

- 常量（生产 `/etc/myfund-prod.env`）：`MYFUND_WORKFLOW_MAX_ROUNDS=24`、`MYFUND_WORKFLOW_INPUT_TOKENS=400000`、`MYFUND_WORKFLOW_OUTPUT_TOKENS=50000`、`MYFUND_WORKFLOW_WALL_TIMEOUT_SEC=1500`。
- 收尾窗口：墙钟耗尽前 300s（`_workflow_wrapup_window_sec`）进入 wrapup，要求模型**软收尾成稿**而不是硬中断。
- 轮次耗尽治理：超轮次也走收尾指令成稿（避免只留过程无结论）。

---

## 5. 监听源（watch）详解

配置项（监听源节点 `data`）：

| 字段 | 说明 | 默认 |
|---|---|---|
| `scriptKey` | 脚本库引用（仅 `watchVisible=true` 的脚本可选） | — |
| `params` | 脚本参数（如 `{"symbol":"600519.SH"}`） | `{}` |
| `intervalSec` | 轮询间隔，**不少于 60 秒** | 300 |
| `field` / `op` / `value` | 条件（见 §6） | — |
| `compareField` | 与另一字段比较（存在时忽略 `value`） | — |
| `cooldownSec` | 冷却秒数 | 1800 |
| `action` | `trigger_run`（执行工作流）/ `notify_only`（仅通知） | `trigger_run` |
| `offHours` | `false`＝仅交易时段执行；`true`＝非交易时段也执行 | `false` |

### 5.1 冷却机制

- 信号身份 = **任务 + 节点 + 条件本身**（脚本、字段、操作符、期望值/比较字段）。
- 状态存 `signal_state (task_id, node_id, signal_key, last_fired_at, fire_count, last_reason)`；命中时以 CAS 更新：仅当 `last_fired_at + cooldownSec <= now` 才真正触发并 `fire_count+1`。
- 未命中不占用冷却；条件变更视为新信号（冷却重置）；`notify_only` 同样占用冷却。
- 效果：60s 轮询 + 1800s 冷却 = 条件持续成立时最多每 30 分钟提醒一次。

### 5.2 交易时段守卫（`app/watch_hours.py`）

- 市场判定：`params.market` → 缺失则按 `symbol` 推断 → 仍未知按 A 股处理。
- 交易日：调 fin-data `tushare/{stock|hk|us}/trade-cal` 的 `is_open`，按 `(market, date)` 缓存；接口失败降级为"按工作日判断"，不阻断。
- 时段（北京时间）：A 股 09:30–11:30 / 13:00–15:00；港股 09:30–12:00 / 13:00–16:00；美股 21:30–04:00（首版不做夏令时切换，文档注明）；美股凌晨按前一交易日归属。
- 非交易时段：不跑脚本、不判定、不通知、不占冷却，理由写作「非交易时段，已跳过（A 股 09:30-11:30 / 13:00-15:00）」。
- **试跑接口不受时段限制**（用户主动测试必须可跑）。

### 5.3 命中记录

- `signal_history (task_id, node_id, fired_at, reason, action)` 记录每次真正触发；
- 任务详情「命中信号」面板展示：条件、读数、次数、最近触发时间。

---

## 6. 条件模型

### 6.1 表达形式

```json
{"field": "last", "op": "lt", "compareField": "ma20"}      // 现价低于 MA20
{"field": "rsi14", "op": "gt", "value": 70}                // RSI 超买
{"field": "price_vs_ma20", "op": "eq", "value": "below"}   // 状态枚举
```

- 操作符：`eq / ne / gt / gte / lt / lte / contains / truthy`；数值类字段前端收敛为六个数值操作符，字符串字段给出 等于/不等于/包含，布尔字段用"为真"。
- 与常量比较时，数值读数启用**宽容解析**：`1%`、`１％`、` 1 `、`1,234` 均可（`1%` 等价于 `1`，不做除以 100 的换算）；非法值给出明确原因「期望值 'abc' 不是有效数字，无法判定」。
- 与字段比较（`compareField`）：两侧都取自**同一份脚本读数**，任一缺失/非数值 → 未命中并说明原因（如「读数缺失（ma999 缺失）」），不报错。

### 6.2 字段语义分类（`outputs[].role`）

脚本元数据给每个输出字段标注用途，前端据此渲染不同控件：

| role | 含义 | 例子 | 界面表现 |
|---|---|---|---|
| `threshold` | 可阈值判定的数值 | rsi14、turnover_rate、pe_ttm | 字段 + 操作符 + 数值（带单位） |
| `base` | 只作比较对象的基准 | ma5/10/20/60、boll_upper/mid/lower、prev_close | 选中时提示"这是比较基准"，可一键改写为「现价 低于 该基准」 |
| `state` | 枚举状态 | price_vs_ma20、macd_cross、boll_pos、vol_state | 期望值变语义下拉（如「低于 MA20」「金叉」），操作符收敛为 等于/不等于 |
| `meta` | 元信息，不参与判定 | name、as_of、adj、price_source | 默认不列入选项 |

### 6.3 人话回显

面板实时把条件组成一句中文，如「当 最新价(last) 低于 二十日均线 时命中」；缺值时显示（未填）/（未选）/（未选基准）。

### 6.4 试跑

`POST /api/automations/{task_id}/watch/test`：跑脚本 + 判定，**不建 run、不发通知、不占冷却、不受时段限制**；返回 `scriptFields`（字段发现结果，供"用此字段"一键填入）、`detail`（结构化读数组）、`notificationText`（与真实通知一致的预览文案）。

---

## 7. 脚本库

### 7.1 组成（23 个脚本，2026-09-18 核对）

- **可用脚本 11 个**：`market_quote`（实时行情）、`tech_snapshot`（技术指标快照）、`trend_scan`（趋势五维扫描）、`redk_guard`（持仓风控，含直接通知模板）、`stock_meta`、`fetch_quote`、`fetch_kline`、`fetch_moneyflow`、`fetch_news`、`fetch_industry`、`fetch_multi`；
- **内部脚本 12 个**（`internal: true`）：依赖任务包快照/产物（`compute_*` 七个、`render_report`、`fetch_estimates`、`fetch_fund_profiles`、`fetch_watchlist_funds`、`fetch_market_quotes`），画布上置底并标注"内部脚本·不建议用于画布"，仅为兼容老任务保留可选。
- 计数与元数据契约由 `tests/test_workflow_contract_parity.py` 守护（每个 `.py` 必须有同名 `.json`；`internal` 与 `watchVisible` 互斥）。

### 7.2 监听源白名单

- 脚本元数据 `watchVisible`（默认 `false`）：当前 `market_quote`、`tech_snapshot`、`trend_scan`、`redk_guard` 为 `true`。
- `GET /api/automations/script-library` 透传该字段；监听源下拉只列白名单脚本。
- 兼容：当前已选中但不在白名单的脚本仍显示当前值（标注「已停止开放」），不清空、不报错。
- 放开某个脚本：改其 `.json` 的 `watchVisible` 即可，无需改代码。

### 7.3 元数据与输出契约

单个脚本 = `templates/task_scripts/<key>.py` + `<key>.json`：

- `title / titleEn / description / descriptionEn`（双语）；
- `paramsSchema`（JSON Schema：`properties` / `required` / `enum` / `default`，前端按类型渲染控件；`format: "security"` 标记证券代码参数 → 可搜索选择器；`autoFrom: "symbol"` 标记可自动推断的市场参数）；
- `outputs`（字段清单：`path / type / label / labelEn / unit / example / role / options`）；
- `watchVisible`、`internal`。

### 7.4 执行协议

- 协议：`python <script>.py --task-id N --params '<json>'`，stdout **单行 JSON**；
- 环境白名单：`FIN_DATA_BASE_URL`、`MYFUND_FIN_DATA_BASE` 等（可访问 fin-data 数据与因子）；
- 字段发现：执行后自动把顶层 + 一层嵌套的点路径 upsert 进 `script_field_cache(script_key, path, type, sample, updated_at)`；`outputs` = 声明优先 + 发现去重补充，因此下拉永远能列出实际可判定字段。

### 7.5 tech_snapshot（首期指标基线）

覆盖 9 类指标、39 个字段：价格（last/prev_close/change_percent/price_source）、均线（ma5/10/20/60、ma_align、price_vs_ma20、ma5_cross_ma20）、量能（vol/vol_ma5/vol_ratio_5d、vol_state）、MACD（dif/dea/hist、macd_cross）、KDJ（k/d/j、kdj_cross）、RSI（rsi6/rsi14）、BOLL（upper/mid/lower、boll_pos、boll_break）、换手率/量比（turnover_rate/volume_ratio）、估值（pe/pe_ttm/pb/total_mv）。
口径：**现价优先**（盘中实时价，取不到用最近收盘）；日线 OHLCV 来自 fin-data `tushare/stock/quote/daily`，估值与换手/量比来自 `tushare/stock/daily-basic`。百分比字段的读数是**百分数本身**（`-0.41` 表示 `-0.41%`），`1` 表示 `1%`。

---

## 8. 数据层

- **fin-data**（本地 127.0.0.1:8000）：行情（realtime quotes、日线、daily-basic）、因子库、交易日历等均由此取用。
- **因子链路**：`data_factor` 节点最先执行、读数作"优先采纳材料"；tasksdk 提供 `factor_catalog` / `factor_readings` / `screen_execute`（选股走 `/api/v1/screen/execute`）。
- **`data_api` 请求策略与可运行面**（[ADR-0002](adr/0002-workflow-data-api-visible-face-equals-runnable-face.md)）：节点只能请求 `/api/v1/` 下的数据面路径（段级校验、归一化一致、排除 `admin/cron/jobs/mirror/data-mirror/quality/internal/debug` 段；POST 仅查询型白名单）。策略参数写在契约 `contracts/workflow-node-contract.json` 的 `data_api` 节，后端 `app/workflow/fin_policy.py` 与前端 `src/lib/finRequestPolicy.js` 由同一份派生同构判定，因此画布可选的接口（`WORKFLOW_DATA_INTERFACES`，454 条）就是运行期能跑的集合；`/flash/*`、`/onepage` 等挂在 `/api/v1/` 之外的路由与写操作 POST 不放行。**模板路径**（`/api/v1/kline/stock/{code}`）由节点 `params` 同名值绑定，`ts_code/symbol/code/stock_code` 缺失时从任务目标抽码、日期类缺失时取当日，其余槽位必须显式填写（前端就绪灯 `missingPathParam`）。
- **证券主数据**（`security_master`）：A 股 5562、港股 2786、美股 24179、ETF 1658（约 3.4 万行）；由 fin-data 各 `*/basic` 拉取，流式分批 upsert，空表时后台惰性同步（约 22 秒），失败降级到原查询路径。
- **标的搜索**：`GET /api/search?q=&limit=` 本地模糊匹配——排序为「代码精确 > 代码前缀 > 名称前缀 > 名称包含」，支持中文名/英文名/带或不带后缀的代码，中英美三市（`茅台`→贵州茅台 600519.SH；`AAPL`→苹果）。

---

## 9. 通知体系

### 9.1 渠道决策链（`app/notify.py`）

1. 任务/节点指定渠道 → 在用户**已启用**的渠道里找匹配；找不到 → 记为 `task_channel_missing`（**不静默降级**）；
2. 未指定 → 用户**默认渠道**（`is_default`）；
3. 无默认 → 按平台优先级取第一个已启用渠道；
4. 完全没有可用渠道 → 不发送（`no_channel`）。

注意：**notify 节点的渠道为空时该节点直接跳过**（"通知节点未配置渠道，已跳过"），不会兜底到默认渠道。

`mybot` 是工作流通知渠道（[ADR-0006](adr/0006-workflow-notify-mybot-channel.md)），不进 `notification_channel`。命中后把摘要写入任务 `bot_id` 的 bot 会话（`mybot_run.origin=workflow_notify`），不调用 ExpertCall。未挂靠 bot 时该节点失败并写明原因。

纯到价提醒编译为 `watch.action=notify_only`（[ADR-0007](adr/0007-price-alert-notify-only.md)）：命中只发结构化提醒，不调模型。双向阈值拆成低于 / 高于两条链，文案写清方向。用户要写几句原因时仍用一条 `not_between` 加极短 Harness（`trigger_run`）。展示图仍由 `lower_graph` 展开，不把运行图写回 definition。

到价原话在 `execute_mybot_run` 里、进入决策路由和 ExpertCall 之前本地编译。`MYBOT_DECISION_ROUTING` / `CUTOVER` 开关不变；关键词仍可能把「提醒」标成专家，但能编译的到价句不会只走 ExpertCall。深度走势分析（没有到价阈值）仍走专家。类 task 153 的半小时提示词盯盘只检测并给出一键迁移，确认前不改原任务。

### 9.2 通知内容

- `output→notify` 直连：LLM 生成 ~200 字摘要（完整句子结尾，不硬截断）+ 「完整产物：{链接}」；
- `prompt→notify` 直连：仅摘要，无链接（双入边时以 output 为准）；
- 监听源 `notify_only` 命中提醒：**结构化文案**，如

```
【监控命中】贵州茅台（600519.SH）
指标：涨跌幅
条件：小于 1.00%
当前：-0.41%
```

规则：标的带代码（名称按 读数 → `security_master` → 代码 回退）、指标用中文名（脚本元数据 label）、操作符中文化、数值两位小数、单位自动跟随（%/元/倍）；与基准比较时附基准值（如「当前：1272.75元（二十日均线：1297.56元）」）。技术版 reason 仍写入信号历史，便于排查。

---

## 10. 前端编辑器（`apps/myfund-web`）

- **画布**：React Flow；节点面板 7 项（见 §3）；就绪灯＝配置完整性 + 连线合法性；播放＝先保存再运行；终止＝取消接口；未命中记录默认折叠。
- **检查器**：按节点类型渲染；参数区按 `paramsSchema` 渲染（含证券代码可搜索选择器、市场自动推断、单位提示、百分比填写指引）；条件区含字段分组、基准引导、语义下拉、人话回显。`branch` 只读展示 cases。
- **已隐藏项**（对小白）：判定闸门 / 分支节点入口、"自定义参数（高级）"区。
- **试跑**：字段表 + 「用此字段」一键填入；结果与真实通知一致。
- **运行视图**：运行列表（状态/耗时/触发来源）、执行结果（未命中折叠）、任务详情「命中信号」面板。
- **图表**：产物中的 ```chart JSON 块渲染为折线/柱/饼/K线（分享页自包含内联 echarts，禁 CDN）。

---

## 11. 数据模型（新增/关键表）

| 表 | 用途 | 关键字段 |
|---|---|---|
| `automation_task` | 任务定义 | `definition`(JSON)、`notify_channel`、`schedule_type/value`、`enabled`、`status` |
| `automation_run` | 执行记录 | `status`(success/partial/failed/running/waiting_user/waiting_proposal/confirmed/silent/no_hit)、`trigger`(schedule/manual/watch) |
| `signal_state` | 监听信号状态 | `task_id, node_id, signal_key, last_fired_at, fire_count, last_reason` |
| `signal_history` | 命中历史 | `task_id, node_id, fired_at, reason, action` |
| `script_field_cache` | 脚本字段发现 | `script_key, path, type, sample, updated_at` |
| `security_master` | 证券主数据 | `symbol, ts_code, name, market, asset_type` |
| `notification_channel` / `notification_outbox` | 渠道与投递 | `platform, enabled, is_default` / 投递记录 |

任务定义结构（`definition`）：

```json
{
  "schema_version": 1, "source": "workflow", "plan_type": "repeat",
      "params": {"workflow": {"version": 1, "graph_schema_version": 2, "mode": "workflow", "inputs": {}, "nodes": [], "edges": []}},
  "output_contract": {"format": "markdown"},
  "lifecycle_schema_version": 1, "completion_policy": "any_terminal"
}
```

> 注意：绑定 strategy revision 的任务，运行时以 revision 定义为准；修改定义必须走 `sync_automation_strategy_from_task`（或前端保存路径），直改 `automation_task.definition` 列运行时无效。

---

## 12. 关键 API

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/automations/script-library` | 脚本库（含 paramsSchema、outputs、role/options、watchVisible、internal） |
| GET | `/api/automations/{task_id}/signals` | 命中信号状态与历史 |
| POST | `/api/automations/{task_id}/watch/test` | 监听试跑（不建 run / 不通知 / 不占冷却 / 不受时段限制） |
| GET | `/api/automations/runs` | 运行列表（含 no_hit 折叠展示所需字段） |
| POST | `/api/automations/{task_id}/run` `…/cancel` | 手动运行 / 终止 |
| GET | `/api/automations/workflow/node-catalog` | 节点类型契约投影 |
| GET | `/api/automations/workflow/capability-catalog?kind=` | 脚本 / 因子 / 数据接口能力目录 |
| GET | `/api/search?q=&limit=` | 标的模糊搜索（本地主数据） |

---

## 13. 部署与运维

- 后端：改代码 → `run_tests.sh`（只打 `myfund_test_local`，禁裸 `python -m unittest`）→ 提交 → `systemctl restart myfund.service`；
- 前端：`npm run build`（dist 由后端直接读盘，无需重启；`/api/health` 的 `frontend_build` 会更新）；
- 迁移：MySQL/SQLite 双份 DDL，`init_db` 幂等（如 `automation_run.status` 增加 `no_hit` 走条件重建）；
- 健康检查：`GET /api/health`（database/frontend_build 等组件状态）；
- 生产 env：`/etc/myfund-prod.env`（工作流预算、公网基址 `MYFUND_PUBLIC_BASE_URL=https://myfund.work` 等）。

---

## 14. 冻结契约清单（改动前必读）

1. 工作流图必须含至少 1 个 prompt、恰好 1 个 output；`gate` 必须有上游脚本或材料节点（无上游时文案仍为「gate 需要上游 data_script」）。
2. 监听源轮询 ≥ 60 秒；冷却默认 1800 秒；信号身份含条件本身。
3. 命中动作取值 `trigger_run` / `notify_only`；文案「执行工作流」/「仅通知」。
4. 交易时段守卫默认开启（`offHours=false`）；试跑不受限。
5. 字段 role ∈ {threshold, base, state, meta}；`state` 必须给双语 `options`。
6. 期望值宽容解析：百分比字段读数即百分数（`1` = `1%`）。
7. 通知：节点渠道为空 → 跳过；任务指定未启用渠道 → 失败，不静默降级。
8. 监听源脚本白名单由 `watchVisible` / `exposure.watch` 控制，**保存期强制**；脚本节点保持全量以兼容老任务。
9. 图表块契约：`{"type":"line|bar|pie|candlestick", "categories":[...], "series":[{"name","data"}], ...}`；非法/解析失败降级为代码块，不报错。
10. 分享页自包含（禁 CDN，内联 echarts + CSP 脚本哈希白名单）。
11. `data_api` 请求策略（前缀 / 拒绝段 / POST 白名单 / 段与模板正则 / 可推断参数名）以契约 `data_api` 节为准；画布可选接口 == 后端可运行子集（[ADR-0002](adr/0002-workflow-data-api-visible-face-equals-runnable-face.md)）；`/api/v1/` 之外的路由不开前缀例外；**不放行** `/flash/*`、`/onepage`。
12. 每个节点每次 run 至少一条 `NodeResult`（`ok`/`failed`/`skipped`），落 `manifest.json` 的 `node_results` 与 `workflow_node` trace；可含 `capability` stamp；`automation_run.sentinel_results` 仍只承载哨兵结果（[ADR-0003](adr/0003-workflow-node-results-in-manifest.md)）。**不**新增 `node_results` DB 表。
13. 能力注册表：脚本 / 因子 / 数据接口统一为 `Capability{key, version, content_hash, stamp}`；谓词字段以 `data/factors/screenable_fields.json` 为真相（[ADR-0004](adr/0004-workflow-capability-registry.md)）。
14. 图信封 `version` 保持 1；实例字段 `graph_schema_version=2` 读取处迁移、保存写回。`branch` 与 `gate` 一样从面板隐藏；`branch` 的契约 `category=harness`，不列入 `sentinel.types`（[ADR-0005](adr/0005-workflow-graph-v2-branch-binding.md)）。

> 守护规则（[ADR-0001](adr/0001-workflow-node-contract-single-source.md)）：本清单中的条目必须在 `tests/test_workflow_contract_parity.py`（或同类文件）有对应断言，无断言不得称「冻结」。节点类型集合、端口、连线规则（`accepts_from`）、哨兵操作符/动作/角色、watch 轮询下限与冷却默认、通知渠道、输出格式的**机器表述**是 `contracts/workflow-node-contract.json`，前后端常量均由它派生（后端 `app/workflow/contract.py`，前端生成副本 `src/lib/workflowContract.js`）。目前已守护：第 1 条的类型集合/连线规则（`tests/test_workflow_node_registry.py` 9×9 穷举）与保存期报错文案/次序（`tests/test_workflow_parse_golden.py` 黄金样本）、第 2 条的 60 秒下限与 1800 秒默认、第 3 条动作取值、第 5 条字段 role 与 `state` 双语 `options`（另补：`object/array` 类型字段必为 `meta`）、第 8 条 `watchVisible` 脚本必有 `paramsSchema/outputs` 且不得 `internal`（保存期强制见 `tests/test_workflow_phase23.py`）、第 11 条的两端逐路由同判（`tests/test_workflow_catalog_drift.py`）、第 12 条的节点结果三处一致（`tests/test_workflow_kernel.py`、`app/tests/test_workflow_runner.py`）、第 13 条能力 stamp / 谓词目录（`tests/test_workflow_phase23.py`、`test_workflow_catalog_drift.py`）、第 14 条 v2 迁移与 branch 隐藏（同 phase23 + 前端 `PALETTE_NODE_TYPES`）。修改任一条目先写 ADR，再改契约 JSON 并重新生成前端副本。

---

## 15. 已知边界与后续路线

- **主数据刷新**：目前为首用惰性同步，可加每日定时刷新（新股/改名）。
- **盘中分钟级**：指标基于日线 + 实时价；分钟级监控需接 1 分钟 K 线（fin-data `xtick`）。
- **多标的批量监控**：当前监听源以单标的为主，`fetch_multi` 支持多标的取数。
- **美股夏令时**：首版固定 21:30–04:00，未处理 DST 切换。
- **组合条件**：一个闸门判一个条件；"与/或"组合可通过多节点串联，后续可评估并入单节点。
- **样例任务**：`115`（盯盘-命中）、`116`（盯盘-未命中）、`117`（跌破 1300 仅通知）为停用状态的样板，可保留作参考或删除。
- **双触发（已实现，2026-09-17/18）**：激活集合（`workflow_activation`）、`plan_type=manual`/`schedule_type=none`、脚本 `notify.modes` 直接通知模板，见 [workflow-dual-trigger.md](workflow-dual-trigger.md)。
- **架构级路线**：节点 SPI / 能力注册表 / 类型化材料流 / Harness 绑定层 / 图 v2 迁移，按 Phase 0–3 推进，见 [workflow-architecture-review-2026-09-18.md](workflow-architecture-review-2026-09-18.md) §6–§7。Phase 0 / 1 / 2 / 3 已完成；`node_results` 表按 [ADR-0003](adr/0003-workflow-node-results-in-manifest.md) 在 Phase 3 之后仍推迟。上述「组合条件」「多标的」在该路线中分别对应 `branch` 节点与图级 `inputs` 绑定。

---

## 16. 变更记录（近期）

| 提交 | 内容 |
|---|---|
| `f654030` | 工作流新轨道设计落地（"一刀切"） |
| `27f9f62` | Context Rot 第一层治理（input −34%） |
| `63bd3e8` / `f10a61d` | 调度器节点 L1~L3（脚本/判定闸门/监听源）+ 前端面板 |
| `5a3e4ef` / `bccaaf9` | run 状态约束迁移、就绪灯误报修复 |
| `9a03cde` / `70c9168` | 字段发现缓存 + 字段下拉/试跑一键填入 |
| `74960b8` / `252f6e5` | React #310 修复、字段下拉开即全量 |
| `bd2f67c` / `af00063` | 脚本库分类（可用/内部）+ 前端分组 |
| `6cd89a9` / `386593a` | 脚本与字段中英双语 |
| `50a4f69` | tech_snapshot 技术指标快照（9 类指标 / 39 字段） |
| `b71bf7c` / `f51392e` | 证券主数据模糊搜索 + 参数代码规范化/市场自动推断 |
| `aa39284` / `b459813` / `f93eb5e` | 字段 role 分类、字段间比较（compareField）、条件构建器语义化 |
| `c70d7f6` | 节点面板隐藏脚本/判定闸门 |
| `7e80c86` | 监听源脚本白名单 watchVisible |
| `b14cc7d` | 命中动作文案「执行工作流」、隐藏高级参数区 |
| `b6b1951` | 「字段路径」→「监测指标」 |
| `1b68217` | 期望值百分比宽容解析 + 单位提示 |
| `8807546` | 命中通知可读化 + 交易时段守卫（offHours） |

---

*文档维护：与实现同步更新；新增节点类型、修改契约或预算时，请同步第 3、6、14 节。*
