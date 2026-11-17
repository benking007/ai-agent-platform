# myfund LLM 计费改造方案：跑前预估拦截 + 超支交付兜底

> 状态：P0–P3 已实施（代码 + 单测）。生产 myfund.service 未部署、未重启、未 merge。  
> 范围：`services/invstbot` 对话（chat）与自动化（automation / workflow）两条主路径。  
> 依据：生产 `logs/uvicorn.log` 事故 + 2026-10-09 代码通读。  
> 非范围：白猪积分（AOTH `tokens`）、`ext_billing_port` / SkillPay 按次售卖、基金净值估算（`docs/myfund-estimation.md`）。

---

## 1. 现状与失败链

### 1.1 计费口径（现网真实公式）

点数账户与流水在 `user_point_account` / `user_point_transaction`（`schema_sqlite.py:194-218`、`schema_mysql.py:297-323`）。  
`consume_points`（`app/points.py:195-272`）是**唯一**会把 LLM 用量写成 `type='consume'` 流水的函数。

**单价来源（现价，不是历史价）：**

| 项 | 位置 | 现值 / 规则 |
|---|---|---|
| 模型表 | `model.price_per_1k_input` / `price_per_1k_output` | 列名仍是 per_1k（不改列）。实际扣点除数是 2000：点 / 2000 token（`points.TOKENS_PER_PRICE_UNIT`） |
| 读取 | `points._model_prices` `87-108` | `SELECT ... FROM model WHERE key = ?` |
| 缺行 / 非法 | 同函数 | 回落 `DEFAULT_INPUT_PRICE=0.57`、`DEFAULT_OUTPUT_PRICE=2.30` |
| 目录默认 | `model_defaults.json` | flash / pro / vision / mybot_flash / mybot_pro 均为 **0.57 / 2.30** |

**生产库迁移（Tokyo 等已有 `model` 行）**：代码 seed 不覆盖已存在 key 的目录价；部署后需手工或脚本 UPDATE，例如：

```sql
UPDATE model
SET price_per_1k_input = 0.57, price_per_1k_output = 2.30
WHERE (price_per_1k_input = 0.31 AND price_per_1k_output = 2.43)
   OR (price_per_1k_input = 1 AND price_per_1k_output = 2);
```

同时将 automation 配置中的 `cache_discount_percent` 设为 **95**（seed/默认值不覆盖已持久化的配置行）。

SQLite / MySQL 列类型分别为 REAL / DOUBLE，存 **0.57** 与 **2.30**（无需四舍五入）。`TOKENS_PER_PRICE_UNIT` 仍为 **2000**，充值 **200 点/元** 不变。
| 缓存折扣 | `automation_config.cache_discount_percent`，默认 95（`automation_config.py:206`） | `points._configured_cache_discount_percent` `186-192` |

**扣点公式（`points.py:234-248` + `orchestration_core.billable_input_tokens` `424-434`）：**

```
billable_input = (input - cached) + cached * discount/100
points = round(billable_input/2000 * price_in) + round(output/2000 * price_out)
if points > max(0, balance):
    raise InsufficientPointsError(f"点数不足：需要 {points}，余额 {available}")
    # 不写流水，同一 ref_id 可在充值后重放
```

要点：

- **按 token 计费**，不是按次数、不是按墙钟。
- **用当前模型表单价**，流水里的 `points` 是当时算死的整数，没有单独存「历史单价」。所谓「历史单价比」只能从流水反推：`points / (billable_tokens / 2000)`。参数名 `implied_per_1k` 是历史名称，单位与目录价一致（点 / 2000 token）。
- token 缺失时，`estimate_usage_tokens`（`points.py:120-135`）用 `len(text)//4` 估；这是**事后补量**，不是跑前预算。
- `ref_id` 必填；`(user_id, type, ref_id)` UNIQUE（`schema_mysql.py:321`、`db.py:1759`）保证幂等。
- 余额硬不变式：`available = max(0, balance)`，`adjust_points` 禁止调到负数（`points.py:318-319`）。**现网不可能出现负余额**。

**现成「预估」函数盘点：**

| 函数 | 作用 | 能否当跑前预算 |
|---|---|---|
| `estimate_usage_tokens` / `_with_cache` | 有 usage 用真值，否则按字数 / 4 | 否。依赖已经跑完的 prompt/answer/usage |
| `aggregate_usage_by_model` `148-183` | 按模型汇总真实 usage | 否。事后聚合 |
| `require_paid_run_balance` `79-84` | `balance <= 0` 则拒 | 半套。只拦 0 点，不估费用 |
| `get_balance` | 读余额 | 只读 |

**没有** `estimate_points` / 预扣 / reserve。`test_automation_budget_reserve.py` 里的 reserve 是 **token 预算**（父/子 Agent 上下文窗口），与点数无关。

### 1.2 charge 调用点

| 路径 | 函数 | 文件:行 | ref_id | 余额不足时 |
|---|---|---|---|---|
| chat 主收尾 | `charge_llm_result` | `chat.py:1087`（成功）/`1040-1042`（降级但仍有真实 usage） | `handle.job_id` | **上抛** → 见 1.3 |
| chat 轮询兜底 | 同上 | `chat.py:2352-2376` | `job_id` | 上抛会打穿 `GET /api/chat/jobs/{id}` |
| chat 孤儿收口 | `_charge_orphan_answer` | `chat_job_recovery.py:263-287` | `job_id` | 上抛。注释 458「内部吞异常」**与实现不符** |
| automation 统一管线收尾 | `charge_automation_run` → `_charge_automation_run` | `scripts_runner.py:1736-1756` → `automation_runner.py:1183/1125` | 单模型=`run_id`；多模型=`automation:{run_id}:{model}` | 外层 `except Exception`：warning「计费失败，待补扣」+ `success→partial`，**产物保留** |
| workflow 收尾 | `charge_automation_run` | `workflow_runner.py:208-219` | 同上 | 同上（内层已吞，不会落到 233 的 failed） |
| 推送摘要 | `charge_llm_result` | `automation_runner.py:2293-2304` | `sum:{run_id}` | 只 warning，摘要仍返回 |
| creator / prompt-draft / 旧 generate | `charge_llm_result` | `automation_creator.py:1498`、`automation_prompt_draft.py:241`、`automation_runner.py:2847` | 各自 ref | 只记 pending，API 仍返回草稿 |
| build_planner 等辅助 LLM | `charge_llm_result` | `build_planner.py:310/671` | 各业务 ref | 随调用方 |

`charge_llm_result`（`automation_runner.py:1213-1259`）契约：

- 只对 `result.ok and result.answer` 扣费；用 `result.model` + `result.usage` **单模型**，**不读** `usage_by_model`。
- `InsufficientPointsError`：**写入 `pending_point_charge` 后重新 raise**。
- 其它异常：只打日志，返回 `None`（不影响主流程）。

`charge_automation_run`（`1164-1210`）任何异常都先 `record_pending_charge` 再 raise；scripts/workflow 外层再吞。

充值后补扣：`payment.py:119-123` → `pending_charges.replay_pending_charges` `119-173`。余额仍不足则 **break**，队头堵住后面的单。

### 1.3 事故链（已用生产日志核对）

会话 `45415730-e765-41cf-8e6f-c751cb62aa52`，job `myfund-dx-3d52d6e23c1a4a24ad78bdd3d6458229`（`logs/uvicorn.log` ~314026-314039）：

```
_run_chat_agent_job 已生成 payload（ok=True, answer=真答案, usage=真实 token）
  → chat.py:1087 charge_llm_result
    → estimate_usage_tokens_with_cache + consume_points
      → InsufficientPointsError: 需要 2713，余额 474
        → record_pending_charge(kind=aux, ref_id=job_id)
        → raise
  → start_chat_job 工厂 except Exception (chat.py:1173)
    → logger: "chat job boundary degraded"
    → _compact_partial_summary(..., reason="点数不足：需要 2713，余额 474")
    → agent_summary.py:285 "chat fallback summary detail: 点数不足…"
    → 用降级摘要覆盖 payload.answer，usage={}，agent_run.status=partial
    → JobOutcome(exit_code=0)   ← 任务体「成功」
  → jobs._supervise_coro: exit 0 → status.json = done + partial
```

前端（`apps/myfund-web/src/hooks/useChatFlow.js`）：

- `pollJob` 看到 `status ∈ {done,failed,stopped}` 即结束（`135,321`）。
- `formatResult`：`done` 时直接展示 `answer`（`61-64`）。用户看到的是降级摘要，不是真答案。
- `agent_summary.py:291-295` 把「点数不足」归为 **配置缺口**，正文变成「未能回答的原因 / 账户条件存在配置缺口」。

automation 对照（`需要 411，余额 24`）：

- `_finish`（`scripts_runner.py:1736-1756`）已吞异常，报告文件仍 finalize。
- 用户侧：run `status=partial`（前端 `runStatusLabel('partial')='完成'`，`automationUtils.js:359-371`），warning 带「计费失败，待补扣」。
- **产物没丢**，但 0 点门槛没挡住「余额 24、实际 411」这种明显不够的启动。

### 1.4 现有「跑前」闸门（都不够）

| 入口 | 检查 | 缺口 |
|---|---|---|
| `POST /api/chat` `1863-1864`、`resume` `2052-2053` | `get_balance() <= 0` → HTTP 402「点数不足，请联系管理员或稍后再试」 | 474 > 0 放行；无预估；无「预估 X / 余额 Y」 |
| `scripts_runner` `1831-1836`、`workflow_runner` `96` | `require_paid_run_balance`：仅 `<=0` | 24 > 0 放行 |
| `POST /automations/generate` `2114-2119` | 同上 → 402 | 只挡创作，不挡 scheduled/manual run 的 HTTP 层 |
| `POST /automations/{id}/run` `2133` | **HTTP 层无点数检查**，直接 202 | 失败发生在后台 `_finish` |
| `agent_runtime` 每轮 / 收尾轮 `2853-2858`、`2586-2590` | `get_balance() <= 0` → 「点数不足，已中止」 | 并发另一任务扣光后，**进行中的任务会被中途掐死** |
| 前端 `friendlyChatError` `50-58` | **不识别 402** | 落到 `chat.diagnosisRequestFailed`：「诊断请求失败：{message}」 |

### 1.5 fallback summary 机制

`agent_summary.compact_partial_summary`（被 `chat.py:1208`、`979` 调用）：

- 输入：已有 events / tool_calls / **reason** / 用户问题。
- 输出：固定四段 Markdown（目标 / 执行情况 / 未能回答的原因 / 建议）。
- 「点数不足」命中 `has_config_gap`（`291-295`），对外不回显具体余额数字。
- **设计意图**：agent 没产出正文时的确定性降级。  
- **事故误用**：agent **已经产出正文**，收尾扣费异常被工厂当成「agent 崩溃」，用降级摘要**替换**真答案。

---

## 2. 跑前预估公式与拦截点

### 2.1 原则

1. 预估点数必须走**与 `consume_points` 同一条公式**（现价 × 预估 token × 缓存折扣），禁止另发明细价。
2. 拦截发生在**任务真正开始执行之前**（chat：`spawn_coro_job` 之前；automation：`_insert_run` / Agent 调用之前）。
3. 对用户文案必须同时给出 **预估消耗 X 点、当前余额 Y 点**。
4. 预估允许高估（多拦），不允许系统性低估到「474 也能开 2713 的深研」。

### 2.2 预估公式

新增只读函数（建议放 `points.py`，本方案不实现）：

```
estimate_run_points(user_id, surface, model_key, *, hint=None) -> Estimate
# surface ∈ {chat, automation, workflow, aux}
# Estimate = {points, input_tokens, output_tokens, cached_input_tokens,
#             model_key, source, sample_n, balance, available}
```

**Token 预估（按优先级）：**

| 优先级 | 来源 | 适用 |
|---|---|---|
| A | 本用户、同 surface、最近 N 笔成功 `consume` 的 **p75** `(tokens_input, tokens_output, cached)` | 有历史（建议 N=20，最少 3 笔） |
| B | 全站同 surface、最近 14 天 p75 | 新用户 / 样本 < 3 |
| C | 配置地板（见下） | 全站也没有样本 |

surface 用 `ref_id` 前缀区分（现网已有稳定约定）：

- chat / 孤儿：`myfund-dx-*` 或裸 `job_id`
- automation 单模型：纯数字 `run_id`；多模型：`automation:{run_id}:{model}`
- 辅助：`sum:` / `prompt-draft-` / creator ref / `judge:` …

**点数换算（与现网一致）：**

```
price_in, price_out = _model_prices(conn, model_key)          # 现价
discount = _configured_cache_discount_percent()               # 默认 95
billable_in = billable_input_tokens(in_tok, cached, discount)
raw = round(billable_in/2000 * price_in) + round(out_tok/2000 * price_out)
estimate = ceil(raw * SAFETY)                                 # SAFETY 建议 1.3
estimate = max(estimate, FLOOR[surface])
```

**「历史单价比」怎么用（只作缺价兜底，不替代公式）：**

```
# 名称 implied_per_1k 保留；分子分母用同一除数 2000，反推预估与除数无关。
implied_per_price_unit = sum(points) / sum(billable_tokens / 2000)   # 从流水反推
# 仅当 model 行缺失或单价被改成 0 时：
estimate = ceil((billable_tokens / 2000) * implied_per_price_unit * SAFETY)
```

正常路径必须用 **当前** `model` 表单价 × 历史 token 量。价格上调后预估自动变贵；价格下调后预估变便宜。不要直接拿历史 `points` 当预算（会把旧价冻结进新请求）。

**建议地板（由本事故量级标定，上线前用生产流水复核 p50/p75/p95）：**

| surface | FLOOR | 事故对照 | 含义 |
|---|---|---|---|
| chat | 800 | 实扣 2713（深研/编排偏肥） | 普通单轮；深研再乘 mode 系数 |
| chat + deep_research / orchestrated | 2000 | 2713 | 余额 474 必拦 |
| automation / workflow | 400 | 实扣 411 | 余额 24 必拦 |
| aux（draft/summarize/creator） | 20 | 现测 3 点量级 | 辅助调用 |

`hint` 可带 `mode` / `research_depth` / 历史同 task_id 的最近 run 消耗，用于上调 FLOOR。

**可用余额：**

```
available = balance - reserved     # reserved 见 §3.3；一期可先 = balance
if available < estimate: reject
```

0 余额、负余额：`available <= 0` 一律拦截，沿用现在的 0 点闸，但文案改为带数字。

### 2.3 chat 拦截点

**主拦截（必须）：** `POST /api/chat`（`chat.py:1856`）在 `start_chat_job`（约 1990+）之前、现有 `get_balance<=0`（`1863`）升级为预估比较。

建议顺序：

1. `chat_jobs_accepting`（已有 503）
2. `check_input_gate`（已有 400）
3. **`ensure_points_for_run(user, surface=chat, model, mode)`**
4. 写 session / 抢并发槽 / `spawn_coro_job`

失败：HTTP **402**，body 建议：

```json
{
  "detail": "预估消耗 2100 点，当前余额 474 点，请充值后再试",
  "code": "insufficient_points",
  "estimated_points": 2100,
  "balance": 474,
  "available": 474,
  "surface": "chat"
}
```

兼容：FastAPI 现有 `detail` 字符串仍可被 `client.js:228-231` 抽成 `ApiError.message`。前端再认 `code`（见 §4）。

**次拦截：**

| 入口 | 处理 |
|---|---|
| `POST /api/chat/jobs/{id}/resume` `2040` | 同样预估。resume 会再跑一轮 LLM |
| `start_chat_job` `1096` | 防御性再检一次（被内部调用时也不漏） |
| 工厂 `1173` / `_run_chat_agent_job` `1086` | **不再**把扣费失败当 agent 崩溃（见 §3） |

不要把拦截放到 `_run_chat_agent_job` 开头：那时 job 已 spawn、session 已 insert、前端已开始轮询。

### 2.4 automation 拦截点

两条执行体都要拦（scheduler 不走 HTTP）：

| 路径 | 现闸门 | 改造 |
|---|---|---|
| 统一脚本管线 | `scripts_runner.py:1831-1836`，在 `_insert_run` **之前** | 换成 `ensure_points_for_run(surface=automation, task_id=…)`；失败 `_finish("failed", 带 X/Y 的文案, notify=False)` |
| workflow | `workflow_runner.py:96`，同样在 `_insert_run` 前 | 同上；失败走现有 `except InsufficientPointsError → status=failed`（`233-236`） |
| 手动 HTTP | `POST /automations/{id}/run` **无检查** 直接 202 | **同步**预估，失败 402（避免「已开始」假象）；runner 内仍保留闸（scheduler 需要） |
| `POST /automations/generate` | 仅 0 点 | 用 aux 地板预估 |
| `prompt-draft` `202-203` | 仅 0 点 | 同上 |
| scheduler `scheduler.py:526` | 间接触发 runner | 只依赖 runner 闸，不要在调度器再写一套 |

automation 对用户的失败态：

- HTTP 同步入口：402 + `预估消耗 X，余额 Y`。
- 定时触发：run 行 `status=failed, error=预估消耗 X，余额 Y`；**不要**发「分析结论」通知（现 `notify=False` 可保留）。

### 2.5 预估不准时的产品语义

- 预估 **>** 余额：任务不启动，用户未消耗 token。
- 预估 **≤** 余额：启动。实际费用以收尾 `consume_points` 为准（可高于预估）。
- 预估写入审计：建议打结构化日志 `estimated_points/source/sample_n/balance`，不必先做新表。二期可把 estimate 挂到 `chat_job` / `automation_run` 方便对账。

---

## 3. 超支容忍与负余额策略

### 3.1 目标

预估通过后任务已经跑完：

1. **结论必须交给用户**（chat 真答案不得被 fallback 替换；automation 报告不得因扣费变 `failed`）。
2. 允许**小额超支**；超支先入账（可负余额），而不是丢答案。
3. 超出容忍的部分走现成 `pending_point_charge`，充值后重放。

### 3.2 容忍口径（建议冻结为配置，勿写死）

事故超支：chat `2713-474=2239`、automation `411-24=387`。前者应被 **§2 预估拦住**，不应靠超支吞下。超支只覆盖「预估打偏」的尾巴。

| 参数 | 建议初值 | 含义 |
|---|---|---|
| `OVERDRAFT_ABS` | **500** | 单笔允许透支的绝对上限（点） |
| `OVERDRAFT_RATIO` | **0.25** | 相对本笔预估：`actual - estimate ≤ estimate * 0.25` |
| `BALANCE_FLOOR` | **-500** | 账户余额下限；低于此值拒绝再入账，改 pending |
| 合成规则 | `slack = max(OVERDRAFT_ABS, ceil(estimate * OVERDRAFT_RATIO))` | 取宽的一边，避免小预估被比例削没 |

入账规则（收尾，持账户行锁，现 `_lock_account` `56-66`）：

```
actual = 按现公式算出的应扣点数
available = balance - reserved_this_run   # 先释放本 run 预留，见 3.3
if actual <= available:
    正常 consume，余额 >= 0
elif actual - available <= slack and balance - actual >= BALANCE_FLOOR:
    consume 全额，允许负余额；note='overdraft'
    不 raise，不写 pending
else:
    consume 到 BALANCE_FLOOR 的部分（或 0）
    差额 record_pending_charge（现表）
    不 raise 到业务边界
```

生产量级对照：预估若按 chat/orchestrated FLOOR=2000，余额 474 → **根本开不了跑**，2239 不会落到超支。预估 800、余额 900、实扣 1100 → 超 200，落入 500 绝对上限，允许负余额 -200。

### 3.3 并发：必须预留，不能只读余额

现网并发：

- chat：每用户最多 `CHAT_MAX_CONCURRENT_JOBS` 默认 **10**（`config.py:98`），`_try_acquire_user_chat_slot`（`chat.py:306-318`）。
- automation：多 task 可被 scheduler + manual 同时跑，**没有**跨 task 的点数锁。
- `consume_points` 有行锁，但锁的是**收尾瞬间**；跑前只读 `get_balance` 会让 10 个 chat 都看见同一笔 800 点。

**一期可接受的最小并发策略（无新表）：**

在 `ensure_points_for_run` 里与 `consume` 同一把 `_lock_account`：

```
available = balance - reserved
if available < estimate: reject
reserved += estimate
```

`user_point_account` 增列 `reserved BIGINT NOT NULL DEFAULT 0`（现表无 CHECK，只加列）。  
任务终态（成功 / 失败 / 取消 / 孤儿收口）必须 `reserved -= estimate`（夹 0）。  
`available = balance - reserved` 给闸门与前端展示。

没有 reserved 列时的降级（不推荐上生产）：只比较裸余额 + 超支兜底。10 路并发仍可能把账户打到 `10 * 实扣`。

### 3.4 边界

**新用户无历史**

- 走 §2 全站 p75 → FLOOR。
- 注册赠送 `MYFUND_SIGNUP_BONUS_POINTS` 默认 **2000**（`points.py` 中 `DEFAULT_SIGNUP_BONUS` / `_signup_bonus_points`），普通 chat FLOOR=800 会通过。
- 不要用「新用户免检」。

**0 余额**

- `available <= 0`：拦截，不启动。
- 已在跑的任务：收尾按 §3.2 入账 / pending，**交付答案**。
- `agent_runtime` 每轮 `get_balance()<=0` 中止（`2857-2858`）与「进行中任务要跑完」冲突：改成只在 `available + OVERDRAFT_ABS <= 0`（或余额 ≤ `BALANCE_FLOOR`）时中止，避免另一笔收尾把余额打到 0 后掐死本轮。

**并发扣费**

- 预留 + 行锁：两个任务不能同时把同一笔余额算两次「够用」。
- `consume` 仍靠 `ref_id` UNIQUE，轮询兜底 / 孤儿收口不会双扣。
- pending 重放按 `created_at, ref_id` 顺序，余额不够 **break**（`pending_charges.py:166-167`）——保持；负余额入账后重放条件改为 `available` 能覆盖队头。

**负余额后如何恢复**

| 动作 | 行为 |
|---|---|
| 用户充值 | `payment` 入账（`type='grant'`）→ 余额向 0 / 正数回升 → `_replay_pending_after_credit` |
| 管理员调点 | `adjust_points` 现禁 `delta < -balance`。允许加正数还债；**不要**为了「再扣一笔」而放松管理员扣到更负 |
| 新 chat / 新 automation | `available <= 0` 或 `< estimate` → 402 / failed，文案带「账户欠费 Z 点，请先充值」 |
| 前端账户页 | `Account.jsx:484` 今日只展示数字；负余额加「欠费」态，引导充值 tab |
| 历史用户 | 上线前不存在负余额（应用不变式）。无需回填。pending 表里已有的欠费单继续重放 |

**chat 收尾不得再上抛（P0，可独立于预估先做）**

`_run_chat_agent_job` 在 `1086-1092` 包住 `charge_llm_result`：

- 成功：照旧 `schedule_turn_distill`。
- `InsufficientPointsError` / 超支入账：payload **原样**返回（真答案、真 usage、`agent_run.status` 保持 completed/partial 的业务含义）。
- 可选：`payload["billing"] = {charged, overdraft, pending, balance}` 给前端弱提示，**禁止**改 `answer`。
- 工厂 `1173` 的 boundary fallback **只**用于 agent 真崩溃，不得再吃到扣费异常。
- 轮询兜底 `2366`、孤儿 `_charge_orphan_answer` 同样禁止把扣费异常冒泡成 HTTP 5xx / 覆盖答案。注释 458 必须改到与实现一致。

automation `_finish` / workflow 内层 already 吞异常，保持「产物优先」；改为走 §3.2 入账后，warning 可从「计费失败」改成「已超支入账 / 待补扣」。

### 3.5 与 pending 表的关系

`pending_point_charge`（已有，`pending_charges.py`）继续承担：

- 超支超过 `BALANCE_FLOOR` 的差额；
- DB 瞬时失败（现 `charge_*` 已 record + raise / 吞）。

不要用 pending 表达「允许的负余额」——那笔钱已经在 `user_point_transaction` 里，账户 `balance` 为负即欠费。pending 只表示**还没入账的应扣**。

---

## 4. 影响面

### 4.1 要改

| 层 | 文件 | 改什么 |
|---|---|---|
| 账本 | `app/points.py` | `estimate_run_points` / `ensure_points_for_run`；`consume_points` 允许有上限负余额；`available=balance-reserved`；`get_balance` 只读账面，新增 `get_available` |
| 预留 | `schema_sqlite.py` / `schema_mysql.py` / `migrations/` | `user_point_account.reserved`；**不要**改 `type CHECK`（继续 grant/consume/admin_adjust） |
| chat 闸 | `app/chat.py` | 1863、2052 升级预估；1087/2366 扣费失败不覆盖答案 |
| chat 恢复 | `app/chat_job_recovery.py` | 扣费失败不抛；释放 reserved |
| automation | `app/scripts_runner.py` `1831`、`1736` | 预估闸；收尾按 §3.2 |
| workflow | `app/workflow_runner.py` `96`、`208` | 同上 |
| HTTP | `app/automation.py` `2133`、`2114`；`automation_prompt_draft.py:202` | 手动 run / generate / draft 的 402 带 X/Y |
| 运行中 | `app/agent_runtime.py` `2586`、`2853` | 0 点中止阈值改为地板，避免掐死在途任务 |
| 辅助扣费 | `app/automation_runner.py` `1213` | `InsufficientPointsError` 对 **chat 主路径**改为「入账或 pending + 不抛」；aux 路径可保持 pending。用参数 `raise_on_insufficient: bool` 区分，避免行为大爆炸 |
| 支付 | `app/payment.py` | 入账后重放逻辑可不变；确认负余额 + pending 共存时先抬余额再 replay |
| 前端 | `apps/myfund-web/src/hooks/useChatFlow.js` `50-58`；`i18n.js` `651` | 识别 402 / `insufficient_points`，展示「预估 X，余额 Y」+ 充值入口 |
| 前端 | `Account.jsx` 余额卡 | 负余额欠费态 |
| 前端 | 自动化 run / generate 错误 | 同步 402 同样文案 |
| 测试 | `tests/test_points_*.py`、`test_chat_billing_terminal.py`、`test_points_aux_charge.py:139` | 现断言「不足必 raise、不写流水」要按 surface 拆开 |

### 4.2 不要改

- LLM 调用、编排、token **预算**（`TokenBudget` / parent reserve）。
- `ext_billing_port.py` / SkillPay / 支付宝按次。
- 白猪积分技能与 AOTH 库。
- `fund_estimate.py` / `docs/myfund-estimation.md`。
- `jobs.py` 的 done/failed 语义（chat 扣费失败后仍应 `exit_code=0` + 真答案）。
- 支付验签与汇率（`docs/payment-callback.md`，200 点/元）。
- 管理员调点「不能调到负」——保留，避免人工把债扣得更深。

### 4.3 迁移 / 兼容

| 项 | 判断 |
|---|---|
| 历史负余额用户 | **无**。现网 `consume`/`adjust` 都不让余额 < 0 |
| `pending_point_charge` | 表已存在，兼容。语义从「失败待补」扩展到「超地板的差额」 |
| 流水 `type CHECK` | 不加新 type，超支仍是 `consume`，`note='overdraft'` |
| `reserved` 列 | 新列默认 0；老进程读不到列时预估退回裸余额（代码要容错） |
| 旧前端 | 只认 `detail` 字符串：只要 402 的 detail 已含「预估消耗 X，余额 Y」就能读懂；`code` 字段向前兼容 |
| 轮询 / 孤儿 | `ref_id=job_id` 幂等不变 |
| 深研 usage | `charge_llm_result` 仍按聚合 `usage` + 单 `model` 计价（现状）。预估用历史 **points** 对应的 token，不在本期拆 usage_by_model。若要对齐 automation 的按模型拆账，单列迭代，不阻塞本次 |

---

## 5. 风险与建议实施顺序

### 5.1 风险

| 风险 | 后果 | 缓解 |
|---|---|---|
| 预估偏低 | 仍出现「先跑后不够」 | SAFETY=1.3 + 按 mode 抬 FLOOR；§3 超支兜底 |
| 预估偏高 | 余额其实够却 402 | 用 p75 而非 max；观察一周后降 SAFETY；日志对账 |
| 预留泄漏 | `reserved` 只增不减，永久拦新任务 | 终态 / 取消 / 孤儿 / 进程重启对账（`reserved` 对不上 running jobs 则收回） |
| 负余额被当成 0 | `available = max(0, balance)` 现逻辑会让欠费户「看起来还能跑辅助路径」 | 所有闸门改读 `get_available`，**禁止**再 `max(0, balance)` 当可用 |
| 在途任务被 0 点掐死 | 与「跑完要交付」相反 | 改 `agent_runtime` 阈值 |
| `charge_llm_result` 一刀切不抛 | aux 单测 `test_insufficient_points_is_raised_and_replayed` 会红；creator 依赖 raise→pending | 用 `raise_on_insufficient` 默认保持 aux 行为，chat/automation 主收尾关 raise |
| 并发无预留就上预估 | 多开任务把债打到 `BALANCE_FLOOR` 以下 | 预估与 reserved **同一 PR**，或先把 `max_concurrent_jobs` 临时降到 1 |
| 前端不认 402 | 用户只看到「诊断请求失败」 | detail 字符串自描述；再补 i18n |
| 定时任务沉默失败 | 用户不知为何没跑 | failed run 的 error 写清 X/Y；可选站内信，本期不做推送结论 |

### 5.2 实施顺序（建议）

**P0 — 先止血（不依赖预估准不准）**

1. chat `1087` / 轮询兜底 / 孤儿收口：扣费失败 **不覆盖答案**、不 5xx。pending 照旧。
2. 单测：复现「usage 很大、余额不够 → payload.answer 仍是真答案」。

**P1 — 超支入账**

1. `consume_points` 按 §3.2 允许有上限负余额；超出地板的差额 pending。
2. 账户页能显示负数。充值回升 + replay 回归。
3. 改掉 `get_balance<=0` 中途掐死。

**P2 — 跑前预估拦截**

1. `estimate_run_points` + 历史 p75 + FLOOR。
2. chat POST/resume、scripts_runner、workflow_runner、手动 run HTTP。
3. 402 / failed 文案带 X/Y。前端认 402。
4. 用生产流水回放：474 vs 2713、24 vs 411 必须拦截。

**P3 — 预留列**

1. migration `reserved`。
2. 启动/收口对账，防止泄漏。
3. 恢复合理 `max_concurrent_jobs`。

**P4 — 观察与校准**

1. 打点：estimate vs actual 的误差分布。
2. 按 surface 调 FLOOR / SAFETY，避免长期误拦。
3. （可选）chat 按模型拆账，与 automation `usage_by_model` 对齐。

### 5.3 验收标准（设计级）

- 余额 0 / 负：chat 402、automation 不 insert running。
- 余额 474、chat orchestrated 预估 ≥2000：402，日志无 `charge_llm_result`。
- 余额 24、automation 预估 ≥400：不启动；定时 run=`failed` 且 error 含数字。
- 预估通过、实扣超过余额但落入 slack：答案完整可见；流水一笔 consume；余额为负；无 fallback summary。
- 实扣把余额打穿 `BALANCE_FLOOR`：答案仍在；部分 consume + pending；充值后 replay 补齐。
- 同一 `job_id` / `run_id` 轮询、孤儿、replay **不双扣**。
- 两路并发：第二路在 `available < estimate` 时被拦，不会两家都看见满余额。

---

## 附录 A — 关键现网行号速查

| 主题 | 位置 |
|---|---|
| 公式与不足异常 | `app/points.py:195-248` |
| 0 点闸 | `app/points.py:79-84` |
| 字数估 token | `app/points.py:120-145` |
| 缓存折扣默认 | `app/automation_config.py:206` |
| chat 收尾扣费 | `app/chat.py:1040-1042`, `1086-1087` |
| chat 扣费异常→降级摘要 | `app/chat.py:1173-1267` + `app/agent_summary.py:285-295` |
| chat HTTP 0 点 402 | `app/chat.py:1863-1864`, `2052-2053` |
| 轮询再扣 | `app/chat.py:2352-2376` |
| automation 收尾 | `app/scripts_runner.py:1736-1756`, `1831-1836` |
| workflow 收尾 | `app/workflow_runner.py:96`, `208-219`, `233-236` |
| charge 实现 | `app/automation_runner.py:1125-1259` |
| pending / 充值重放 | `app/pending_charges.py`, `app/payment.py:119-123` |
| 前端轮询与 402 | `apps/myfund-web/src/hooks/useChatFlow.js:50-74,286-328,486-514` |
| 前端 detail 抽取 | `apps/myfund-web/src/api/client.js:221-240` |

## 附录 B — 生产证据（节选）

```
chat job boundary degraded job=myfund-dx-3d52d6e23c1a4a24ad78bdd3d6458229
    charge_llm_result(...)  automation_runner.py:1232
    InsufficientPointsError: 点数不足：需要 2713，余额 474
chat fallback summary detail: 点数不足：需要 2713，余额 474
GET /chat?session=45415730-e765-41cf-8e6f-c751cb62aa52
```

同会话另一 job `myfund-dx-33c00c024dc7420e882e016d40bcc3fd` 同一模式。
