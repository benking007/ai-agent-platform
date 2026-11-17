# Agim 独立服务：预算、账务与恢复实现说明

状态：设计交付，尚未实现或完成生产验收。日期：2026-11-14。
本文是[产品需求与实现说明](agim-harness-product-and-implementation-spec.md)的可靠性附件；与[协议 v1](agim-harness-protocol-v1.md)、[迁移与验收](agim-harness-migration-and-acceptance.md)共同使用。本轮不实施迁移、代码或生产变更。
核对基线：平台 `4597a67`；Agim `.artifacts/references/agim-20261114` 的 `763191d8`。
本稿所有“新增、必须、禁止”均为待实施要求；引用代码仅说明目前基础或缺口。

## 1. 必须成立的所有权与不变量

1. InvstBot API + ControlWorker 是产品 run、计划/任务、fence、审批、预算及账务的唯一真源；ControlWorker 使用同一后端发布物、独立进程角色运行。
2. Agim 是单进程分片执行服务，只持有模型/工具循环及私有协议状态；不得直连或写产品数据库。
3. Agim 既无真实 provider key，也无产品积分账户；所有模型调用经过平台 Model Proxy。
4. 所有工具经过平台 Tool Gateway，执行前重新校验 user/bot/run/fence/capabilities，并保留现有 handler 的授权检查。
5. 平台接受业务结果须通过当前 fence；已发出请求的真实 usage 可在旧 fence、取消或终态后结算，但不得恢复业务执行。
6. 交付语义为持久化的至少一次投递 + 接收端去重 + fenced 提交；不承诺跨外部系统的 exactly-once。
7. 主任务和所有子任务共用同一 `root_budget_id`；拆分子任务、切换模型、重启或续租都不能重置硬额度。
8. 平台不可用、预算无法持久预留、状态归属不明时停止新外部 I/O；不能靠本地“先执行后补账”降级。

### 1.1 状态/存储 owner 表

| 数据 | 唯一 owner / 存储 | Agim 可做什么 | 平台接收条件 |
| --- | --- | --- | --- |
| run、执行引擎 pin、状态、stop、lease/fence | 平台 `mybot_run` + `mybot_turn_state` + 执行绑定 | 保存绑定副本、发状态提议 | 当前 owner/fence/引擎版本，平台事务决定 |
| 产品计划、任务验收、公开事件 seq | 平台既有 revision/task/item 表 | 提议计划、提交证据和结果 | 当前计划版本、目标版本和 fence |
| 审批、capabilities、工具 action 回执 | 平台审批及 `mybot_turn_action` | 发出申请、消费明确决定 | 身份/参数摘要/授权版本均匹配 |
| 全局预算、active clock、attempt exposure | 平台 `budget_json` + model attempt 明细 | 获取剩余额度投影 | 平台锁定事务；任何模型文本均无权放宽 |
| 积分余额、预留、扣款、修正 | 平台积分账务 | 只展示平台返回的摘要 | 唯一 attempt + 单一结算 owner |
| 私有 messages/tool protocol/checkpoint | Agim JSONL + 本地 SQLite | 追加、压缩、校验、恢复 | 可追溯 run/session/fence/checkpoint，不作为产品成功凭证 |
| 双向命令/事件投递记录 | 平台持久投递表；Agim 本地 SQLite inbox/outbox | 幂等接收、重发、ACK | event/command ID + payload hash + 单调 seq |
| 附件/报告/证据正文 | 平台现有文件/Page owner | 经 gateway 上传并保留引用 | 平台回执后才可引用为已持久化 |

### 1.2 最小持久结构建议

- 复用既有 turn_state/plan_revision/task/action/item/checkpoint 与积分账户/流水；不在 Agim 新建产品 run/审批/账务镜像表。
- 建议新增平台 `invstbot_harness_binding`：run/execution、`runtime_backend=legacy|agim`、runtime/协议版本、instance、session/generation、lease/fence、事件游标、checkpoint 引用；唯一 execution_id 和 `(run_id,fencing_token)`，同 run 的 backend/version pin 不可漂移。
- 沿用一个平台 `fencing_token`，不能增加竞争的 fence；`executor_version` 保留既有 WorkTurn 控制协议含义，不直接改成 agim-v1。所有 legacy dispatch/sweeper 必须查询独立 binding。
- 建议新增平台 `invstbot_engine_delivery`：direction、message_id、user/bot/run、fence、seq、kind、payload_hash/ref、状态、重试时间、ACK、租约；唯一 `(direction,message_id)`。
- 建议新增平台 `invstbot_model_attempt`：attempt_id、logical_request_id、root_budget_id、run/task/stage、fence、model/price_version、reserved/observed tokens/cost、provider_request_id、send/settle 状态、receipt hash/revision；`attempt_id` 唯一。
- 若通用投递或模型明细表已存在并满足这些事务/唯一约束，扩展复用；最终 DDL 前核对真实 schema，避免为每种事件单独建表。
- Agim 本地 SQLite 仅新增 adapter inbox/outbox、binding、checkpoint_index、quarantine 状态；与协议 JSONL 共处当前分片独占状态目录。

拟新增实现模块统一为仓库根 `contracts/harness/v1/`（wire schema）、`services/invstbot/invstbot_api/harness/`（绑定、远程适配及 ControlWorker）、`services/invstbot/invstbot_api/agent_gateway/`（Tool Gateway、Model Proxy 与结算）。本附件的表名是逻辑建议，迁移脚本需在现有 schema 核对后确定。

## 2. 全链路分层预算

### 2.1 继承现有服务器配置，不另设一套时限

| 配额 | 当前生产代码默认 | 新服务约定 |
| --- | --- | --- |
| `MYBOT_WORK_TURN_ACTIVE_SECONDS` | 900 秒 | 包含最终成稿时间的累计 active 总额 |
| `MYBOT_WORK_TURN_FINAL_SECONDS` | 90 秒 | 在 900 秒内保护的 final reserve，常规阶段最多使用 810 秒 |
| input / output token exposure | 512000 / 128000 | 全部实际 attempt 汇总，未知保持风险上界 |
| model steps / API attempts | 64 / 96 | step 与 provider 实际发出请求分别计数 |
| tool calls / parallel reads | 192 / 4 | root 共用计数与并发信号量 |
| absolute expiry | 86400 秒 | 从产品接受本轮时固定，排队/审批/暂停也继续流逝 |
| final input / output reserve | 32000 / 12000 tokens | 继承当前 `mybot_turn_context` 生产绑定；input 可动态升高 |

配置来自现有 config/env 及平台有效配置；创建 run 时持久 snapshot 与 config/price version，恢复沿用原快照。
不能使用 `TurnBudgetLimits` 类的测试/独立构造默认值替代生产绑定；不能误写成 `900+90` 秒。
Agim bridge 文档的 20 分钟 timeout、六小时上限不得覆盖上述产品配置；adapter 只接受平台给定 deadline/剩余量。
active 计算继续采用 `active_seconds - (final ? 0 : final_seconds) - active_used`，并取绝对过期剩余的较小值。
排队、显式 waiting_user/审批、平台暂停不计 active；模型/工具执行、研究计算、重试退避、compaction/finalizing 算 active。
ControlWorker 负责 active 启停；Agim 心跳携带进度供核对，但不能自行暂停时钟以逃避额度。
非正常失联期间没有可信暂停边界，按最后 active 状态保守计时至平台认定执行停止/撤销租约，不能重启归零。
单个 HTTP timeout 是 `min(平台该类请求配置, 本阶段剩余 active, absolute 剩余, lease 允许窗口)`；超时不等于上游未执行。

### 2.2 配额层级与统计语义

- 平台层：账户可用积分/并发配额、provider 限流、Model Proxy 容量；先过总闸门再进入 root 预算。
- root 层：input/output/cost exposure、model steps、API attempts、工具次数、active/absolute 时间、最终成稿保留额。
- stage 层：`planner/main/context_compaction/vision/humanizer/history_summary/child/final` 等分类投影；可有更紧局部上限，不能增加 root 额度。
- 子任务层：平台签发 child identity、范围与可选子额度；所有预留仍在同一 root 事务中，不各自维护完整额度。
- `model_steps` 是一次逻辑模型决策；一次决策的 primary、429/5xx retry、stream fallback、provider/model failover 是独立 `api_attempts`。
- planner、摘要/压缩、视觉、润色、验证器、隐藏反思、子代理模型调用都计入额度与账务；没有“辅助模型免费/不占调用”旁路。
- 新协议统一传 `stage`；不能把只统计 main loop 的 `turns`、Agim 聚合 usage 或工具数当作实际 provider 调用数。
- Tool Gateway 在 action 接受时占一个 tool slot；确定性重放同 action 不再占 slot，真实外部 retry 另计 external I/O attempt。
- external I/O 数只有在每个 connector 发出请求前插桩才可称实测；不完整覆盖必须标记 unknown，不能从工具次数推导精确 HTTP 次数。
- 主任务和 children 同时申请额度时由平台串行事务裁决；子任务并行不放大 token、cost、最终保留或并发读配额。

### 2.3 最终成稿动态保留与拒绝事务

1. Model Proxy 准入前，按平台实际待发 messages/tools/multimodal 输入重算 input estimate，并投影完整无工具 final 候选（含最终需要展开的证据）；不能只按 L1 短视图或信任 Agim 自报 token 数，投影不另调模型。
2. 保护额 `final_input_high_water = max(既有保护额, 当前投影输入, 可信实测输入)`；它只升不降，不提高原始总 input/cost 硬限。
3. 非 final 调用及 final 阶段的 compaction 都须留下成稿 input/output/cost、最后一个 step 和 API attempt slot。
4. `budget_phase=final` 由平台阶段转换授予；`stage` 仅分类统计。首次批准 final permit 时平台原子进入 finalizing，此后拒绝 research；Agim 给请求贴 final 标签不能得到保留额度或重新打开 research。
5. 在同一带 fence 事务里先持久化更大的 final 高水位，再判断当前研究 attempt 可否预留；拒绝结果在提交后返回。
6. 不可在事务内部直接抛异常回滚高水位；否则并发 child/摘要可花掉刚被发现必须保留的 final 空间。
7. 若 final 输入已超过总剩余，停止研究；只允许经过相同预算的受限 compaction，仍不能侵占最后成稿 slot。
8. 若压缩也无法容纳，确定性生成 partial/预算耗尽说明并保留未完任务与证据，不额外发起无额度模型调用。
9. 取消或绝对过期后不为“友好收尾”发新模型请求；平台本地生成明确终态。

## 3. 平台 Model Proxy 与单一积分账单

### 3.1 代理契约与每次实际调用的顺序

首期仅提供 OpenAI compatible 接口；真实 provider endpoint/key、模型别名/价格表/缓存折扣规则保留平台。
Agim 持有短期 run-scoped credential，绑定 user/bot/run/root_budget/fence/capabilities；只准访问平台 Proxy/Gateway。
网络与配置双重关闭 Agim 直连 provider、CLI agent 模型、私有 MCP 模型/exec 网络旁路；不合规路径不可作为可用 backend。
Agim 私有 `assertCanSpend/chargeTurnUsage/chargePoints` 在平台模式明确禁用，不只隐藏 UI。

按协议 v1，`model_call_id` 是稳定逻辑请求 ID（本附件 logical_request_id），`http_attempt_id` 是每次真实 provider 请求 ID（本附件 attempt_id），`model_step_id` 是逻辑决策 ID；三者不能互换。
一次逻辑请求携带 model_call_id、task_id、stage、budget_phase、request hash；同 ID 同 hash 重传只查询/重放，不重复发往 provider。`budget_phase=research|final` 是平台授权阶段，`stage` 是全覆盖统计分类，二者不能替代；runtime 不能自行领取 final 阶段。
实际 provider 重试由 Proxy 唯一管理；关闭 Agim provider 内部 retry、首 token 隐形 retry 和自动跨模型 fallback。流已公开给 runtime 后再次尝试必须先结束旧流，再按协议显式申请新 call，不能直接由 SDK 重发。
Proxy 的 provider SDK 自动 retry 也必须关闭；由 Proxy 在每次真实发送前显式建立新 attempt 和预留，不能一次预留覆盖多次可能收费的调用。

1. Proxy 验证凭证、当前 fence/phase/版本、任务范围与模型 allowlist；平台 DB 锁定 root budget 与账户预留。
2. 分配唯一 `attempt_id`，按实际 payload 和 max output 上界预留 tokens/cost/points，记录 price_version、缓存折扣口径及 attempt_kind。
3. 预留、attempt 明细及可执行发送状态原子落库成功后才允许发 provider 请求；不足立即拒绝，不产生外部 I/O。
4. 发送前再次检查 stop/fence，做 `reserved -> sending` CAS；确认尚未发送则可释放预留，已进入 sending 则不能假定免费。
5. 将 provider_request_id 和可用的 usage receipt 持久化；流式输出、断流、非流 fallback 各自归属真实 attempt。
6. 使用可信实测 prompt/completion/cached/reasoning/vision usage 归一化结算；不只取最终回答的 usage。
7. 事务锁定 attempt，按未结算版本写唯一扣款流水、更新 exposure、释放对应预留并 ACK；失败由平台 reconciler 重试。
8. retry/fallback/failover 必须新 attempt、新预留；是否重试仍检查 root 余额与最后 final slot，不能透支后再报警。
9. 可信 usage 超过估算时按实测记录，不截断成预估值；停止后续准入并按平台现有欠费/追偿政策处理超额。

对于进程在 `sending` 落库后、实际发送前崩溃的窗口，发送事实本身未知；无 provider 幂等/查询能力时不能自动重发同 attempt。
应保留 exposure 并进入 `unknown`；如明确决策需要新请求，创建新 attempt，原未知风险仍占额度。

### 3.2 账单幂等方案：唯一 attempt 明细，run 聚合展示

选定单一方案：每个真实 provider attempt 是唯一结算单元；run 账单为这些明细的聚合投影，不再另扣一次 run 总额。
点数换算使用同一 run/model/price_version 的累计 usage，沿用旧点数单价、缓存折扣与舍入公式；当前 attempt 的 posting 为“新累计应收减旧累计应收”，不是逐 attempt 舍入金额的简单相加。乱序回执与修正不得改变最终累计总价，账本保留每次差额的归属与 receipt revision。
唯一业务键为 `model-attempt:{http_attempt_id}`，数据库约束覆盖 `(user_id, ledger_type, ref_id)`，扣款与结算状态处在同一事务。
首次实测结算使用稳定键；重复相同 receipt 返回既有回执，不因 callback 重投、重启、fence 变化而再扣点。
重复键但参数/receipt hash 冲突须隔离报警；不能沿用旧回执，也不能覆写历史用量。
run 展示 `settlement_revision`、已结算总额、待对账估算、unknown 数量；聚合版本单调递增，不是扣款幂等键；attempt 的 settlement_revision 用于晚到可信用量修正。
若 provider 后续更正已确认 usage，使用平台批准的唯一 `model-attempt:{id}:adjustment:{receipt_revision}` 差额/退款流水；同 revision 冲突隔离。
估算 exposure 不是第二份实际扣款；pending unknown 必须展示估算/待对账，不展示“0 消耗”。
BYOK 也必须完整记录 token/attempt/active 与未知 exposure；是否扣平台模型点数按平台原有计费归属快照执行，不能因“用户自己的 key”跳过预算或把实测成本伪作平台收费。

现状 `mybot_billing.billing_ref_id()` 固定 `mybot-run:{run_id}`，`consume_points()` 遇同 ref 返回既有余额。
因此多次调用/迟到 usage 不能复用该 ref 重复结算，也不能先按 run 扣再按 attempt 扣。
Agim run 创建时 pin `billing_owner=model_proxy_attempt_v1`；旧 `charge_local_turn`、run finalize 收费与 Agim 私有积分路径必须对此 owner 跳过。
已有 legacy 运行继续走其原 owner；不在运行中切换账务算法，不把历史 run 余额归集当成新收费。

现有 `points.py` 的 `_RESERVATIONS` 是进程内映射，启动 reconciliation 会清零 reserved；不满足跨进程持久预留要求。
新 attempt reservations 必须以持久明细为真源重建账户 reserved，启动不得清除活跃/未知 attempt 的风险占用。
锁顺序在实现前统一：Bot/run/turn -> root budget -> 账户 -> attempt/ledger，所有发起/恢复/结算路径遵循同序并避免外部 I/O 占锁。
已有实际锁序需核对后统一，不能在 Proxy 中调用会另开事务的旧积分 API 假装获得原子提交。

### 3.3 未知用量与取消后的迟到 usage

- 无 usage、断流、超时、代理崩溃、旧 fence 结束时，attempt 从 sending/in_flight 进入 unknown，保留完整输入/输出/cost 风险预留。
- 仅可信 provider receipt 或 Proxy 可证明“未发送/明确不计费”的响应可归零；HTTP 错误、客户端取消和无输出不构成该证明。
- 有限重试查询 provider 对账；超过策略窗口进入人工待对账，不随 TTL 自动释放或把未知记为零。
- 可信迟到 usage 由独立 accounting reconciler 按不可变 attempt 身份和 provider receipt 接收；不走当前业务 fence 的 result endpoint。
- reconciler 校验最初的 user/bot/run、真实发送记录、价格版本及 receipt，旧 credential 不能任意提交自报用量。
- 取消后仍可从原预留实测结算；同一事务更新账务，不修改 run 终态/答案/计划、不产生新业务 action。
- 取消后到达的正文、工具结果、子任务成功和 done 事件仅可留审计；全部拒绝产品状态写入。
- 生命周期终态与账单终态分离：run cancelled/completed 不等于“所有 provider 账已清”；UI 可展示结算中。

## 4. 跨域交付、队列与 session 原子串行

### 4.1 至少一次投递与 inbox/outbox

1. 平台事务内提交产品状态与 command outbox；网络发送不在 DB 事务内，worker ACK 丢失按同 command_id 重投。
2. Agim SQLite 事务校验绑定、payload_hash，唯一写 inbox + durable queue；提交后才返回 accepted，不能只放 Promise 队列。
3. 同 command_id 同 payload 返回原 receipt；同 ID 异 payload 返回冲突并隔离，禁止把内容覆盖成新命令。
4. Agim 私有 checkpoint 提交后写 event outbox，私有 source event seq 按 execution 从 1 连续递增并重发；平台事务原子记录 inbox + 应用 fenced 状态/事件。产品事件 seq 独立按 run 生成，不能直接复用私有 seq。
5. 平台对重复 event 返回原 ACK；乱序事件缓存至有界 gap 窗口并要求补传，不能跳 seq 猜测完成。
6. 回调只用于加速，平台定期按 seq/status 主动 reconcile；出现 callback 永久失败仍可从持久状态补齐。
7. tool/result/approval/model 调用分别使用 action_id、approval_id、logical_request_id；传输 message_id 不可替代业务幂等键。
8. 两侧 outbox/inbox ACK tombstone 保留时间覆盖最大命令有效期 + 最大重投窗口；不得比 24h run expiry 更早清理活动绑定。
9. outbox 总容量将满、磁盘低水位或 SQLite 不可写时停止接受新任务；不能 accepted 后静默丢失。

### 4.2 有界调度与取消优先

- 产品排队真源在平台；Agim accepted 队列只持有已经明确分配到本分片的执行命令。
- 单 session 待执行深度沿用当前实现 20 的上限，run/tenant/shard 另设明确有界容量与字节上限；部署配置必须给定数值并做容量验收。
- 满载返回 `429/queue_full` 或 `503/engine_unavailable` 和 retry-after；平台保持 queued，不能重复创建 run 或无限积压 payload。
- 平台为每 tenant 公平取队列头；慢 Bot/大量 child 不可饿死其他用户，重试采用有界退避和 jitter。
- 控制与 ACK/结算采用保留容量的独立通道；stop/fence-revoke 必须绕过普通模型/工具队列和 session 长任务等待。
- cancel 在入队前、取队列头时、每次外部 I/O 前各检查；取消排队项不得先执行一次再认停。
- 同一产品 session 的“检查空闲 -> inbox 入队 -> 绑定当前执行”必须在同一本地 SQLite 事务/CAS 中完成。
- 单 session 同时只能有一个协议 writer；已有进程内 `thread-queue` 和 `sessionLocks` 不能替代持久 admission 或跨副本排他。
- stop 在控制通道设置 tombstone/abort，不与运行中的 session mutex 互相等待；退出后仍等 writer 确认退出才释放 session。
- child 使用独立子 session，可并发读取但共享平台 root 限额；同一 session 不因 child/final/compaction 标签出现并行 writer。

### 4.3 单进程分片和磁盘一致性

- 一分片一进程、一独占 `AGIM_HOME` 与 workspaces；启动持有 OS 级独占锁并验证 instance/directory identity。
- 严禁两副本共用同一 AGIM_HOME/SQLite/JSONL，包括共享卷滚动发布；SQLite WAL 或 sticky routing 不提供这种安全性。
- 分片映射由平台记录并 pin 到 session；迁移须先撤销旧 fence、确认旧 writer 停止，复制校验后再给新实例授权。
- JSONL 是私有协议日志，SQLite 是 admission/checkpoint index；文件 append/rename 不与 SQLite 天然构成原子事务。
- checkpoint 先完整写入并同步协议文件，再事务发布 seq/path/length/hash；未发布尾部不可视作已提交协议。
- 恢复验证 checkpoint 的绑定/hash/完整记录边界及最近完整 tool-call/tool-result 组；仅允许修复明确未提交尾部，不猜补历史结果。
- 本地 fsync/SQLite durability 策略须写进部署配置并做断电/kill 测试；“原子 rename”不等于全部协议已持久。
- 备份必须包含一致 checkpoint、对应 JSONL 和 SQLite WAL 处理后的快照；不得单独拷 JSON 文件宣称可恢复。

## 5. 恢复、stop 与副作用不确定性

### 5.1 平台控制与重启流程

1. ControlWorker 获取平台 run lease，增 fence，持久化引擎 pin/配置快照/执行 owner，再发带稳定 command_id 的 start/resume。
2. Agim 启动仅盘点本分片绑定和未 ACK outbox，先向平台核对 lease/fence/phase；不能因本地状态 running 就自行恢复执行。
3. 可信 checkpoint 恢复后先对账所有 started/unknown actions 与 model attempts；已成功的回执重用，未确认副作用不重放。
4. 恢复 claim 不重置 budget、active_used、绝对 expires_at、attempt 次数、高水位或已消耗积分；旧凭证全部失效。
5. lease 续期仅由平台决定，Agim 心跳供健康/进度；无法确认有效 lease 的实例 fail closed，不再发起 Proxy/Gateway 请求。
6. 当前平台 lease 默认 300s、监督检查约 1s、续约约 20s 可复用为首期基线；它们是 ownership 机制，不是额外业务执行时间。
7. stop 事务先持久 cancelled/控制事件、增 fence、废止 capability/新准入，并写 cancel outbox，然后尽力 abort HTTP/进程任务树。
8. stop API 可立即返回平台已停止接受业务提交；物理 abort/清理另有 ACK 状态，不把网络 abort 当作外部操作已撤销。
9. graceful drain 先停接新任务，保留控制/结算通道，持久 checkpoint/outbox 后退出；超时强杀时统一按未知动作恢复。
10. 绝对过期由平台 deterministic partial/failure 关闭；保留证据与未完项，新续接 run 重新校验授权，旧审批不自动复用。

### 5.2 Gateway 的 ambiguous side-effect 处理

- tool action 在发 I/O 前由平台写 started、参数摘要、授权版本、provider idempotency key/查询线索；审批通过后执行前再验 fence。
- 可幂等内部写：业务唯一键/CAS 与 action receipt 同事务，重复请求返回原 receipt。
- 外部服务支持 idempotency key：相同 action 固定同 key，先查询/对账再决定补发；不能恢复时生成新 key 重复付款/发信/发布。
- 外部查询可证实操作结果：把确认回执绑定原 action；确认未发生且授权仍有效时才允许按策略重试。
- 无幂等且无法查询、或在“外部成功 -> receipt 持久化”窗口崩溃：标 `uncertain` 并进入 quarantine，停止该依赖链自动推进。
- quarantine 是不确定操作/损坏 session 的隔离状态，不等于成功或无副作用；UI 呈现待核实事项，平台授权人工处置/明确重试。
- read-only 工具可按策略重试，但仍占工具/I/O/active 等额度；不能把所有工具一概当作安全重试。
- 不确定旧 action 未解决前，不允许新 fence 自动重做同语义操作；计划重建/模型“再试一次”不能绕过隔离。
- 会话损坏、绑定/hash 冲突、seq 无法修复也 quarantine；保留只读原件和诊断指纹，禁止扫描时重新发现并执行。
- 既有 Agim retired-session quarantine 用于保留清理，不能直接代表产品侧 uncertain-action 审核与解除授权。

### 5.3 legacy 恢复器隔离是上线前置条件

目前 `mybot_turn_store.requeue_expired()` 按非终态/expiry/lease 扫描，缺少 executor_version 条件；`adopt_unpinned_runs()` 也不识别 Agim。
仅在 claim/queue 判断 `work-turn-v2` 不足以阻止 legacy sweeper 误杀/重排 Agim run。
须列出 API startup、adopt/requeue、计划唤醒、shutdown、run queue drain、孤儿回收等全部入口，按 pin 后引擎显式路由。
legacy worker/sweeper 只认 legacy；Agim reconciliation 只认 agim；共享 absolute-expiry closer 必须通过 ControlWorker 使用平台统一 fence。
历史未 pin run 的回填只赋 legacy，不能凭本地同名 session 推断归属；有不明 execution_owner 的记录隔离待核。
禁止简单关闭所有旧恢复逻辑：legacy 在途 run 的租约失效、过期关闭及账务清理仍须正常工作。

## 6. 故障矩阵与验收门槛

| 故障/竞态 | 必须产生的结果 | 禁止结果 |
| --- | --- | --- |
| start 已入 Agim inbox，ACK 丢失 | 同 ID 重投返回原绑定，最多一个执行 writer | 重复建 session/run 或重复模型调用 |
| 平台状态已提交、command 尚未发出即重启 | outbox 补投，queued/lease 状态可追踪 | accepted 后任务永久失踪 |
| event 平台已应用、ACK 丢失 | inbox 去重返回原 seq/结果 | 重复公开完成或重复扣点 |
| 两 child 同时接近 token/cost 上限 | 同 root 事务只准入可承受者，final 保留不变 | 各按本地剩余额度同时超发 |
| 研究被拒绝但发现 final 输入增大 | 拒绝事务仍提交高水位 | 回滚保留额，辅助调用侵占成稿空间 |
| stream 超时后尝试 fallback | 原 attempt unknown 保留，新 attempt 重新预留 | 只统计 fallback 或退还原风险 |
| provider 成功后 Proxy 在扣点前重启 | receipt/attempt 对账、唯一扣款补齐 | 漏账或 run 聚合再扣一遍 |
| 同 usage 重复 callback/对账任务并发 | 唯一 attempt/revision，只结算一次 | 多扣或覆写不同 receipt |
| stop 与 done/result 并发 | 平台事务线性化；stop 已生效则拒绝旧 fence 业务提交 | cancelled 被旧 done 改回成功 |
| cancelled 后收到真实 usage | 仅账务结算；run 保持 cancelled | 拒绝记账、记零或恢复执行 |
| 工具外部成功后回执丢失 | 查询/原 key 对账；不可证实时 uncertain/quarantine | 无条件重放有副作用工具 |
| Agim 宕机/本地 JSONL 损坏 | 新 fence 核对 checkpoint；坏日志隔离 | 读取任意尾部继续并猜测工具成功 |
| 两进程指向同 AGIM_HOME | 第二进程启动失败且不接任务 | 共同写 JSONL/SQLite |
| 普通队列满、请求持续涌入 | 新工作 backpressure，stop/ACK/结算仍可用 | cancel 被无限排在普通工作后 |
| DB/SQLite/磁盘不可写 | 不接受新任务/新 provider I/O；保留 unknown | 先调用后尝试补预留 |
| legacy sweeper 与 Agim 在途运行并存 | 按 engine pin 各自处理，统一过期关闭经 ControlWorker | legacy 将健康 Agim run 判中断/重排 |

验收必须用故障注入覆盖 provider 请求发出前后、receipt 落库前后、outbox/inbox 事务与 ACK 之间各崩溃窗口。
并发验收至少包含同 session 双提交、不同 session 公平调度、主/子任务抢 final 配额、stop/usage/result 同时到达。
计量验收构造 main + planner + compaction + vision + humanizer + child + retry + fallback，核对 provider 调用日志与 attempt 明细一一对应。
用可控时钟验证常规阶段 810 秒、总 active 900 秒含 final 90 秒，暂停/审批不耗 active 而 24h absolute 继续。
用数据库唯一约束与多进程测试证明重复结算只扣一次，恢复后 reserved 可从 durable attempts 重建，unknown 始终不为零风险。
保留 root/run/task/stage/attempt/action/message/fence/engine/checkpoint 的关联指标，记录 queue depth/age、late usage、unknown cost、quarantine、stale-fence rejection。
观测日志只记录 IDs、摘要、状态与计量，不泄露 provider key、审批密钥或完整私有协议；排障读取原文走平台授权。

## 7. 核对依据（供主文档保留可追溯引用）

- 平台 `services/invstbot/app/config.py:549`：生产 active/final/token/step/attempt/tool/expiry 默认。
- 平台 `services/invstbot/app/mybot_turn_context.py:37`：生产 final token reserve 为 32000/12000。
- 平台 `services/invstbot/app/mybot_turn_budget.py:99`：恢复不重置 limits、旧 fence in-flight -> unknown；`:122` active 包含关系；`:184` 原子预留/高水位；`:233` 已有 usage 结算。
- 平台 `services/invstbot/app/mybot_turn_controller.py:447`：budget_mutate 使用同事务与业务 fence；迟到 usage 不能直接复用此 guard。
- 平台 `services/invstbot/app/mybot_billing.py:20`、`services/invstbot/app/points.py:996`：run 级 ref 与积分消费幂等；`points.py:904` 启动 reserved 清理。
- 平台 `services/invstbot/app/mybot_turn_worker.py:70`、`services/invstbot/app/mybot_turn_store.py:386`：adoption/过期恢复及现有引擎过滤缺口。
- Agim `src/core/thread-queue.ts:24`、`src/plugins/agents/agim-agent/index.ts:725`：进程内队列深度 20 与 session lock。
- Agim `src/core/session.ts:1`、`src/core/agim-agent-session-lifecycle.ts:1`：metadata/JSONL、retired-session quarantine 的边界。
- Agim `src/core/outbox.ts:1`、`src/core/bridge-callback.ts:1`：既有至少一次本地 outbox/callback，不等于跨平台业务 exactly-once。
- Agim `src/core/points.ts:237`、`src/core/llm/openai-compat-provider.ts:497`、`src/core/llm/agent-loop-stream.ts:221`：私有积分及多层真实 retry 路径需平台模式治理。
