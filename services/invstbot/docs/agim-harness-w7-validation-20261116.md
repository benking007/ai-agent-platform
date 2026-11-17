# W7 故障、保留与本地容量验收

日期：2026-11-16（Asia/Shanghai）。基线为平台 `728c644`、Agim `c81dcf2`。本批完成可重复的隔离故障验收、安全保留机制和本地负载测量；生产质量、真实模型成本、分布式 MySQL 压测、持续运行和切流仍须单独验收，不能把以下通过结果当作生产签署。

最终平台统一相关回归：**1872 passed、247 subtests passed、1 skipped、1 deselected、0 failed**，耗时 311.20 秒，包含全部 InvstBot 测试、真实进程/SQLite/隔离 MariaDB/Chromium、账务、研究、关闭流程及原删除功能。唯一 skipped 的旧微投研 MySQL 用例随后在其专用新建无 TCP 实例补跑 **1 passed**，合计 1873 个不同平台测试通过。唯一 deselected 是 W6 已在未改基线复现的旧 `dispatch_to_expert` 测试失败，继续单独保留，不算作通过；另有既有 Starlette/httpx 弃用警告。

## 安全保留

清理默认关闭。显式启用后，Control 按 TTL、root 数、对象数、调用数及字节三重预算分批处理，不在模型、API 请求或事件循环上执行同步大查询。

退休前同时检查产品终态及年龄、全部 Native root/child 关闭且终态事件已确认、没有待投递控制、审批、未知/发送中的模型或工具、没有 final 资金占额、没有可恢复或活动跨会话引用。一个条件不满足就保留，不以过期或用户删除代替结算证明。

平台先原子标记 session generation 永久退役，后续用户请求只能建立新 generation。通过已有 service-only controls 发送 `retire_session`，携带精确 session revision/checkpoint CAS 和固定幂等 control ID；双方均核对身份、fence、计划及 ACK。Native 持久确认后，平台才能收回对应原始正文。响应丢失重发同一控制，不改 CAS、不复活旧 generation。

平台有界清理原始 model payload、tool result、call 参数/context/stream，以及不再使用的 micro workspace/action 大副本；保留对象 owner/hash/原字节数、幂等键、状态、用量、账本及产品正文/版本。generic artifact、snapshot 和仍被授权的材料继续保留。已回收对象明确 `410 OBJECT_RETIRED`，不伪造空数据或重新执行旧动作。跨 run 显式授权仍支持，grant 与 GC 用对象锁串行：新 grant 先提交则保护原文，GC 先退休则拒绝新授权。

Native 在退休证明下有界清理事件正文、报告、JSONL 和旧 checkpoint，保留执行身份、摘要、fence、终态和 ACK 审计；只级联唯一归属于该 generation、已关闭且全 ACK 的只读 child。活跃、共享或关系不明的 session 留存。退休后 snapshot/events/admit 返回 `410 SESSION_RETIRED`，ACK 和相同退休控制仍可幂等重试。SQLite 页和备份不会因逻辑删除立即缩小；离线维护与备份保留仍由运维策略处理。

新增显式第九份迁移 `20261116_agim_retention.sql`，含三张保留/游标/退休证明表和必要索引；共九份增量迁移、30 张 Harness 新表。服务启动不执行 DDL。关闭新清理不会撤销已经提交的永久退休事实。

## 故障中修复的问题

- 完整 checkpoint 不代表模型请求未发送。普通对话也新增根级未知 I/O 检查：中断、挂起或失败且无可验收候选时，存在发送中/未知模型或不确定工具就暂停同一 run，禁止自动重发。显式恢复保留账务占额；微应用同样覆盖 `uncertain` 工具。
- 非 SSE HTTP JSON、snapshot 和 SSE 错误正文改为流式有界读取。协议损坏按明确错误隔离，不能无限缓冲或反复当临时故障重连。
- 子任务心跳在数据库故障导致撤权落库失败时，仍会取消安静的 SSE monitor，避免永久占用监督槽；不伪造成功撤权或重放 I/O。
- 每次新 create、重连 monitor 和退休资格检查刷新实际 runtime/build 握手，防止长期缓存把同地址升级后的新二进制当成旧 pin。
- 保留任务独立后台运行，慢退休 RPC 不阻塞活动任务派发；受保护 root 和旧目录扫描采用游标轮转，避免后段永久饥饿。
- 平台候选先查 ID/长度、符合字节预算后单行加载；Native 文件引用查询增加路径/检查点索引，避免清理时反复解析全表的大 snapshot。保留记录和会话代次使用路由压缩，连续多次退休不会耗尽固定跳转深度。
- 硬删 Bot 前在同一删除事务释放已终结的 final 保留及确证未发送的 attempt。发送中、未知工具/模型、活动 Native/child 或待确认 ACK 时暂不硬删，保留迟到结算主体；释放/文件移动/删除任一步失败整体回滚，不能重置账户或动其它 Bot 的占额。

## 健康与诊断

`/api/health` 保留进程存活语义。新增 `/api/health/ready` 使用单个后台线程探测、短数据库超时和有期限缓存；请求只读缓存，不按健康请求数量创建数据库连接。数据库不可用或样本过期返回 503，恢复后回到 200，不暴露数据库错误、地址或密码。API 部署脚本改查此就绪入口；Gateway 和 Control 继续使用各自的内部健康/owner 检查。

只读诊断命令：

```bash
PYTHONPATH=services/invstbot:services/invstbot \
  <venv>/bin/python -m invstbot_api.harness.diagnostics --limit 25
```

输出租约、待投递、未知费用、保留队列、样本账户守恒和数据库 metadata 容量，不读取正文或密钥。所有统计标明样本、截断和下界，不把未抽中的记录算作正常。exit 0 为本次可读样本未发现异常，1 为样本警告/未安装，2 为配置或数据库不可读；不是全库财务审计，也不会退款或修复账户。

## 真实本地进程矩阵

`test_harness_qualification_process.py` 启动两个真实产品 API、一个 Harness Control、独立 HTTPS/mTLS Gateway 和独立 Node Native。模型响应和用量是合成 fixture；HTTP、原生 Pi、数据库、工具、身份、账务和进程中断均为真实实现。Control lab 只运行 Harness 与单 owner 锁，不启动完整 scheduler/IM 生产 profile。

| 场景 | 实际结果 |
| --- | --- |
| SIGKILL API / Control，再启动 | 同一 Native 执行保留，没有第二个供应商请求；显式停止后未知费用继续占额 |
| SIGKILL Gateway / Native，再启动 | 每个场景只发送一次供应商请求；同一 run 暂停，未知费用保留，不自动创建第二个 execution |
| 双 API 并发幂等提交 | 16 次 HTTP 提交仅建立 8 个用户任务；32 个结算 attempt、8 次真实时钟工具，无重复扣费 |
| 16 路 SSE 与并发分析 | 活跃根上限实测为 2；全部消息流完成，公开流不含 reasoning 内容，成功后 reserved 为 0 |
| 数据库无法打开 | 就绪返回 503，存活接口继续 200；恢复数据库后就绪恢复 200；20 组探针请求从缓存快速返回 |
| 真实退休 → SQL GC → 新用户回合 | Native 旧读取返回 410；清理 13 个原始对象、5 条调用大正文，保留原答案和账单；同 Bot 新 generation 成功 |

2026-11-16 本机最终构建的一次完整可执行命令验收 **7 项通过**，耗时 48.265 秒。机器为 Darwin arm64、10 核，Python 3.14.3、Node 24.14.0。API 存活探针 372 个样本，P95 **3.453ms**；用户任务 P95 **12.877s**；五个服务 RSS 合计峰值 **613456KiB**（约 599MiB，共享页可能重复计数）。本地回归阈值在运行前固定为健康 P95 <500ms、活动 root ≤2、零重复执行/成功悬挂费用；这些不是生产 SLO 或吞吐承诺，也不能据此推算云主机规格。

可重复命令（需要已经安装测试依赖）：

```bash
<qa-venv>/bin/python services/invstbot/scripts/qualify_harness.py \
  --runtime-dir /absolute/agim-checkout \
  --node-bin /absolute/node \
  --output-dir /absolute/qualification-reports
```

命令只创建 localhost 组件、临时 SQLite 及合成模型，不接收生产 URL 或真实模型配置。每次使用独立报告目录，输出 build、阈值、逐场景实测、日志与 `production_qualified:false`。临时私钥和数据库在测试结束后删除，不混入报告。

## N / N-1 与回退方向

真实 N-1 为 `c81dcf2` / 构建 `9224d074fe128d6e380763cccbf6487fa68d884e`，兼容门独立重算旧 JS+schema 哈希，不能用新 JS 配旧 metadata 假冒旧版。旧 v2 存储实际完成执行、ACK 响应丢失、SIGKILL 和后续回合；N 在 v3 验证完整 checkpoint、CAS、过期授权及永久退休重启幂等。

升级顺序为平台先升级，再保留旧 runtime 池并引入新池。N 平台能继续使用 N-1 Native 的核心功能，不向没有 `session-retirement` 的旧池发退休；N-1 平台不能识别 N 的新 feature，握手明确拒绝。新退休表/触发器可以阻止旧 writer 复活，但不使原始 N-1 的读取协议理解已经删除的历史。**启用退休/清理后的 v3 state 不允许直接换回原始 N-1 二进制。** 回退应走未迁移的旧池或完整备份恢复，并保持 run/session 原 pin，不悄悄换后端。

Agim 本批本地提交为 `25160d8` 和索引补丁 `9d4138c`，最终构建 `1.6.54-platform.1` / `648d999c64615204ebc01672ae0fb5be013e8991`，**71 项 Node 测试通过，0 skipped**，全仓 TypeScript、lint error 级和 diff 检查通过。索引补丁后还以最终构建重跑上述七个进程场景，以及原有九个聊天/子代理/微投研跨进程场景，全部通过；这些重复验收不与平台统一计数相加。`npm run test:runtime:compat` 在未提供真实 N-1 artifact 时明确失败；具体准备命令见 Agim 仓库 `docs/invstbot-headless-runtime.md`。

## 尚未签署的生产门

未调用真实付费模型、验证真实金融数据质量、执行目标环境 MySQL/API 分布式压测、持续运行或生产部署。真实成本、模型/研究质量、scheduler/IM/通知全矩阵、目标主机 SLO、备份清理和灰度观察期仍需真实环境证据；本批不标记 W7/W8 全阶段上线完成。既有旧代理测试的基线失败继续按 W6 记录保留，不通过修改旧业务语义来凑通过数。
