# MyBot 上下文预算实现与验收

日常 Bot 在工具循环中使用 L1 出站清理、大结果文件旁路、L2 会话摘要，减少重复发送旧材料。原始工具协议、研究证据、公开聊天记录保持独立；摘要写入成功后才改变后续模型视图。适用入口为 `surface=mybot_local`，不切换路由，不修改点数计费公式。

实现参考 [Agim 上下文预算代码](https://github.com/benking007/agim/blob/main/src/plugins/agents/agim-agent/context-budget.ts)及[会话压缩代码](https://github.com/benking007/agim/blob/main/src/plugins/agents/agim-agent/transcript-compaction.ts)，本次核对的本地参考版本为 `623c7f3067da3729d02b87782f7a6db7d9117568`。MyBot 的 `first_kept_entry_id` 旧字段实际是排除式游标，读取 `id > cursor`；新审计表分别保存真正首个保留 ID 与排除式游标，不能直接套用 Agim 的包含式游标。

## 执行顺序

1. 新消息进入后，在历史 prompt 硬裁剪前读取完整会话。历史超过独立配额或总输入有效线时生成 L2 摘要，CAS 原子追加审计记录并更新会话摘要/游标；允许折叠最近一个已完成历史 turn，但不折叠当前 run 或未回答的用户消息。
2. Prompt 的历史 Page 每条只展示最多 4096 字符预览，并带 owner/Bot 校验的 `library_preview` 入口和准确续读偏移。摘要源及公开 Page 仍保留完整正文。普通历史不在 renderer 静默截断；历史身份由服务端字典类型标记，不能靠模仿文本前缀获得。
3. 每次工具模式请求前，历史工作集超过独立配额时，将旧历史完整存入当前 run 的私有归档，模型只收到近期完整记录和短恢复索引。归档或恢复索引无法容纳时保留全文；不会借硬 fitting 静默丢失约束。当前用户原文、补充和系统策略不参与历史投影。
4. 工具完成时先做现有业务压缩，再按阈值归档完整原文。普通及 child/Expert 超过 2000 字符可落盘；child 预览最多 2000 字符加恢复指针，总可见长度仍受原 8000 字符上限约束。恢复读取首次返回正文，不会再次旁路成另一个指针。
5. 对出站副本进行 L1：先规划旧完整工具结果，再保存原回包、确认挂载了恢复 reader，最后才替换。旧 `read_run_file`、研究分页及专家结果不再永久豁免，但没有有效恢复引用就不清；通常保留最新 8 个结果，软线以上最多保留 2 个。相同页复用稳定引用；占位明确禁止仅因被清理就重复读取或重新分派。修改/发送类未知工具和控制状态继续保护。
6. L1 后仍超过软线，或历史仍超独立配额时，按新增量、源指纹、冷却及摘要成本预算重复执行 L2。只折叠完整协议组，保留近期完整尾部；先持久化完整源，再替换为不可信历史摘要。旧摘要可以再压缩。没有可折组不消耗模型尝试；失败不会永久锁死整条用户消息。
7. 最后执行单次输入硬上限保护。不能拆活跃 tool/CoT 协议。`tools=None` 成稿保留完整活跃证据或已提交的 L2 摘要，不发送无法读回的 L1 空占位，不重新开启工具。

L2 摘要使用同一模型路由，关闭思考和工具。每次压缩最多 8 个有序数据块、总等待不超过 45 秒，仍受当前回合截止和计量约束。额外压缩另有共享成本预算；到达该预算只停止继续压缩，不改变原研究轮次、工具权限或任务超时。摘要调用照常计费，收尾阶段使用已有 final 预留。

`research_calculate_model` 完整 snapshot 仍保存在服务端回合状态；保存成功后，模型侧只收到结果与 snapshot 标识，避免返回 `results` 和 `state_snapshot(spec+results)` 两套重复数据。

## 配置

所有开关由服务端配置控制，和 WORK_TURN/ROUTING/CUTOVER 无关。未设置的整数使用下表默认值；不能让工具或模型覆盖。

| 环境变量 | 默认值与语义 |
| --- | --- |
| `MYBOT_CTX_CLEAR` | `1`，L1 出站清理 |
| `MYBOT_CTX_CLEAR_TRIGGER_TOKENS` | 自动：`min(150000, max(50000, window*0.15))`；0 表示立即可触发 |
| `MYBOT_CTX_CLEAR_KEEP_TOOL_USES` | 8；紧急清理最多保留 2 |
| `MYBOT_CTX_CLEAR_AT_LEAST_CHARS` | 8000；普通清理的最小净释放字符数 |
| `MYBOT_CTX_CLEAR_EXCLUDE` | 逗号分隔名称；显式排除仍生效。默认保护控制/修改类；受审查的恢复读取与专家结果只有成功归档后才能清理 |
| `MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS` | 2000，普通及 child 大结果落盘阈值 |
| `MYBOT_TOOL_RESULT_MAX_CHARS` | 32000，普通结果可见上限；0 关闭硬字符帽，独立落盘阈值仍生效 |
| `MYBOT_CHILD_RESULT_MAX_CHARS` | 8000，含恢复指针；0 关闭 child 旁路 |
| `MYBOT_CTX_COMPACT` | `1`，L2 摘要及写入；0 立即停止新 L2 读写/调用，保留 L1 和旁路 |
| `MYBOT_CTX_COMPACT_AT_TOKENS` | 200000；0 仅使用 `window-reserve` |
| `MYBOT_CTX_COMPACT_RESERVE_TOKENS` | 48000，上限为实际窗口的 25% |
| `MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS` | 32000，上限为实际窗口的 20%，不拆工具批次或历史完整 turn |
| `MYBOT_CTX_LOOKAHEAD_TOKENS` | `min(24000, reserve/2)`；0 关闭前瞻 |
| `MYBOT_CTX_COMPACT_INSTRUCTIONS` | 可选的服务端摘要补充要求 |
| `MYBOT_CTX_HISTORY_TOKENS` | 自动 `min(24000, window×15%)`，最多实际窗口一半；历史独立配额，包含近期原文与恢复索引；0 关闭该投影 |
| `MYBOT_CTX_COMPACT_MIN_GROWTH_TOKENS` | 自动 `min(4096, max(256, window/32))`；成功后再次压缩所需新增量 |
| `MYBOT_CTX_COMPACT_COOLDOWN_SECONDS` | 5；两次尝试之间的冷却 |
| `MYBOT_CTX_COMPACT_MAX_ATTEMPTS` | 8；同消息额外压缩最多尝试数，同一失败源最多 2 次 |
| `MYBOT_CTX_COMPACT_MAX_FAILURES` | 3；失败预算 |
| `MYBOT_CTX_COMPACT_MAX_MODEL_CALLS` | 12；pre-turn 与 mid-turn 摘要分块共享的模型调用预算 |
| `MYBOT_CTX_COMPACT_MAX_INPUT_TOKENS` | `window×2`；摘要输入累计预留预算，包含失败调用 |
| `MYBOT_CTX_COMPACT_MAX_OUTPUT_TOKENS` | 16384；摘要输出共享预算 |

有效线为 `min(window-reserve, compact_at)`，软线为有效线减 lookahead。这里的 window 使用当前 MyBot 输入预算，不假定供应商始终支持 1M。131072 token 输入预算时：history=19660，reserve=32768，keepRecent=26214，有效线=98304，软线=81920。历史预压缩近期原文目标为 history 配额的一半，为摘要留位。最后一次实际供应商输入用量仅在 system/history/schema 完整前缀未变、同一请求继续增长时用作测量下界；历史投影、L2 或阶段切换后不套用旧大请求用量。审计分别标注 `provider_usage` 和估算。

## 保全与恢复

- 普通和子任务结果存入 `MYFUND_ARTIFACTS_ROOT/{user_id}/mybot/{bot_id}/{run_id}`。`read_run_file` 只读当前 owner/Bot/run 的已注册相对路径，校验 SHA256，拒绝符号链接和目录穿越；offset 分页按实际序列化响应长度控制。
- 只有父代理已获 `read_run_file` 授权时才使用文件旁路；不能恢复时保留完整结果，不自动扩大权限。恢复读取工具不会再次落盘成指针。
- L1 原文保留在原消息与 run 内观察索引；恢复读取使用 `mybot_read_observation`。L1 副本不会写进 V2 checkpoint。
- L2 原始完整源与摘要追加到私有 `mybot_transcript_compaction` 表。原 `mybot_run`、会话条目和分享快照不重写。旧后台抽取压缩在新 L2 开启时退出，避免两套机制竞争。
- 追加时在同一事务验证 owner、当前 running、legacy 租约或 V2 fence、取消状态，以及 session summary/cursor CAS。模型调用期间不持有数据库锁，数据库与文件操作放在线程中。
- V2 checkpoint 保存工作视图、可信历史位置、原文观察索引及尝试状态。恢复后重新标记历史身份；追加成功但 checkpoint 尚未完成时，可按提交顺序重放多段已提交压缩链。只接受完整源和尾部精确匹配；总恢复源读取限制为 16 MiB，不重做模型压缩。
- 摘要、存储、CAS 或文件 I/O 失败时保留原始材料。取消和 fence 撤销直接传播。mid-turn 区分无候选、冷却、成功和失败；源指纹及共享成本预算防止重试风暴，旧 checkpoint 的 `mid_attempted` 不再永久禁止后续压缩。
- Bot 删除同步清理其私有摘要记录与工作区。没有新增用户可见压缩提示或计数 UI。

## 私有逐请求审计

`mybot context request started` 在模型调用前记录；`mybot context request` 在完成、失败或取消后记录同一 `request_id`。只包含数量、分类和受控工具名，不包含提示词、推理正文、参数值、文件内容、URL 或邮箱。

- 投影分别保留 `raw / after_l1 / after_l2 / outbound`，不会用 L2 后结果覆盖 L1 初次清理统计。
- 分类覆盖 system、历史 user、当前用户、schema、工具参数、工具结果、assistant 文本与 reasoning。记录 L1 候选/跳过原因和 L2 跳过/成功/失败状态。
- 实际供应商 input/output、cache hit/miss 独立于本地估算；legacy、子代理、摘要、流式回退和重试全部通过同一计量入口。缺失用量标为 unknown，不伪造为零费用。
- `context_totals` 仅为本执行上下文自绑定以来的累计，不是跨进程/租约的完整 run 总账；内存只保留最近 64 次记录。跨重启应按 run 与 request_id 汇总日志，或使用原 WorkTurn/点数账单。统计不修改计费公式。
- 这组日志只供平台排查，没有新增用户可见执行诊断。大请求分项统计在工作线程中执行，不新增同步 DB 热路径。

## 验证方法

在后端开发 Python 环境运行：

```sh
PYTHONDONTWRITEBYTECODE=1 python services/myfund/scripts/test_mybot_research_offline.py
PYTHONDONTWRITEBYTECODE=1 python services/myfund/scripts/benchmark_mybot_context_budget.py
PYTHONDONTWRITEBYTECODE=1 python services/myfund/scripts/benchmark_mybot_context_working_set.py
```

这些脚本使用临时 SQLite/工作区并禁止网络、子进程；不读取生产数据，不调用付费模型。新增测试覆盖 L1 配对/排除/净释放回滚、原文恢复、跨 run 隔离、超长与转义分页、L2 CAS/故障原子性、取消/fence、首请求使用摘要、同轮继续、收尾计量以及 checkpoint 恢复。

第一版（`37f44c57`）全量运行 1277 项，新增 140 项全部通过。11 个断言失败和 8 个错误与改动前 main 基线的 19 个失败 ID 完全一致，没有新增失败；这些原有问题涉及日期/参数契约、缓存预算及旧历史/调度夹具，未在本次改造中改写业务规则以迁就断言。真实供应商摘要质量与 MySQL 实例迁移尚未实测。

第一版理想化基准：32 次合成工具调用（每次约 24K 字符，均为普通查询且推理很短，不能代表真实研究收益）：

| 视图 | 累计输入估算 | 后 16 次输入估算 | 最后一次估算 |
| --- | ---: | ---: | ---: |
| 原文重复发送 | 3610468 | 2671325 | 217708 |
| L1 | 789085 | 287054 | 19017 |
| L1 加文件旁路 | 272472 | 193094 | 15401 |

后半程累计输入估算下降 92.77%，32 份原文逐份读回相等。另将 L2 触发线降低到 8000 做独立机制压力测试，合成摘要模型使单次视图估算从 15401 降到 2237。该 L2 测试使用确定性模型替身，不代表真实报告质量或供应商账单；真实降幅取决于资料体积、工具使用与摘要质量。


### 研究工作集补充验收（2026-11-03，`97a8d97a`）

本轮全量离线回归 1412 项；11 个失败和 8 个错误与改动前基线 ID 完全一致，新增失败为 0，3 项实库测试仍跳过。核心工作集、首请求、连续压缩、恢复和私有统计定向回归通过。

补充回放使用约 117K token 的历史 user 证据，以及 32 次混合调用：12 次 `read_run_file`、8 次研究证据读取、4 次普通查询、4 次 child、2 次大参数 findings、2 次观察读回；包含长推理和大工具参数。模型输入视图共 33 次。默认窗口、L1 触发线和 L2 软线不变；仅将测试时钟每步推进 6 秒以模拟冷却，不真实等待。

- 历史估算 117129，独立工作集降至 1247；首请求估算 3316。
- 后续请求峰值 81866。L2 在第 12、23 次工具后分别成功，证明压缩后继续增长可以再次压缩。
- 请求累计估算 1778963，额外摘要输入 107177，二者合计 1886140。摘要成本不能从收益统计中漏掉。
- 19 份观察、8 份旁路文件完整读回；原始参数、推理和结果与归档逐字一致；三只股票、价格、日期可精确恢复。当前问题、补充、系统均保持原文，活跃工具协议完整。
- 另有真实 `run_agent` 隔离集成测试验证：首个 provider 请求的历史小于 12K，随后通过观察读取恢复股票/买点/日期；Page 集成测试通过真实 `library_preview`/`read_run_file` 分页取回正文后部事实，并保留待确认任务权限断言。

回放中的“全文重复发送”反事实基线累计 9911272，且 31 个请求本来就超过窗口；不能把与该基线的降幅当作相对已部署版本的实际省费率。摘要使用确定性模型替身，不证明真实模型报告质量。生产效果应按相同任务、模型及输入材料，比较逐请求实际 input/cache hit/cache miss、总费用和事实质量。

### 已读资料返读控制（2026-11-04）

在 `read_run_file` 的当前 run 不可变工具归档、研究证据页和运行内观察页中，只有完整正文随成功的模型请求送达后，才登记为已读。仅有落盘预览、调用失败或尚未送达的页仍可正常首读。已读记录属于当前工作视图，动态文件、其他 run、其他 Bot 和未获授权的工具不能借用该记录。

同一已读范围再次普通请求时，服务端返回小回执，保留分页游标和校验值，不重送全文，也不生成新档案入口。新分页范围仍可读取；确需再核对已读页可传 `recover=true`，同页一次、工作视图合计四次，读取继续通过原授权。L1 对已送达的旧页保留简短原文摘录和回执，完整协议仍在私有工作视图或归档中。资料库已有合法分页且响应在上限内时直接传页，不再落盘后要求模型另读一次。

一轮仅包含复用回执时不按上游失败处理。连续两轮只重复已读页时提示推进；再无进展则用已有材料进行一次无工具成稿。有新页、明确恢复获得正文或其他工具进展即重置连续计数。L1 阈值、研究工具授权和计费公式沿用原配置。

在默认 Uvicorn 部署日志中按 `request_id` 关联 `mybot context request started` 与 `mybot context request`。完成事件的 `projection.l1` 包含 `cleared_tools` 与 `chars_freed`，`projection.evidence_reads` 包含完整页送达、重复短路、显式恢复和达到恢复额度的计数。这些记录只包含统计字段，不包含提示词或原文。总计数按工作视图读取；聚合多条日志时不能把同一视图的累计值直接相加。

离线三组配对固定工具动作，底层读从 13 次减到 8 次，累计输入估算约 7.88 万降到 6.40 万。另用持续重复的模型替身验证，在一次实际读取及三个重复回执后转为无工具成稿。两类测试分别验证载荷和循环退出，不能视为线上扣点降幅。

部署后复测建议固定 Bot、模型、思考档、分析问题、起始历史及资料快照，每个版本至少做三组配对并交错运行顺序。逐组对照整轮实际输入/输出、缓存命中/未命中、工具请求和短路数、峰值上下文、耗时及扣点；将摘要、子代理和重试计入整轮，并核对报告中的关键事实和来源。结果用配对差值及中位数判断。

## 部署核对与回滚

MySQL 采用 create-only 迁移 `20261103_mybot_transcript_compaction.sql`，标准 schema 与启动 ensure 也包含该表。按项目既有 DBA 迁移流程执行后部署服务；本次本地实现没有执行生产迁移或部署。

本轮没有新增迁移或线上环境修改。可设置 `MYBOT_CTX_HISTORY_TOKENS=0` 关闭新历史配额投影；恢复旧 Page 被动全文注入需回退代码，不应把缺少实际证据的占位当完整答案。

独立关闭 L2：设置 `MYBOT_CTX_COMPACT=0` 并重启服务；独立关闭 L1：设置 `MYBOT_CTX_CLEAR=0`。已产生的私有归档保留以供恢复，关闭开关不删除原始证据。数据库或工作区不可用时走全文模式，输入节省可能下降；现有单次模型上限仍是最后保护。
