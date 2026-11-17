# 自动化任务可观测性与运行时守卫

本文说明 2026-09 执行运行时四项修复后的观察字段、run 状态机，以及超时 / 取数循环 / 思考链过长的排查方法。

## 1. 观察字段

| 字段 | 来源 | 含义 |
|------|------|------|
| `run_id` | `automation_run.id` | 开跑即插入的 running 行主键；计费 `ref_id=run_id` |
| `task_id` / `user_id` / `task_name` | 任务元数据 | 关联任务 |
| `status` | 应用终态 | 见第 3 节状态机 |
| `trigger` | schedule / manual / confirm_rerun … | 触发源 |
| `started_at` | `_now_local()` 实际开跑时间 | **不是**调度档期时间；update 不覆盖 |
| `finished_at` | 收尾 `_now_local()` | running 行该列为 NULL |
| `tool_names` | `AgentResult.tool_calls` | 本 run 全部工具名（含被守卫短路的取数名） |
| `fetch_calls` | runtime 计数 | 名称命中 `_FETCH_TOOL_RE` 的次数（含被拦） |
| `llm_round_ms` | 每轮 `chat_completion` 墙钟 | 毫秒浮点数组，含超时轮 |
| `error` / `warning` | 原有列 | 失败原因 / 脚本降级预警 |

可观测数据**优先落 jsonl**，不改 `automation_run` 表结构（避免生产 ALTER）。表内仍只有 status / error / warning 等原列。

## 2. jsonl 路径与格式

- 目录：`services/invstbot/data/observability/`（可用环境变量 `MYFUND_OBSERVABILITY_DIR` 覆盖）
- 文件：`runs.jsonl`
- 编码：UTF-8，每 run 一行 JSON

```json
{
  "run_id": 598,
  "task_id": 55,
  "user_id": 1,
  "task_name": "低位资金热度",
  "status": "silent",
  "trigger": "schedule",
  "started_at": "2026-09-01 21:05:01",
  "finished_at": "2026-09-01 21:05:07",
  "output_name": null,
  "error": null,
  "warning": null,
  "tool_names": [],
  "fetch_calls": 0,
  "llm_round_ms": []
}
```

executor 跑过工具的示例：

```json
{
  "run_id": 601,
  "task_id": 12,
  "status": "success",
  "tool_names": ["kline_a_daily", "quote_a_realtime", "kline_a_daily", "kline_a_daily", "kline_a_daily"],
  "fetch_calls": 5,
  "llm_round_ms": [1820.4, 54110.0, 890.2]
}
```

上述 `fetch_calls=5` 且第 5 个仍出现在 `tool_names`：第 5 次取数已被轮内守卫短路（未真正打上游），名称仍记入列表。`llm_round_ms` 第二轮接近 60s → 单轮 LLM 超时边界。

## 3. run 状态机

```
              ┌─────────┐
   开跑插入    │ running │
              └────┬────┘
                   │
     ┌─────────────┼──────────────────┬──────────────┐
     ▼             ▼                  ▼              ▼
 success     waiting_user      waiting_proposal    failed
     │        waiting_* ──确认──► confirmed          │
     │                                               │
     └────────────── silent ◄── 任务包 hit=false ────┘
```

| 状态 | 含义 | 推送 | 扣点 | 前端（当前 web） |
|------|------|------|------|------------------|
| `running` | 已开跑、尚未收尾 | 无 | 无 | tone=running「运行中」 |
| `success` | 有有效产物 | 成功/预警 | 有 answer 则扣（`ref_id=run_id`） | tone=success |
| `failed` | 异常 / 超时 / 无效占位输出 | 失败 | 仅当已有 charge_result | tone=failed |
| `silent` | 任务包条件未命中，无产物 | **无** | **无** | tone=**muted**，文案回退为字面 `silent` |
| `waiting_user` / `waiting_proposal` | 待确认 / 待批准 | 确认推送 / 不推提案 | 有 answer 则扣 | tone=waiting |
| `confirmed` | 用户已确认 | — | — | tone=confirmed |

### 3.1 为何引入 `silent`（兼容性）

- **问题**：scripts_runner `hit=false` 原写 `status=success`（任务 55 / run 598：6 秒内 success、无产物、无扣点）→ 前端当成功、调度用 `started_at` 当「上次已跑」。
- **选择**：应用层终态改为 `silent`，不复用 `failed`（避免把「未命中」显示成失败）。
- **表约束**：`automation_run.status` CHECK 目前为  
  `success|failed|running|waiting_user|waiting_proposal|confirmed`，**不含 silent**。
- **运行时回退**：INSERT/UPDATE `silent` 若被 CHECK 拒绝，自动落库为 `failed` + `error=条件未命中（silent）：…`，jsonl 仍写应用态 `silent`。
- **前端缺口**（`apps/myfund-web/src/lib/automationUtils.js`）：
  - `runStatusTone('silent')` → `muted`（不是 finished）
  - `isFinishedRunStatus` 不认 muted → 手动「立即运行」轮询可能多转几圈直到 `maxTimes`
  - 父代理应：tone 把 `silent` 当 muted/finished，label「未命中」，`isFinishedRunStatus` 纳入 silent
- **计费**：silent 不写产物、不 `charge_automation_run`；`ref_id=run_id` 仍指向开跑时插入的那一行。
- **ALTER**：见 `docs/sql/alter_automation_run_status_silent.sql`，**由父代理执行**，本改动不直接 ALTER 生产库。

## 4. 运行时守卫行为（排查用）

### 4.1 取数收敛（以代码为准）

`FETCH_GUARD_LIMIT` / `FETCH_BLOCKED_NOTICE` **已取消**，`agent_runtime.py` 中无这套符号。  
同一轮内的取数收敛靠：

- `DEDUP_TOOLS`：相同参数的确定性工具不重复注入
- `loop_guard`：相同工具签名 / 上游全挂 / 连续空结果软收尾再硬停（`LOOP_GUARD_STREAK`、`EMPTY_RESULT_STREAK`、`UPSTREAM_DOWN_MARKERS`）

排查请看 jsonl 的 `tool_names` / `fetch_calls` / `llm_round_ms` 与 `finish_reason`，不要再按「第 4 次取数被拦」理解。

### 4.2 单轮 LLM 超时

- 单轮 LLM 超时 = model 表 timeout_sec（admin 可配，当前 300s）
- 实现：`asyncio.wait_for(chat_completion(...), timeout=single_llm_timeout)`，值来自 model 表 `timeout_sec`，**不改** `app/llm.py`
- 行为：首超 → 注入 `LLM_TIMEOUT_INSTRUCTION` 再给一轮；再超 → `finish_reason=llm_timeout`，invoke 视为失败并按既有重试/收尾

### 4.3 墙钟超时与孤儿线程

- 墙钟：`AUTOMATION_AGENT_TIMEOUT_SEC=180`
- 超时后：
  1. `context._cancel_event.set()` → 下一轮 / 下一工具边界立刻收尾
  2. `loop.call_soon_threadsafe(task.cancel)` → 取消孤儿线程内 asyncio.Task，从而取消 in-flight HTTP
  3. `ThreadPoolExecutor.shutdown(wait=False, cancel_futures=True)`
- 线程无法安全 kill；若卡在不可取消的阻塞调用，孤儿可能短暂存活。日志关键字：`abandoned wait, cancel_event set`

### 4.4 max_iter

- executor：`AUTOMATION_EXECUTOR_MAX_ITER=24`（`180 / 60 ≈ 3` 轮纯 LLM，工具轮更快故给 24）
- 其它自动化角色：12

## 5. 监控排查手册

在机器上：

```bash
# 最近 20 条 run
tail -n 20 /root/workspace/ai-agent-platform/services/invstbot/data/observability/runs.jsonl

# 某任务
grep '"task_id": 55' /root/workspace/ai-agent-platform/services/invstbot/data/observability/runs.jsonl
```

| 现象 | 看什么 | 判定 |
|------|--------|------|
| 超时 / 思考链过长 | `llm_round_ms` 单元素 ≥ 55000，或数组很长且总和接近 180s；status=failed，error 含「超时」 | 单轮 LLM 封顶生效；或墙钟取消 |
| 取数循环 | `fetch_calls` ≥ 4，`tool_names` 后几项重复 kline/quote | 守卫已拦后续取数；若仍超时，看 `llm_round_ms` 是否被思考链吃光 |
| 6 秒假成功、无产物 | 旧数据：`status=success` + 空 `output_name`；新数据：`status=silent` + `fetch_calls=0` | 任务包未命中，不再当成功 |
| 卡 running | 表 status 仍为 running，jsonl 无对应 finished 行 | 进程被杀/未收尾；查 journalctl，不要当成功 |
| CHECK 回退 | 表 status=failed 且 error 以「条件未命中（silent）」开头；jsonl status=silent | 尚未 ALTER CHECK |

生产库**不要**在本改动里直接 ALTER。需要 `silent` 入库时，由父代理执行 `docs/sql/alter_automation_run_status_silent.sql` 后重启（或等下次发布）。可观测列（tool_names 等）刻意不入库，避免无 migrate 机制时改表。
