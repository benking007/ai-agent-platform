# 独立执行链路验证记录

日期：2026-11-15。范围是本地开发验收，未执行生产迁移、部署或远端推送。

最终统一回归：**793 passed，54 subtests passed，0 skipped**。同一次运行启用真实本机 Node、HTTPS Gateway、临时 MariaDB，并包含下列组件及三种完整链路场景。唯一警告是既有 FastAPI/Starlette TestClient 的 httpx 弃用提示。

## 可复现的完整链路

`services/invstbot/tests/test_harness_process_e2e.py` 启动独立 Node CLI 与独立 HTTPS Gateway。产品 API 经真实 admission、SQL outbox、ControlWorker、mTLS/JWT/capability、原生 Pi AgentHarness、Model Proxy 和平台工具 handler，最终由平台验收并写入产品状态。

唯一替代组件是模型供应商流，使用合成 OpenAI 响应；没有使用真实付费 key 或生产数据库。TLS CA、签名密钥、数据库和文件都在测试临时目录生成。

| 场景 | 观测与断言 |
| --- | --- |
| 普通对话与工具 | `discover_tools → load_tools → agim_now → 成稿`；4 个真实 Proxy attempt 均结算、1 次真实平台时钟 handler；根任务通过验收，公共流终态 succeeded；点数余额确实下降、reserved 归零 |
| 主动澄清 | 原生 `ask_user` 上传受限问句产物，经平台计划事务进入 waiting_user；1 个 attempt 后不再额外调用模型；问句与公共等待终态持久化 |
| 流中停止 | 用户 control 先提交根 fence；停止传播至独立 runtime/Gateway；迟到输出不能恢复为成功；没有 usage 的已发 attempt 保持 unknown 及风险占额 |

运行：

```bash
DB_ENGINE=sqlite DB_PATH=/tmp/agim-launch.db \
PYTHONPATH=services/invstbot:services/invstbot \
AGIM_RUNTIME_DIR=/absolute/agim-checkout AGIM_NODE_BIN=/absolute/node \
  .artifacts/qa-venv/bin/python -m pytest -q \
  services/invstbot/tests/test_harness_process_e2e.py
```

已通过 **3 项**。测试选择明显可见的合成价格，仅用于证明真实点数扣减；生产仍保留原有每百万 token 单位和累计舍入规则，没有为了测试改为向上收费。

## 组件与数据库验证

平台综合命令覆盖 `services/invstbot/tests`，加上 myfund 的 binding、ledger、service roles、研究事务、WorkTurn integration、shutdown/lifespan、InvstBot app 和 schedule/wake 路由回归。前期未设置外部构建路径/测试 socket 时对应测试明确跳过；最终运行显式提供 `AGIM_RUNTIME_DIR`、`AGIM_NODE_BIN`、`MYBOT_RESEARCH_MYSQL_SOCKET`，上述测试均实际执行，没有把跳过计入通过。

隔离 MariaDB 使用本机 socket，测试建立/删除随机临时库与账号，不访问生产库。联合运行 ledger、Gateway、binding、service-role、原研究事务，以及迁移 CLI，记录 **43 passed，6 subtests passed**，包含真实并发/锁、完整 DDL、索引和事务回滚。

Agim 仓库独立运行记录为 **21 项 Node 测试通过**，以及全项目 TypeScript 检查、独立 runtime 编译、npm 锁文件一致性检查通过。覆盖原生 JSONL 多轮、L1/L2、120 个授权工具的渐进 schema、Unicode 游标、70KB 答案引用、审批 receipt 重开、受限附件/历史图片、读取旧工具原文、真实 mTLS 与 SIGKILL 后恢复。对应本地源码提交 `6ffc719`、`60624d5`；最终产物版本 `1.6.54-platform.1`、构建摘要 `49595b7de6736074cf60406dc0f4a25a5d7c811d`。部署仍应从实际 `dist-runtime/contracts/build.json` 获取 pin，不能使用 Git 上游 SHA 代替。

Web API transport **30 项通过**；Mobile transport/相关测试 **15 项通过**，TypeScript 检查通过。新增的是持久异步命令的 202→poll 行为，没有修改对话输入框设计。

## 在回归中修复的实际问题

- Node CLI 查找编译合同/版本文件的相对路径错误。
- JCS 对数字形式对象 key 的排序与 Python 不一致；合法大数值工具 schema 被误当作协议计数器拒绝。
- 平台 task artifact 私有结构与 wire 的 ID 列表不兼容；legacy `ask_user` 与原生受限控制工具同名冲突。
- 过期或停用执行仍可投公开 delta，quarantine 后根回合/会话阻塞，过期排队头阻塞其它候选。
- 本地终态提交后 ACK 丢失无法补发；等待回合后取消遗留 final hold；全局通知只在进程内可见。
- API/Gateway 不应启动旧本地消费者；远端归属、服务命令及角色启动必须持久化隔离。
- MySQL BLOB 文本适配破坏二进制附件，累计研究事实反复全量复制导致 O(n²) 负担。
- 固定 120 秒的原生传输 watchdog 早于根预算终止深研；同模型 alias 更换实际路由未建立新的 session generation。

## 保留的验收边界

本记录对应首批基线，不能证明真实金融数据质量、真实 DeepSeek 费用、生产容量或生产灰度已通过。后续本批已实现 W5 child 执行域，新增测试与独立版本见 [W5 验收记录](agim-harness-w5-validation-20261115.md)，不要将本页首批计数与后续计数相加。W6 的原生微应用编码沙箱与逐 attempt 模型适配尚待完成，不能通过旧嵌套 Python 生成器绕过新模型代理来冒充迁移完成。安全审核等独立平台 Domain job 与用户研究执行区分归属，不重复扣入研究 root。

另有旧账务测试基线问题：对归档 HEAD 和当前实现独立运行 `test_mybot_local_billing.py`、`test_points_precheck_overdraft.py`，两边均为相同 **6 failed / 9 passed**。失败涉及旧估算/扣费期望，与本次新 ledger、真实 Proxy 点数扣减及累计舍入用例区分记录；原始对照日志保存在本地 `.artifacts/agim-service-spec/billing-{baseline,current}-regression.txt`，没有把这些失败说成全仓通过。
