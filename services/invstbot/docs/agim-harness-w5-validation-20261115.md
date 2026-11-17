# W5 子代理协作：实现与验收

日期：2026-11-15。本批在 `Web/App → InvstBot API → Control → 独立 Agim → 平台 Gateway` 上实现只读子代理。本文记录本地开发验收，不代表生产切换或全部 W0–W8 发布门已通过。

最终统一回归：**1008 passed，98 subtests passed，0 skipped**，耗时 50.02 秒。一次运行同时提供实际 Node 构建路径、TLS 本机端口和临时 MariaDB socket，包含全部 `services/invstbot/tests` 与相关 myfund 预算、执行绑定、角色、研究来源/控制器、恢复及调度路由测试。唯一测试警告为既有 Starlette/httpx TestClient 弃用提示。本计数已经包含跨进程及数据库测试，不与分项数相加。

## 交付内容

- 共享 Schema/OpenAPI 增加 child create、dispatch、join、按 child/command 查询，以及 typed receipt/result。子代理与根任务分别使用 execution/session/owner/fence，产品仍只有一个 Run。
- 平台冻结单个计划切片及资料、模型、权限和局部预算；child 无递归、审批、计划修改、外发或公开正文权限。每次模型/工具/外部 I/O 都重新校验父子授权。
- 原生 Pi AgentHarness 真正执行子任务；父模型派发后由服务等待 join，不靠模型不断询问状态。候选报告必须经平台来源/回执验收，不能自行完成父 TODO。
- 已验收子任务明确引用的用户文字/PDF 全文可作为 `attachment:` 来源进入父级证据集合；仅认冻结 typed upload、全文内容 ref、显式双层授权及完整性检查，不伪造工具回执。纯图片、截断文本、任意 artifact、目录元数据和未被引用的附件不生成文本证据记录。
- 所有 child 用量共享根预算与点数；局部 quota 只能缩小，不能改写根限制或占用 final 保留。不同 child 的相同模型/工具 ID 在内部隔离，已发 unknown 请求继续保留风险占额。
- 显式新增四张表保存 child 权威身份及私有 runtime、delivery、event。Control 始终负责旧 child 的恢复、ACK、续租和撤权，关闭新派发不卸载旧恢复工作。

实现入口是 `agent_gateway/child_service.py`、`harness/children.py`、`harness/child_builder.py`、`harness/child_worker.py`、`harness/child_runtime_store.py`；迁移为 `20261115_agim_children.sql`。部署配置和限制见[部署说明](agim-harness-deployment.md)。

## 真实跨进程验证

`test_harness_process_e2e.py` 启动真正独立的 Node CLI、HTTPS/mTLS Gateway、产品 API、ControlWorker 和 ChildSupervisor。模型响应及外部行情数据使用离线 fixture；平台行情 handler、授权、任务验收、数据库事务与点数扣减均运行实际代码。

| 场景 | 实际断言 |
| --- | --- |
| 普通对话、澄清、流中停止 | 保留首批三个完整场景，持续检查扣费、持久 waiting 和 unknown 风险 |
| 两个 child 并行后汇总 | 同时两个 running child、独立 session、两次真实平台行情 handler；父子共 10 个结算 attempt、共享根计数和账户；产品仅一个 Run/根 binding；私有子报告不直接发布 |
| 子任务响应中停止根任务 | 两个 child 都撤权并关闭，own fence 提升；根保持 cancelled，迟到输出无效；两次已发送且没有 usage 的子请求保持 unknown 与占额 |

复现入口：

```bash
DB_ENGINE=sqlite DB_PATH=/tmp/agim-w5-launch.db \
MYFUND_DISABLE_DOTENV=1 PYTHONPATH=services/invstbot:services/invstbot \
AGIM_RUNTIME_DIR=/absolute/agim-checkout AGIM_NODE_BIN=/absolute/node \
  .artifacts/qa-venv/bin/python -m pytest -q \
  services/invstbot/tests/test_harness_process_e2e.py
```

跨进程测试需要绑定 localhost 端口。凭证均在临时目录生成，无生产密钥或生产数据库。Agim 本地源码提交 `3688432`，构建为 `1.6.54-platform.1` / `f34b2a34fc42816a23c36a295a7f116b9bd3bcf9`；部署必须重新读取实际 `build.json`，不能用上游 Git SHA 替代。

## 数据库、恢复与权限矩阵

SQLite 与 socket-only 隔离 MariaDB 覆盖真实事务及并发：command 幂等、payload 变更拒绝、父子双重身份、任务状态/版本变化、停用账号/Bot、父暂停/取消/失租、局部与根预算争用、迟到账务、原子回滚、私有事件重放及 ACK 恢复。

新增 `test_harness_child_attachments.py` 覆盖文字/PDF 子任务材料真正完成父级 evidence task、来源可核验、拒绝把附件冒充 `toolreceipt:`，以及未引用/截断/图片/任意产物反例。`test_gateway_children.py` 验证目录/时钟/空或乱码结果不能通过附件包装获得有效材料身份，并覆盖同用户/Bot 历史原文在明确授权下进入新 child 的独立 session。

Node 自有 **33 项测试通过**，并通过全项目 TypeScript 和 lint error 级检查。包括真实 HTTPS/mTLS、父加双 child 并行、SIGKILL 后只能恢复 interrupted 终态、未知派发按原 command 查询、只读/递归/根 final 禁止、已读附件来源、局部输出 8192 上限。独立部署仍须带匹配的同源合同和明确的身份域迁移。

## 在联调中修复的问题

1. Node 与 Gateway 对 child 请求的幂等 header 约定不一致。
2. 历史附件沿用原会话“已读取”标志，使独立 child 看不到文档/图片。
3. 目录或空结果包装成附件后被误认作材料；坏 UTF-8 answer_ref 导致 join 永久报 503。
4. ChildStore 没有投影 running 状态；首次 create 投递前的正常 404 被误计为故障。
5. 子任务完成与续租并发时，已关闭 writer 拒绝续租被误当成租约失败；先收到撤权后的 native closed 时又可能阻止 own fence 提升。
6. 子任务取消后的嵌套外部 I/O 只检查根授权，留下撤销窗口。
7. 模型看不到工具来源 ref；最终模型实际仍使用 L1 占位内容；跨轮重复 tool_call_id 可能覆盖旧材料；final 输出上限未独立收紧。

来源检查只证明资料归属、取回、完整性与版本，不认证事实时效或金融判断的正确性。平台不会把 child 的 findings 自动提升成根 findings，根代理仍需独立整理和提交验收。

## 保留边界

本批未运行付费模型、生产数据质量、生产负载、正式灰度或远端发布。W6 原生微应用编码/沙箱/增量编辑尚未完成，旧嵌套 Python 生成器仍被拒绝；W7/W8 的多节点故障、全成本、质量及生产交接门不因这批测试而视为通过。首批旧账务测试的已知基线失败仍按[原记录](agim-harness-validation-20261115.md)单独保留，不能据此宣称全仓测试全部通过。
