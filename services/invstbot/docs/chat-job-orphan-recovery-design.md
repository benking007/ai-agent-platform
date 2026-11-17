# 孤儿 chat job 自动化收口设计（2026-09-04）

> 状态：P0/P1/P2 已实施并覆盖自动化测试；生产重启/崩溃场景待验证。解决
> "chat job 状态与执行体生命周期脱节"导致的永久 running 孤儿会话。
> 触发现场标识已匿名化：session_uuid `<redacted-session-uuid>`、
> job_id `myfund-dx-<redacted>`。

## 1. 背景与问题现场

### 1.1 现象

- 目标 `chat_job` 于 2026-09-04 16:59:56 创建（`status=running`），此后 30+ 分钟、
  经历多次服务重启仍保持 running，`completed_at=NULL`；对应 `chat_session` 同步
  running，前端一直转圈。
- 同会话上一 job 用 2.3 分钟正常完成；同时间段其他会话 job 全部 done。
- 会话内容：用户要求联网搜索 ADP/非农数据重做金银分析（前一轮 assistant 报告
  "公开资讯检索通道不可用，连续多次返回空结果"）。

### 1.2 现场证据（2026-09-04 诊断，只读）

| 时间 (CST) | 事件 |
|---|---|
| 16:54:39 | myfund 受控重启，PID 3461387 启动 |
| 16:59:56 | `POST /api/chat` 202；协程 job 启动（attempt 1/5），DB 插入目标 job running |
| 17:00:02–17:00:08 | 5 次 `web_search` 空结果，触发本轮禁用（单次 344–811ms，未 hang） |
| 17:00:12–17:02:56 | 转资讯抓取/`web_fetch`：部分页面成功（63ms–3.05s）；最后两个 403 快速返回，触发 5 次熔断 |
| 17:02:56 | 最后一条 job 事件（日志 mtime 同刻） |
| 17:03:24 | systemd `Stopping → Deactivated successfully → Started`；uvicorn 正常 shutdown，PID 3461387 → 3468709（受控重启，非崩溃/OOM） |
| 17:04:50 之后 | 新进程正常完成后续 job；仅目标 job 遗留 running |
| 17:51:47 | 复查：目标 job / session 仍 running（再次部署重启仍未收口） |

结论：目标 job 不是卡在联网或 LLM 调用（所有工具调用毫秒/秒级返回，最后一步在
"工具结果回填、等待下一轮 LLM"阶段被重启打断；LLM 超时 300s / 主墙钟 600s 均未到，
任何超时收口都来不及触发）。它是**跨服务重启窗口的执行中断孤儿**。

## 2. 现状执行链路与孤儿成因

### 2.1 执行链路（无独立 worker）

```
POST /api/chat
  → start_chat_job()                       app/chat.py:1555（先起协程再插 chat_job）
  → spawn_coro_job()                       app/jobs.py:305
  → _supervise_coro()                      app/jobs.py:327（loop.create_task，进程内）
  → _run_chat_agent_job() → run_agent()    LLM / tool 调用
  → 终态写 done/failed/stopped             app/jobs.py:269（仅在任务正常结束/取消时）
```

- `chat_job` 表不是任务队列，没有持久化 worker 消费；
- 任务仅存于进程内 `_JOBS` 字典（app/jobs.py:29）；
- 磁盘状态快照 `data/jobs/<job_id>/status.json` 供轮询接口读取。

### 2.2 孤儿成因（四缺口）

1. **无实例归属 / lease / heartbeat**：DB 与 status.json 只有 running，无法区分
   "活任务"与"进程已死的遗留状态"。
2. **startup 不收口 chat_job**：启动清理只处理 `automation_run`
   （app/main.py:86），完全不处理 chat_job / chat_session / 遗留 status.json。
3. **shutdown 不 drain `_JOBS`**：lifespan 退出未遍历取消并等待
   （app/main.py:112），任务随进程内存消失，终态逻辑未运行。
4. **zombie 检测覆盖不全**：仅在磁盘 job 文件不存在（`job_status == not_found`）时
   修复（app/chat.py:1626）；本例磁盘文件存在、新进程又信任 status.json 的 running
   （app/jobs.py:347,369），永远进不到该分支。

### 2.3 与既有修复的关系

2026-09-04 已对 automation 链路落地同源修复
（`fix(myfund): finalize cancelled automation runs and isolate child fences`）：
捕获 CancelledError、startup 收口 orphan automation_run。chat 链路缺同样机制。
本设计与其共享"收口语义"思想，但实现独立（不同状态表/快照文件/入口）。

## 3. 目标与非目标

### 3.1 目标

- 服务重启（受控或崩溃）后，遗留 running 的 chat_job / chat_session 能被自动
  终态化，前端不再永久转圈。
- 进程活着但任务异常丢失时（task 未捕获异常退出、handle 丢失等）能兜底收口。
- 不误杀：长任务（长 LLM 推理、长时间无事件的取数等待）不得被判定为孤儿。
- DB 与磁盘 status.json 终态一致。

### 3.2 非目标

- 断点续跑/任务恢复执行（分析型 job 中断不可续跑，失败后由用户重发）。
- 多实例 / 独立 worker 队列架构（见 §8 远期选项，当前单实例无需）。
- 改变 job 执行语义、预算或模型路由。

## 4. 方案总览（三层）

| 层 | 机制 | 覆盖场景 | 优先级 |
|---|---|---|---|
| P0 | startup 收口：启动时终态化全部遗留 running chat_job | 服务重启（受控/崩溃） | P0 |
| P1 | shutdown drain：停止接单 + cancel/await `_JOBS` | 减少重启中断窗口，尽量优雅终态 | P1 |
| P2 | heartbeat + sweeper：进程内定期孤儿清扫 | 进程活着但任务丢失/异常退出未收口 | P2 |

P0 单独即可消除 2026-09-04 现场这一类问题；P1 降低触发概率；P2 补齐长尾。

## 5. P0：启动收口（核心，先实施）

### 5.1 原理

单实例架构下，服务**刚启动瞬间进程内不存在任何本实例的活 chat job**。因此启动时
凡是 DB 中 `chat_job.status='running'`（或 `chat_session.status='running'`）的行，
必属上一实例遗留 → 可直接终态化为 failed，无歧义、无需 heartbeat 即可判定。

### 5.2 改动点

- `app/main.py` lifespan startup（紧邻现有 automation_run 清理处）增加：
  1. `UPDATE chat_job SET status='failed', error='执行被服务重启中断', completed_at=NOW()
     WHERE status='running'`
  2. `UPDATE chat_session SET status='failed' WHERE status='running'`（若存在 running 语义；
     核对 chat_session 状态机与前端展示，必要时改为 stopped 并在前端显示对应文案）
  3. 对每个受影响 job_id：若磁盘 `data/jobs/<job_id>/status.json` 存在且为
     running/pid 存留，原子改写为 failed（`exit_code=-1`、
     `error='执行被服务重启中断'`），保留原文件为 `.orphan-<ts>.bak` 证据。
- 收口逻辑收敛为**一个函数**（如 `_finalize_orphan_chat_jobs()`），DB 与 status.json
  双写在同一函数内完成，保证一致。

### 5.3 一致性细则

- 轮询接口优先读磁盘 status.json（本次现场证明只改 DB 无效），故磁盘必须同步终态；
- 若 status.json 已被正常终态（done/failed/stopped）则跳过（防覆盖已完成 job）；
- 幂等：可重复执行，第二次执行无 running 行可收口。

### 5.4 判定正确性论证

- 启动瞬间无本实例 job：`_JOBS` 为空、无任何协程在跑 → 所有 running 皆遗留；
- 无需 heartbeat 即可在此阶段全量收口（P2 的 heartbeat 只用于进程存活期的兜底）；
- 崩溃重启同理：新进程启动即收口，无 90s 等待、无人工介入。

## 6. P1：shutdown drain（减少中断窗口）

### 6.1 改动点

`app/main.py` lifespan shutdown（或 jobs.py 增加 `drain()`）：
1. 置"停止接单"标志：`start_chat_job` 后返回 503/繁忙；
2. 遍历 `_JOBS`：对每个任务 `cancel()`，`asyncio.wait_for(gather, timeout=15~30s)`；
3. 宽限内完成的走正常终态；超时的置 failed（error='执行被服务关闭中断'）并同步
   status.json；
4. 与 systemd `TimeoutStopSec`（当前默认 90s）协调：drain 宽限建议 ≤30s，留足
   systemd 优雅停机余量，避免 SIGKILL。

### 6.2 效果

受控重启时，正在跑的 job 尽量拿到终态再退出；未拿到的由 P0 启动收口兜底。
两级配合后，受控重启不再产生孤儿。

## 7. P2：heartbeat + sweeper（进程存活期兜底）

### 7.1 heartbeat

- `chat_job` 增加 `heartbeat_at`（datetime，NULL 允许）；status.json 同步写入
  `heartbeat_ts`。
- 刷新方式：**独立后台 task 周期刷新（每 30s）**，绝不采用事件驱动
  （长 LLM 推理期间无事件，事件驱动会把活任务误判为孤儿）。
- 每个 job 一个轻量刷新协程；job 终态后停止。

### 7.2 sweeper

- 进程内周期任务（每 5 分钟，可在既有 scheduler/后台循环挂载）：
  `SELECT id, job_id FROM chat_job WHERE status='running' AND
   (heartbeat_at IS NULL OR heartbeat_at < NOW() - INTERVAL 3 分钟)`
- 对命中项：若 `_JOBS` 无该 job 的活 handle（或 handle 已 done 但未终态化）→ 判定
  orphan → 走统一收口函数置 failed + status.json 同步。
- 阈值：heartbeat 30s / 判定 180s（3×周期），留足网络与调度抖动余量；
  阈值做成配置常量便于调参。

### 7.3 zombie 检测扩展

`app/chat.py:1626` 的 zombie 修复分支从"仅 not_found"扩展为：
磁盘 running + 无内存 handle + heartbeat 过期 → orphan 收口。
（P0 落地后此分支主要防"进程活着但 handle 丢失"的窗口。）

## 8. 远期选项（当前不需要）

若未来多实例 / 独立进程部署：
- chat job 迁 DB-backed 队列 + 独立 worker 进程（参照 automation 的 lease 思路）；
- job 加 lease 续租 + 失败重投 + 实例归属（instance_id）；
- 状态机升级为持久化、可审计。

当前单实例下 P0+P1+P2 已覆盖全部孤儿成因，无需此架构。

## 9. 终态语义

- 统一使用 `failed`（error 说明原因：`执行被服务重启中断` / `执行被服务关闭中断` /
  `执行进程异常丢失`），**不用 stopped 混淆**（stopped 保留给用户主动停止）；
- 前端对 failed 展示原因并允许一键重发（新建 job）；
- 计费/会话展示以 DB 终态为准，与 status.json 一致。

## 10. 数据 / 文件变更

| 项 | 变更 |
|---|---|
| `chat_job` 表 | （P0 无需新列；P2）加 `heartbeat_at datetime NULL` |
| `chat_session` | （P0）启动收口时置 failed/stopped |
| `data/jobs/<job_id>/status.json` | 终态同步写 failed；孤儿原文件备份 `.orphan-*.bak` |
| 配置常量 | P0 错误文案；P2 heartbeat 周期/判定阈值/收口函数集中定义 |

P0 无 schema 变更（不动 DDL）；P2 需一次 `ALTER TABLE chat_job ADD COLUMN
heartbeat_at`（低风险，可随时执行；测试库同步）。

## 11. 测试计划（走 ./run_tests.sh，禁止裸 pytest）

- 单测（新增/扩展 app/tests/test_chat_stop.py 或新 test 模块）：
  1. **重启孤儿模式**：构造"DB running + status.json running + 无内存 handle"，
     调 startup 收口 → 断言 DB/status.json 终态一致、原文件有备份、幂等；
  2. 正常完成 job 不被启动收口误伤（done 行跳过）；
  3. P1：drain 宽限内完成 / 超时强制终态两分支；
  4. P2：heartbeat 过期判定、sweeper 命中与跳过活任务（handle 存在 + heartbeat 新鲜）；
  5. zombie 分支扩展：not_found 与 heartbeat 过期两条路径。
- 回归：`./run_tests.sh` 全量（当前 78 模块基线；注意 fin_data_mcp 桥接 self-test
  超时为外部依赖面，单独确认）。
- 手工验证（可选，需登录态）：起一个长 job 后重启服务，确认 job 自动 failed、
  前端不再转圈。

## 12. 验收标准

1. 重启（受控 `systemctl restart` 与 `kill -9` 模拟崩溃）后，遗留 running
   chat_job/chat_session 在启动 1 秒内全部终态化，status.json 同步；
2. 正常运行的 job 不受启动收口影响（无 done job 被改写）；
3. 进程存活期任务异常丢失能在 ≤ 5 分钟（sweeper 周期）内被收口；
4. 长 LLM 推理（>3 分钟无事件）不被误判孤儿（heartbeat 独立刷新验证）；
5. DB 与 status.json 终态一致（轮询接口不再返回 running）；
6. 全量回归通过（除既有外部依赖面失败）。

## 13. 实施顺序与风险

| 步 | 内容 | 风险 |
|---|---|---|
| 1 | P0 落地 + 单测 + 全量回归 | 低；仅 startup 增一段收口，幂等 |
| 2 | P1 drain | 中；需与 systemd TimeoutStopSec、前端重连配合验证 |
| 3 | P2 heartbeat+sweeper（含 DDL） | 低-中；DDL 低风险，阈值需压测校准 |

- 回滚：P0/P1 纯代码回滚（还原 main.py 段落）；P2 含 DDL，回滚仅需停止写入
  heartbeat（列保留无害）。
- 不引入第三方依赖；改动限于 myfund app/ 与测试。

## 14. 参考

- 现场诊断：目标 chat_job / session 标识已匿名化
  （2026-09-04 codex 只读诊断，含日志行号与时间线）
- 执行链路：app/chat.py:984,1555,1626,2094；app/jobs.py:29,269,305,327,347,369
- 启动/关闭：app/main.py:86（automation_run 清理）、app/main.py:112（lifespan）
- 相关文档：docs/chat-orchestration-m0-m1.md、docs/automation-observability.md、
  docs/myfund-architecture.md
- 相关提交：93250a3（automation 取消收口 + fence 隔离，同源模式先例）
