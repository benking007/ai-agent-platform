# W6 原生微投研：实现与验收

日期：2026-11-15。平台和 Agim 分别迭代，本批把微投研首次生成与已有应用修改接到独立原生执行链路。部署和灰度配置见[部署说明](agim-harness-deployment.md)，总体范围及生产门见[交付进度](agim-harness-delivery-tracker.md)。本文记录隔离开发环境结果，不代表生产发布。

最终统一相关回归：**1691 passed、237 subtests passed、1 skipped、1 deselected、0 failed**，耗时 247.14 秒。一次运行包含全部 `services/invstbot/tests`、原有微投研、逐 attempt 账务、Harness 绑定、角色、WorkTurn、研究、调度及审批相关测试，并提供真实 Node、Chromium 与临时 MariaDB。唯一 skipped 是需另一独立 socket 的旧微投研 MySQL 用例，随后已补跑 **1 passed**；合计 1692 个不同平台测试通过。唯一 deselected 是在未改动基线上也失败的旧代理测试，见下文，不算作通过。另有既有 Starlette/httpx TestClient 弃用警告。

## 平台与执行服务的边界

API 只做应用归属、输入、基础版本和持久 admission；Control 固定 runtime、租约、epoch、预算及模型，负责候选验收和产品状态。每个应用的隐藏 actor 提供独立根执行域，不成为用户可见机器人，不占用来源 Bot 的聊天锁。独立 Agim 使用原生 Pi 执行编码，不调用旧 Python `generate_app` 或它的提示词细化、压缩、视觉模型闭环。

Gateway 独占两文件工作区、数据工具和浏览器。初始文件从可信平台 session SQL 复制，后续修改经版本 CAS 提交并镜像 session 文件；不读取 Control 私有工作目录。无 shell、任意文件或任意网络权限。新迁移仅增加 domain/actor、workspace/action 四表，不改旧模型密钥或公开 API。

首次生成先理解请求、接受结构化需求及可执行验收，再在后续模型步骤编码。已有应用修改必须先读两份原代码和修改历史，再记录诊断与局部修改计划，在后续步骤 patch 同一应用。既有验收用例继续保留；候选被保存成同哈希的不可变版本不会误撤销正在进行的修改。

Native 只提交私有候选；不输出代码或工具细节到聊天流。平台根据实际包、测试、epoch 和哈希封存 `MicroappCandidate`，Control 对比真实 SQL 及授权 blob 后才将 micro run 设为通过。保存、预览、发布、分享、撤销和版本回滚仍由现有平台功能完成，模型不能自行发布。

## 测试与视觉计量

复用平台静态包限制、Chromium 交互烟测、窄屏 DOM、业务正常/空/缺字段/上游失败/慢响应及刷新断言。生成或修改后实际执行，失败回到同一 Pi 会话有限修复；模型“已完成”文字不作为测试结果。受信测试工具按结构化结果判定，验收中的失败场景名称不会被旧关键词规则误判成整次工具失败。

视觉评审先由平台真实截图，固定截图及请求摘要持久化后才允许 Model Proxy 调用。平台依据真实模型 receipt 解析报告，不接受模型自填通过结果。沿用 off/advisory/required：advisory 的 failed/unverified 不阻断交付、不强迫额外付费修复；required 的明确失败允许有限修复，无法核验则不通过。图片不支持时不私自切换模型。

主模型、上下文整理和视觉请求全部进入同根逐 attempt 账本，保留原微投研预算及每响应工具上限。原生代码交付没有额外聊天 final 模型，不建立重复的假想成稿资金预留；普通聊天、研究及子任务的 final 保护保持不变。停止和失败按真实已发生用量汇总，不重复扣旧 generation 费用，不退回已发送但尚不清楚用量的风险占额。

## 恢复与授权

每次模型、工具及嵌套外部 I/O 重新验证应用、来源用户/Bot、基础版本、产品状态、domain epoch、worker token 和根 fence。停止、删除或停用立即撤权，迟到输出不能保存候选。产品仍遵循“生成中先停止，再删除”的原有交互规则。

未知模型/工具中断时保留可恢复任务并暂停根执行，禁止自动重发。显式恢复沿用同一 micro run、应用、根账本、文件和截止时间，仅换新 epoch；未知费用不清零。完整检查点且无未知 I/O 才可自动接续。关闭新灰度不卸载已 pin 任务的恢复，也不允许它们落到 legacy。

## 可重复验收

测试入口：

```bash
DB_ENGINE=sqlite DB_PATH=/tmp/agim-w6-collection-test.db \
MYFUND_DISABLE_DOTENV=1 PYTHONPATH=services/invstbot:services/invstbot \
AGIM_RUNTIME_DIR=/absolute/agim-checkout AGIM_NODE_BIN=/absolute/node \
PLAYWRIGHT_BROWSERS_PATH=/absolute/qa-browsers \
  .artifacts/qa-venv/bin/python -m pytest -q \
  services/invstbot/tests/test_harness_microapp_process_e2e.py
```

该入口启动真正独立 Node CLI、HTTPS/mTLS Gateway、产品 API 和 ControlWorker。只有模型决策、视觉判断及外部行情值是明确标记的离线 fixture；文件写入、真实 Chromium、业务验收、数据库事务、点数预留/扣减、版本与分享授权均执行实际实现。视觉用合成响应只能验证调用和计量链路，不能证明真实模型的视觉或编码质量。

跨进程场景覆盖创建后保存发布、分享行情权限与撤销、原版本只改标题并保留其它代码、保存第二版及回滚、advisory 失败交付、流中停止及停止后删除的未知占额。组件和真实 socket-only MariaDB 另外覆盖并发 admission、原子 CAS、隐藏 actor、同源聊天并行、来源版本失效、未知恢复及显式八份迁移。

四个跨进程场景已全部通过。创建及原地修改共 18 个真实结算 attempt（其中 2 个视觉请求），没有旧 generation 重复扣费，结束账户 reserved 为 0；advisory 失败场景只调用一次视觉模型，仍按原策略交付。停止/删除场景各保留一个已发送且无 usage 的 unknown attempt 及其风险占额，没有候选或公开代码事件。这里的 token 数和评审结论来自合成提供方，不能用于估算真实模型成本或质量。

Node 本地提交为 `c81dcf2`，版本 `1.6.54-platform.1`，本批冻结构建摘要为 `9224d074fe128d6e380763cccbf6487fa68d884e`。Node **60 项测试通过**，全仓 TypeScript、lint error 级与 diff 检查通过。部署时仍须重新读取实际构建的 `build.json`，不能把 Git SHA 当作构建摘要。

统一回归使用独立测试 JWT 及 `MYFUND_ALLOW_LEGACY_REGISTER=1` 仅为旧 schedule 测试建立用户，不修改运行默认值。发现一条既有失败：`test_mybot_turn_executor.py::ExecutorTests::test_legacy_delegation_is_hidden_and_direct_execution_denied` 仍要求隐藏/拒绝 `dispatch_to_expert`，而当前基线只屏蔽 `dispatch_subagent`。在未修改的 `5a320b5` 单独导出副本中得到完全相同的失败；本批不改变旧代理调度语义，最终相关回归明确排除这一条并保留记录，不宣称全仓全部测试通过。

旧 `MicroRealMysqlTests` 使用不同的 opt-in socket 约束，另在全新 `/private/tmp/micro-mysql-qa.*/server.sock`、独立 datadir、`--skip-networking` 的 MariaDB 执行真实 DDL/usage roundtrip，**1 项通过**，测试后正常 shutdown。未放宽测试的数据库安全检查，也未以软链接绕过目录约束。

## 保留边界与发布门

本批没有调用真实付费模型、连接生产数据库、运行生产迁移、切流或推送远端 main。真实金融数据/模型质量、生产负载、多节点和版本回退矩阵仍属于 W7/W8，不能以本机通过数量替代。

新增工作区及 Gateway 私有模型/工具/blob 目前有单 run 配额，尚无全生命周期的自动 TTL 回收；旧文件目录的“每应用保留八个工作区”不会清理这些 SQL 副本。W7 必须完成统一保留及删除策略：仅对终态、全部绑定 closed、无未知/在途 I/O 的任务有界清理大正文，保留哈希、归属、幂等和计费审计；暂停/可恢复/unknown 数据不能提前删除。此项未实现，不应据本批宣称已满足无限期生产存储和删除保留门。
