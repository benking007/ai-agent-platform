# 工作流双触发架构设计（周期定时 + 监听触发共存）

状态：设计定稿（2026-09-17），**已实现**（2026-09-18 核对）——激活集合 `workflow_activation` / `evaluate_sentinels(eligible=…)`（`app/workflow_runner.py`、`app/workflow_sentinels.py`），`plan_type=manual` + `schedule_type=none`（`app/automation.py`、`app/scheduler.py next_run_for`），脚本 `notify.modes/template/actionLine`（`templates/task_scripts/redk_guard.json`）。§2「现状机制」描述的是实现前基线，仅作对照。
适用：myfund 自动化工作流（services/invstbot），通用机制，不绑定具体策略
首个消费者：任务 122「红K短波 · 周三选股扫描」+ 新增 `redk_guard` 持仓风控脚本
架构定位：本设计用「激活集合」绕过了哨兵链线性 + 单一 `proceed` 的限制，但没有改变线性模型；路由规则仍写在 prompt 里（§3.4）。通用化方向（`branch` 节点、类型化材料）见 [workflow-architecture-review-2026-09-18.md](workflow-architecture-review-2026-09-18.md) §4.5/§7 Phase 3。

---

## 1. 目标

1. **一张图、两种触发**：同一个工作流既能被周期调度（cron/daily/interval）唤起，也能被监听源命中唤起，两者互不干扰。
2. **触发隔离**：定时 run 不能被监听条件掐断；监听 run 不执行定时支线的重数据采集。
3. **「不自动执行」计划类型**：任务可只创建、不排期，专供监听触发 / 手动运行。
4. **通知形态跟随脚本**：监听脚本可声明「直接通知（固定格式模板）」与/或「AI 润色后通知（经 harness）」两种模式，由使用者在节点上选择。
5. **通用性**：机制层只依赖「触发源 → 激活集合」抽象，不感知任何业务脚本。

## 2. 现状机制（实现前的事实基线）

| # | 事实 | 位置 |
|---|---|---|
| 1 | 哨兵（data_script/gate/watch）按拓扑序**线性评估**，共用一个 `proceed` 变量；任一哨兵不命中 → 后续哨兵标记「已跳过」 | `app/workflow_sentinels.py` `evaluate_sentinels` |
| 2 | run 阶段：`sentinel = evaluate_sentinels(...)`；`if not sentinel["hit"]: raise NoHit()` → run 状态 `no_hit`，**不进入 LLM 阶段** | `app/workflow_runner.py:1675-1681, 1803` |
| 3 | 轮询：`poll_watches`（scheduler 每 30s tick 调用）→ `_poll_task` **单节点**评估（`watch_ids` 语义等价"只放该节点进图"）→ `claim_poll`（intervalSec 限流）→ `claim_signal`（cooldownSec 冷却）| `app/workflow_signals.py:104-145, 182-224` |
| 4 | 命中动作：`action=trigger_run` → `run_automation_task_async(tid, "watch")` 跑**整图**；`action=notify_only` → `_notify_watch` 直接发通知（`format_watch_message`）| `app/workflow_signals.py:148-193` |
| 5 | 监听任务扫描条件：`WHERE enabled = 1 AND status = 'active'` 且含 workflow 图（**与 schedule 无关**）| `app/workflow_signals.py:104` |
| 6 | 图校验：prompt ≥ 1、output 恰好 1、多 prompt 文本会被 `"\n\n".join` 拼成同一 objective（**故不能靠多 prompt 做分支**）| `app/workflow_runner.py:707-819` |
| 7 | 允许边：`watch→prompt`、`watch→notify`、`data_script→prompt`、`data_script→gate`、`gate→prompt` 等 | `app/workflow_runner.py:745-765` |
| 8 | 计划类型：`plan_type ∈ {repeat, once}`；调度类型 `SCHEDULE_TYPES={cron, interval, daily}`；`next_run_for` 按 schedule_type 分支 | `app/automation.py:101,296`；`app/scheduler.py:398` |
| 9 | `automation_run.sentinel_results` 列已存在（可存激活信息）| DB schema |

**核心症结**：哨兵链是线性 + 单一 `proceed`，watch 的命中判定与数据支线共处一链 → 定时 run 会被 watch 的「不命中」静默掉（`NoHit`）。

## 3. 核心设计：激活集合（Activation Set）

### 3.1 概念

每次 run 由**触发源**计算一个**激活集合**，决定哪些节点参与本次 run：

- **哨兵参与集合**：哪些哨兵节点执行评估；
- **材料源参与集合**：哪些 data_api / data_factor 节点取数。

未参与的哨兵/材料源：**直接跳过、不评估、不产生材料、不影响 `proceed`**。

### 3.2 规则表

| 触发源 | 参与哨兵 | 参与材料源 | `NoHit` 条件 |
|---|---|---|---|
| `watch`（命中节点 N） | **仅 N**（data_script / gate / 其他 watch 全部跳过） | **无**（事件材料=命中详情，由 N 提供） | N 未命中（重评估防抖） |
| `schedule` / `manual`（图含数据支线*） | 全部 **非 watch** 哨兵（watch 跳过） | 全部 | 参与哨兵未命中（gate 等） |
| `schedule` / `manual`（纯监听图，无数据支线） | 全部（**保持现状**） | 全部 | 现状 |

\* 「图含数据支线」判定：图中存在 data_script / data_api / data_factor 节点，或存在不经 watch 到达 prompt/output 的哨兵路径。**该条件保证纯监听任务（如 121 兴业银锡）行为零变化。**

### 3.3 接口变更

```python
# app/workflow_sentinels.py
def evaluate_sentinels(
    definition, task_id, *, cancel_event=None, deadline=None,
    eligible: set[str] | None = None,        # 新增：None=全部（兼容现状）；给定=仅评估集合内哨兵
    bypass_watch_hours=False, task_name="", user_id=None,
) -> dict: ...
```
- 现有 `watch_ids` 参数由 `eligible` 取代（轮询层改为传 `{node["id"]}`）。
- 跳过节点写入 `results`：`{"nodeId":..., "ok": True, "skipped": True, "reason": "未激活（触发源不匹配）"}`，**不写入 `scriptFields`/`materials`**。

```python
# app/workflow_runner.py
def run_workflow(..., watch_node_id: str | None = None): ...
# 内部：
#   trigger == "watch"  → eligible = {watch_node_id}；材料源集合 = 空
#   trigger == "schedule"/"manual" 且图含数据支线 → eligible = {所有非 watch 哨兵}
#   否则 → eligible = None（现状）
#   激活摘要写入 trace 与 automation_run.sentinel_results

# app/automation_runner.py
async def run_automation_task_async(task_id, trigger, extra_prompt=None, user_id=None, watch_node_id=None)
def run_automation_task(..., watch_node_id=None)

# app/workflow_signals.py（poll_one）
if node["data"]["action"] == "trigger_run":
    result = await run_automation_task_async(int(task["id"]), "watch", watch_node_id=node["id"])
```

### 3.4 提示词与材料

- 保持**单 prompt + 材料自适应**：prompt 文本由使用者编写「材料→输出」分派规则（例：材料含 `actions` → 出风控提醒；含 `selected/dropped` → 出选股清单）。
- watch 触发的 run：材料 = 命中详情（`verdict.detail` + `notificationText`），无定时支线材料；
- schedule/manual 的 run：材料 = 数据支线与因子材料，无事件材料。

### 3.5 可观测

- `automation_run.sentinel_results` 记录：`{"trigger": "watch", "watchNodeId": "wf-...", "eligible": [...], "skipped": [...]}`；
- run 工作区 trace 增加 `workflow_activation` 事件。

## 4. 「不自动执行」计划类型

### 4.1 数据契约

- `plan_type ∈ {repeat, once, manual}`（新增 `manual`=「不自动执行」）
- `schedule_type ∈ {cron, interval, daily, none}`（新增 `none`；仅与 `manual` 搭配，`schedule_value` 允许为空）
- 兼容：缺省/非法值回落 `repeat`（现有行为）。

### 4.2 行为

| 层 | 变更 |
|---|---|
| `app/scheduler.py next_run_for` | `plan_type == "manual"` 或 `schedule_type == "none"` → 返回 `None`（永不自动 due） |
| `app/automation.py` | `SCHEDULE_TYPES` 加 `"none"`；校验：`none` 时 `schedule_value` 可为空；创建/更新时 `plan_type`/`schedule_type` 联合校验（`manual` ↔ `none`） |
| `collect_due_tasks` | 无需改动（`next_run_for` 返回 None 自然不选） |
| watch 轮询 | 无需改动（只看 `enabled`/`status`）——**监听触发照常工作** |
| 前端 `ScheduleFields.jsx` | 「计划类型」第三项「不自动执行」；选中时隐藏频率/时间/星期字段 |
| 前端 `AutomationCreateWizard.jsx` | `toSchedule` 映射 `manual → {plan_type:"manual", schedule_type:"none", schedule_value:""}` |
| 前端任务卡片/详情 | 「不自动执行」任务显示「监听触发 / 手动运行」标签 |
| i18n（中英成对） | `automations.manual`='不自动执行' / 'No auto run (listen or manual)'；`automations.manualHint` 等 |

## 5. 通知形态跟随脚本（direct / harness）

### 5.1 脚本元数据新增 `notify` 段

```json
"notify": {
  "modes": ["direct", "harness"],
  "template": "【红K持仓风控】{count} 只触发\n{actions}",
  "actionLine": "- {name}({code}) {rule}：{returnRatePct}%（买入 {buyPrice} → 现价 {latestPrice}）"
}
```
- `modes`：脚本支持的通知模式（缺省 `["harness"]`，兼容现状）；
- `template` / `actionLine`：**direct 模式**的固定格式模板；
  - 占位符 `{path}`：取脚本输出 `data` 的字段路径（支持 `.` 与数组索引，如 `coverage.market_cap_verified`）；
  - `{actions}` 特殊占位：按 `actionLine` 对数组字段逐项渲染并用换行连接（数组字段名可在 metadata 里以 `listField` 指定，缺省 `actions`）。

### 5.2 节点与后端行为

| 项 | 说明 |
|---|---|
| watch 节点 `action` | 维持 `{trigger_run, notify_only}`；语义映射：`notify_only`=**直接通知**，`trigger_run`=**AI 润色后通知** |
| `_notify_watch` | 渲染顺序：脚本 `notify.template`（若声明且 mode 有效）→ 否则现有 `format_watch_message` |
| 前端监听源节点「命中动作」文案 | 「直接通知（按脚本格式）」/「AI 润色后通知」；若脚本 `modes` 不含对应模式 → 置灰并提示 |
| 校验 | 后端软校验：脚本未声明 `direct` 时，`notify_only` 仍可回退到 `format_watch_message`（不 hard fail） |

## 6. 首个消费者：`redk_guard` 持仓风控脚本

- 数据源：`GET /api/v1/paper-trade/positions?strategy=<strategy>`（返回 `buy_price / quantity / latest_price / latest_return_rate / max_return_rate / status / stock_name`）
- 参数（**全部可配**，放脚本 paramsSchema，用户在节点上填）：
  `strategy`(默认 `redk-short-wave`)、`stop_loss_pct`(-5)、`take_profit_half_pct`(10)、`take_profit_all_pct`(15)、`trailing_trigger_pct`(8)、`trailing_drawdown_pct`(3)
- 规则（逐只，产出 `rule` 与 `suggestion`）：
  1. `return_rate ≤ stop_loss_pct` → 止损
  2. `return_rate ≥ take_profit_all_pct` → 清仓
  3. `return_rate ≥ take_profit_half_pct` → 止盈一半
  4. `max_return_rate ≥ trailing_trigger_pct` 且 `return_rate ≤ max_return_rate - trailing_drawdown_pct` → 移动止盈
- 输出：`action_count`（需处理数）、`actions[]`（`code/name/buy_price/latest_price/returnPct/rule/suggestion`）、`checked_count`、`as_of`
- 监听源使用：条件 `action_count ≥ 1`；metadata `watchVisible: true`；`notify.modes=["direct","harness"]`
- **仅提醒、不下单**（半自动口径与任务 122 保持一致）

## 7. 验收标准

### 后端单测（pytest，`services/invstbot/tests/`）
1. 混合图 + `trigger=schedule`：watch 被跳过（skipped 结果）、data_script 正常、`sentinel.hit=True` → 不误触发 `NoHit`；
2. 混合图 + `trigger=watch(watch_node_id=N)`：仅 N 参与；data_script/data_api 未执行（无材料）；
3. 纯监听图 + `trigger=schedule`：**行为与现状一致**（回归锚点）；
4. `plan_type=manual` / `schedule_type=none`：`next_run_for → None`；`collect_due_tasks` 不返回；创建 API 接受该组合；
5. `notify.template` 渲染：占位符与 `{actions}` 循环输出正确；无模板时回退 `format_watch_message`。

### 集成验证（任务 122）
- `POST /api/automations/122/run`（manual）→ 正常出选股清单（watch 不影响）；
- 构造 watch 命中（临时把阈值放宽/命中条件设为必真）→ 触发 run：材料为事件详情，输出风控提醒；
- `notify_only` + direct 模板 → 钉钉收到固定格式通知。

### 质量门
- 后端：`services/invstbot/run_tests.sh tests/<相关文件>` 全绿；新增测试覆盖上述 5 点；
- 前端：`npm test` 全绿 + `npm run build` 通过；
- 不改变现有 API 响应结构（除新增字段）。

## 8. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 哨兵评估是全部工作流共用路径 | `eligible=None` 保持现状；新行为仅在「混合图」或 `trigger=watch` 出现；纯监听任务零变化（§3.2 条件） |
| 并行开发冲突 | 分包：后端机制 / 前端表单 / 脚本 三者文件不重叠；统一由主代理 review + 提交 |
| 通知模板注入 | 模板仅做字段渲染，不执行表达式；缺字段渲染为空串并记录 warning |
| 回滚 | 单提交 revert；无 DB 迁移（仅新增枚举值） |
