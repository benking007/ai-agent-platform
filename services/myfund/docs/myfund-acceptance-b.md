# myfund 验收轮 B — 稳定性与边界验收结果

> 执行时间：2026-08-26 09:00–09:15（Asia/Shanghai）
> 执行方式：uvicorn 127.0.0.1:8010（tmux 常驻，测完即停）+ httpx 脚本 + 查库（**当时** SQLite；**迁移后**生产 MySQL / 测试本机 `myfund_test_local`。本文件结论不改写。）
> 判定口径：PASS / FAIL（表格内逐项给出证据）
> 改动边界：agim 仓库仅第 1 步回退；myfund 仅改 `app/chat.py`、`app/config.py`；未碰前端/fin_data；未执行 npm。

## 1. 回退结果（agim 仓库）

| 操作 | 命令 | 结果 |
|---|---|---|
| 回退 cli 改动 | `cd /root/workspace/agim && git restore src/cli.ts && rm -f src/cli/ask.ts` | 成功 |
| 确认干净 | `git status --short` | **空输出，工作树干净**（无其他脏文件，若有仅报告未改动） |

## 2. 实现摘要（M3-06 / M3-07 / 状态回写 / 长消息）

### M3-06 崩溃自恢复重试（`app/chat.py` `_build_agim_command` + `app/config.py`）
- bgjob 内层脚本对 agim 命令做 **≤3 次尝试（含首次，即最多 2 次重投）**，指数退避基数 2s：2s / 4s（`MYFUND_CHAT_RETRY_MAX=3`、`MYFUND_CHAT_RETRY_BASE_BACKOFF=2` 可覆盖）。
- 每次尝试/退避/失败原因均 echo 进 bgjob 任务日志：`attempt N/3 starting`、`attempt N/3 failed, reason: exit_code=X`、`retry attempt N+1 in Ys (exponential backoff)`。
- 全部尝试失败 → 退出码非 0 → bgjob 任务置 **failed**。

### M3-07 熔断（`app/chat.py` `_CircuitBreaker` + `app/config.py`）
- 进程内线程安全计数：**连续失败 ≥5 次**（阈值 `MYFUND_CHAT_BREAKER_THRESHOLD=5`）后熔断打开，`POST /api/chat` 返回 **503「服务暂不可用，请稍后再试」且不创建 job**。
- **冷却窗口 60s**（`MYFUND_CHAT_BREAKER_COOLDOWN=60` 可覆盖）；窗口内任一成功即重置计数；冷却结束自动半开复位计数、放行探测。
- 失败/成功计数在 `GET /api/chat/jobs/{id}` 轮询到终态时记录（按 chat_session.status 变更去重，同一 job 只计一次）。

### chat_session.status 回写（`app/chat.py` `chat_job_status`）
- job 进入终态时（done/failed）将 `chat_session.status` 由创建时的 running 快照更新为 **done / failed**，不再停留在创建时快照；DB 已验证。

### 长消息保护（`app/chat.py` `ChatIn`）
- PRD 未定义消息长度上限（已查证 myfund-prd.md 无 8000/截断定义）；按验收规范取 **max_length=8000**，超长由 Pydantic 返回 **422**（代码注释说明依据），避免超长 prompt 打爆 harness。

## 3. 边界/稳定性测试表 B01-B10

| 编号 | 验证项 | 方法 | 结果 | 证据 |
|---|---|---|---|---|
| B01 | fin-data 完全不可达（FIN_DATA_BASE_URL=http://127.0.0.1:1） | 起服后 GET quote/batch、dossier/stock、dossier/fund；再 GET health | **PASS** | quote/batch → **502** `fin-data 上游不可达: All connection attempts failed`；dossier/stock → **200** 结构化降级包（source=fallback + warnings 注明回退原因，非 500 不崩溃）；dossier/fund → **502** 明确错误；随后 health → 200 服务存活 |
| B02 | 篡改 token / 过期 token | 篡改末位字符；pyjwt 构造 exp 已过期 token，访问 /api/user/me | **PASS** | 篡改 → **401**「Token 无效」；过期 → **401**「Token 已过期」 |
| B03 | 空密码注册 / 超长用户名 | POST /api/auth/register | **PASS** | 空密码 → **422**（string_too_short，min 6）；username 65 字符 → **422**（string_too_long，max 64） |
| B04 | automations 非法 task_type / 不存在 id | POST task_type=BOGUS_TYPE；PATCH/DELETE id=999999 | **PASS** | 非法 task_type → **422**（literal_error 枚举）；PATCH/DELETE 不存在 → **404**「自动化任务不存在」 |
| B05 | channels 非法 type | PUT /api/channels/sms | **PASS** | **422**（literal_error：仅 wechat/email/telegram） |
| B06 | 重复 watchlist | 同用户重复 POST 相同 symbol | **PASS** | 首次 **201**；重复 **409**「该标的已在自选列表中」 |
| B07 | 长消息 10000 字符 | POST /api/chat message=10000 字符 | **PASS** | **422**「at most 8000 characters」（M3 长消息保护生效）；随后 health → 200 不崩溃 |
| B08 | 并发 3× POST /api/chat（真实 AGIM_ENABLED=1） | 3 线程并行提交，轮询全部终态 | **PASS** | 3 个均 **202 + job_id**；约 43s 内全部 **done** 且日志含 `"ok":true` |
| B09 | 重试验证 + 熔断 | AGIM_CLI_ENTRY 指向必败脚本（fake_agim_entry.mjs, exit 1）起服 | **PASS** | ① 任务日志含 attempt 1/3→failed(exit_code=1)→retry in 2s→2/3→retry in 4s→3/3→`all attempts exhausted, final status: failed`（≤3 次尝试，2s/4s 退避，最终 failed）；② 连续 5 个失败 job 后第 6 个 POST → **503**「服务暂不可用，请稍后再试」（未创建 job）；③ 冷却窗口（本测试用 MYFUND_CHAT_BREAKER_COOLDOWN=5 覆盖默认 60s，验证 env 覆盖能力）过后 POST → **202** 恢复 |
| B10 | 回归：正常 chat（真实链路） | 恢复 AGIM_CLI_ENTRY 后 POST 一条真实消息 | **PASS** | **202** → 轮询 **done**，日志含 `"ok":true`（熔断恢复、全链路回归正常） |

### 状态回写 DB 证据（当时 sqlite3 `chat_session`；迁移后同表在 MySQL）
- B08 三任务 → `done`；B10 → `done`；B09 六个失败任务 → `failed`（不再停留 running 快照）。
- 遗留：验收轮 A 期间两行（08:58）仍为 `running`（历史数据，轮询回写机制本轮起生效，未做历史回填——见遗留问题）。

## 4. 遗留问题 / 观察项

1. `GET /api/chat/jobs/{id}` 未校验 job 归属（任何登录用户可凭 job_id 查他人任务状态/日志尾部）——超出本轮边界，建议立项加固。
2. 熔断失败计数依赖轮询触达终态（无人轮询则不计入）——与「POST 侧熔断」的组合在真实场景足够，但非主动探测，特此说明。
3. 历史 chat_session（验收轮 A 之前）未回填终态（本轮机制自生效起工作）。
4. B09 熔断冷却以 `MYFUND_CHAT_BREAKER_COOLDOWN=5` 覆盖默认 60s 以控制验收时长；默认值 60s 已随代码生效。
5. 验收产生的测试用户与 chat_session/automation 数据当时保留在 dev SQLite（`services/invstbot/data/myfund.db`）；**迁移后**该文件已备份为 `myfund.db.bak`，生产数据在 MySQL `myfund`。如需清理走测试库 TRUNCATE / 运维流程，勿对生产库乱删。
6. 服务已停止、8010 已释放、tmux 会话已清理。
