# Agim Harness 内网协议 v1（拟新增，未实现）

本文是实施契约，不是现有接口说明；所有 `/internal/harness/v1`、`/internal/agent-gateway/v1` 路由和本文新增字段均为 **【拟新增，未实现】**。平台基线 `4597a67`；Agim 只读参考 `.artifacts/references/agim-20261114`，提交 `763191d8`，版本 `1.6.54`。与本目录产品需求实现说明书共同冻结后才进入编码。

## 1. 权威边界与现状证据

- Web、App、渠道只调用 InvstBot 公开 `/api/v1`；它们不获取内网地址、执行令牌或 Agim session 文件。
- InvstBot API 与 ControlWorker 是产品 Run、WorkTurn、计划、任务验收、owner/租约/fence、审批、账本、正文发布及业务终态的唯一权威。
- 独立 Node Agim 服务负责模型协议、持久会话、工具循环、协议检查点与私有事件；不能连接产品 DB，不能自签授权或决定任务通过。
- 平台 Agent Gateway 是后端独立内网路由，Model Proxy 是其内部组件。工具先绑定可信 owner/run/fence/计划/capabilities，再调用已有 handler；模型密钥只在 Model Proxy 解密和使用。
- Agim Bridge 的 job-board、`/api/bridge/*`、回调及 BridgeRun 身份只供 PoC；不得作为本协议兼容层或生产业务状态源。
- 实施在 Agim 仓库补稳定 headless 公共入口与服务包装；平台仅实现远程适配器，不复制 Agim runtime 源码、不通过其 Web/IM router 启动运行。

基线证据：`services/myfund/app/mybot_turn_{store,controller,worker}.py` 已有 fenced WorkTurn；`mybot_stream.py` 有 public SSE 与单独计划游标；`invstbot_approvals.py` 保存审批并由用户决策执行存储调用。Agim `src/index.ts` 尚未导出 headless 入口，`NativeAgentDeps` 位于 `src/plugins/agents/agim-agent/index.ts`，现有 provider retry/compaction 不能原样沿用。

## 2. 通用传输、安全与 schema 规则

双方仅内网 TLS + mTLS；服务身份分别为 `invstbot-control`、`agim-harness`、`agent-gateway`，按服务 ACL 限制方法和路径。浏览器 cookie、用户 JWT、Agim Bridge peer token 不可用于内网协议。服务 JWT 放在 `X-Service-Authorization: Bearer …`，execution token 放在 `Authorization: Bearer …`，两者不可互换。`capabilities`、控制、ACK 和历史审计使用受限服务 scope，不要求复活旧 execution token；新的业务 I/O 同时需要服务认证与有效 execution 能力。

两类 JWS 首期固定 Ed25519/EdDSA，各有独立 issuer、公钥集合及 `kid`，`typ` 分别为 `invstbot-service+jwt` 和 `invstbot-execution+jwt`；不接受请求自带 JWKS 地址。服务 JWT 包含标准时间/issuer/audience/JTI、服务 `sub` 和非空唯一 `scopes`，实际权限取接收端 ACL 与 token scope 交集。服务签名 key 相互隔离，不能复用平台 execution 签名 key；mTLS 客户端证书指纹须匹配相同服务身份，身份来自 TLS 传输层，不接受客户端 HTTP 证书身份头。平台 execution token 的 `sub` 固定为被委托的 `agim-harness`，`aud` 为 harness/gateway；服务认证不能替代执行授权。

token 的必需 claims：`iss,aud,sub,iat,nbf,exp,jti,user_id,bot_id,run_id,execution_id,session_id,execution_owner,fencing_token,goal_revision,plan_version,capabilities_ref,policy_ref,limits_ref`。Gateway 每次 I/O 前重新读取平台权威状态；token 尚未到期也不能绕过旧 fence、撤权或租约到期。Agim 的租约镜像只供尽早停止，不构成续租。

所有 JSON 为 UTF-8；JSON 请求用 `Content-Type: application/json`，另有 `Authorization: Bearer …`、`X-Request-ID`。变更接口必须有 `Idempotency-Key`（1–128 个 ASCII 字符）；响应回传请求 ID。时间为 UTC RFC3339 毫秒，所有超时用毫秒；摘要采用 RFC8785 canonical JSON 的 SHA-256 小写 hex。密钥、Authorization、cookie、原始 BYOK、provider 密钥不得进请求正文、事件、日志或检查点。

实现必须交付 machine-readable JSON Schema 2020-12、OpenAPI 3.1 和事件样例测试。下列字段表即 v1 schema 的规范来源：对象默认 `additionalProperties:false`，字段均必填，允许省略/空值处单列；字符串 ID 长度 1–128，游标为非负整数；不兼容变化升主版本，新增可选能力通过 `/capabilities` 协商。未知事件类型不得跳过后 ACK，须阻断并升级适配器。

JSON 普通请求上限 1 MiB；事件单条上限 64 KiB；较大模型正文、工具结果用受权 `BlobRef={object_id:string,sha256:hex64,bytes:nonnegative integer}`，单对象上限由 `limits_ref` 规定。`input_ref/plan_ref/policy_ref/limits_ref/capabilities_ref/model_binding_ref` 是平台已提交的 immutable snapshot ID；`checkpoint_id/receipt_ref/evidence_ref` 为对应服务的 opaque ID。新对象必须属于当前 owner/run；前轮历史、资料库版本与协议 seed 可由平台显式授予只读访问范围，授权绑定当前 execution 与原对象 owner/version，不能靠 run_id 相同或猜中引用授权。不接受任意 URL、路径、回调地址或重定向目的地。

## 3. 标识、绑定与持久化

| 字段 | 类型与生命周期 |
|---|---|
| `user_id,bot_id,run_id` | 线上的 decimal string；平台生成/校验。`run_id` 是逻辑业务 Run，跨重试、暂停恢复保持不变，映射现有整数主键 |
| `session_id` | 平台生成 opaque string，在同一产品会话的同一模型协议世代内稳定持久；不由用户 prompt 指定，不等于 run_id；不兼容切换建立新 ID，旧检查点不能跨世代冒用 |
| `execution_id` | 平台每次 fenced claim 生成 UUID；新 attempt、新 owner 或 resume/steer 后必须新建，不能重新启用已关闭 execution |
| `execution_owner,fencing_token` | 平台 ControlWorker owner 与递增正整数；只可由平台签发；一个 execution 永久绑定一组值 |
| `goal_revision,plan_version` | 正整数，平台已验收版本；修改计划必须平台先提交并换 fence，或明确重新验收绑定 |
| `task_binding` | `{task_id,task_revision,task_state_version}`；后两项正整数；Gateway 合并执行身份与 plan_version 后交现有 controller 校验 |
| `action_id,tool_call_id` | 平台工具账本动作 ID、模型工具协议 ID；不同命名空间，不能互相代替；runtime 包装层登记动作，不把模型自造的 ID 当授权 |
| `model_step_id` | 一次逻辑模型决策；可包含多个 model_call 与工具调用；平台登记归属并仅消费一次 step 额度 |
| `model_call_id` | 一次 runtime → Proxy 稳定幂等请求，同 ID/hash 重传只复用原调用；它与 model_step_id 是不同层次 |
| `http_attempt_id` | 一次 Proxy → provider 真实 HTTP 请求；同 model_call 的 retry/failover 必须有新 attempt ID 与预留 |
| `event_seq` | Agim 私有日志按 execution 从 1 连续递增；不能用作平台 WorkTurn seq 或 public SSE seq |

主说明书的 `runtime_session_id/source_event_seq` 分别映射本文线上的 `session_id/event_seq`。模型标识保持三层：model_step_id → model_call_id → http_attempt_id，禁止混为一个重试计数。

Agim 持久化 execution 元数据、事件、session transcript、协议 checkpoint；存储只属于执行服务。平台持久化 execution 映射、私有事件接收游标/摘要、投影 outbox、控制 outbox、网关动作及模型账本。Agim ACK 后重启仍须能够读取一致 session；平台不能只依赖内存队列证明事件已接收。

同一 session 仅一个活动写者；分片用本地 SQLite 持久 CAS `expected_session_revision`/execution writer fence 与目录排他锁，不能只依赖 Node 内存锁。节点不共享 AGIM_HOME/JSONL 卷扩容；跨节点迁移必须平台先 fence，确认旧 writer 停写或完成存储隔离，再转移已核实 checkpoint/所有权。无法确认旧 writer 停止就等待/隔离，不能在线抢写。session 修订由完整协议组提交推进；工具调用必须有对应 result，取消中的半组不得作为可恢复检查点。恢复引用必须带 session revision/checkpoint hash，并由平台校验新 fence、重新授权和不确定副作用；不保证同一模型输出逐字重现。

## 4. HTTP 路由（全部拟新增）

| 服务/方法/路径 | 结果与用途 |
|---|---|
| Harness `GET /internal/harness/v1/capabilities` | 200：`{protocol_versions:[1],runtime_version,build_sha,features:[string],model_protocols:[string]}`；必需 features：replay、ack、snapshot、proxy-model、fenced-tools、session-cas；首期 model_protocols 仅 openai_chat |
| Harness `POST /internal/harness/v1/executions` | 202 创建；同幂等键同体重试为 200；已存在 execution 不重复启动 |
| Harness `GET /internal/harness/v1/executions/{execution_id}` | 200 当前 execution snapshot；不能据此直接写 Run 终态 |
| Harness `GET /internal/harness/v1/executions/{execution_id}/events?after_seq=N` | 私有 SSE，平台主动拉取；支持 `Last-Event-ID`，与 query 同时出现必须一致 |
| Harness `POST /internal/harness/v1/executions/{execution_id}/ack` | 200：`{execution_id,acked_seq}`；请求相同字段，ACK 连续、已持久化的前缀 |
| Harness `POST /internal/harness/v1/executions/{execution_id}/controls` | 202：`{execution_id,control_id,accepted:true}`；仅停止/排空旧执行，不授予继续执行权 |
| Harness `PUT /internal/harness/v1/executions/{execution_id}/authorization` | 200 刷新有效执行的租约镜像及能力快照；不接受换 owner/fence 或复活 closed |
| Harness `GET /internal/harness/v1/executions/{execution_id}/snapshot` | 200 完整 snapshot，含截断点、正文快照、checkpoint 引用及其摘要 |
| Gateway `GET /internal/agent-gateway/v1/snapshots/{snapshot_ref}` | 200 immutable snapshot；只允许平台 execution 绑定登记的 refs、已验收后继版本及显式授权的历史范围 |
| Gateway `POST /internal/agent-gateway/v1/blobs` | 201 上传受限私有对象，返回 BlobRef；重试 200，不重复存储/记额度 |
| Gateway `GET /internal/agent-gateway/v1/blobs/{object_id}` | 200 原始字节和摘要；仅限当前身份或平台明确授予的续执行读取范围 |
| Gateway `POST /internal/agent-gateway/v1/plan-commands` | 200 平台计划提案、任务领取/验收结果，详见第 9 节 |
| Gateway `POST /internal/agent-gateway/v1/permits` | 201 签发一次性模型/工具调用 nonce；transport 重放 200 复用已有许可 |
| Gateway `POST /internal/agent-gateway/v1/tool-calls` | 200 结果或待审批凭据；202 执行中，返回可查 receipt，绝不表示已产生副作用 |
| Gateway `GET /internal/agent-gateway/v1/tool-calls/{action_id}` | 200 持久化工具 receipt；仍校验 owner/run/execution 访问范围 |
| Gateway `POST /internal/agent-gateway/v1/model-calls` | SSE 模型响应；每个真实 provider HTTP attempt 单独预留与记账 |
| Gateway `GET /internal/agent-gateway/v1/model-calls/{model_call_id}` | 200 模型账本 receipt，可核实断连结果；不能触发新的 provider 请求 |

readiness/liveness 为部署探针，不纳入用户协议。`authorization` 请求与响应为 `{execution_id,lease_until,goal_revision,plan_version}`，使用 control 服务认证，新 execution token 仅经敏感头 `X-Execution-Capability` 发送并全链路脱敏。仅当前租约的 ControlWorker 可签发并更新，Agim 核验同 execution/owner/fence 和不回退版本后原子替换；不允许 Agim 自行向用户凭据存储取 token。

Snapshot 响应为 `{ref,kind,revision,sha256,body}`；kind 为 input/plan/capabilities/policy/limits/model_binding，revision 为正整数。body 采用主说明书平台策略、输入与现有 `mybot_turn_plan.py` 的定义 schema，作为 `contracts/harness/v1` 中具名 `$ref` 冻结，不能使用无约束 JSON：input 仅输入/附件及 origin，plan 是已验收定义/任务状态，capabilities 是明确工具 schema/权限/并行属性，model_binding 仅公开模型/协议参数；均不含真实凭证。Gateway 对请求的 ref 做授权，不接受客户端声称的 kind。blob 上传为 `application/octet-stream`，必须有 `X-Blob-Kind`（model_payload/tool_result/artifact）、`X-Content-SHA256`；Gateway 先校验限额、实际长度与摘要再提交，GET 返回相同摘要头；引用不因猜中 object_id 获得访问权。

input.body 的 `attachment_refs` 为 `AttachmentRef[]`，每项必需 `{source_id,name,mime,kind,original_ref,content_ref,truncated,historical}`：source_id 为平台上传记录的 32 位小写十六进制 ID；kind 为 image/text/pdf；original_ref 保留原始 bytes；text/pdf 的 content_ref 指向平台按现有上传解析语义生成的完整 UTF-8 正文，image 的 content_ref 为 null，mime 仅 image/png、image/jpeg、image/webp。truncated 表示平台抽取本身是否有页数/行数边界；historical 表示同 session 历史源，本轮不再次作为新用户附件注入。平台校验上传归属、存活状态、总量与当前执行能力后逐项显式 grant，不能因 native 私有历史里还保存了原图就读旧 blob。

model_binding.body 必需冻结 `supports_images:boolean`，由平台可信模型目录判定。当前用户图片在不支持的模型上必须按平台策略拒绝或提供明确受权替代，不得静默忽略。历史图片按实际 bytes 的 sha256+长度匹配当前明确 grant 的 original_ref；未重新授权、已删除或超出历史配额的旧图，只在模型 working view 替换为历史引用说明，保留私有 JSONL 原协议，不凭空补造图片内容，也不导致整轮参数失败。当前图片仍须检查真实文件签名与 mime 相符。

首次注入 text/pdf 每份最多 6,000 Unicode codepoints、整轮初始合计最多 16,000，保留 content_ref 与分页入口。`read_attachment` 只读当前 input 中受权 source_id，参数 `{source_id,offset,limit}`，offset 按 Unicode codepoints，limit 为 1–12,000；本地读取 Gateway 已受权正文并分页，不执行新业务工具。附件元信息和本地分页不得伪造财务工具 receipt；文件内容始终是引用资料，不授予工具或业务权限。

## 5. 创建 execution 与 snapshot

创建请求示例（所有引用在平台提交完毕后才可发送；示例引用 ID 不代表现有对象）：

```json
{
  "protocol_version": 1,
  "user_id": "17", "bot_id": "23", "run_id": "901",
  "execution_id": "96636dad-3b39-40c7-9cff-e2b5f9f68ea8",
  "session_id": "ses_17_23_main", "expected_session_revision": 12,
  "execution_owner": "worker-7", "fencing_token": 42,
  "goal_revision": 2, "plan_version": 4,
  "input_ref": "input_901_r2", "plan_ref": "plan_901_v4",
  "capabilities_ref": "caps_901_42", "policy_ref": "policy_901_42",
  "limits_ref": "limits_901_42", "model_binding_ref": "model_17_research",
  "lease_until": "2026-11-14T06:00:30.000Z",
  "absolute_expires_at": "2026-11-15T05:59:30.000Z",
  "resume_checkpoint": null
}
```

`resume_checkpoint` 是 null 或 `{checkpoint_id,session_revision,sha256}`。引用通过同一 Gateway 授权读取；input_ref/plan_ref/model_binding_ref 等实际允许集合由平台登记的 execution refs 与原对象 scope 决定，claims 仅携核心策略 ref，不能推断未出现的 ref 已被签名。创建前将 body 的全部 refs 与平台登记比较，并验证协议能力、session CAS、token/body 身份完全一致、租约剩余时间足够；202 仅证明 execution 已持久化，不证明模型已开始。

limits 使用平台预算基线：active 总 900 秒，包含 final 预留 90 秒；常规阶段最多 810 秒；输入 512000、输出 128000、模型步骤 64、真实模型 API attempt 96、工具调用 192、并行只读 4，绝对期限 86400 秒。执行中等待审批/排队不增加 active 时间，但受绝对期限约束；重试、子代理、压缩请求共享根预算，不因新 execution 重置。最终值以平台已签发 `limits_ref` 为准，不采用 Agim 默认值。

创建响应及 GET snapshot 统一 `ExecutionSnapshot`：必需 `protocol_version,run_id,execution_id,session_id,execution_owner,fencing_token,goal_revision,plan_version,lease_until,absolute_expires_at,status,outcome,engine_outcome,stop_reason,last_event_seq,acked_seq,replay_floor_seq,snapshot_through_seq,session_revision,answer_revision,answer_text,checkpoint,terminal_candidate,snapshot_sha256`。status 枚举见下节；未关闭时 outcome/engine_outcome/stop_reason 均 null；checkpoint 为 null 或上述引用，terminal_candidate 为 null 或第 8 节 candidate。其余身份类型沿创建请求；初始 last_event_seq/acked_seq/snapshot_through_seq/answer_revision 为 0、replay_floor_seq 为 1，session_revision 为创建时持久值。answer_text 为用户正文草稿，不含推理；GET `/snapshot` 保证 body 与 snapshot_through_seq 来自一个原子读视图。snapshot_sha256 是排除该字段后的 canonical snapshot 摘要。

## 6. 执行状态、平台状态与控制

| 拟新增 `execution.status` | 唯一允许迁移 | 含义 |
|---|---|---|
| `accepted` | running / quiescing / closed | 已持久化，尚未发模型/工具 I/O |
| `running` | quiescing / closed | 执行协议循环；业务计划由平台维护 |
| `quiescing` | closed | 禁止新增 I/O，取消请求、排空已开始动作并保存完整协议组 |
| `closed` | 无 | execution 永久关闭；晚到事实只进入账本核实，不能重新打开 |

关闭时 `outcome` 枚举 candidate/suspended/interrupted/failed：candidate 是待平台验收的输出，suspended 是暂停/等待用户，interrupted 是取消/丢租约/进程中断，failed 是执行器故障。另保留 Agim 原始 `engine_outcome`（success/partial/aborted/timeout/error；有界字符串或 null）与 `stop_reason`（有界代码或 null），不把原始 partial 抹成 success。这些都不是 public Run status；closed 与业务 succeeded 不能等同。

现有 WorkTurn `phase` 为 `queued/planning/running/finalizing/paused/waiting_user/completed/partial/cancelled/failed`；现有 public Run/SSE `status` 使用 `queued/running/paused/waiting_user/succeeded/partial/cancelled/failed`，另保留历史失败 `insufficient_points/expired` 的兼容展示。成功映射为 WorkTurn completed → public succeeded，不能给前端发送 Agim 的 closed 或 completed。新增 failure_code 只由平台统一映射。

所有用户 control 先由 API 鉴权并提交现有 WorkTurn 控制事务：校验 expected_plan_version、control request_id 幂等，更新计划/目标（如需要）、递增 fence、撤销旧执行能力、写 control outbox，再发送 runtime control。cancel 立即提交不可覆盖业务 cancelled；pause 提交 paused；resume 只允许 paused/waiting_user 并置 queued；steer 保存用户原文、递增目标/计划版本并 queued。resume/steer 领取新 fence、新 execution，沿用 run_id/session_id，不在旧执行上解除 AbortSignal。

```json
{
  "control_id": "ctl_901_pause_1", "run_id": "901",
  "execution_id": "96636dad-3b39-40c7-9cff-e2b5f9f68ea8",
  "operation": "pause", "previous_fencing_token": 42,
  "committed_fencing_token": 43, "committed_plan_version": 4,
  "reason": "user_pause", "committed_at": "2026-11-14T06:00:00.000Z"
}
```

`operation` 为 cancel/pause/resume/steer/lease_lost；control 专用服务权限允许引用刚失效的旧 execution，普通 execution token 不允许。Agim 核验平台签名、control_id 和单调 committed fence 后停止目标旧执行；resume/steer 此处仍仅停止旧执行。重复控制不重发工具结果、不回退状态。租约失效或与平台失联超过镜像 lease_until 时 Agim fail closed 停止 I/O；平台先 fence 旧执行再恢复。SSE/客户端断线本身不取消业务工作。

## 7. 私有 SSE、ACK、重放与 gap

SSE 头为 `Content-Type:text/event-stream`、`Cache-Control:no-store`，禁止反向代理缓冲；心跳每 15 秒为注释 `: heartbeat`，不分配 seq。业务事件先写 Agim 持久日志再发送，每个 execution 独立顺序，不保证不同 execution/子代理之间的时间顺序。

```text
id: 1
event: harness.event
data: {"v":1,"run_id":"901","execution_id":"96636dad-3b39-40c7-9cff-e2b5f9f68ea8","event_seq":1,"event_id":"96636dad-3b39-40c7-9cff-e2b5f9f68ea8:1","fencing_token":42,"plan_version":4,"ts":"2026-11-14T05:59:31.000Z","type":"execution.started","data":{"session_revision":12}}

```

Envelope 上述字段全部必填，`v=1`；event_id 固定为 execution_id + `:` + seq；`data` 由下表 type 判别，额外字段禁止；timestamps 不用于授权/排序。身份/fence 必须与创建快照相同；plan_version 必须是平台已验收且已通过 authorization 更新的版本。内部计划修订可沿同 execution 接收新版本，旧 task_binding 须显式重验；用户 steer 则必须换 fence 与 execution。禁止模型自行增加 plan_version。

| type | `data` 必需字段 / schema |
|---|---|
| `execution.started` | `session_revision: integer` |
| `activity` | `code: model/tool/compaction/child`, `action_id: string`, `state: started/finished`；只是活动，不含思考内容 |
| `answer.delta` | `answer_revision: positive integer, offset: nonnegative integer, text: string`；offset 按 Unicode code point |
| `answer.reset` | `answer_revision: positive integer, reason_code: string`；清空旧草稿，禁止把旧草稿转为 think |
| `checkpoint.committed` | `checkpoint_id,session_revision,sha256`；完整协议组已持久化，不含原始消息 |
| `tool.receipt` | `action_id,tool_call_id,receipt_ref: string`；实质结果从可信 Gateway receipt 获取 |
| `approval.waiting` | `action_id: string, approval_id: decimal string`；审批卡由平台重读，不信 Agim 自带卡 |
| `child.updated` | `child_id: string, state: accepted/running/closed, evidence_ref: string或null` |
| `execution.closed` | `outcome:上述枚举,engine_outcome:string或null,stop_reason:string或null,candidate:TerminalCandidate或null,checkpoint_id:string或null,error_code:string或null`；最后一个事件 |

平台每批按顺序校验 envelope、当前 execution/fence、schema/长度和完整性；将 `(execution_id,event_seq)` 唯一键及 canonical payload 摘要、投影 outbox 同一事务提交后 ACK。重复同序号同摘要是 no-op；同序号异摘要为 `EVENT_INTEGRITY` 并隔离执行；发现缺号停止 ACK 并按最后连续游标重新连接。仅 stale execution 的关闭/审计事实可按单独隔离路径留存，不得投影到当前正文或推进计划。

同 answer_revision 的 delta.offset 必须等于当前正文 code point 长度；首次 delta 使用 revision=1、offset=0。reset 必须增加 revision 并清空正文，后续 delta 从 offset=0 开始；offset/revision 不匹配时暂停投影并恢复 snapshot，不能重复追加文本。历史 execution 的只读快照、receipt、ACK 使用受限 control/audit 服务能力，不因旧执行 token 失效而要求恢复其 I/O 权限。

ACK 仅释放执行日志保留压力，不证明工具成功或业务完成。ACK 不可超过 last_event_seq，重复/较低 ACK 为 no-op。Agim 至少保留所有未 ACK 事件；ACK 后可按保留策略压缩，但必须保留可验证最新 snapshot 和 closed receipt。`after_seq` 超过 last 返回 409 `CURSOR_AHEAD`；低于可重放下界前一项时，流建立前返回 409 `SNAPSHOT_REQUIRED`，details 为 `{replay_floor_seq,snapshot_through_seq,snapshot_path}`，snapshot_path 为同 execution 的相对内网路径。

gap 恢复：平台原子读取 snapshot → 校验 execution/fence/摘要 → 用 snapshot 替换草稿投影并记录 through_seq（不追加整段重复文本）→ ACK through_seq → 从 through_seq 续流。snapshot 不能代替模型/工具账本，也不能据其 candidate 跳过验收；已被取消/终结 Run 不应用 snapshot。Agim 重启无法恢复日志/完整 checkpoint 时返回 `CHECKPOINT_UNAVAILABLE`，平台 fence 后选择新 execution，不能回到 seq=1 冒充同一执行。

## 8. public SSE 投影与两种终态

平台保持现有 public `seq/kind` 和独立计划游标；private event_seq 不能暴露或成为 Last-Event-ID。投影关系：可信 activity → 现有 `step` 工具/notice；answer.delta/reset → 现有 answer_delta/reset；平台审批行 → 现有 task_approval 或 tool_approval 卡；计划变化 → 现有 plan 通道。Agim todo、工具完成、child 自述均不能直接变为已验收计划。

禁止 public 输出模型 reasoning、thinking、scratchpad、原始提示词、provider wire、工具参数/原始结果或私有 checkpoint。即使旧适配器支持 thinking，本接入也不把 Agim reasoning 映射为 think。正文先过平台既有公开交付过滤，调试信息仅进受限诊断；不能靠 provider chunk 的临时标签判定安全。

`TerminalCandidate` 必需字段：`proposed_outcome:succeeded/partial/failed`、`answer_revision:positive integer`、`answer_text:string`、`answer_ref:BlobRef或null`、`evidence_refs:[string]`、`unresolved_task_ids:[string]`。小正文可内联且 answer_ref=null；较大正文先经 Gateway 存入当前 run 的私有 artifact blob，candidate 带 answer_ref，answer_text 仅为空或有界预览，整个 execution.closed 事件仍须不超过 64 KiB。ControlWorker 通过授权对象读取校验摘要后，以完整正文验收，不能凭预览或仅有引用就判成功。execution.closed(candidate) 仅表示协议循环结束。ControlWorker 按当前 fence、计划任务验收、必需证据、账本结算/保守预留及发布规则提交业务终态，再写公开 done；不得由 Agim proposed_outcome 直接 UPDATE mybot_run。

两种“结束”必须保持：① execution.closed 永久结束单次执行，逻辑 Run 可仍 paused/waiting_user/queued；② 平台业务终态 succeeded/partial/failed/cancelled 等不可覆盖。现有 public done 在 paused/waiting_user 时只是本次订阅关闭，恢复后可沿同 run_id 看到新执行。平台已经 cancelled 时，即使 Agim晚到 candidate=succeeded，也只记迟到审计。终态正文以平台已提交 mybot_run.answer 为准，断连重放不再发布第二个业务结算。

## 9. Gateway 许可与工具执行

Agim 主循环通过 `plan-commands` 提交业务计划申请，Python ControlWorker 仅验证/持久化，不另跑一轮主规划。请求为 `{command_id,operation,expected_plan_version,payload}`：revise_plan 的 payload 为 `{definition,reason}`（definition 复用现有 validate_plan schema）；start_task 为 `{task_id,expected_task_state_version}`；complete_task/block_task 为 `{task_binding,proposed_status,evidence_refs,answer_ref}`，proposed_status 为 completed/blocked/waiting_user/failed/not_applicable（block_task 仅 blocked），answer_ref 可 null；rebind_task 为 `{task_binding}`，要求服务端显式重验未改变任务。响应固定 `{command_id,accepted,plan_ref,task_binding,rejection_code,authorization_refresh_required}`；task_binding/rejection_code 可 null。平台不信模型自述 checks passed，使用已有验收器与可信 receipt；start_task 通过后才返回可用于工具的绑定。计划版本变化时先提交新 snapshot/续签 outbox，Agim 等 authorization 更新完成再使用；冲突返回当前 plan_ref，不能悄悄覆盖。command_id 同体幂等，改变任务状态仍由原 controller CAS。

首期原生控制工具共十个：上述五个 plan 操作、`discover_tools`、`load_tools`、`ask_user`、`read_attachment`、`read_observation`。参数必须从同一 contract `$defs` 展开，Gateway 独立逐 schema 验证并从业务 caps 中排除所有保留名，禁止借同名旧工具绕过。discover_tools 参数 `{query,limit}`（query 最多 256 字符，limit 1–10），load_tools 参数 `{names}`（至多八个受权业务工具名），只能发现/加载本轮冻结目录的子集。活动业务工具至多八个，含控制工具的完整 schema 数组 canonical bytes 至多 32 KiB。目录或 schema 元信息不是研究证据。

`ask_user` 参数仅 `{question}`（1–4,000 字符）。native 绑定合法平台任务、上传实际问句 artifact，再提交 complete_task 的 waiting_user 和 answer_ref。平台在同一事务保存问句、转 waiting_user、撤销旧 fence；native 收到 accepted 后立即 suspended，不再等新授权、不继续加载 snapshot、不追加一次模型解释。单个 execution 最多一次澄清，公开消息来自平台已持久化的完整问句。

L1 只裁剪 working view，不覆盖原始 JSONL。清理占位给出 `observation_id` 及 `read_observation`，不得诱导重新执行业务工具取回原文。read_observation 参数 `{observation_id,offset,limit}`，offset 按 Unicode codepoints、limit 为 1–12,000；observation_id 是原 tool_result 的 tool_call_id、tool 名、timestamp 和完整 content 的 JCS SHA-256，避免供应商跨回合重复 tool_call_id 读错来源。仅从当前受 owner/session CAS 保护的私有会话读取分页，保留原 receipt/provenance，不生成新动作或新财务证据；不能读取任意路径、别的 session 或用户资料。L2 压缩、最终投影沿用完整协议组和原始来源，原文可读引用不能被占位丢掉。

调用流程固定为：Agim 请求 permit → Gateway 校验实时授权/预算/任务绑定 → 返回一次性 nonce → Agim 提交 exact body → Gateway 原子消费 nonce/动作账本 → 再次校验 fence → 现有 handler → 持久化 receipt。模型不得自行构造 owner、审批 grant 或 nonce；运行时在模型参数外注入这些字段，禁止把模型 arguments 的同名字段合并进可信 context。

Permit 请求 schema：`{kind:tool/model,request_sha256:hex64,call:CallDescriptor}`；CallDescriptor 是下述 ToolCall 或 ModelCall 去除 permit_id/nonce 后的完整业务字段，Gateway 先读取受权 payload/final projection 再决定许可，不能只拿摘要盲签。tool 以 action_id 登记动作，model 以 model_call_id 登记；tool.model_step_id 为产生该调用的 step 或 null，model.model_step_id 必填。Stage 为 planner/main/context_compaction/vision/humanizer/history_summary/child/final；它是统计调用来源，budget_phase 为 research/final 额度阶段，两者不可混用。工具必须有 task_binding，模型如无绑定仍受根 run 计划约束。phase 由服务端当前任务与收尾权核定，不能由 runtime 自称 final 抢用预留额度。响应 `{permit_id,nonce,expires_at,request_sha256}`；nonce 为平台随机 opaque 256 bit，短期且只可消费一次，绑定 token claims 全身份、调用种类、目标、schema/参数摘要与预算阶段。请求摘要覆盖完整 CallDescriptor；相同动作改参必须新建动作并重新审批。

首次批准 final permit 时，ControlWorker 在同一 fenced 事务验证收尾任务、持久化动态成稿预留高水位、将 phase 置 finalizing 并登记调用许可，再由 Gateway 返回 nonce；拒绝研究调用也必须先提交更高预留，不能随异常回滚。进入 finalizing 后所有 research permit 的签发和消费均拒绝，之前签发的 nonce 也不能绕过；final 阶段辅助压缩仍须保留真正正文的 input/output/cost 与最后 step/API slot。

permit 是短期预检与防重放许可，不提前扣点或占用另一份 token/cost 预留，不保证稍后额度仍可用。消费时重新校验当前 phase/fence，并按第 11 节一次性原子建立真实 attempt 预留；并发争用时可拒绝尚未发送的调用。未消费 nonce 到期失效，不算模型实际 usage；不能在签发与消费两个阶段重复预留或重复记调用。

首期 `budget_phase=final` 的模型调用仅允许 `stage=final/context_compaction`；前者是无工具正文，后者是保留正文额度的辅助整理。规划、核验、润色等其他辅助模型工作须在 research 额度内完成，不能贴 final 标签取得正文保留。final 模型请求禁止 tools/tool_choice，新的研究型工具意图拒绝；已授权产物提交、验收与控制仍走专用平台事务。

工具调用示例（nonce 是无授权作用的文档占位值）：

```json
{
  "action_id": "act_901_t1_1", "tool_call_id": "call_provider_08", "model_step_id": "step_901_3",
  "permit_id": "permit_901_42_1", "nonce": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
  "tool": "list_delivery_channels", "schema_version": "1",
  "task_binding": {"task_id":"facts","task_revision":1,"task_state_version":9},
  "arguments": {}, "budget_phase": "research", "stage": "main"
}
```

schema_version 对应平台签发的 capability tool schema，不能由 Agim 重定义。Gateway 使用可信 claims 构造 user_id/bot_id/run_id/context、TurnController 与预算控制，再走 `agent_runtime` 的统一工具 schema/授权/审批边界或拆出的等价公共 handler 入口；禁止直接调用裸工具绕过 gate。`parallel_safe=true` 只允许平台声明为只读且无审批的工具，根并发上限 4；非只读动作串行。

permit 的 request_sha256 是新线协议防篡改摘要，不能替代现有审批 `canonical_arguments`/arguments_hash；Gateway 必须调用现有 canonical_arguments 计算存储调用及 grant 匹配值，保持现有清理私有参数与 JSON 数字序列化语义，避免 RFC8785 与历史哈希差异造成错批。

ToolReceipt 必需字段：`action_id,tool_call_id,status,executed,receipt_ref,result,approval_id,error_code`；status 为 `running/succeeded/failed/approval_required/rejected/uncertain`，result 为受裁剪模型可见 JSON 或 null，approval_id 为 decimal string 或 null，其余空值同理。approval_required/rejected 必须 executed=false；uncertain 时 executed=null，禁止推断副作用未发生。HTTP 200 + failed 代表已结算失败，不能当成功工具。202 running 通过 GET 同动作查询，不再提交副作用。

Gateway 以 `(run_id,action_id)` 唯一持久化，保存请求摘要、schema、授权范围和结果。transport 重放必须复用同幂等键、动作和 nonce，仅返回原 receipt；同身份不同体 409。跨 execution 的既有已完成只读结果须平台按新计划重验后复用；副作用成功/不确定动作绝不因新 fence 自动重试。外部返回前失联时记录 uncertain 并核实，下游不支持幂等时不得承诺 exactly-once；取消也不能撤销已经发生的外部动作。

## 10. 审批卡、决策与恢复

审批唯一来源是平台现有审批策略与持久审批行。Gateway 在执行前发现需要审批，保存 canonical arguments/schema/action/task/goal/plan、主体、origin、policy revision 与过期条件；通过平台审批/控制事务将 WorkTurn 置 waiting_user、递增 fence、撤销旧 permit、提交停止旧 execution 的 outbox 后才返回 approval_required，不能在返回后留下可继续写的窗口。Agim 只暂停，不声称已执行、不换工具绕过；等待不保持可写租约。

公开 tool 审批卡示例（由平台投影；新增 UI 控件字段也是拟新增）：

```json
{
  "type": "tool_approval", "approval_id": 77, "run_id": 901,
  "tool": "send_im_message", "title": "发送 IM 消息", "category": "account_write",
  "category_label": "账号写 / 外发", "origin": "message", "origin_label": "对话",
  "external_trigger": false, "reason": "本次调用需要用户确认",
  "fields": [{"key":"channel","label":"渠道","value":"feishu"}],
  "status": "pending", "result_preview": "",
  "created_at": "2026-11-14T06:00:00.000Z", "decided_at": null,
  "controls": {
    "approve": {"method":"POST","path":"/api/v1/bots/23/tool-approvals/77/approve","body":{"remember":false}},
    "reject": {"method":"POST","path":"/api/v1/bots/23/tool-approvals/77/reject","body":{"remember":false}}
  }
}
```

现有 task_approval 卡仍沿现有专用审批路径，不与 tool_approval 混用。UI 不发送工具参数、nonce、grant、run owner；remember 默认 false，用户明确选择后才 true，且仅影响该 Bot 策略，不能放宽本轮根 capability。路径必须由平台生成/白名单校验，不能执行模型生成的任意 controls。

用户决策仍调用现有公开 approve/reject 语义：平台验 owner、pending、Run 未终结、目标/参数/策略未失效，CAS claim 决策，再由平台执行已存调用一次并保存结果；不让 Agim 重放批准动作。原执行 fence 已释放时，使用绑定审批 action 的平台专用执行凭据，重新获取/验证有效执行许可，不复活旧 token。参数/目标变化要求新审批；审批过期、拒绝或 uncertain 均可观察，但不能产生隐式重试。

全部待定审批结算后，平台置 queued，重新 claim 新 execution，将已保存工具 result 与拒绝事实作为完整协议 observations 交给 Agim，并校验 tool_call_id 与原 assistant 调用对应。恢复只消费结果，不再次执行工具。终态后审批自动失效；重按按钮返回既有决策，不能再执行或恢复 cancelled Run。

## 11. Model Proxy：逐次真实请求预留与计量

Agim 不持有 provider/BYOK 原文，model_binding_ref 仅是平台可解析的模型选择。所有模型 HTTP（主循环、压缩、摘要、评估、重试、子代理）只访问 Gateway Model Proxy；出网 ACL 禁止 Agim 直连 provider。自定义 provider stream hook 必须覆盖所有上述路径，不能只替换普通对话 URL；不能靠兼容 OpenAI 的 base_url 覆盖 Anthropic/Gemini 等不同协议路径。

ModelCall 请求 schema：`{model_step_id,model_call_id,permit_id,nonce,model_binding_ref,budget_phase,stage,task_binding,payload_ref,final_projection_ref,protocol,stream}`；task_binding 可 null，stream 必须 true。首期 protocol 仅 openai_chat（含当前生产 OpenAI compatible/DeepSeek）；openai_responses/anthropic_messages/gemini_generate 只作为后续候选，未在 capabilities 与 model policy 同时声明就拒绝。payload_ref 为 BlobRef，包含协议消息、工具 schema 与请求上限，但不能覆盖 provider origin/headers/credential。Gateway 校验 payload 与 permit 摘要、阶段和 model policy 后自行渲染真实请求。

final_projection_ref 为 BlobRef，research 调用必需，final 调用可与 payload_ref 相同；两种 blob 均为 `{session_id,session_revision,checkpoint_id,model_binding_ref,evidence_refs,request}` 包装，checkpoint_id 可 null，投影的 request 是展开成稿所需完整证据后的无工具候选请求。Agim 私有协议层生成并上传，Proxy 校验其与当前 session revision/checkpoint/model policy 及授权来源 blobs 的绑定，再按实际 request 字节、平台 tokenizer/保守模型规则核算输入与最大输出，不能相信 runtime 自报 token 数或 L1 裁剪正文。缺失、旧版本或不完整来源投影拒绝 research permit；新的完整投影高水位与研究拒绝在同一事务持久化，不能为生成投影另调模型。

首期 request 允许字段仅 `messages,tools,tool_choice,max_tokens,max_completion_tokens,temperature,top_p,reasoning_effort,stream,stream_options`，各可选性由 model policy 固定；max_tokens/max_completion_tokens 互斥，Proxy 强制 model 与 stream/usage 配置。messages 每项为 `{role,content,tool_calls?,tool_call_id?}`，role 为 system/developer/user/assistant/tool；content 为 string、null 或 text/image_blob 类型块，image_blob 必须用受权 BlobRef，不能直传任意 URL。assistant.tool_calls 每项为 `{id,type:"function",function:{name,arguments}}`（arguments 为 JSON 字符串），tool 消息必须有 tool_call_id；tools 每项为 `{type:"function",function:{name,description,parameters}}`，只能来自受权目录，parameters 是已冻结 JSON Schema。需要保留的 provider reasoning 使用私有扩展 `reasoning_content:string或null`，仅允许 assistant 且由 codec/model policy 明确开启，不进入 public。未知顶层/消息字段拒绝；final projection.request 必须省略 tools/tool_choice 且不能包含未配对协议组。

Agim/provider SDK 的隐藏 HTTP retry、首 token retry 和自动跨模型 fallback 必须关闭；重试策略由 Gateway 管理。每次真正上游 HTTP attempt（包括 429/5xx、连接失败、compaction、fallback）前，Gateway 生成唯一 `http_attempt_id` 和一次性 `attempt_nonce`，原子写 request reserve、累计 api_attempt/时间/token/cost 上限后才发请求；无余额立即失败。Gateway 按已登记 model_step_id 消费一次 step 额度，任何真实 HTTP 均消费 API attempt；两个计数都不能因断连、压缩或换执行重置。step/call ID 必须由 runtime 包装层稳定生成并持久化，Gateway 校验归属与摘要，不能让模型提供 ID 逃避新调用计数。

Model Proxy SSE envelope 必需 `{v,type,model_step_id,model_call_id,http_attempt_id,stream_seq,attempt_seq,ts,data}`，v=1，stream_seq 按 model_call 从 1 连续递增，attempt_seq 按真实 attempt 从 1 递增。type 为 model.started/model.delta/model.finished/model.failed：started.data 为 `{protocol,reservation_id}`；delta.data 为 `{protocol,wire_data}`（wire_data 是一条 provider SSE data 的 UTF-8 字符串，不含密钥和 HTTP 头）；finished/failed.data 均为 `{receipt}`，receipt 采用 ModelReceipt。协议块只在私有模型传输层解析；reasoning 不能转为 public 正文。

openai_chat 的 wire_data 为 `[DONE]` 或原始 chunk JSON 字符串；chunk 允许 `id,object,created,model,choices,usage,system_fingerprint`，choices 每项为 `index,delta,finish_reason`，delta 允许 `role,content,reasoning_content,tool_calls`；tool_calls 增量为 `index,id?,type?,function?:{name?,arguments?}`。usage 保留 prompt/completion/total 与缓存明细，Proxy 提取为账本而不交 Agim 自行收费；供应商额外 codec 字段需协商并冻结 schema，不以任意 object 放行。原始 reasoning_content 保留于私有会话协议供后续模型使用，不能成为 answer.delta/activity/public thinking。

Proxy 对外暴露第一条 delta 后禁止透明 retry/failover 拼接第二段答案；失败必须终止本逻辑流，runtime 丢弃未完成协议组，若策略允许再显式申请新 call。第一条 delta 前 Gateway 可有界重试，每个 attempt 仍独立预留/记账。重试同 model_call_id/nonce 与 Last-Event-ID=`model_call_id:stream_seq` 只重放持久化流/receipt，不新发 HTTP；模型流若超过保留窗口，返回 SNAPSHOT_REQUIRED，调用方核对 receipt/response_ref 重建完整结果，不能据 gap 再发供应商请求。新 provider attempt 只能由 Gateway 写新记录。

Model Proxy 的 SNAPSHOT_REQUIRED.details 为 `{model_call_id,replay_floor_seq,snapshot_through_seq,response_ref}`，response_ref 为 BlobRef 或 null；与 Harness 的 execution/snapshot_path 分支明确区分。只有已校验完整结果才有可恢复 response_ref，null 或未知 receipt 不能触发隐式 provider 重发。

```json
{
  "model_step_id": "step_901_3", "model_call_id": "model_901_5", "status": "succeeded",
  "attempts": [{
    "http_attempt_id":"http_901_6", "attempt_nonce_id":"an_901_6",
    "budget_phase":"research", "stage":"main",
    "status":"succeeded", "reservation_id":"reserve_901_6",
    "input_tokens":1200, "output_tokens":180, "cached_input_tokens":200,
    "usage_source":"provider", "settlement":"settled", "settlement_revision":1
  }],
  "response_ref":null, "error_code":null
}
```

ModelReceipt 顶层字段以示例为准；status 为 running/succeeded/failed/uncertain；response_ref 是 BlobRef 或 null（示例只展示结算，不指代可恢复结果），error_code 可 null；需要 snapshot 恢复时必须有已校验完整协议结果的 response_ref。attempts 每项字段以示例为准，attempt status 同上，usage_source 为 provider/estimate/unknown，settlement 为 reserved/settled/held，settlement_revision 为递增正整数；tokens 在 unknown 时为 null，不能记成 0 释放余额。provider 返回实际 usage 后去重结算；缺失/断连保守 held 并核实，平台关闭 Run 可保留冻结额。每 attempt 首次入账唯一键 `model-attempt:{http_attempt_id}`，可信更正按 `(http_attempt_id,settlement_revision)` 写唯一差额调整，不重复完整扣款；新 Run 禁用 Agim 与 legacy turn 级重复扣点，UI 按 run 聚合。Agim 的 turn 汇总 usage 仅诊断；晚到回执由专用 accounting reconciler 核实历史 attempt 并入账，其权限独立于失效业务 fence，但不能发布正文、验收任务或重新放行执行。

## 12. 子代理与 headless 实现约束

v1 子代理只能通过平台批准的 dispatch 能力申请，不能调用 Agim Bridge/A2A、任意本地 CLI、shell、内置发信/定时任务或自选 MCP 绕过 Gateway。平台发 child_id、独立 child execution/session 与缩小的 capability token，绑定 parent_run_id/parent_execution_id/root budget；child 不是新产品 Run。子代理默认只读、不可再派生、不可批审批/外发；层数、数量和并行限额均来自 limits_ref，未授权就拒绝。

具体入口为 Gateway 目录内的 `dispatch_child`（拟新增平台工具），仍走标准 tool-calls/permit；模型 arguments 严格为 `{task_id,objective,evidence_refs}`，外层 task_binding 决定任务切片，objective 不得扩大该任务。平台计算 capability 交集、冻结 child model policy/limits 与根预算引用，创建 child 执行绑定并由 ControlWorker 投递。私有 receipt.result 为 `{child_id,child_execution_id,child_session_id,root_budget_ref,parent_execution_id,task_slice_ref,depth,parallel_limit,capabilities_ref,model_policy_ref,limits_ref,status}`；refs 均平台签发，depth 为 1、parallel_limit 不超过根剩余并发；给模型仅 child_id/status，绝不返回 child token。child token 另有 parent_run_id/parent_execution_id/parent_fencing_token/child_id/root_budget_ref/task_slice_ref/depth claims，基础 run_id 仍为根 run；Gateway 同时校验父 fence/租约和独立 child binding，不把 child 冒充当前根执行。child result/evidence 关联 child_id、parent_execution_id 与 task_slice_ref，平台校验后父级才能消费。

child 的模型、工具请求仍逐次进根账本；子代理不能替父级验收任务、发布正文或业务终态。父 cancel/pause/steer/失租约先撤根 fence，所有 child 同时失权，再级联 AbortSignal；父级结束前纳入所有子结果或明确缺口，不把 child 的成功自述当证据。跨 child 的结果引用需平台验 owner/任务/计划再转父级。

Agim 仓库拟公开 `createHarnessRuntime({sessionStore,eventStore,modelTransport,toolTransport,clock})`，返回 `startExecution/getSnapshot/streamEvents/ackEvents/updateAuthorization/controlExecution/close`；具名参数、结果与本协议同 schema，单独导出版本与 capability manifest。入口可注入纯 Gateway transports，不能初始化 messenger、Web dashboard、job-board、heartbeat、reminder、默认本地工具或 provider credential resolver；同一公共入口用于单元测试与独立 Node 服务。平台 schema 落 `contracts/harness/v1/`，远程适配器落 `invstbot_api/harness/`，网关落 `invstbot_api/agent_gateway/`，均为拟新增模块。

`startExecution` 返回持久化接受凭据；AbortSignal 必须传递到模型、工具等待、压缩及子代理；close 有界排空并落完整 checkpoint/closed 事件，服务重启不把半截协议组标为可恢复。session root 路径由服务配置与 opaque session_id 映射，禁止用户输入拼路径。平台与 Agim 独立版本发布，以 protocol/capabilities 协商，升级必须覆盖迁移与回滚读旧日志。

## 13. 错误、幂等与验收门槛

错误统一 `{ "error": {"code":string,"message":string,"retryable":boolean,"request_id":string,"details":object} }`；message 只能是安全摘要；details 按 code schema 严格定义，默认 `{}`，不能带密钥、栈或原始 provider body。401 token 无效；403 范围/能力拒绝；404 不存在或跨 owner；409 冲突；410 不可恢复；422 schema；429 预算/并发；503 短暂不可用，必要时 Retry-After。

| code | HTTP / 重试要求 |
|---|---|
| `AUTH_INVALID / CAPABILITY_DENIED` | 401 / 403；不原样重试，平台重新授权 |
| `STALE_FENCE / LEASE_EXPIRED / PLAN_CONFLICT` | 409；details=`{current_fencing_token,plan_version}`，仅受权平台可见；旧执行停机，不能自换 fence |
| `IDEMPOTENCY_CONFLICT / SESSION_CONFLICT` | 409；同键异体/会话 CAS；重新读取权威状态，不自动重复 I/O |
| `CURSOR_AHEAD / SNAPSHOT_REQUIRED / EVENT_INTEGRITY` | 409；仅 SNAPSHOT_REQUIRED 采用第 7 节 details；完整性冲突隔离 |
| `CHECKPOINT_UNAVAILABLE / EXECUTION_CLOSED / RUN_TERMINAL` | 410；旧 execution 不可复活，终态 Run 不可续执行 |
| `SCHEMA_INVALID / PROTOCOL_UNSUPPORTED` | 422；修正调用或版本，不访问下游 |
| `BUDGET_EXHAUSTED / CONCURRENCY_LIMIT` | 429；前者不自动重试，后者在租约有效且限额允许时有界重试 |
| `UPSTREAM_UNAVAILABLE / RECEIPT_PENDING` | 503；先查 receipt，再以同键重放；不得推断动作未发生 |
| `AUTHORITY_UNAVAILABLE / RUN_NOT_EXECUTABLE` | 503 / 409；平台权威存储不可用时禁止新 I/O，暂停、终态或执行绑定失效不自动恢复 |

幂等键按服务主体 + 路由 + owner/run/execution 分区，创建另按 execution_id 唯一；工具动作再按 run/action_id 唯一。保存期限至少覆盖 Run 绝对有效期及账本核实期，状态为 uncertain 的副作用不得提前删去去重凭据。HTTP 超时不是失败证明；调用方重试前先读 execution/receipt。对晚到终态、usage、工具结果采用不可覆盖结算与审计路径。

上线契约测试必须覆盖：创建网络重试只启动一次；同键异体冲突；session CAS；事件重复/缺号/异摘要/ACK 后崩溃；snapshot gap 不重放正文；暂停/审批关闭与恢复同 run 新 execution；cancel 与 final 竞态；旧 fence 读写/模型/子代理全拒；模型 429/compaction/fallback 每 HTTP attempt 预留记账；未知 usage 保留冻结；审批重复点击/改参/终态后批准；副作用 uncertain 不重试；私有 reasoning 永不进入 public；Node 重启完整协议恢复。接口未通过这些测试不得切生产流量。
