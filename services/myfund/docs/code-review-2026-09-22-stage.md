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

### 建议的第一刀（S1–S3）

| 编号 | 做什么 | 验收 |
|---|---|---|
| S1 | 向导 / 编辑器 / 保存框 / API 默认 `enabled=false` | 新建任务不进调度，直到用户打开 |
| S2 | `_write_active` 不再写死 `enabled=1`，保留创建时的开关 | 创建时关闭的任务，构建完成后仍是关的 |
| S3 | 第一次打开「启用」时展示 `NOTIFICATION_DISCLAIMER`，未勾选不得 PATCH `enabled=true` | 没有勾选就 400；已有开启任务不打断 |

不要本批做投资者分类、适当性问卷表、年龄校验。

---

## 5. 双轨：旧创建口还在，运行器不能拆

### 事实

调度入口一份（`automation_runner.py` 约 2584–2595 行）：有工作流图或 `task_type=workflow` 走 `run_workflow_task`，否则 `run_task_with_scripts`。两边共用脚本库、通知、调度器。

新创建默认工作流（`/automations/new`）。旧轨仍从 Watchlist 向导（`W1_*`–`W6_*`）和编辑器 Prompt 页签进来，经 `build_planner` / `build_service` 写成 `data/tasks/<id>/task.json`。

架构评审写明：旧轨维护模式，**不要迁移存量**；Phase 4 也不是删 `scripts_runner`。没有 EOL 日期。

### 建议的第一刀（R1）

- **新创建** 藏起 Prompt 页签；Watchlist 向导改走 `/automations/new`（可带预填简单链）。
- 存量 prompt 任务、`scripts_runner`、`fix-script`、磁盘 `task.json` **全部保留**。
- 运行日志已有 `track=workflow` 的，补 `track=legacy`，方便以后数两条轨。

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
