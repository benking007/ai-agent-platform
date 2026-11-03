# MyBot 上下文预算实现与验收

日常 Bot 在工具循环中使用 L1 出站清理、大结果文件旁路、L2 会话摘要，减少重复发送旧材料。原始工具协议、研究证据、公开聊天记录保持独立；摘要写入成功后才改变后续模型视图。适用入口为 `surface=mybot_local`，不切换路由，不修改点数计费公式。

实现参考 [Agim 上下文预算代码](https://github.com/benking007/agim/blob/main/src/plugins/agents/agim-agent/context-budget.ts)及[会话压缩代码](https://github.com/benking007/agim/blob/main/src/plugins/agents/agim-agent/transcript-compaction.ts)，本次核对的本地参考版本为 `623c7f3067da3729d02b87782f7a6db7d9117568`。MyBot 的 `first_kept_entry_id` 旧字段实际是排除式游标，读取 `id > cursor`；新审计表分别保存真正首个保留 ID 与排除式游标，不能直接套用 Agim 的包含式游标。

## 执行顺序

1. 新消息进入后，在历史 prompt 硬裁剪前加载完整会话。超过有效线时生成摘要，CAS 原子追加审计记录并更新会话摘要/游标；同一条消息继续执行。
2. 工具完成时先做现有业务压缩，再按阈值归档完整原文。默认普通结果超过 2000 字符落盘，模型收到预览和当前 run 相对路径。child/Expert 长结果默认总可见长度不超过 8000 字符，包含恢复指针。
3. 每次工具模式模型请求前，对出站副本进行 L1 清理。通常保留最新 8 个工具结果，软线以上最多保留 2 个；普通清理净释放不足 8000 字符则整次撤回。
4. L1 后仍接近有效线时，尝试一次 mid-turn L2。只折叠完整工具批次，保留当前用户原文、补充消息、系统策略及最近完整尾部。先持久化完整源，再替换为不可信历史摘要；随后同轮继续。
5. 最后才执行现有硬输入兜底。只调整出站历史副本，不截断当前问题、系统约束或活跃工具协议。tools=None 的最终成稿保留完整活跃材料或已提交的 L2 摘要，不发送无法读回的 L1 空占位。

L2 摘要使用同一模型路由，关闭思考和工具。摘要请求先清理重复协议视图，再把被清的工具结果作为单独的证据数据分块输入，保留数值事实，隐藏原始 CoT；每次压缩最多 8 个有序数据块，总等待不超过 45 秒，仍受当前回合截止和预算约束。摘要调用计入现有供应商用量与 WorkTurn 预算，收尾阶段从已有 final 预留中计量。

## 配置

所有开关由服务端配置控制，和 WORK_TURN/ROUTING/CUTOVER 无关。未设置的整数使用下表默认值；不能让工具或模型覆盖。

| 环境变量 | 默认值与语义 |
| --- | --- |
| `MYBOT_CTX_CLEAR` | `1`，L1 出站清理 |
| `MYBOT_CTX_CLEAR_TRIGGER_TOKENS` | 自动：`min(150000, max(50000, window*0.15))`；0 表示立即可触发 |
| `MYBOT_CTX_CLEAR_KEEP_TOOL_USES` | 8；紧急清理最多保留 2 |
| `MYBOT_CTX_CLEAR_AT_LEAST_CHARS` | 8000；普通清理的最小净释放字符数 |
| `MYBOT_CTX_CLEAR_EXCLUDE` | 逗号分隔名称；未设置时排除记忆、便签、确认、计划、恢复读取和修改/发送类工具 |
| `MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS` | 2000，普通工具大结果落盘阈值 |
| `MYBOT_TOOL_RESULT_MAX_CHARS` | 32000，普通结果可见上限；0 关闭硬字符帽，独立落盘阈值仍生效 |
| `MYBOT_CHILD_RESULT_MAX_CHARS` | 8000，含恢复指针；0 关闭 child 旁路 |
| `MYBOT_CTX_COMPACT` | `1`，L2 摘要及写入；0 立即停止新 L2 读写/调用，保留 L1 和旁路 |
| `MYBOT_CTX_COMPACT_AT_TOKENS` | 200000；0 仅使用 `window-reserve` |
| `MYBOT_CTX_COMPACT_RESERVE_TOKENS` | 48000，上限为实际窗口的 25% |
| `MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS` | 32000，上限为实际窗口的 20%，不拆工具批次或历史完整 turn |
| `MYBOT_CTX_LOOKAHEAD_TOKENS` | `min(24000, reserve/2)`；0 关闭前瞻 |
| `MYBOT_CTX_COMPACT_INSTRUCTIONS` | 可选的服务端摘要补充要求 |

有效线为 `min(window-reserve, compact_at)`，软线为有效线减 lookahead。这里的 window 使用当前 MyBot 输入预算，不假定供应商始终支持 1M。128 KiB 输入预算时：reserve=32768，keepRecent=26214，有效线=98304，软线=81920。最后一次实际供应商输入用量用作未缩小请求的测量下界；L1 真正缩小时按出站视图重新估算，避免旧大请求的 usage 淹没本轮收益。审计分别标注 `provider_usage` 和估算。

## 保全与恢复

- 普通和子任务结果存入 `MYFUND_ARTIFACTS_ROOT/{user_id}/mybot/{bot_id}/{run_id}`。`read_run_file` 只读当前 owner/Bot/run 的已注册相对路径，校验 SHA256，拒绝符号链接和目录穿越；offset 分页按实际序列化响应长度控制。
- 只有父代理已获 `read_run_file` 授权时才使用文件旁路；不能恢复时保留完整结果，不自动扩大权限。恢复读取工具不会再次落盘成指针。
- L1 原文保留在原消息与 run 内观察索引；恢复读取使用 `mybot_read_observation`。L1 副本不会写进 V2 checkpoint。
- L2 原始完整源与摘要追加到私有 `mybot_transcript_compaction` 表。原 `mybot_run`、会话条目和分享快照不重写。旧后台抽取压缩在新 L2 开启时退出，避免两套机制竞争。
- 追加时在同一事务验证 owner、当前 running、legacy 租约或 V2 fence、取消状态，以及 session summary/cursor CAS。模型调用期间不持有数据库锁，数据库与文件操作放在线程中。
- V2 checkpoint 保存压缩后工作视图、原文观察索引及本消息的尝试状态。追加成功但 checkpoint 尚未完成时，新租约恢复可读取已提交记录；只有完整源和保留尾部精确匹配才复用摘要，不重做模型压缩。
- 摘要、存储、CAS 或文件 I/O 失败时保留原始材料继续执行。取消信号直接传播。mid-turn 在尝试前锁存，每条用户消息最多尝试一次，失败也不循环重试。
- Bot 删除同步清理其私有摘要记录与工作区。没有新增用户可见压缩提示或计数 UI。

## 验证方法

在后端开发 Python 环境运行：

```sh
PYTHONDONTWRITEBYTECODE=1 python services/myfund/scripts/test_mybot_research_offline.py
PYTHONDONTWRITEBYTECODE=1 python services/myfund/scripts/benchmark_mybot_context_budget.py
```

两个脚本使用临时 SQLite/工作区并禁止网络、子进程；不读取生产数据，不调用付费模型。新增测试覆盖 L1 配对/排除/净释放回滚、原文恢复、跨 run 隔离、超长与转义分页、L2 CAS/故障原子性、取消/fence、首请求使用摘要、同轮继续、收尾计量以及 checkpoint 恢复。

2026-11-03 最终全量运行 1277 项，新增 140 项全部通过。11 个断言失败和 8 个错误与改动前 main 基线的 19 个失败 ID 完全一致，没有新增失败；这些原有问题涉及日期/参数契约、缓存预算及旧历史/调度夹具，未在本次改造中改写业务规则以迁就断言。真实供应商摘要质量与 MySQL 实例迁移尚未实测。

32 次合成工具调用对照（每次约 24K 字符，固定工具契约）：

| 视图 | 累计输入估算 | 后 16 次输入估算 | 最后一次估算 |
| --- | ---: | ---: | ---: |
| 原文重复发送 | 3610468 | 2671325 | 217708 |
| L1 | 789085 | 287054 | 19017 |
| L1 加文件旁路 | 272472 | 193094 | 15401 |

后半程累计输入估算下降 92.77%，32 份原文逐份读回相等。另将 L2 触发线降低到 8000 做独立机制压力测试，合成摘要模型使单次视图估算从 15401 降到 2237。该 L2 测试使用确定性模型替身，不代表真实报告质量或供应商账单；真实降幅取决于资料体积、工具使用与摘要质量。

## 部署核对与回滚

MySQL 采用 create-only 迁移 `20261103_mybot_transcript_compaction.sql`，标准 schema 与启动 ensure 也包含该表。按项目既有 DBA 迁移流程执行后部署服务；本次本地实现没有执行生产迁移或部署。

独立关闭 L2：设置 `MYBOT_CTX_COMPACT=0` 并重启服务；独立关闭 L1：设置 `MYBOT_CTX_CLEAR=0`。已产生的私有归档保留以供恢复，关闭开关不删除原始证据。数据库或工作区不可用时走全文模式，输入节省可能下降；现有单次模型上限仍是最后保护。
