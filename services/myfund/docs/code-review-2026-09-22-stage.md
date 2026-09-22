# myfund 深度代码审查（下一阶段对焦，2026-09-22）

> 视角：可直接对客的资产账户 + 投研自动化。本轮是 P2（PR #26）合进 `main` 之后的对焦，不重复已闭合的数字/计费项。
> 基线：`main@7940ecb`（#26：夏普非年化、估算免责上持仓、画布拦混选、回撤 3y/5y 只在控件隐藏）。
> 范围：持仓账本、适当性、组合层、旧轨退役。对照当前源码。未给出文件位置的猜测不进入分级。
> 仍不放行：`/flash/*`、`/onepage`、自定义代码节点、`node_results` 表、未重做 golden 的 `LINKED_RULE_PRECEDENCE`。

---

## 1. 结论

**「钱和失败会被说成成功」的主路径，以及几条会算错的对客数字，已经合进 `main`。** 它现在是一个 **主账本对得上、失败会闭嘴、口径写在标签上的内部投研工作台**。

挡下一阶段投产的东西换了：不再是「这笔今日盈亏是反推的」，而是 **持仓还不是账、自动化默认就开、组合层没接到用户持仓、新旧两条创建轨同时可跑**。

| 维度 | `main@7940ecb` | 还开着 |
|---|---|---|
| 持仓 | MTM：`数量 × 行情 − 用户录入成本`；无行情不画 ¥0 | 没有流水驱动的成本；没有现金/在途/已实现；`holding_transactions` 建了表但零读写 |
| 自动化启用 | 创建向导 / API / 构建成功都默认或强制 `enabled=1` | 没有发送前确认；程序尾注代替不了开启前的同意 |
| 组合 | `concentration()` 在 F3 自选任务里算基金披露集中度 | 不读 `holdings.quantity`；持仓页 / `myfunds_quotes` 看不到 |
| 双轨 | `/automations/new` 默认工作流；调度/脚本库共用 | Watchlist 向导和 Prompt 页签仍创建旧任务包；`scripts_runner` 仍是生产路径 |

一句话：下一阶段按对客价值排序是 **先挡住「默认就推送」**，再 **声明持仓是市值不是账**，然后 **藏起旧创建口**。不要在这批之前加组合归因或会计分录。

---

## 2. 已合进 main、不要推倒

| 批次 | 现在的代码事实 |
|---|---|
| #23 / #25 | 付费 run 余额门；待补扣可重放；无行情不画 ¥0；ETF 走独立复权；金价拒 `implied_from_pct` |
| #26 | 夏普对客写非年化；`nav_change` as-of 早于全部点返回空；持仓估算免责；画布就绪拦金银混选；回撤 3y/5y 控件隐藏、保存仍 422 |

这些回归测试应当继续钉住。

---

## 3. 持仓：市值快照，不是会计账

### 事实

`holdings` 表（`schema_mysql.py` 约 123–145 行）只有静态 `quantity` / `cost_price` / `cost_amount`。`holding_transactions`（同文件约 147–160 行，类型含 `buy|sell|dividend|split|fee`）**已建表、零 API、零 UI**。产品计划 M5（`docs/holdings-product-plan.md` §11）写的是「流水重算」，还没落地。

市值与盈亏两边都是 MTM：

- 前端 `positionsCalc.js`：`marketValue = qty × price`，`pnl = MV − cost_amount`
- 代理 `agent_tools.py` `_myfunds_quote_item`：同一套；`summary.basis = "market"`
- MCP `user_data_mcp.py` `myfunds_summary`：只加总 `cost_amount`，并写明 `"basis": "cost"`

**没有：** 现金户、在途、费用入成本、分红再投资、拆分调仓、货基万份收益入账、已实现损益。黄金「费用/点差」写在 `account` 字段，不进盈亏。货基万份收益只在估算管线（`fund_estimate.py`），持仓基金仍用单位净值 × 份额。

`fund_lookthrough.concentration()`（`fund_lookthrough.py` 约 551–581 行）吃的是 iFund **披露持仓**，名单来自 `watchlist_item`，不是用户 `holdings`。F3 任务脚本和自选文案用它；持仓页和 `myfunds_quotes` 不用。

### 不要做

- 不要 silently 改基金市值口径（继续用单位净值；除息日列表日收益继续用累计净值）。
- 不要把单票/单基 `concentration()` 加成「你的账户怎么样」。
- 不要在声明之前把 `holding_transactions` 接成「真实成本」——用户会把加权成本当成券商账。

### 建议的第一刀（H1，声明，不改数）

持仓总览加一条固定说明：市值按最新行情 × 数量；成本是用户录入快照；**不是会计账本**；不含现金、在途、分红送股、费用和已实现。可选：列表接口加 `valuation_basis=mark_to_market`。

验收：文案出现在 Positions 总览；`positionsCalc` 数字不变。

---

## 4. 适当性：默认就开，尾注代替不了同意

### 事实

创建路径默认打开任务：

- `AutomationCreateWizard.jsx`：`useState(true)`，重置也写回 `true`
- `AutomationEditor.jsx` / `AutomationTaskInfoDialog.jsx`：新任务 `enabled: true`
- `automationCreatePayload.js`：`enabled: state.enabled !== false`
- `automation.py`：`AutomationCreate.enabled` 默认 `True`；`insert_automation(..., enabled=True)`

构建成功会 **覆盖** 用户的关闭选择：`build_service.py` `_write_active` 写 `status='active', enabled=1`（约 115、121 行）。Prompt 轨异步构建完成后，即使用户创建时关了开关，也会被打开。

发送侧只有程序尾注 `NOTIFICATION_DISCLAIMER`（`workflow_notifications.py`：「以上内容根据公开数据整理，不构成投资建议。」）。`notify_enabled` 在有 `notify_channel` 或磁盘 `task.json` 时默认 true。仓库里没有 suitability / risk_ack / 投资者类型 / 年龄字段。

已有、可复用的「先确认再跑」：`chat_proposal.py` 落库 `enabled=False, status=pending_approval`。

`status` 和 `enabled` 已经绑死，不能只改默认值：

- `insert_automation`：`status` 省略时 `enabled → active / paused`；`status=active` 会把 `enabled` 强制成 `True`；`building` **不**改写 `enabled`。
- HTTP `POST /api/automations`：工作流图或 `task_type=workflow` 跳过异步构建，`status` 按上面解析；旧轨进 `building`，`enabled` 能先保住。
- `PATCH`：`enabled true/false` 在 `active|paused` 之间互转。
- `_write_active`：构建成功写死 `status='active', enabled=1`，覆盖用户关掉的开关。
- `collect_due_tasks`：只扫 `enabled=1`。

所以 S1 的产品态是 **新建 = paused + enabled=0**，不是「active 但没开」。S2 是构建成功只把 `building →` 用户当初选的状态，不再写死打开。

| 编号 | 做什么 | 验收 |
|---|---|---|
| S1 | 向导 / 编辑器 / 保存框 / API 默认 `enabled=false`；payload 不再把缺省当成 true | 新建任务不进 `collect_due_tasks`，直到用户打开 |
| S2 | `_write_active` 按创建时的 `enabled` 写成 `active` 或 `paused`，不再写死 `enabled=1` | 创建时关闭的任务，构建完成后仍是关的 |
| S3 | 第一次 `false→true` 要勾选 `NOTIFICATION_DISCLAIMER`；ack 写入 `definition.enable_disclaimer_ack_at`；已 `enabled=1` 的存量视为已同意 | 没勾选 400；再暂停再开不用二次勾选；已开任务不打断 |

不要本批做投资者分类、适当性问卷表、年龄校验。不要为 S3 加新表。

---

## 5. 双轨：旧创建口还在，运行器不能拆

### 事实

调度入口一份（`automation_runner.py` 约 2584–2595 行）：有工作流图或 `task_type=workflow` 走 `run_workflow_task`，否则 `run_task_with_scripts`。两边共用脚本库、通知、调度器。

新创建默认工作流（`/automations/new`，`resolveNewEditorMode` 无参已是 workflow）。旧轨仍从 Watchlist 的 `AutomationCreateWizard`（`W1_*`–`W6_*`）和编辑器 Prompt 页签（含 `?mode=prompt`）进来，经 `build_planner` / `build_service` 写成 `data/tasks/<id>/task.json`。

架构评审写明：旧轨维护模式，**不要迁移存量**；Phase 4 也不是删 `scripts_runner`。没有 EOL 日期。

### 建议的第一刀（R1）

- **新创建** 藏起 Prompt 页签；`resolveNewEditorMode` 不再认 `?mode=prompt`。
- Watchlist 卡片不要再挂 `AutomationCreateWizard`（它走旧模板包）；改 `navigate('/automations/new', { state: 预填 })`。
- 存量 prompt 任务编辑页仍显示 Prompt 页签；`scripts_runner`、`fix-script`、磁盘 `task.json` **全部保留**。
- 运行日志已经能数：`workflow_runner` 写 `track=workflow`，`scripts_runner` 写 `track=unified`。本批不要改字段名。

不要本批删 `scripts_runner`、`build_planner`、`TYPE_SPECS`，不要改 `LINKED_RULE_PRECEDENCE`。

---

## 6. 组合层：有函数，没接到用户持仓

`concentration()` 算的是基金披露 top10 / 行业 HHI，名单是自选。接到持仓页需要：用 `holdings.quantity` 做权重、拉披露、和 MTM 盈亏分栏，并且不能把「这只基金重仓茅台」说成「你的账户重仓茅台」。

**本阶段不做。** 排在 S1–S3、H1、R1 之后。

---

## 7. 建议的下一批次

不要加会计分录或组合归因，直到下面三件事有回归测试。

| 顺序 | 做什么 | 验收 |
|---|---|---|
| 1 | 新建自动化默认关闭；构建成功不强制打开；第一次启用要勾选免责 | 新建任务不进 `collect_due_tasks`；创建时关闭的任务构建后仍关闭；未勾选启用返回错误 |
| 2 | 持仓总览声明「市值快照，不是账本」 | 文案在 Positions；数字与 `positionsCalc` 现网一致 |
| 3 | 新创建只走工作流；Watchlist 不再开旧向导 | 存量旧任务仍跑；`scripts_runner` 测试不删 |

做完这三件，再动 `holding_transactions` 加权成本（产品计划 M5）和持仓版 `concentration()`。会计分录、适当性问卷、删除旧运行器，仍是再下一阶段。

---

## 8. 开工切片（同意后再改代码）

不改公式、不改计费、不加表。按这个顺序动文件。

### S1–S3 默认关闭 + 构建不强制开 + 首次启用勾选

| 文件 | 改什么 |
|---|---|
| `app/automation.py` | `AutomationCreate.enabled` 默认 `False`；`insert_automation` 默认 `False`。`AutomationPatch` 加 `disclaimer_ack: StrictBool \| None`。`PATCH enabled=true` 且任务尚未 ack、也不是存量已开：没勾选 → 400；勾选 → 写入 `definition.enable_disclaimer_ack_at`。已 `enabled=1` 视为已同意。 |
| `app/build_service.py` `_write_active` | 读当前行 `enabled`：1 → `status='active'`；0 → `status='paused', enabled=0`。不要再写死 `enabled = 1`。 |
| `app/chat_proposal.py` | 继续 `pending_approval` + `enabled=False`；批准走现有 `/approve`，不套 S3 复选框。 |
| `apps/myfund-web/.../AutomationCreateWizard.jsx` | `useState(false)`，`reset` 也回 `false`。 |
| `apps/myfund-web/.../AutomationEditor.jsx` | 新建 `useState(false)`。 |
| `apps/myfund-web/.../AutomationTaskInfoDialog.jsx` | `EMPTY_INFO.enabled = false`。第一次把关改成开：对话框展示 `NOTIFICATION_DISCLAIMER`，未勾选不能确认。 |
| `apps/myfund-web/src/lib/automationCreatePayload.js` | `enabled: Boolean(state.enabled)`，缺省不再当 true。 |
| `apps/myfund-web/src/lib/i18n.js` | 启用确认文案（中英）。 |

测试：

- `test_async_build.py` / `tests/test_automation_versions.py`：创建 `enabled=0, status=building`，`_write_active` 后仍是 `paused` + `enabled=0`；`enabled=1` 的仍变成 `active`。
- 新建 HTTP 默认：不进 `collect_due_tasks`。
- PATCH 首次启用无 ack → 400；有 ack → `active`；存量已开任务 PATCH 其它字段不要求 ack。
- `automationCreatePayload.test.js` / `automationEditorEdit.test.js`：缺省 `enabled === false`。

### H1 持仓总览声明（不改数）

| 文件 | 改什么 |
|---|---|
| `apps/myfund-web/src/lib/i18n.js` | 新键 `positions.mtmDisclaimer`：市值 = 最新行情 × 数量；成本是用户录入快照；不是会计账本；不含现金、在途、分红送股、费用、已实现。 |
| `apps/myfund-web/src/pages/Positions.jsx` | 总览里 `todayPnlTimezoneNote` 旁固定展示。基金 tab 的 `estimateDisclaimer` 保留。 |
| `app/holdings.py`（可选） | 列表/汇总加 `valuation_basis: "mark_to_market"`，不改数字。 |

**不要改** `positionsCalc.js`。`positionsCalc.test.js` 数字断言保持原样。

### R1 新创建只走工作流

| 文件 | 改什么 |
|---|---|
| `automationCreatePayload.js` `resolveNewEditorMode` | 新建一律 workflow；忽略 `?mode=prompt`。 |
| `AutomationEditor.jsx` | 新建不渲染 Prompt 页签；编辑存量非工作流任务仍显示。 |
| `Watchlist.jsx` | `openWizard` 改为 `navigate('/automations/new', { state: { template, symbols, universe } })`；拆掉 `AutomationCreateWizard`。 |
| `automationCreateWizard.test.js` | Watchlist 断言改成走 `/automations/new`，不再挂向导。 |

**不要删** `scripts_runner.py`、`build_planner.py`、`TYPE_SPECS`、`AutomationCreateWizard.jsx`（其它入口若还在用先留着）。**不要改** `track=unified` / `track=workflow`。

### 本批明确不做

`holding_transactions` 读写、持仓加权 `concentration()`、适当性问卷、删旧运行器、`/flash/*`、`/onepage`、自定义代码节点、`node_results`、未重做 golden 的 `LINKED_RULE_PRECEDENCE`、`php_intval`、基金市值改累计净值。
