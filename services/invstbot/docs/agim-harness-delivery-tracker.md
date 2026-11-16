# Agim 独立执行服务：开发优先级与进度

更新：2026-11-16。实现基线见[产品说明书](agim-harness-product-and-implementation-spec.md)，验收门见[W0–W8 迁移计划](agim-harness-migration-and-acceptance.md)，独立进程配置见[部署说明](agim-harness-deployment.md)。首批范围见[验收记录](agim-harness-validation-20261115.md)，子代理协作见[W5 验收记录](agim-harness-w5-validation-20261115.md)，原生微投研见[W6 验收记录](agim-harness-w6-validation-20261115.md)，保留、故障和本地容量见[W7 验收记录](agim-harness-w7-validation-20261116.md)。

优先级按故障影响和前置依赖排列。可以并行准备合同及隔离测试，真实能力开放必须依次通过前置门；本表不把“模块已实现”当作整个阶段上线完成。

| 顺序 | 优先级／工作包 | 交付要求 | 当前状态 |
| --- | --- | --- | --- |
| 1 | P0／W0 执行归属与生命周期 | 运行前固定引擎、版本和账务 owner；legacy 不领取、不恢复、不收口远端执行；API 与消费者角色分离 | 已实现 combined/api/control/gateway 分立、持久服务命令、执行 pin 与恢复隔离；SQLite、MariaDB 和角色回归通过 |
| 2 | P0／W0 预算、余额与账务 | 持久预留、完整 final 保护、真实 attempt 去重结算、未知及迟到费用核对；不再整轮重复扣费 | 已实现逐 attempt ledger、价格冻结、未知占额、迟到修正及 final hold；真实数据库争用与守恒回归通过 |
| 3 | P0／W0–W1 服务身份 | mTLS、独立服务 JWT、execution capability、实时 fence／归属／期限校验；真实服务配置拒绝缺项 | 已接独立 Gateway 与 Agim listener；真实跨进程 TLS、错证书、错 subject/scope、撤权拒绝测试通过 |
| 4 | P1／W1 正式合同与 headless 装配 | 单一 Schema 真源、双端适配与兼容测试；Agim 独立构建、配置、数据卷和服务入口 | 已实现双端同源 Schema、独立 Node 构建、原生 Pi AgentHarness／JSONL 装配、版本握手与配置；合同和原生运行回归通过 |
| 5 | P1／W2 只读端到端 | 产品 API → ControlWorker → Agim → 模型代理／只读工具 → 候选验收；每次调用可对账 | 真实 Node + HTTPS Gateway + 产品 API 的合成提供方联调已通过：渐进发现/加载→真实时钟工具→成稿→点数扣减、澄清持久等待、流中停止及未知费用保留。真实金融数据/付费模型质量门仍未执行 |
| 6 | P1／W3 持续会话与控制 | 原生协议、历史与资料库衔接、排队、停止、暂停、恢复、事件重放及手机接续 | 已实现 generation／seed、原生 L1/L2、渐进工具 schema、持久 outbox/inbox、事件/快照恢复、终态 ACK、公共 SQL 流、停止与独立续租；系统联调仍在进行 |
| 7 | P1／W4 审批与业务写入 | 平台审批、幂等动作、未知副作用核查；未批准零写入 | 已接平台原授权/审批 handler、持久 receipt、unknown 不重派、澄清事务交付及审批恢复；业务场景整体门尚未签署 |
| 8 | P2／W5 自动化与协作 | 单一调度源、持久触发、父子权限与根预算、通知去重 | 已实现独立只读 child 执行域、切片派发、并行/join/私有验收、共享根预算、级联撤权及持久恢复；真实独立进程联调与 SQL 回归通过。生产调度/通知矩阵、真实模型质量及容量门仍需执行 |
| 9 | P2／W6 产物与微应用 | 报告、库页、分享、附件、既有应用微调、沙箱测试与发布 | 已实现原生微投研首次需求、原代码诊断/增量修改、SQL 两文件工作区、真实浏览器验收/有限修复、全模型 Proxy 计量及平台候选封存；版本、发布/分享/撤销/回滚跨进程联调通过。W7 已补永久退休和安全原始正文回收；真实模型/数据质量仍需生产门 |
| 10 | P0 发布门／W7–W8 | 故障、多节点、N/N-1、质量与全成本验收，生产灰度／回退／交接 | 已完成本地真实进程故障、双 API/SSE 幂等负载、Native N/N-1 定向兼容、原始数据回收及只读诊断；目标环境分布式 MySQL、真实模型/数据/成本、持续运行与生产切换尚未签署 |

## 第一开发包的范围

执行归属使用平台 `invstbot_harness_run` 固定 run 的 backend、runtime、protocol 与 billing owner，`invstbot_harness_binding` 保存每次 execution 的身份、fence、session、租约及能力引用。保留现有 `executor_version` 的控制语义；缺少迁移不能接收 Agim run，未知 backend 不能交给 legacy 执行。

模型账务复用当前产品余额、点数单价与 WorkTurn 根预算；新表保存 attempt、供应商回执修正和最终成稿的账户占额。真实发送前原子准入，取消不能清零已发请求的风险；run 账单只是明细聚合，旧整轮收费对新账务 owner 跳过。

鉴权模块不读取个人配置、不内置密钥或访问生产库。有效签名仍须匹配当前 SQL 中的用户、Bot、run、execution、计划、fence 和租约；执行绑定的 accepted 镜像不能覆盖已暂停或取消的产品状态。数据库不可用时拒绝新调用。

## 角色拆分与启用门

已经为以下入口增加持久 admission／outbox 与明确消费者，API 不执行模型与工具：

- MyBot 新消息、唤醒、peer 和审批恢复：API 保存请求／决定，消费者执行，避免 API 本地直接 dispatch。
- 自动化手动执行、routine webhook、定时与到价：持久化触发上下文、幂等 ID 和补跑规则。
- 微应用 generate／resume：持久化恢复意图，消费者能领取 queued 编码任务。
- 旧聊天 job：序列化原有进程内任务和授权产物，或在新部署 profile 明确不开放该入口。
- 启动恢复、通知中断处理、history summary、memory、skill review、IM 和 scheduler：按角色及 owner／lease 运行，API 启停不收口其他进程的活动任务。

旧部署默认保持 combined；新 profile 必须显式迁移、配置独立签名/TLS、通过健康检查后启用。新 Agim Bot 白名单默认空；已有 run 的引擎、版本和账务 owner 不会因开关改变。迁移脚本、真实模型测试及生产灰度均需另有执行记录，未运行不能记为已验收。

## 当前验证口径

同源合同、SQLite 真实事务、隔离 MariaDB、多进程 mTLS、原生 Node AgentHarness、JSONL 重开、L1/L2、渐进 schema、审批 receipt 和附件测试已经覆盖各自组件。三种跨服务场景均启动实际独立 Node 服务与 HTTPS Gateway；模型供应商响应是合成数据，平台 handler、计划验收和点数账务是真实实现。未使用生产数据库或真实付费模型，未执行生产迁移、生产部署或推送 main。生产质量门不能以本机合成提供方通过数量替代。

## 本批 W5 子代理协作

已实现以下共同边界，没有复用根绑定伪装子任务：

1. 新建独立 child 权威绑定，记录 parent execution/fence、切片任务版本、缩小后的权限、模型、租约、结果和回执；child 不新建产品 Run。
2. 平台和 Node 都检查父子双层身份、fence 与租约；独立 child session/CAS，禁止递归、外发、审批、根计划变更和公开输出。
3. 所有 child attempt/tool/并发在同一根预算与点数事务中准入；child 不能占有或抬高根 final reserve。父级 finalizing 必须先 join 或终止 child，并保留 unknown 占额。
4. 子任务独立 outbox/monitor/候选回收；仅经平台切片验收后的结果与 provenance 可授权给父级。`closed` 不是已验收结论，不能调用根 finalizer。
5. 增加父停止的真实双 child 进程联调，及暂停/失租约/换计划、并发争用、重启与旧 fence、未验收结果不可推进根任务的组件/数据库用例。Node SIGKILL 测试证明不自动重发未知模型请求；不将组件矩阵声称为全部生产矩阵已签署。

新 run 默认最大深度 1、全程 4 个、同时 2 个 child；可通过独立配置关闭新 admission，已有 frozen limits 不变，Control 仍恢复/撤销旧 child。子代理只产生私有报告和来源引用，根代理必须自行整理 findings、提交验收并交付用户正文。默认预算、显式新迁移及双端版本 pin 见部署说明。

## 本批 W6 与剩余发布门

W6 微应用沿用已有平台版本/编辑/发布语义，原生编码已独立接入。灰度用户的 `micro_app_card(create/edit)` 及生成 API 进入原生持久 admission；其余旧部署保持原入口。已 pin 的原生任务绝不执行旧 `generate_app`。首次需求补全、编码、上下文整理、视觉辅助统一走 Native/Proxy，同一根预算与 attempt 账本计量；不再通过旧嵌套 Python 模型路径。单独用户灰度、两份显式迁移及取消/恢复说明见部署文档。

W7 已交付默认关闭的保留策略、平台/Native 永久退休证明、原始 Gateway/micro 正文分批回收和同 Bot 新 generation，保留产品正文/版本及账务/幂等审计。还补了进程中断后的未知 I/O 暂停保护、有界协议读取、数据库就绪探针和只读诊断。真实两个 API、16 路 SSE、本地 Control/Gateway/Native 故障和退休闭环已验证；N/N-1 按方向和未迁移旧池回退验证，不支持清理后的 v3 存储原地换回原始 N-1。

W7/W8 仍未签署：真实金融数据及付费模型质量、全成本、目标环境 MySQL 分布式负载与 SLO、完整 scheduler/IM/通知矩阵、持续运行、备份保留、生产灰度和运维交接。未知和可恢复任务的账务、幂等、检查点仍受保护；generic artifact/snapshot 不随本批原始正文 GC 删除。上述门槛不能以本机合成供应商和单机测试通过数量替代。
