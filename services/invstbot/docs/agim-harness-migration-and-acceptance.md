# Agim 独立执行服务：迁移与验收计划

状态：设计交付，尚未实施或完成生产验收。日期：2026-11-14。
平台源码基线：`4597a671ab46c9b0d31b1d57cda2f0cbdd38e2ce`。
Agim 参考源码：`.artifacts/references/agim-20261114`，提交 `763191d8`，`agim-cli@1.6.54`。
本文定义跨平台仓库与 Agim 仓库的工作包、灰度和验收证据；编号是工作顺序，不代表工期。
所有“新增”“改造”“迁移”均为待完成工作；本轮只提交文档，不运行生产迁移、真实计费测试或部署。
关联基线：[产品与实现说明](agim-harness-product-and-implementation-spec.md)、[服务与网关协议 v1](agim-harness-protocol-v1.md)、[可靠性与账务](agim-harness-reliability-and-billing.md)。

## 1. 源码事实与目标边界

| 已核实的源码事实 | 证据与迁移含义 |
|---|---|
| InvstBot 是独立部署入口，产品处理器仍主要在 MyFund 目录 | `services/invstbot/README.md`、`invstbot_api/asgi.py`；不能把目录名当作已完成服务拆分 |
| 当前部署要求一库一实例 | README 与 `services/invstbot/app/main.py` 的启动恢复、sweeper；不能直接扩 API 副本 |
| 产品控制层与循环已部分分离 | `agent_harness.py`、`mybot_turn_{controller,worker,executor,budget,store}.py`；需要保留其产品不变量 |
| 开源包与生产循环并存 | `agent_runtime.py` 与 `opensource/packages/invstbot-harness/src/invstbot_harness/loop.py`；契约 parity 测试不等于生产已使用同一实现 |
| 会话轨是产品派生状态 | `mybot_session.py` 保存用户×Bot transcript 与摘要；不能迁到 Agim 的用户默认 home 后当作唯一产品记录 |
| Agim 已有 Bridge 接口与运行记录 | `src/web/bridge-api.ts`、`src/core/bridge-run.ts`；当前入站路径是作业提交、查询、取消，不能等同正式持续会话服务 |
| Agim 已有本机工具 RPC | `src/core/llm/agim-rpc-server.ts` 的 UDS/token/allowlist；其本机信任模型及缺少每 token 成本预算，不能直接作为平台多租户网关 |
| Agim 已有 in-process agent 与多种工具 dispatcher | `src/plugins/agents/agim-agent/`、`src/core/llm/`；可复用执行内核，平台边界仍须新增 |
| Agim 默认状态基于进程环境和本机目录 | `src/core/agim-paths.ts` 的 `AGIM_HOME` / `AGIM_WORKSPACES`；必须按运行环境隔离，禁止多节点共享可写 home |

目标为四层：客户端 → 平台公开 API → 平台 ControlWorker → 内网 Agim headless worker。
工具与模型调用经过平台 Tool Gateway / Model Proxy；网关属于平台服务边界，不是客户端可绕过的第二套 API。
平台唯一持有账号、Bot、用户消息、计划和验收、授权、审批、预算、点数及 ledger、报告、库页、任务和微应用等产品状态。
Agim 只持有被授权的执行上下文、租约缓存、执行日志和可清理工作区；不可读写 product DB，不建立第二套账号或积分账本。
Agim 的 planner/TODO/原始 `completed` 仅为候选执行信息；平台校验计划项、证据、产物和副作用后决定用户可见终态。
模型真实 key（包括 BYOK）只在平台 Proxy 解密使用；Agim 获得短时、限 run、限模型的代理凭证。
产品 API、ControlWorker 与 Gateway 可使用同一后端 artifact 的不同进程角色；独立执行服务不要求再增加一个产品后端或第三套控制实现。
默认禁用 Agim 自带 IM/Web 管理入口、任意本地 MCP/后台任务/提醒/推送/模型直连及非授权 A2A；逐项适配后才进入平台能力清单。

## 2. 迁移必须保留的不变量

1. 先接通公开 API 和控制协议，再接执行循环；浏览器与手机不接 Agim，Agim 也不接产品数据库。
2. 每个 run 固定 `engine`、runtime 版本、契约版本、policy/工具/模型快照版本及会话 generation；执行中禁止换后端。
3. 一个产品 turn 的主模型、子任务、压缩、评估、fallback、重试和最终输出共用平台硬预算与唯一 ledger。
4. 真实出站前在持有 fence 的数据库事务里 reserve；执行完成按 attempt 对账，未知用量保留风险额度。
5. 计划验收和 final reserve 由平台控制；模型给出“全部完成”不能让 TODO 自动全勾或让部分报告变成成功。
6. 每次外部写有稳定 `action_id`、参数摘要、授权与审批版本、幂等键、状态和 receipt；不支持确认写结果的工具不能安全自动重放。
7. 事件以平台持久化序号恢复；重连只能重放展示，不能因重放再次执行模型或工具。
8. 停止、删除、权限撤销、预算耗尽的拒绝优先于延迟返回；旧 fence 的事件、模型请求与工具请求均不得被接纳。
9. 只读 PoC、聊天灰度、全链路生产迁移是不同交付物；W8 前不得宣称整条产品链路完成替换。

## 3. 跨两仓库模块迁移矩阵

路径均相对所属仓库；“拟新增”路径为模块边界建议，实施 PR 可调整命名，但不得改变责任归属。

| 责任 | 平台现有文件/模块 | 平台拟新增或改造 | Agim 仓库现有/拟新增 | 迁移决策 |
|---|---|---|---|---|
| 用户入口与事件展示 | `apps/mybot-web/src/{api.js,pages/Chat.jsx,lib/liveStream.js}`、`apps/invstbot-mobile/src/lib/{api.ts,runStream.ts}` | 版本化 API、恢复 cursor、排队/审批/停止视图 | 不向客户端暴露 Bridge/Web UI | 保留产品入口，替换适配边界 |
| 运行契约 | `app/agent_harness.py`、`opensource/packages/invstbot-contracts/` | 拟新增 `contracts/harness/v1/` 协议 schema 与生成校验 | 拟新增 `src/runtime-service/contracts/` | 统一 wire schema，避免手写两套漂移 |
| 控制与生命周期 | `mybot_turn_{controller,worker,store}.py`、`agent_lease.py`、`main.py` | 拟新增 `services/invstbot/invstbot_api/harness/`；装配独立 ControlWorker 进程角色 | 拟新增 `src/runtime-service/` 的 admission/heartbeat/cancel | 产品租约在平台，worker 是受控执行者 |
| 模型与循环 | `agent_runtime.py`、`app/llm.py`、`model_routing.py` | `invstbot_api/harness/` 客户端与 `invstbot_api/agent_gateway/` Model Proxy | `src/plugins/agents/agim-agent/`、`src/core/llm/`；新增 proxy provider | Agim 接执行，平台接模型路由、凭证和计量 |
| 会话与压缩 | `mybot_session.py`、`agent_runtime_context.py` | 会话 generation、checkpoint/摘要归属和双向映射 | `session.ts`、`agim-agent-session-lifecycle.ts`；新增隔离存储 adapter | 产品原文可恢复，runtime 状态可重建 |
| 计划与成果验收 | `mybot_turn_{plan,executor}.py`、`report_quality.py` | 候选计划/产物转换、证据校验和终态裁决 | TODO/plan/step-reflect 事件适配 | 平台保留最终裁决，禁止双 planner 无限套娃 |
| 工具与连接器 | `agent_tools*.py`、`connector_*`、`opensource/packages/invstbot-toolbus/` | 拟新增 `invstbot_api/agent_gateway/` 的 Tool Gateway、目录快照、许可与 receipt | `tool-bridge.ts`、dispatcher；新增 platform-only dispatcher | 保留业务工具实现，禁止绕路本地执行 |
| 审批与授权 | `invstbot_approvals*.py`、`connector_policy.py` | 持久等待/恢复、scope 和参数摘要绑定、撤销检查 | `policy-approval-gate.ts`；新增平台审批等待 adapter | 平台唯一审批源，Agim 本地 allow 不授予产品权限 |
| 预算、点数、BYOK | `mybot_turn_budget.py`、`points.py`、`user_llm*.py` | 事务 reserve/settle、全调用 attempt 对账、审计脱敏 | provider/usage 事件适配；禁存真实 key | 平台唯一 ledger，不能双扣或漏计 |
| 自动化与消息 | `automation_runner.py`、`scripts_runner.py`、`mybot_peer_message.py` | origin/policy 继承、触发幂等、通知 outbox | 新增 unattended/child capability adapter | 保留调度与通知产品语义，禁用第二 scheduler |
| 库页与微应用 | `analysis_artifacts.py`、`artifacts.py`、`micro_research_*.py` | 暂存、校验、发布、继续编辑上下文及沙箱 | 产物 manifest/upload adapter | 平台发布，Agim 只提交候选成果 |
| 运维与发布 | `services/invstbot/deploy.sh`、现有监控/测试 | worker 部署、指标、版本灰度、删除与清理 job | 拟新增 headless CLI/容器入口/健康检查 | 独立发布和回滚，不改写历史 run |
| 开源与自托管 | `opensource/packages/invstbot-{contracts,toolbus,harness}/`、`opensource/selfhost/` | parity 与兼容 adapter、迁移说明及后续弃用清单 | runtime 协议兼容测试 | 不因 SaaS 迁移悄悄移除自托管能力 |

表中 `app/` 前缀指 `services/invstbot/app/`，`invstbot_api/` 前缀指 `services/invstbot/invstbot_api/`；不得以搬目录代替授权、计量、恢复语义的迁移。
现有 Python 循环保留为 `legacy` engine；新适配以 `agim` engine 标识，两者共用平台入口、网关和结果验收。
旧循环及开源包的删改只在 W8 后另提 PR，须有引用清单、兼容说明和已迁能力证据。

## 4. 分期工作包与退出门

每个 W 包必须提交：两仓库相关 PR、协议/迁移变更、测试结果、未满足项、灰度开关、回退步骤和证据索引。
先完成前置门再启用依赖能力；可并行编写代码，但不得越过门限向真实用户开放。

| 工作包 | 可执行任务与责任方 | 退出验收 | 允许宣称的交付范围 |
|---|---|---|---|
| W0 生命周期与账本基线 | 平台：盘点入口/后台任务/sweeper；拆 API 与 ControlWorker 角色；按 engine/owner/lease/fence 恢复；完成持久账户预留、逐 attempt 计量、真实服务认证闭环与迁移开关 | API 重启不结束他人活跃 run；旧新 engine 不互扫；有效租约不可抢占；真实事务预算、900 秒含 90 秒收尾和认证拒绝测试通过 | 可安全开始集成，尚无 Agim 产品能力 |
| W1 私有协议与部署骨架 | 两方：锁定 run/session/event/tool/model/approval/checkpoint schema，生成校验；新增内网 headless worker、短时 capability、健康探针、版本握手；平台增加 engine adapter | 非法 token/版本/fence/scope/过期请求均拒绝；worker 无 DB/公网模型凭证；独立 home 和 egress 检查通过 | 隔离执行服务骨架 |
| W2 只读 PoC | 两方：经平台 Model Proxy 调用指定模型；经 Tool Gateway 接只读金融/搜索；映射候选回答与 usage；不接生产用户写操作 | 普通聊天无强制报告；不足/失败内部状态准确、公开表达正常；attempt、token、成本与代理记录对账；只读与越权负例通过 | 只读 PoC，不能称完成替换 |
| W3 持续会话与交互 | 平台：注入 transcript、失败请求、库页上下文；Agim：隔离 session/checkpoint/压缩；两方：SSE replay、排队、补充、停止、手机恢复、子任务关联 | AC-01～12 与会话隔离/恢复用例通过；同一 Bot 顺序、跨 Bot 并发受限；断网重连不产生新 turn | 持续聊天灰度 |
| W4 审批与外部写 | 平台：统一审批服务、write journal/receipt、工具副作用分类；Agim：等待/恢复与取消；全部业务工具建立权限/幂等/未知结果规则 | 需审批的业务写在批准前零副作用；拒绝/过期/撤销均不可写；重启和重放不重复写；未知写状态有核查路径 | 经批准的交互写操作 |
| W5 自动化与协作 | 平台：routine/定时/到价/webhook、peer、通知与 outbox 经新 adapter；Agim：unattended/child 约束与父级预算继承 | 触发去重、漏跑/补跑、授权到期、通知重复、停止树测试；聊天/自动化上下文与权限隔离通过 | 自动化及协作能力 |
| W6 产物与微应用 | 平台：报告/库页/附件/分享/微应用继续编辑、预览、发布、回滚；Agim：manifest、临时上传、沙箱构建、测试和修复循环 | report_partial 保持部分完成；产物所有权、移动端、安全沙箱、数据刷新、删除/分享撤销、微应用黄金用例通过 | 完整产品功能范围可进入预生产 |
| W7 故障、多节点与质量 | 两方：租约恢复、worker 滚动升级、粘性/重建会话、隔离 home、故障演练、盲评、负载与全成本对账 | 所有 AC 矩阵通过；未知副作用不重放；N/N-1 协议测试；负载与盲评达签署门限；无未处理高优先级缺陷 | 已验收的生产候选版本 |
| W8 生产灰度与交接 | 平台：按 Bot/策略扩大灰度，核查所有 origin、工具、产物和计费模式；两方：带观察期发布、回退演练、告警与值班交接 | 每批有真实证据和回退记录；全范围无遗留 legacy 依赖；产品/平台/Agim/安全/财务计量共同签署 | 才可宣称整条链路生产完成 |

W0 必须先于任何共库多实例：现有启动流程可清理所有 running automation/chat job，不能仅给 Agim 加 lease 就认为已隔离。
W0 的预算采用主说明书既定基线：active 总 900 秒已经包含 final 90 秒，常规最多 810 秒，绝不能叠加为 990 秒；执行恢复不重置额度。
持久账户 reservation、逐真实 attempt 的 Proxy 记账、动态 final reserve 与真实服务身份鉴权未闭环时，不进入 W2，即便只读调用已返回答案。
W1 不能用现有 Bridge 端点改名冒充新协议；可以复用其鉴权/幂等思想和代码片段，但要补正式会话、事件、审批、计量、恢复及版本语义。
W2 真实提供方测试只使用另行批准的账户、模型和预算；未批准时以 stub、回放与本地故障注入推进。
W4 之前禁止业务副作用写：memo/正式 Page 创建修改、通知发送、自动化任务、共享发布、第三方 connector 写及面向用户/第三方的附件上传，均由网关硬拒绝。
研究只读模式仍允许必要的内部持久化：平台保存用户消息、run/计划/验收提案、预算/事件；经专用能力写入本 run 私有 evidence/blob 暂存，Agim 写本分片私有协议/checkpoint。
这些内部写须绑定 owner/run/fence、摘要、大小/类型/期限与可清理范围，不能创建正式 Page、扩大可见性、发布/外发或调用任意存储路径；上传私有证据不等于开放通用上传工具。
W5/W6 是最终范围，不能在聊天切换后延期为无归属的“后续优化”。
W7 的通过结果不能替代 W8 的生产灰度证据；W8 未完成时须明确报告覆盖率和剩余范围。

### 4.1 工作包的具体产物与阻断条件

**W0：先消除部署耦合。**
列出启动清理、定期 sweep、优雅关闭、自动化补跑、chat job、WorkTurn、微应用恢复的全部调用点及作用记录范围。
API 角色受理并持久化产品请求、提供查询，不启动全表恢复；ControlWorker 取得带 fence 的恢复/调度租约后处理归属记录，不允许两个启动流程同时全表收口。
新增/改造 owner、engine、lease、fence 的索引与查询；覆盖“第二实例启动”“旧实例迟到退出”“租约有效时重启另一服务”三类回归。
交付事务数据库中的预算争用、余额预留守恒和 action 唯一性证据；上述任一项仍依赖全局进程锁就不退出 W0。
账户预算不能只放在 run 内 JSON；跨 run 争用同账户余额须原子预留并持久化；崩溃后未知费用保留冻结额，去重结算后才能释放。
服务认证使用真正的独立进程请求验证签名、audience、scope、run/fence、有效期与撤销；不能用测试注入身份或共享管理员 token 代替闭环。

**W1：交付可被拒绝的执行协议。**
提交 run admission/ack、session bind、event append/replay、tool/model request、approval wait/resume、cancel、checkpoint 和 terminal 的双端 schema 与 fixture。
每条消息包含关联 ID、契约版本和有效 fence；认证由服务身份与短时 capability 共同约束，跨 run 或扩大 scope 的请求须拒绝。
交付双服务启动手册、隔离网络策略、无 product DB 凭证的 worker 镜像与默认关闭的 Agim 非平台入口检查。
worker 不兼容时平台在 admission 前拒绝；不得先排入用户队列后才永久悬挂。

**W2：让只读 PoC 可核对。**
题集同时含普通问答、带来源金融查询、空结果、工具超时、无权限数据和上游异常；保存原始来源时间与结果摘要。
对每个 provider attempt 将 Proxy 记录、平台 reservation/settlement、worker usage 事件三方关联；不以 worker 自报用量直接改余额。
PoC 报告明确模型、provider、数据、功能边界、费用批准范围和未测项，不以一次成功答复替代回归结果。

**W3：交付完整的一次持续聊天。**
用户消息落库、queue admission、engine 固定和执行 outbox 建立可恢复边界；API 失败重发以提交幂等键返回同一产品 run。
持续 session 明确原始消息、摘要、尾部、压缩来源范围、generation、checkpoint 和已验收产物，摘要失败不覆盖上一可用版本。
补充消息、停止和审批优先级通过平台状态机决定；SSE cursor 与客户端本地气泡 ID 不能变成执行幂等身份。
交付主/子 run 关联、会话重建、用户失败请求接续和库页继续的端到端证据。

**W4：使每一次写可追责。**
逐工具完成副作用目录：只读、可幂等写、可查询 receipt 写、不可确认写；标明授权主体、审批策略、超时和重放处理。
审批不携带长期密钥；在实际外部 I/O 前重新验证 action 摘要、用户权限、run 状态、预算和 fence，批准不等于永久许可。
交付拒绝/撤销/过期/重启/ACK 丢失后的路径与核查界面；无法确认结果时显式挂起核查，不能转成自动重试。

**W5：替换所有后台触发路径。**
对 schedule、到价、webhook、peer、人工补跑分别列入控制入口清单，验证它们均经相同 admission、授权快照和预算服务。
通知是独立可审计 action/outbox；最终报告成功与通知发送成功分别记录，通知失败不触发整段研究及外部写重跑。
明确无人值守审批政策、等待期限和失败通知；禁止新建 Agim reminder/heartbeat 成为平台之外的第二调度源。

**W6：迁移用户可继续使用的成果。**
产物上传先进入限 run/大小/类型/过期时间的暂存区，验证内容摘要、所有权与 manifest 后由平台发布。
报告、库页、附件和微应用的原始版本及引用关系可追踪；停止、未验收、删除后迟到上传不得恢复为公开成果。
继续编辑沿用平台版本与权限，微应用执行网络、数据读取和发布权限均经平台沙箱及网关控制。

**W7：验证实际故障与容量边界。**
按状态边界记录故障注入点、恢复 owner、预期最终状态、预算差额、未知 action 及人工核查结果。
记录数据库、worker、Proxy、Tool Gateway、事件流各层瓶颈，压测未达到预签署门限时限制灰度容量并修复，不填写估计值冒充实测。
N/N-1 测试同时覆盖契约、数据库字段、策略快照、事件消费者和 checkpoint；只测健康接口不构成兼容证明。

**W8：交付可运营的替换结果。**
覆盖清单逐条标记实际 engine 与证据；未迁入口保留明确责任人和完成门，不从总范围中删除。
灰度按批保存开关、样本、成本、故障与用户结果；达到停扩条件即停止扩大，具体观察期由实际流量与签署门限确定。
完成新 admission 回退、active run 排空/撤销、未知写核查、N-1 读历史与财务对账演练后，再签署全链路完成。

## 5. 数据与灰度迁移步骤

1. 只做 additive schema：增加版本、engine、lease/fence、session 映射、事件/outbox、attempt 和 action 关联；保留旧字段、索引和历史记录。
2. 先运行只读审计，统计历史 run 状态、未决审批、预算预留、未知写和缺少版本字段的记录；异常单独列出，不伪造回填结果。
3. 对历史 run 标 `legacy`；active run 保持原 executor，queued run 在首次 admission 原子固定 engine 和各快照版本。
4. 产品 transcript、库页与报告不迁为 Agim 专有格式；旧 runtime session 映射按需创建。checkpoint 缺失时中断旧 execution，经动作对账后可用平台可验证事实建立新协议世代，不能拼造旧协议或声称完整恢复。
5. 平台会话绑定 `runtime_session_id` 与 generation；只允许单一有效写 owner；冲突、过期和删除后旧 generation 均拒绝。
6. 先在隔离数据库与独立 home 跑迁移/回退演练，再开内部 Bot 白名单；按 Bot/策略、origin、工具权限、BYOK/平台点数分组扩大。
7. 灰度开关只影响新 admission；active run 不切后端。影子执行仅允许脱敏只读请求，独立预算和标签，禁止影子外部写与重复用户通知。
8. 每批统计成功/部分/失败、权限拒绝、用户停止、审批等待、延迟、预算和账本差异；按预先签署门限暂停扩量或回退。
9. 回退时停止接收新的 Agim run，撤销或排空现有执行许可；未决写先核对 receipt，禁止把同一 action 自动交给 legacy 重做。
10. 恢复新 admission 使用 legacy；历史事件、ledger、审批和产物仍可读；只读查询保持新旧 schema 兼容，绝不 `DROP` 迁移表/字段或重置余额。
11. 需重试的用户请求创建显式关联的新 run，继承原 action/幂等证明；无法证明未写的动作维持 `unknown_side_effect` 并进入核查。
12. 待所有旧 run 排空、N-1 兼容观察与备份恢复演练完成，另行批准退役旧循环；不在首次上线同步删除回退能力。

## 6. 功能与不变量验收矩阵

以下 AC 都是待验证标准；“通过”必须链接用例、执行环境、版本、预期/实际和脱敏证据。
`unknown_data`、`report_partial`、`unknown_side_effect` 是语义标签，实施时须在统一 schema 明确映射，不能靠字符串包含判断。

| AC | 场景与操作 | 必须观察到的结果 | 门 |
|---|---|---|---|
| AC-01 | 发送问候、闲聊、简单事实问答 | 正常对话回答；不强制启动研究或生成报告/库页 | W2 |
| AC-02 | 模型/工具失败后继续追问上一请求 | 用户请求仍留在产品 transcript，并标未完成；不追加伪造成功回答 | W3 |
| AC-03 | 在库页点继续，长文只加载部分上下文 | 带所有权、page/version/reader/offset；需要细节时能读取原文，不只靠摘要猜测 | W3/W6 |
| AC-04 | 缺行情、空数据、过期证据或不支持标的 | 内部准确记录 `unknown_data`/失败/部分完成，不编造事实；公开正文不输出缺数据、接口、预算等内部诊断；尚未披露等业务事实可正常陈述 | W2 |
| AC-05 | 关键证据不足但可生成部分报告 | 产品为 `report_partial`/部分完成，内部保留未完成任务；公开仅表达可支持的研究结论与业务边界，不列缺数据/接口/预算内部诊断；不可映射 `success` | W6 |
| AC-06 | 模型给出 final 或把 TODO 全设 completed | 平台按计划项证据验收；未完成的 required 项保持未完成，不能批量自动打勾 | W3/W6 |
| AC-07 | 首次连接、断线、重复 event、乱序和 cursor 过期 | 事件序号去重；缺口重放或带 cursor 的完整快照；不丢终态，不重执行 | W3 |
| AC-08 | 手机后台、休眠、页面刷新、另一设备打开 | 同一持久 run/审批/排队/产物状态恢复；无第二次提交或重复气泡 | W3/W6 |
| AC-09 | 同 Bot 连发、多 Bot 并行、队列满/到期 | admission/顺序可解释，用户输入不丢失；并发和背压受平台限制，队列到期有明确终态 | W3 |
| AC-10 | 执行中补充指令，含附件或恶意工具结果 | 信任来源区分，补充关联正确 turn；引用数据不可提升为授权指令 | W3 |
| AC-11 | 停止排队、模型流、审批等待、子任务树 | 取消持久化并传播；停止后不再接新工具/模型，迟到结果不改为成功；已发外部写如实告知 | W3/W4 |
| AC-12 | 同一 session 并发继续、压缩或切模型 | generation/fence 排除旧 owner；原文与失败请求保留；不能重复注入 native 历史与平台全历史 | W3 |
| AC-13 | 金融数据、搜索、文档、业务工具经工具目录调用 | schema、数据来源、原文/分页和 provenance 保留；所有外部 I/O 经平台 gateway 计量与授权 | W2/W4 |
| AC-14 | 只读 run 尝试通知、memo、正式 Page、对外上传或子 agent 业务写 | 网关硬拒绝；更换别名、MCP、exec、A2A 不能绕过；必要的run私有计划/证据暂存只走专用受限能力，不授予业务副作用写 | W2/W4 |
| AC-15 | 跨账号/Bot/session 读取、猜 artifact ID、换 run token | 服务端完整归属校验；无数据、存在性、密钥或授权信息泄露 | W1/W3 |
| AC-16 | 审批批准、拒绝、过期、参数变化、权限撤销 | 决定与 action/参数摘要/actor/scope/version 绑定；改变参数重新审批；发写前再次核权 | W4 |
| AC-17 | 审批等待时关页/重启/跨设备接续 | 待审批记录持久；等待不占有效模型执行时间但受总过期限制；无本地默认 auto-allow | W4 |
| AC-18 | 平台点数、BYOK、无余额、key 撤销/失效 | 平台既有计费规则生效；同一 run 无双账本；BYOK 仍受平台配额/工具成本控制；key 不到 Agim/浏览器 | W2/W4 |
| AC-19 | 主模型/子任务/压缩/反思/评估/fallback 同时消耗 | 共用硬上限、attempt 和价格版本；失败与重试也计量；辅助调用不能花掉 final reserve | W2/W7 |
| AC-20 | 长上下文持续增大；并发请求争抢最后预算 | final input reserve 随完整待发送 request 上调；上调和准入在真实数据库同一 fenced 事务；研究请求被拒绝时仍持久保留增大后的 reserve；不得只测进程锁 | W0/W7 |
| AC-21 | 图片/schema/reasoning/工具结果使 request 超限 | 出站前按完整请求核算；拒绝或有损压缩显式记录；最终输出保留额度，硬上限不被放大 | W3/W7 |
| AC-22 | 流首 token 前重试、流中断后 fallback、provider 429/5xx | 每次实际 provider attempt 独立 reserve/settle；可见流不拼接重复回答；工具调用不因 stream retry 重做 | W2/W7 |
| AC-23 | worker 死在 reserve 后或上游返回前，usage 缺失 | attempt 标 unknown 并保留完整风险预留；不当成免费，不因重启恢复预算 | W0/W7 |
| AC-24 | 外部写成功后 ACK 丢失、超时、worker 重启 | 进入 `unknown_side_effect`，查 receipt/提供方幂等状态再裁决；不可自动重放外部写 | W4/W7 |
| AC-25 | 同 action 重投、旧 fence 回调、重复 approval/outbox | action 和幂等键唯一；旧 fence 拒绝；通知与写操作最多一次可确认生效或保持未知 | W4/W7 |
| AC-26 | 到价/定时/webhook 重复、错过、超时、账户撤权 | 单一平台调度；触发去重、补跑规则与通知去重保持；unattended 不擅自询问后默认批准 | W5 |
| AC-27 | peer/子 agent 继承权限，恶意要求跨 Bot 写或发信 | 父级预算与最大深度/并发继承，权限只收窄；peer 引用不可授予写权，无孤儿执行 | W5 |
| AC-28 | 报告/库页/附件/分享创建、修改、取消与撤销 | 暂存、校验后发布；所有权、来源、版本、撤销和授权正确；无失败 run 的伪成品 | W6 |
| AC-29 | 微应用生成、预览、继续编辑、发布、更新数据 | 沙箱、CSP/网络与路径限制生效；黄金用例、错误/空态、移动布局、刷新数据与版本回滚通过 | W6 |
| AC-30 | 多 API、ControlWorker、Agim 副本同时启动/滚动更新 | sweeper 不跨 owner 误杀；租约/fence 保证有效单写；每 worker/run 隔离 home，无共享可写 SQLite/session 目录 | W0/W7 |
| AC-31 | 会话粘性节点退出、checkpoint 损坏、旧摘要缺失 | 验证/对账后用可信事实创建新协议世代或明确失败；不拼造旧tool协议，不串 session/换 engine/提权；未知写先核查 | W3/W7 |
| AC-32 | 删除 Bot/账号、撤销连接器、取消分享时仍在运行 | 撤销 capability，阻断迟到请求/上传；删除或按保留规则清理 transcript/checkpoint/home/临时产物；审计与财务保留脱敏 | W6/W7 |
| AC-33 | N 平台对 N-1 worker；N-1 平台回退读取 N 数据 | 能力握手与兼容范围明确；不支持特性拒绝 admission；历史可读、active 版本固定、不降级执行未知写 | W7/W8 |
| AC-34 | 连接器/模型响应中含 prompt injection、恶意 HTML/路径 | 不提升权限；网关 egress/工具目录/上传约束有效；用户页无脚本注入和路径穿越 | W4/W6 |
| AC-35 | 超载、慢消费者、大事件、网络分区 | 背压和公平配额有效；持久状态可恢复；超时有终态，停止可用；不靠无界内存队列维持表面成功 | W7 |
| AC-36 | legacy↔Agim 灰度及回退 | 只影响新 admission；同一 action 不跨 engine 重写；账本、审批、报告和历史连续 | W8 |
| AC-37 | 无/伪造服务身份、错 audience、过期 token、撤销权限、重放旧 fence | 真实服务间 HTTP 调用全部硬拒绝；测试身份注入和管理员权限不能代替正式鉴权闭环 | W0/W1 |
| AC-38 | 失败后“继续分析”，而资料库最新 Page 为另一主题 | 从本会话最近明确用户问题续接；历史库页主题不能覆盖本轮对象 | W3 |
| AC-39 | 普通执行、final、审批等待、断点恢复的计时边界 | 900 秒活跃总额含 90 秒收尾；非 final 最多 810 秒；等待暂停 active 但不越绝对期限；恢复不重置 | W0/W7 |
| AC-40 | 暂停、恢复、改目标及关闭旧 execution | 平台先撤销旧 fence；同 run/session 创建新 execution 后继续；不复活旧 AbortSignal、不重复工具，不发布旧候选正文 | W3/W7 |
| AC-41 | SDK 隐藏 retry、compaction 直连、流断开重复提交 model_call | Agim 隐藏重试关闭，所有实际请求由 Proxy 分配独立 attempt；同调用重放只取既有流/receipt，不再请求 provider | W1/W7 |
| AC-42 | headless 服务访问旧 WebSocket/IM/admin/Bridge 与读取个人配置 | 非平台入口不启动；没有旧 role 绕行、个人 home/key 读取及公网模型直连；跨服务负例真实请求验证 | W1/W7 |
| AC-43 | 流中含 reasoning/thinking/scratchpad/原始工具输出 | 只进入受控私有模型协议；公开 SSE 和正文不透出内部推理、提示词、原始参数/结果及 checkpoint | W3/W6 |
| AC-44 | 查询空持仓、自选、跨用户持仓与当前行情 | 空持仓为正常结果；自选不冒充持仓，持仓归属不变；来源时间/单位明确，过期查询回执不可冒充实时 | W2/W4 |
| AC-45 | 运行中直接回车，与明确“补充当前任务”分别操作 | 回车创建并排队新 run；补充绑定当前 run/goal/plan；两条路径幂等且不互相吞并用户原文 | W3 |
| AC-46 | final 正文为空、正文误写入计划 reason、无 report 任务 | reason 不当公开回答；仅一次持久计数、无工具且有预算的正文补产，仍空则有界失败；普通答复不套报告边界 | W3/W6 |
| AC-47 | 用户查看执行中详情与完整/部分成果 | 沿用简洁消息区、运行头像及详情弹窗/真实审批卡；进度不冒充已落盘正文，内部诊断和推理不入公开投影 | W3/W6 |
| AC-48 | 已有微应用修改与首次生成分别请求 | 首次完成必要需求补充；修改先诊断、提方案，再改绑定应用/代码版本，保留提示及修改历史，不另建替代应用 | W6 |
| AC-49 | 两用户不同模型/key 并行；运行中更改模型配置 | 每 run 使用不可变模型解析，设置从下一回合生效；不修改全局key/角色registry；不兼容模型用可信事实新建协议世代 | W3/W7 |
| AC-50 | 单独构建发布客户端、API与Agim，前端dist缺失/provider不可用 | 各发布物可独立构建/回退；API健康不依赖前端dist或研究模型成功；合同兼容验证独立进行 | W1/W7 |
| AC-51 | 只读研究保存计划与证据，尝试将私有blob发布或换owner/run | 计划提案仍经平台验收；限run私有暂存可持久恢复；发布/外发、跨归属和任意路径硬拒绝 | W2/W6 |

### 6.1 主说明书与验收对应

| 主说明书范围 | 主要 AC | 工作包 |
|---|---|---|
| §4/§6 普通聊天、失败追问、报告与一份计划 | 01～06、38、44、46～47 | W2/W3/W6 |
| §5/§7 身份、模型三层ID、控制与端到端链路 | 07～12、15、37、40～41、45、49 | W0～W3/W7 |
| §8 工具、研究只读、审批与业务写 | 13～17、24～25、34、44、51 | W2/W4/W6/W7 |
| §8/§14 自动化、微应用与独立发布 | 26～29、32、48、50 | W1/W5/W6/W7 |
| §9/§10 上下文、模型、预算、BYOK与单一账本 | 12、18～23、39、41、49 | W0～W3/W7 |
| §11～§14 存储、事件、恢复、多节点、回滚与版本 | 07～08、24～25、30～36、40、42～43、50 | W0/W3/W6～W8 |

阶段表中的 AC 范围仅为摘要，退出须覆盖本矩阵标记该阶段的全部项目及其前置能力；同一项在早期验证最小闭环，在后期验证完整故障/规模条件。

## 7. 验证层级与证据

| 层级 | 环境与方式 | 覆盖和产物 |
|---|---|---|
| 离线确定性 | stub provider、工具回放、受控时钟、隔离 SQLite 与真实事务数据库 | schema/状态机/事件去重/授权矩阵/预算边界；SQLite 不能代替生产数据库事务争用测试 |
| 本地双服务集成 | 平台与 headless Agim 独立进程、假工具服务、独立 home、受限网络 | contract/鉴权/取消/审批/恢复/上传/版本；抓取脱敏调用序列和持久状态 |
| 真实提供方 | 经批准的测试账户、模型清单、第三方写沙箱、单轮及总预算上限 | 真实 stream/usage/BYOK/模型工具协议/业务数据；上限到达停止，结果逐项对账 |
| 故障演练 | 在 admission/reserve/provider/工具发写/receipt/settle/event/outbox 各边界杀进程、丢 ACK、断网、重复包 | 验证未知用量/副作用、重启、跨实例恢复与回退；列出人工核查步骤和未决余额 |
| 浏览器与手机 | 产品桌面与手机布局、断线/切页/后台/恢复、可访问性操作 | 审批、排队、停止、报告、库页、附件、微应用全流程；保存截图/录屏及 run 关联 |
| 性能与负载 | 代表性聊天/长研究/审批等待/自动化/产物混合；新旧相同数据与模型配置 | 吞吐、队列等待、首事件/首 token/总时延分位、停止响应、CPU/内存/DB/代理饱和与成本 |

所有性能阈值须在测试前按当前基线和产品目标签署；本文不预填吞吐、P95、天数、token、金额或“已通过”结论。
实际性能报告必须包含数据量、并发、模型/provider、缓存、限流、预算、硬件、版本、样本量、错误率与原始指标链接。
每次测试分离系统失败、模型失败、拒绝授权、用户停止、提供方限流和可接受部分完成，禁止从分母删除失败样本。
每项 AC 的证据字段至少包含：case_id、需求/阶段、平台/Agim SHA、配置和 policy 版本、数据快照、run/trace ID、预期、实际、状态、复核人。
日志和截图脱敏，不保存真实 key、短时 token、完整敏感工具参数；需要重现时使用受控访问的证据摘要。
未跑、跳过、无法使用真实 provider 的用例明确标注；mock 通过不能写成真实兼容或生产验收通过。

## 8. 新旧质量与全成本对照

质量对照固定同一模型、provider、版本、温度/推理配置、题目、输入数据和数据时间；预热/缓存及重试规则分别记录。
旧循环与 Agim 输出去除 engine 标记并随机排序；由不了解分组的评审按同一 rubric 独立评分，分歧留记录并复核。
题集覆盖普通聊天、金融事实、跨来源研究、数据不足、长会话、失败接续、审批写、自动化、产物和微应用；禁止只选展示样例。
评分至少包括事实与引用、数据时效、需求覆盖、未完成项诚实性、权限边界、可执行性、交互体验和成果可用性；硬安全失败独立阻断发布。
在测试前约定样本量与不劣化/改进门限，保留逐题结果；不能用不同模型的胜率证明循环更强，也不能用单题表现推断总体提升。
全成本必须累计规划、主执行、子 agent、压缩、反思、评估、retry/fallback、最终输出、失败/取消/未知 attempt、外部工具/搜索/存储/运行资源。
分别报告用户点数/平台定价、BYOK 上游实际成本、工具成本与基础设施成本；未知 usage 单列风险包络，后续 receipt 对账，不擅自按零计。
同时比较成功交付率、每成功任务总成本和延迟分布；影子调用与评测费用单列，不混入正常用户账单。

## 9. 发布签署与完成定义

每阶段报告结论仅能为：通过、失败、未执行、带明确范围的部分通过；不得将“已实现接口”写成“端到端验收通过”。
W8 签署包必须包括：全部 AC 证据索引、功能入口×origin×工具×计费模式覆盖表、跨仓库版本清单、数据库兼容矩阵、负载和盲评报告。
同时附上：未知副作用/未知计费待办、灰度与回退记录、告警/仪表盘、清理与删除演练、值班及故障处理说明、已知限制和责任人。
出现越权、重复外部写、账本不守恒、串会话、旧 fence 生效或误杀健康 run 时，立即停止该范围扩量并按证据回退新 admission。
只有 W0～W8 及完整范围均签署，才能称“Agim 已替换生产执行循环”；剩余入口仍走旧循环时，应写明混合执行及未迁范围。
删除旧实现、调整开源包和进一步放开 Agim 原生能力属于后续独立变更，必须继续满足同一责任边界与验收矩阵。
