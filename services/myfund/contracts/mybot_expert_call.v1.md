# mybot → myfund 专家调用契约 v1

> 状态：**目标契约；v1 runtime slice 已落地**（`POST /api/v1/expert/calls` + mybot 接线）。本文仍是调用面的源。
> 定调：myfund 是可挂载综合专家，不是 bot 运行时本体。
> 对照：L5 数据主依赖见 [`services/fin_data/docs/l5-main-dependency-whitelist.md`](../../fin_data/docs/l5-main-dependency-whitelist.md)。计费闸门见 `app/points.py`。积分不足通知规则见 `notify_insufficient_points_run`。

读完这一页应能实现「runtime 怎么叫专家、成功/失败怎么判、谁扣点、重试是否安全」，不必先改 harness。

---

## 结论

| 问 | 答 |
|---|---|
| myfund 是什么？ | **L2 可选挂载专家**：行情 / 盯盘 / 选股 / 复盘，以及平台技能与积分闸门。 |
| bot 运行时是什么？ | **L1 `mybot-runtime`**：人设、工具白名单、bot 私有记忆、会话策略、编排。 |
| 数据中心呢？ | **L3**：fin-data（`/api/v1/findata`）+ ifund。专家内部消费，runtime **一般不直连**。 |
| 今天差在哪？ | L2 专家门面已落地。对话入口已降级 Jev：每一轮用户消息进 mybot agent（`execute_local_turn`），不再因关键词 / ROUTING / CUTOVER 自动 `create_expert_call`，也不再预编译到价。ExpertCall 实现保留；回滚 `MYBOT_JEV_DEMOTED=0`。 |

---

## 1. 定位

三层不得互相吞并：

| 层 | 名字 | 职责 | 不做什么 |
|---|---|---|---|
| L1 | `mybot-runtime` | 人设、工具白名单、bot 私有记忆、会话策略、编排、用户可见任务卡 | 不当行情权威；不直连 fin-data / ifund；不重复扣点 |
| L2 | myfund expert（可选挂载） | 综合专家：quotes / watch / stock-pick / review；平台技能；**唯一积分闸门** | 不拥有 bot 人设记忆；不替代 runtime 会话 |
| L3 | 数据中心 | fin-data 产品面 + ifund 公募权威 | 不被 L1 当聊天 API；不定义 bot 成功 |

挂载语义：某个 bot **可以**把 myfund 专家挂上，从而获得平台技能。直接调用 ExpertCall 时，未挂载仍返回 `expert_not_mounted`，而不是静默落到全量 invest harness，也不是去打 L3。对话入口降级后，未挂载 bot 的普通消息留在本地 agent，不因未挂载拒绝。

L2 对 L3 的主依赖仍受 L5 白名单约束：A 股日频三件套缺口是 503 硬失败；公募权威在 ifund，不在 `findata/fund/nav`。

---

## 2. 调用关系

目标：

```
用户 / mybot-web
    │  POST /api/mybots/{bot_id}/messages   （L1 用户面，本契约不改）
    ▼
L1 mybot-runtime
    │  persona / tool whitelist / bot-private memory / session
    │  POST /api/v1/expert/calls            （L2 专家面，本契约）
    │  + Idempotency-Key
    ▼
L2 myfund expert   ← 单次积分闸门 ensure_points_for_run
    │  quotes / watch / stock-pick / review
    │  不接收 bot 私有记忆 dump
    ▼
L3 fin-data /api/v1/findata  +  ifund
```

现状（进程内塌缩，见 §9）：

```
mybot-web  POST /api/mybots/{id}/messages { text }
    → app/mybot.py:post_message  落 mybot_run(status=running)
    → execute_mybot_run
    → run_agent("auto", role="invest", context={_user_id,_mybot_id})
         同核、无 AgentHarness、无入口计费、无幂等
    → mybot_run.answer | error
```

L1 用户面继续是 `/api/mybots/...`。L2 专家面是新的 `/api/v1/expert/calls`。二者不得再共用同一处理函数当「契约已落地」。

---

## 3. Request

目标入口：`POST /api/v1/expert/calls`

鉴权：站内 JWT（与现网 `get_current_user` 同锚：`user.id`）。**调用方身份只来自凭证 + runtime 已校验的 bot 归属，不接受请求体里的冒充 `user_id` / `bot_id`。** 这一点与现网 `app/mybot.py` 模块注释一致：`bot_id` 只来自路径和数据库。

### 3.1 身份（服务端裁定）

| 字段 | 来源 | 说明 |
|---|---|---|
| `user_id` | JWT | 计费账户、平台记忆、技能配额的锚 |
| `bot_id` | L1 已校验的路径/库 | 专家只记「谁在调用」，不因此接管人设 |
| `session_id` | L1 会话 | 可选；专家用来把同会话的多次调用对齐，不自建 bot 会话库 |

### 3.2 正文

```json
{
  "session_id": "sess_...",
  "idempotency_key": "mybot:12:sess_...:k1",
  "input": {
    "kind": "text",
    "text": "茅台今天怎么走",
    "skill": null,
    "skill_args": {}
  },
  "tool_scope": ["quotes", "watch", "stock_pick", "review"],
  "context": {
    "symbols": ["600519.SH"],
    "locale": "zh-CN",
    "visible_facts": {}
  }
}
```

也可用头 `Idempotency-Key` 代替正文键；两者都给时必须相同，否则 `invalid_request`。

| 字段 | 必填 | 说明 |
|---|---|---|
| `input.kind` | 是 | `text`（自由文本）或 `skill`（点名技能） |
| `input.text` | `text` 时必填 | 用户原话或 runtime 改写后的提问。计费/输入门禁扫描这段，不扫描 `visible_facts` |
| `input.skill` | `skill` 时必填 | 见 §3.3 |
| `input.skill_args` | 否 | 技能参数；不得带私有记忆 |
| `tool_scope` | 否 | runtime 白名单 ∩ 专家能力。缺省 = 该 bot 已挂载技能。空数组 = 只问答、不调技能 |
| `context.symbols` | 否 | 已解析标的 |
| `context.visible_facts` | 否 | runtime **主动出示**的短事实（持仓摘要、用户已选范围）。有上限，不是记忆 dump |
| `session_id` | 否 | L1 会话 id |
| `idempotency_key` | 是 | 见 §7 |

`bot_id` 若出现在正文，只能与 L1 已裁定值相同；不一致视为伪造，`auth_forbidden`。

### 3.3 专家技能（L2 能力面）

| skill | 含义 | 现网锚（能力在，入口未独立） |
|---|---|---|
| `quotes` | 行情 / 估值只读 | watchlist quotes、`myfunds_quotes`、fin-data 产品面行情 |
| `watch` | 盯盘 | `myfund-watch`（`app/skillpay_registry.py`） |
| `stock_pick` | 选股 | `myfund-stock-pick` |
| `review` | 复盘 / 点评 | 股票分析 / `fin-data-fundamental-review` 一类能力，不是独立 mybot API |

`tool_scope` 与 `input.skill` 冲突时（点名了未授权技能）→ `invalid_request`。未挂载专家 → `expert_not_mounted`，不要降级成「全工具 invest」。

### 3.4 禁止发送

L1 **不得**把下列内容放进 `context` / `text` / `skill_args`：

- bot 私有记忆全文、向量库 dump、系统提示词原稿
- 其它 bot 的 persona / 会话
- 通知渠道 token、支付密钥、JWT
- L3 原始表行或 mirror 水位（`mirror_*` / `cached_at` 不是产品成功标准）

专家收到疑似记忆 dump（超长「以下是该 bot 的全部记忆」类附件）应拒绝：`invalid_request`，`code=memory_dump_forbidden`。

---

## 4. Response

同步完成或异步落定时，信封相同。接受调用但未结束时 HTTP 202，之后用 `call_id` 查询（查询协议可与本信封共用，不在本文展开 UI）。

```json
{
  "call_id": "exp_...",
  "bot_id": 12,
  "session_id": "sess_...",
  "idempotency_key": "mybot:12:sess_...:k1",
  "status": "succeeded",
  "answer": {
    "text": "……",
    "cards": [
      {
        "type": "ask_user",
        "question": "看日线还是估值？",
        "choices": ["日线", "估值"]
      }
    ]
  },
  "tool_trace": {
    "summary": [
      {"skill": "quotes", "name": "quote_daily", "ok": true}
    ],
    "truncated": false
  },
  "error": null,
  "billing": {
    "surface": "expert",
    "gate": "entry",
    "charged": false
  }
}
```

### 4.1 `status`

| 值 | 含义 | L1 任务卡 |
|---|---|---|
| `running` | 已接受，未终态 | 进行中 |
| `succeeded` | 有可用正文或卡片 | 成功 |
| `partial` | 有部分证据/正文，技能未齐 | 部分完成（勿当满成功） |
| `failed` | 专家内部失败 | 失败 |
| `insufficient_points` | 入口闸门未过，**未扣点** | 见 §5 / §6 |
| `timeout` | 墙钟 / 工具超时 | 失败（可按幂等重试，见 §7） |
| `cancelled` | 调用方取消 | 已取消 |

终态：`succeeded` / `partial` / `failed` / `insufficient_points` / `timeout` / `cancelled`。同一 `idempotency_key` 到达终态后不得改写成另一种终态。

### 4.2 `answer`

| 字段 | 说明 |
|---|---|
| `text` | 对用户可展示的助手正文（Markdown 可）。长文时是摘要/导语，完整报告在 `cards`。禁止内部路径、表名、密钥 |
| `cards` | 结构化卡。已支持 `ask_user`（`question` + `choices`）和长文 `reader`（`title` / `excerpt` / `toc` / `markdown` / `kind=report`）。技能卡 `quote` / `watch` / `pick` / `review` 仍延期 |

现网 L1 前端从 `answer` 字符串里用 `splitAskUser` 抠 `"ask_user"` JSON（`apps/mybot-web/src/lib/thread.js`）。目标把卡片升为一级字段；过渡期专家仍可把 `ask_user` 嵌在正文，但 **新实现以 `cards` 为准**。

### 4.3 `tool_trace`

只给 **摘要**：技能名、工具名、成败。不回传原始行情 payload、不回传 L3 响应全文。L1 可记审计，不可当 bot 私有记忆写入。

现网 `mybot_run` **不落** `events` / `tool_calls`（`tests/test_mybot.py` 明确断言）。目标摘要可选；默认仍应对 L1 用户面隐藏原始 tool 轨迹。

---

## 5. Errors

稳定 `code`（snake_case）。HTTP 状态只作传输；产品分支认 `code`。

| code | HTTP | 何时 | L1 怎么露 |
|---|---|---|---|
| `auth_required` | 401 | 无/坏 JWT | 登录 |
| `auth_forbidden` | 403 | 用户不拥有该 bot，或正文冒充身份 | 当 404 也可，不得泄露他人 bot |
| `bot_not_found` | 404 | bot 不存在或不属于当前用户 | 现网文案「bot 不存在」 |
| `bot_disabled` | 409 | `mybot.enabled=0` | 现网「bot 已停用」 |
| `expert_not_mounted` | 409 | 该 bot 未挂载 myfund 专家 | 任务卡：未开通专家 |
| `invalid_request` | 400 | 空文本、skill 不在 scope、记忆 dump、幂等头/体不一致 | 校验错误 |
| `insufficient_points` | 402 | 入口闸门：可用点 < 预估 | **只写任务卡**。没有启用中的 `notification_channel` 时 **不发通知**（与 `notify_insufficient_points_run` 现网规则相同：`reason=no_channel` 则 skip） |
| `data_unavailable` | 503 | L3 产品面硬失败（如 `a_share_quote_daily_market_incomplete`） | 任务卡：数据未齐，可重试；**禁止**改打透传凑 200 |
| `upstream_timeout` | 504 | 专家墙钟或工具超时（现网工具默认 `CHAT_TOOL_TIMEOUT_SEC=120`；chat 墙钟默认 600s，mybot 路径未单设） | `status=timeout` |
| `idempotency_conflict` | 409 | 同 key、不同规范化请求 | 不要当成功 |
| `memory_dump_forbidden` | 400 | 见 §3.4 | 让 runtime 收敛 context |
| `expert_internal` | 500 | 未分类异常 | 任务卡失败；可重试若未落扣点 |

`insufficient_points` 载荷沿用 `http_insufficient_points_body` 形状：`code` / `detail` / `estimated_points` / `balance` / `available` / `surface`。`surface` 固定为 `expert`（不要复用 `chat`，避免账本和预留对错入口）。

数据 503 须带上 L3 原 `error_code`（例如 `a_share_*_market_incomplete`）作为 `cause`，但对外 `code` 仍是 `data_unavailable`。不得用 mirror 行数定义成功。

---

## 6. Billing

**闸门在 L2 专家入口与 L1 本地 LLM 回合各打一次。** L1 纯工具/关键词路径不得再调 `ensure_points_for_run` / `consume_points`（本地 LLM 回合由 `mybot_billing` 统一处理）。

目标顺序：

1. 鉴权、挂载、校验、幂等命中检查
2. `ensure_points_for_run(user_id, surface="expert", ...)`  
   - 不足 → `insufficient_points`，不跑技能、不扣点  
   - 任务卡展示；通知仅当用户有启用中的 `notification_channel`（现网自动化已如此，专家调用沿用）
3. 执行技能 / harness
4. 实际用量仍走现网唯一扣点函数 `consume_points`（`docs/llm-billing-precheck-overdraft-design.md`）。同一 `call_id` / `ref_id` 重放不得双扣

SkillPay 订阅（watch / stock-analysis / stock-pick）是另一条身份锚，不能和站内 `user_id` 点账混用（`docs/skillpay-integration.md`）。本契约的闸门是 **站内真人点账**。未挂载或技能未授权不是 402。

现网缺口：`POST /api/chat` 在入口 `ensure_points_for_run(..., "chat", ...)`；`execute_mybot_run` **没有**入口闸门。`run_agent` 循环内用 `context.user_id` 看余额地板，但 mybot 传入的是 `_user_id`，这条中途检查对 mybot **不会触发**。目标纠正为入口单闸门，而不是在 L1 补一层。

---

## 7. Idempotency

| 规则 | 说明 |
|---|---|
| 键空间 | 同一 `user_id` + `idempotency_key` |
| 命中进行中 | 返回同一 `call_id`、`status=running`（或 202），不新开跑、不新扣点 |
| 命中终态 | 原样返回当时信封（含当时的 `status` / `answer` / `error` / `billing`） |
| 冲突 | 规范化请求（kind/text/skill/tool_scope/symbols）不同 → `idempotency_conflict` |
| 重试 | 网络 5xx / `timeout` / 调用方超时后，用 **同一 key** 重放是安全的 |
| 键格式 | 建议 `mybot:{bot_id}:{session_id}:{client_seq}`；服务端当不透明字符串，最长 128 |

现网：`mybot_run` 无幂等列；每次 `POST .../messages` 都插入新行。通知 outbox 已有 `idempotency_key`，那是投递层，不是专家调用层。

---

## 8. Memory boundary

| 记忆 | 所有者 | 专家 |
|---|---|---|
| bot persona、bot 私有笔记、L1 会话策略 | L1 | **只读短提示**（若 runtime 放进 `system` 等价物或 `visible_facts`）。禁止 `memory_save` 把人设写成平台记忆 |
| 用户 / 平台记忆 `user_memory` | L2（现网 `app/memory.py`，按 `_user_id`） | 可 search/save **用户事实**（持仓偏好、关注标的），与具体 bot 脱钩 |
| 技能状态（盯盘列表、选股任务） | L2 对应技能 | 按 user / install 既有锚，不挂到 bot persona |

现网 mybot 表只有 `name` / `persona` / `enabled`，没有 bot 私有记忆表。`run_agent` 把 `context.user_id` 注入工具 `_user_id`；mybot 传 `_user_id` 而不是 `user_id`，因此 memory / watchlist 注入对 mybot **当前是空的**——这是 bug 形缺口，目标由专家入口按 JWT `user_id` 注入，**仍然不要**让专家写入 bot 人设库。

L1 若需要跨轮记忆，自己存；需要专家「知道」的事实，逐条放进 `visible_facts`，不要整库上传。

---

## 9. As-is → to-be

依据当前代码（2026-10-25 通读），不是愿望。

| 维度 | As-is | To-be（本契约） |
|---|---|---|
| 用户入口 | `mybotsApi.send` → `POST /api/mybots/{botId}/messages` body `{ text }`（`apps/mybot-web/src/api.js`） | L1 用户面保持；L1 再调 L2 `POST /api/v1/expert/calls` |
| 落库 | `mybot` / `mybot_run`（`schema_*.py`）；202 `{ run_id, bot_id, status }`；前端 1s 轮询 `GET .../runs` | L1 继续拥有 run 卡；L2 另有 `call_id`，用幂等键对齐 |
| 执行核 | `create_expert_call` → `run_agent`（`app/expert.py`），`role=invest`，`max_iter=get_chat_gate_config().max_rounds`（与普通 chat 同一套门控：`MYFUND_CHAT_MAX_ITER` / `chat_gate_config`，默认 100；不再写死 8） | 同一核可以复用，但必须经专家入口：挂载检查、闸门、幂等、身份注入 |
| Harness | myfund 聊天走 `execute_async_agent_run` / AgentHarness（`app/chat.py`） | 专家内部可走 harness；**对 L1 不可见**。本 PR 不改 harness |
| 身份注入 | `context={_user_id, _mybot_id}`；工具绑定只认 `context.user_id` | 专家入口写入 `user_id`（JWT）+ `bot_id`（已校验）。禁止正文冒充 |
| 计费 | L1 本地 LLM：`mybot_billing`（surface=`mybot_local`，ref=`mybot-run:{run_id}`）；ExpertCall：surface=`expert` | 二者均跑前 `ensure_points_for_run`、跑后 `consume_points`（allow_overdraft 与 chat/expert 一致）；纯非 LLM 路径不扣 |
| 积分不足 | 聊天 402；自动化写 `insufficient_points` + 无渠道不通知；mybot 无此状态 | 专家返回 `insufficient_points`；L1 画在任务卡；无 `notification_channel` 不 notify |
| 幂等 | 无 | 同 key 同结果 |
| 卡片 | 正文里抠 `ask_user`（`thread.js`） | `answer.cards` 一级字段 |
| 工具轨迹 | 不入库 | 可选摘要；默认不对用户面展开 |
| 挂载 | 无；进程内必经 `run_agent` | 可选挂载；未挂载 `expert_not_mounted` |
| 数据面 | 随 invest 工具 / ifund MCP / fin-data 走，L1 无隔离 | L3 只由 L2 消费；产品 503 硬失败上抛为 `data_unavailable` |
| 记忆 | persona 在 `mybot.persona`；无 bot 私库；平台记忆未接通 | §8 边界 |

假设已核实：今天 mybots 消息与 myfund ask **同核**（`run_agent`），但 **不是** 同一条 chat 产品路径（没有 job 日志、没有 harness 分派、没有 chat 入口计费）。缺口是「缺一层专家门面」，不是「换一个模型」。

---

## 10. Non-goals（本 PR / 本草案）

- 不改 UI（`apps/mybot-web` 交互保持 as-is）
- 不部署、不改环境变量、不做迁移
- 不重写 `agent_harness` / `agent_runtime` / `chat.py`
- 不把 `/api/chat` 改名为专家 API
- 不让 L1 直连 `/api/v1/findata` 或 ifund
- 不合并 SkillPay 订阅账本与站内点账
- 不在本文展开 UI / harness / SkillPay / L1→L3

落地时以本文件为验收清单：身份、闸门、幂等、记忆红线、错误码、L3 硬失败。

---

## 11. v1 slice（已实现 / 仍延期）

实现入口：`app/expert.py` 的 `create_expert_call`（HTTP `POST /api/v1/expert/calls` 与 `execute_mybot_run` 共用，无 HTTP 自环）。

| 已落地 | 说明 |
|---|---|
| 信封 / 错误码 | 校验、稳定 `code`、`call_id` / `status` / `answer` / `error` / `billing` / 可选 `tool_trace` 摘要 |
| 幂等 | `user_id` + `idempotency_key`（头或体）；规范化 payload 冲突 → `idempotency_conflict`；终态原样重放，不重入闸门 |
| 入口闸门 | `ensure_points_for_run(..., surface="expert")`；不足 → `insufficient_points` / 402；L1 不再 ensure/consume |
| 身份注入 | `context.user_id` 来自 JWT；`bot_id` 为已校验元数据；纠正 mybot 只传 `_user_id` |
| 挂载开关 | `mybot.expert_mounted`，存量默认 1；未挂载 → `expert_not_mounted`，不落到全量 invest |
| mybot 接线 | `POST /api/mybots/{id}/messages` 仍 202 + `mybot_run` 轮询；幂等键 `mybot:{bot_id}:{run_id}`；`GET .../runs` 现带 `cards`，长文 `answer` 为导语 |
| 长文 reader 卡 | 超长专家 Markdown 抽成 `reader`（title / excerpt / toc / markdown）；mybot-web 流里是 Page card，点开进 Reader |
| L1 本地分流 | 前闸：默认 / shadow 用 `classify_mybot_intent`；`MYBOT_DECISION_ROUTING=on` 时按置信度门控（≥0.75 且 `needs_expert` 一致才跟轻决策；0.55–0.75 留 Bot；低于 0.55 / clarify / 超时回退关键词）。`expert_*` → ExpertCall，`local_*` / 回退本地 → Bot。Bot 侧一律轻量 `run_agent` + 工具白名单，**不再**拼行情/持仓/身份 formatter。**不**打专家闸门。点名专家、研报/尽调、复盘、选股、因子、自动化/策略创建、盯盘提醒、长文才 `create_expert_call`。开关 `MYFUND_MYBOT_LOCAL_ROUTING`（默认 1；0 = 回退每条都专家） |
| L1 派发简报（P1） | live dest=`expert` 时，`execute_mybot_run` 先用本 bot LLM `compose_dispatch_brief` 写结构化中文简报，再 `create_expert_call(input_text=brief)`。用户原话进 `expert_call.request_json`（`user_text` / `brief_version` / `brief_fallback`）；发出的简报正文同时写入 `input_text` / `input.text`（超长截断到 16000 字，幂等 hash 仍按完整正文）。简报失败/超时用模板包装原话，`brief_fallback=1`，不阻断派发。local 路径不写简报。主会话气泡不展示简报全文。本 slice **不改** `compose_dispatch_brief`。 |
| L1 embedding shadow（P2a） | 决策路由已是 shadow/on（或当轮纠偏写审计）时，并行用 `hashed_char_ngram_v1`（384-d 汉字 1–3 gram + 拉丁词，余弦）检索已批准 `route_example`（accepted/used_in_train）+ 题库 `examples`。**live dest 仍由 KeywordStub / `classify_mybot_intent` 决定**，shadow 不得改目的地。建议写入 `mybot_route_decision.answers_json.embed_shadow`（route / needs_expert / destination / score / top_k / agree_live / encoder / index_size / error）。空索引或编码器失败只记 error，不挡应答。开关 `MYBOT_EMBED_SHADOW=off\|shadow`（默认 shadow；`on` 亦当 shadow）。**不改** `MYBOT_DECISION_ROUTING` 语义。 |
| L1 灰区 LLM shadow（P2b） | 决策路由已是 shadow/on（或当轮纠偏写审计）时，在 P2a embed 之后：仅当 L1 低置信 / 空弱索引 / embed dest 与 live keyword 分歧时，才调轻量 `LlmDecisionBackend`（同 P1 `run_agent` 栈，`surface=mybot_llm_shadow`，无工具，~2s 超时）。结构化 JSON：`route` / `needs_expert` / `confidence` / `rationale`，并映射 local vs expert。**未开 P2c 时 live dest 仍由 KeywordStub / `classify_mybot_intent` 决定**，即使 `MYBOT_LLM_SHADOW=on` 也强制当 shadow。建议写入 `answers_json.llm_shadow`（含 `agree_live` / `agree_keyword` / `agree_embed` / `trigger` / `skipped`）。高置信 embed 同意且索引够厚（默认 score≥0.72 且 index_size≥32）则跳过并记 `skip_reason=high_confidence_embed_agree`。超时/解析失败 fail-closed，keyword live 仍工作。词表只作 prompt hint。Tokyo 现网索引偏薄（~18）会走更多 LLM。开关 `MYBOT_LLM_SHADOW=off\|shadow`（默认 shadow）。**不改** `MYBOT_DECISION_ROUTING` 语义。 |
| L1 校准切流（P2c） | 独立开关 `MYBOT_DECISION_CUTOVER=off\|shadow\|on`，**默认 off**（未设 = 现网 live 仍 keyword / 既有 `MYBOT_DECISION_ROUTING` 门控）。不改 `MYBOT_DECISION_ROUTING` / `MYBOT_EMBED_SHADOW` / `MYBOT_LLM_SHADOW` 语义。`off`/`shadow`：live 不跟 embed/LLM，继续写 `embed_shadow` / `llm_shadow`；`shadow` 另写 `answers_json.live_source=keyword` 与 `cutover`。`on` 级联：① 高置信 embed（复用 P2a/P2b 门槛：`MYBOT_LLM_SKIP_MIN_SCORE` 默认 0.72 且 `MYBOT_LLM_SKIP_MIN_INDEX` 默认 32，无 error、dest∈local\|expert；**不要求**与 keyword dest 一致，否则无法切流）→ `live_source=embed`；② 否则灰区 LLM 结构化结果、`confidence≥MYBOT_CUTOVER_LLM_MIN_CONF`（默认 0.75）、无 timeout/error、未 skipped → `live_source=llm`；③ 否则 fail-closed 回 keyword，`live_source=keyword`。超时/解析失败/**薄索引**不得误升 expert。当轮纠偏仍覆盖切流。live dest=`expert` 时 P1 `compose_dispatch_brief` 不变。东京启用须在 `/etc/myfund-prod.env` **显式**设 `MYBOT_DECISION_CUTOVER=on`；建议先把 `MYBOT_LLM_SHADOW_TIMEOUT_SEC` 调到 5–8（本 slice **不改**该默认）并复盘 shadow 抽样后再开。 |
| L1 进度气泡 | live dest=`expert`（含 peer_bot 同一 ExpertCall 路径）时，`execute_mybot_run` 在 `create_expert_call` 前发一条短进度（`phase=dispatch`，`surface=mybot_progress_ack`）。信封 `succeeded/partial` 且有可见回包时，**同一条** `phase=complete` 改成 bot 对回包的解读（`kind=readout`，`surface=mybot_agent_readout`，`role=summarize`，无工具、跳过 invest todo 规划，墙钟 20s，`max_tokens` 1024，上限 900 字）。prompt 带标题、章节和结论/风险等关键段，不只有报告开头。替代「已经完成」短句，不另加第三条完成气泡。有回包且模型写出可用解读时，气泡就是这段模型原文，不得等于「我看过…没有把原文再贴一遍…」。只有超时、空回答或不可用输出才降级成短失败句（「没写成解读」），不复述原文，不阻断交付。无回包时 complete 仍是短进度。文案落 `mybot_run.progress_json`，`GET .../runs` 出站 `progress_notes`。研报 / page card、delivery pill、专家 `answer` 保留。失败投递不写 readout、不伪造 from。local 不写。开关仍是 `MYBOT_PROGRESS_ACK`（默认 1），不新增路由开关。**不改** `compose_dispatch_brief` / `MYBOT_DECISION_ROUTING` / CUTOVER / Jev 路由 / HistoryPack H0/H1。 |
| L1 对话流（P4，只读） | `GET /api/mybots/{bot_id}/deliveries/{call_id}/thread` 按时间拼 bot↔agent 往来：派发简报（`request_json.input_text`，旧行回退 `exec_text` / `user_text`）、`progress_json`、成功/部分时的回包摘要或 `reader` 卡。`complete.kind=readout` 时在回包之后多一条 bot 解读（`kind=readout`），不标成又一条进度。失败只出「投递未完成」，不写假 from。`continuable=false`。无新表。pill 点击走该接口，mybot-web 把 PeerThread 铺满右侧 `chat-main`（左栏保留，关闭聊天回到主会话），不是浮层 dialog。`open_url` 仍出站作 fallback，pill 不 `window.open`。 |

| 延期 | 说明 |
|---|---|
| `answer.cards` 全量技能卡 | 已抽出 `ask_user` 与长文 `reader`；`quote` / `watch` / `pick` / `review` 仍延期。正文仍可嵌 `ask_user` JSON |
| `tool_scope` → 工具白名单细映射 | 空数组已禁工具；具名 skill 只做校验，不拆 invest 核 |
| 异步 `GET` 协议 / 202 长任务 | HTTP 本 slice 同步完成；`GET /api/v1/expert/calls/{call_id}` 只读已落库信封 |
| AgentHarness / `/api/chat` 产品路径 | 不改 |
| SkillPay 账本 / L1 直连 L3 | 不改 |
| 技能卡 `quote` / `watch` / `pick` / `review` | 不改（后续 PR） |
| BGE-M3 编码器换装 / HistoryPack | 不在本 slice |
| 对话流里继续追问同一 ExpertCall | P4 只读，`continuable=false`；不在本轮做 |
