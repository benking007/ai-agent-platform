# myfund 自动化子系统优化需求说明书 —— Creator 引擎与动态提示词/任务契约

- 版本：v1（讨论稿，未排期、未实施）
- 日期：2026-09-05
- 状态：需求说明，供排期与实施参照；不构成代码改动
- 关联实证案例：task 73「第一手关于金银的新闻」run 861（2026-09-05 18:00 自动运行，产物质量差）；同链路 chat 会话 3682ae10（symbols 注入缺陷，仅作跨链路旁证）

---

## 1. 目的与范围

本文参考外部《自动化策略监控平台——Creator 引擎与动态提示词引擎子系统设计》，与 myfund 现有
Creator（任务构建）与执行链路逐项对比，结合实证案例定位质量差距，产出一份**可排期的优化需求清单**
（含验收标准与优先级），作为后续改造的输入。

范围：myfund 自动化任务从「用户自然语言 → 可重复执行任务」的**创建期（Creator）**与
**执行期（编排 + 动态任务契约）**。不包含 chat 会话链路（除共享缺陷旁证与 **F1 新闻双源约束**——
该约束为跨 automation/chat 的行为约定，属范围例外）、不包含 fin-data 上游修复本身。

---

## 2. 参考系统架构摘要

参考设计要点（完整见用户提供文档）：

1. **Creator 引擎**：意图解析（LLM + JSON Schema 结构化输出，歧义/缺项走澄清对话，可配置询问次数）
   → 策略定义生成器（分层 Schema：trigger / data_plan.sources / analysis_plan.steps / output，描述
   "需要做什么"而非"怎么做"，步骤可任意组合、可条件分支/循环）→ 策略存储（可版本化、可回滚）。
2. **动态提示词引擎**：每次执行时按「策略定义 + 实时上下文（日期/已取数据/历史结果/用户反馈）」
   动态生成 LLM 提示词；不做固定模板填空；只给结构约束（输出格式/标签），不限制分析角度。
3. **调度与执行**：trigger → cron 调度 → 执行编排（加载策略→取数→动态提示词→LLM→格式化→通知→记录）。
4. **数据源适配层**：统一可插拔接口，认证/限流/标准化；**数据源失效自动切换备用源**。
5. **通知与反馈闭环**：多渠道；用户反馈（点击/评分/回复）回流为策略微调信号。
6. **容错**：LLM 输出解析失败重试或降级；单次执行资源上限（token/抓取条数）；版本控制与回滚。

---

## 3. myfund 现状组件映射（对比基线）

| 参考组件 | myfund 对应实现 | 关键文件/位置 |
|---|---|---|
| Creator 意图解析 | role=creator 的 LLM 调用（输入=assemble_user_need 白名单字段） | app/automation_creator.py:482、app/agent_prompts.py:437-441 |
| Creator schema 约束 | CREATOR_SYSTEM_PROMPT（代码内）+ AGENTS.creator.md（**仅 7 行人设**） | app/agent_prompts.py:162、AGENTS.creator.md |
| 策略定义 | automation_task 行 + data/tasks/{id}/task.json（TaskDraft：objective/scope/universe/schedule/dimensions/completion_criteria/output_contract/data_requirements/parameters/unresolved/clarification） | app/build_planner.py:245-394、app/automation_creator.py:242 |
| 机读元数据 → 执行契约 | compile_task_prompt 确定性编译为「执行指引 + 汇报指引」双层 Markdown（**无动态生成，构建期一次性固化**） | app/automation_creator.py:910 |
| 调度 | scheduler.py（parse_cron/parse_daily_hm/parse_interval）+ agent-cron 轮询扫描 | app/scheduler.py |
| 执行编排 | automation_runner → 任务包 → plan（一轮 1 子任务）→ child 取数成文 → gate → finalize（合成/提炼） | app/automation_runner.py、app/automation_orchestrator.py |
| 数据源适配 | fin-data 服务端点 + ths_flash / tushare / 内部快照表（数据面由 task.json data_plan 决定，quotes.symbols 空则无预取行情） | app/agent_tools.py、data_plan.py:69 |
| 产物 | 报告 Markdown 落 {workspace}/{user_id}/artifacts/{name}_{ts}.md | app/automation_runner.py:1187、config.py:192 |
| 通知 | notify.send_notification(channel=task.notify_channel)；未配置 channel 则不推送 | app/automation_runner.py:1864、app/notify.py |
| 反馈闭环 | **无**（无评分/点击/回复回流） | — |

---

## 4. 实证案例复盘（为什么产物质量差——根因链，含行号证据）

### 4.1 案例：task 73「第一手关于金银的新闻」，run 861（2026-09-05 18:00:13–18:02:51）

任务要求「收集第一手关于金银的新闻」，产物却是一份以 **8 月旧闻为"结论"** 的报告：新闻索引停在
2026-08-29，运行日 9/5 当天无任何新闻；token 超预算后走 emergency 降级模板，连成稿器都没运行。

根因链（每环均有落盘证据）：

| # | 环节 | 事实 | 证据位置 |
|---|---|---|---|
| 1 | 用户输入极简 | name=description=「收集第一手关于金银的新闻」，无 symbols、无模板 | automation_task id=73 |
| 2 | **creator LLM 输出格式失败** | unresolved[0]：`creator 输出含 prose、markdown 围栏或非 JSON 前后缀`（blocking） | task.json creator_task_draft.unresolved |
| 3 | 严格解析零容错 → 整单作废 | _strict_json_object 要求首 `{` 尾 `}`，无剥围栏/重试 | app/automation_creator.py:95 |
| 4 | 落入确定性 fallback | generate_prompt 见 objective 缺失 → fallback_task_draft(task_row) | app/build_planner.py:196-205、automation_creator.py:588 |
| 5 | **资产词表盲区 → generic 维度** | objective「金银」未命中 gold 正则（黄金\|金价\|贵金属\|伦敦金\|现货金…）→ asset_research=False → 必答问题退化为「关于『X』当前证据支持的核心结论是什么？」（source=inferred 0.7） | automation_creator.py:650-672、task.json required_dimensions |
| 6 | 数据面空洞 | CUSTOM 不在 TYPE_SPECS → 不抽 data_plan；normalize_data_plan 纯关键词：quotes.symbols=[]、无任何金银标的行情预取（仅 news=true） | build_planner.py:245-294、data_plan.py:69 |
| 7 | 执行期无当日新闻 | child 现搜 ths_flash：'金银'仅 2 条（8/6、8/11）；global news 当日无金银专项 → 用 8 月旧闻拼结论 | run861 children/*/derived/tool_outputs |
| 8 | 3 轮 child 全 partial、零 success | round1/2 内容雷同重复；round3 只补 gap 不答主问题；gate retry 至第 3 轮才 finalize | round_0*_gate.json（term 全 partial） |
| 9 | **token 超预算 → 成稿器未执行** | input 47.9 万 > 预算 40 万；errors：`synthesis: final synthesis token reserve unavailable`、`distill: …` → emergency deterministic 模板 | finalization.json |
| 10 | 状态语义失真 | DB run status=success（实际 emergency/partial 产物），warning 仅列两个 gap；report_quality 77 分 advisory 但 UI 不展示 | run 861 行、report_quality.json |

### 4.2 实证补充（2026-09-05 23:20 之后，task 74/75 两连败）

AGENTS.creator.md 改版（114 行新版模板）落地后新建两个任务，creator 仍全部失败，且暴露三个新证据：

| # | 任务 | 事实 | 证据 |
|---|---|---|---|
| 1 | 74（AAPL，08:39）/ 75（中际旭创，23:20） | **creator backend=flash，两次调用均输出 prose/围栏**（unresolved[0] 同款 blocking 错误），改版模板（prompt 层）对 flash 无效 | user_point_transaction `build:74/75:*:prompt` model_key=flash；task.json creator_task_draft.unresolved |
| 2 | 75（中际旭创） | fallback 命中 decide_adaptive_research 资产研究分支，但 objective 无代码、类型模糊 → 输出 **4 条基金/组合通用维度**（持仓结构/风格集中度/供需政策/风险失效），与「机构一致预期 EPS」需求错位——用户详细约束只活在 objective 文本，没进必答问题 | task.json required_dimensions |
| 3 | 74（AAPL） | fallback 走 generic 分支时把**整段 description 原样塞进必答问题文本**（万金油外衣下的 objective 抄写） | task.json required_dimensions[0] |

归纳增量缺陷：D9 creator 模型选型不当（结构化 JSON 输出用 flash，格式失败率高）；D10 fallback 在资产类型不确定时给出与需求无关的资产维度；D11 fallback 可用 objective 全文污染必答问题。

### 4.3 跨链路旁证：chat 会话 3682ae10（symbols 注入）

同一 harness 体系的 chat 链路：前端 useChatFlow.js 向 chat_session 注入硬编码
['600519','00700','AAPL','510300']（与用户所问 600570 无关）→ 服务端 multiple_targets=4 → adaptive
决策被抬成 comprehensive → 资产类型误判为 fund+stock → child 用基金维度答股票任务 → 82s 轮次耗尽
仍 partial，551 字 answer 无任何买卖结论。**根因：任务输入被无关上下文污染 + 决策对输入噪声敏感。**
与 automation 链路共享的教训：**"输入契约不干净 → 下游决策失真"**。

### 4.4 缺陷归纳（用于第 5 节需求条目归因）

- D1 Creator 输出契约无容错（失败即整单作废，且失败对 UI 不可见）
- D2 资产/主题识别词表残缺（"金银"漏判 gold；无 topic 级关键词建模）
- D3 必答问题拆解无约束（fallback 可产出万金油问题且无质量门槛拦截）
- D4 数据面表达与真实取数脱节（data_requirements 是文本；quotes 预取依赖用户手填 symbols，creator 推断的 universe.symbols 不回流）
- D5 任务契约构建期一次性固化，无"当日/新鲜度"这类运行时语义（新闻时间窗未参数化；"当日无新闻须明说"未进验收）
- D6 编排对"无新证据"不敏感（gate 空转 retry 烧预算；synthesis/distill reserve 无硬性预留 → emergency 出口常态化）
- D7 终态语义不上浮（success/partial/emergency 不区分；quality score 不回流）
- D8 无用户反馈闭环（参考系统的"更多关注白银"式迭代无法表达）

---

## 5. 优化需求清单

优先级定义：**P0 止血**（实证缺陷直接修复，产出可验收质量）；**P1 质量**（系统性防复发 + 编排/预算治理）；
**P2 演进**（参考系统的动态提示词与反馈闭环）。

### A. Creator 引擎（创建期）

#### A1 creator 输出解析容错（P0）
- 现状：_strict_json_object 对 prose/```json 围栏/前后缀整单判废 → fallback；实证 D1（task 73 触发点），D9（task 74/75：改版模板落地后 flash 仍两连败）。
- 期望：解析前先剥离 markdown 围栏与首尾 prose（找首个 `{` 至末个 `}` 的子串）再 json.loads；
  仍失败时**带原始输出重试一次**（同 input 重试 1 次，不重复计费到用户逻辑），再失败才 fallback。
- 验收：用 task 73/74/75 原始 prompt 复现，模型输出带围栏时仍能产出合法 TaskDraft 且 objective 不丢；
  失败率（fallback 命中率）指标化后可观测（见 E1）。
- 涉及：app/automation_creator.py:95；补单测（围栏/前后缀/嵌套花括号用例）。

#### A2 资产类型/主题词表补盲与"不确定不给维度"（P0）
- 现状：fallback 与 decide_adaptive_research 的 detect_asset_types 词表不含"金银/贵金属"，"金银"
  连 gold 都识别不出（实证 D2）→ generic 维度；反向问题实证 D10（task 75）：objective 无代码、
  类型模糊时反而命中资产研究分支，输出与需求无关的基金/组合通用维度（持仓结构/风格集中度等）。
- 期望：gold/bond/macro 词表补充等价词（gold 增加 金银、贵金属、铂金、钯金、白银、银价、伦敦银 等；
  按参考设计思路将词表抽为可维护配置而非代码常量）。**资产类型不确定（无代码、无类型词、无明确
  universe）时不得套用任何资产专用维度**——退回 generic 单问题或 clarification 询问标的/类型，
  宁可少给维度，不可给错维度。
- 验收：objective 含"金银"时 decide_adaptive_research 返回 asset_research=True 且 required_dimensions
  非空（含行情/新闻维度）；对"收集 X 新闻"类目标能给出 topic 语义而非仅资产维度；
  对"中际旭创机构一致预期"这类无代码 objective，asset 分支不输出基金维度（应询问代码或给研究通用维度）。
- 涉及：adaptive 决策模块（decide_adaptive_research/detect_asset_types 所在文件）+ 词表配置文件 + 单测。

#### A3 必答问题拆解约束（P0，配合 AGENTS.creator.md 重写）
- 现状：AGENTS.creator.md 仅 7 行；无流程引导；fallback 万金油问题直接进任务（实证 D3）。
- 期望：按已提交的 AGENTS.creator.md 改写稿落地：步骤化思考（目标→对象→调度→**拆可验收必答问题**→
  数据要求→产出物形态→检查记账）；"当日无新闻须明说、不得旧闻充数"类完成标准按任务定制进
  completion_criteria；输出纪律自查（裸 JSON）。
- 验收：对同款输入（金银新闻）重建任务，required_dimensions ≥2 且非万金油模板；产物覆盖运行日。
- 涉及：AGENTS.creator.md（热生效，无代码）。

#### A4 构建期质量门槛（P0/P1）
- 现状：fallback/generic 产物直接 plan_is_ready → active，无任何质量闸门（实证 D3/D4）；D11（task 74：
  fallback 把整段 description 原样塞进必答问题）与 D10（task 75：无关资产维度）均可直接进入执行契约。
- 期望：build 尾段加契约 lint：
  ① 必答问题数 ≥1 且非万金油模板（拒绝等于「关于『X』当前证据支持的核心结论是什么」的单问题任务）；
  ② 必答问题不得等于或内含 objective 全文（拒绝 objective 抄写）；
  ③ data_requirements 非空；④ objective 有 scope 边界；
  ⑤ **creator_task_draft.unresolved 含 blocking（如 $ 格式错误）时禁 active**——不合格 → 用已修好的 creator 输出重生成 1 次或标 failed（携带原因上浮 UI），不静默 active。
- 验收：构造 generic 任务 / blocking unresolved 任务 → 构建被拒或重生成而非 active；构建失败原因在 UI 可见。
- 涉及：app/build_service.py:run_build 尾段 + app/automation_policy.py（新增 plan_lint）。

#### A5 creator 推断元数据回流（P1）
- 现状：creator 的 universe.symbols（如推断 518880/XAU 相关标的）不回流到 automation_task.symbols →
  task.json data_plan.quotes.symbols 仍空（实证 D4；run 861 行情缺口正源于此）。
- 期望：creator TaskDraft 中 universe.symbols 且 source=inferred 时，经 UI 确认（或规则放行）回填
  task.symbols 供 normalize_data_plan 预取；无法回填时必须进 unresolved 并让用户在任务详情看到。
- 验收：重建"金银新闻"任务并在 UI 确认推断标的 → data_plan.quotes.symbols 非空 → run 有行情预取。
- 涉及：build_service._merge_creator_metadata、automation.py 任务编辑 API、前端任务表单（可选）。

#### A6 策略定义可版本化编辑（P2）
- 现状：任务可 rebuild，但无"定义版本"概念；无回滚。
- 期望：task.json/definition 变更留版本快照，支持回滚到历史版本（对齐参考系统 strategy versioning）。
- 验收：修改任务定义 → 生成 v2；一键回滚 → 执行回到 v1 语义。
- 涉及：automation.py（definition 版本表或快照列）+ 前端任务编辑。

#### A7 creator 模型选型与 JSON 模式（P0/P1，实证 D9）
- 现状：role=creator 实际调用 backend=flash（user_point_transaction 实证 task 74/75 均为 flash），
  结构化 JSON 输出（禁围栏/prose）在 flash 上两连败；AGENTS.creator.md 改版（prompt 层）未改变行为。
- 期望：creator 角色改用格式遵循更强的模型（deepseek-v4-pro）或开启 JSON mode/response_format；
  成本与失败率取平衡（creator 调用体量小，3446/1283 token 级，换 pro 增量可忽略）。
- 验收：同输入下 creator 输出可被 json.loads 直接解析的占比显著提升（目标 ≥95%）；74/75 原始输入复现通过。
- 涉及：role→backend 解析（invoke_agent/agent_prompts resolve_backend_alias 或 llm.py role 表）；
  与 A1 解析容错互为双保险（A1 兜格式偶发、A7 降概率）。

### B. 任务契约与动态化（执行期输入）

#### B1 新鲜度/当日语义参数化（P0，配合 D5）
- 现状：执行指引无运行时参数；"新闻需覆盖运行日"这类要求不进契约；ths_flash 索引停滞时 child
  无强制信号识别"无当日新闻"，拿旧闻充数（实证 run 861）。
- 期望：任务包携带运行日/时间窗上下文；creator 或 lint 对 news 类任务注入验收项"当日无相关新闻必须
  明说并给出搜索依据（关键词/源/时间窗），不得用旧闻充数"；产物侧做新鲜度校验（见 D1）。
- 验收：运行日当天新闻源为空时，产物明确写"当日无"，且不含前一日之前新闻冒充当日结论。
- 涉及：compile_task_prompt（运行上下文注入）、执行 child 的 system prompt 降级规则（已有 a/b/c 阶梯，
  补"陈旧数据禁当当日事实"）。

#### B2 动态提示词引擎（参考系统 3.2，P2）
- 现状：任务提示词构建期一次性固化（agent_prompt_markdown 静态），执行期不注入日期/上次结果/反馈。
- 期望（演进目标，非本期）：执行期由 meta-prompt + 上下文组装器生成本次 LLM 提示词——注入运行日期、
  本次已取数据摘要、上次运行结论/缺口、用户反馈；不改变分析角度自由度，只加结构与约束。
- 验收：同任务两次运行，提示词含各自运行日与上次结果引用；token 增量受控（≤+15%）。
- 涉及：automation_runner（执行前 prompt 组装点）+ 新上下文组装模块。

### C. 执行编排与预算治理

#### C1 gate 提前终局（P0，实证 D6）
- 现状：round2 gate 已 usable=True 仍 retry；round3 child 转向补 gap 不答主问题，纯烧预算。
- 期望：gate 判定"本轮无新证据/新缺口且剩余缺口全 non_blocking"时直接 finalize_partial；
  连续两轮 child 结论实质相同（相似度阈值）即视为无进展。
- 验收：run 861 场景（新闻源停滞）应在 2 轮内终局，token 消耗显著下降（目标 ≤60% 现值）。
- 涉及：automation_orchestrator gate/round 决策。

#### C2 预算分层硬预留（P0，实证 D9）
- 现状：child 轮吃到 47.9 万 input > 预算 40 万，synthesis/distill reserve 耗尽 → emergency 模板。
- 期望：预算在 plan 时即分层预留（child 上限 < 总预算 - 成稿预留 - 兜底），child 达自身上限即停
  （partial），成稿器 reserve 不可被 child 挪用。
- 验收：任意 run 的 finalize 不再出现 "token reserve unavailable"；emergency 出口触发率趋零。
- 涉及：automation_runner/finalization 预算记账与分配。

#### C3 终态语义上浮（P0，实证 D10）
- 现状：run status=success 掩盖 emergency/partial；report_quality 分数不回流任务/UI。
- 期望：run 终态区分 success / partial / emergency（或带 quality band），任务列表/详情/通知可见；
  report_quality score 写入 run 元数据并上浮（advisory 降级需明示）。
- 验收：emergency 产物在 UI 标记而非 success；历史 run 861 显示为 emergency+低分。
- 涉及：automation_runner 终态写库、automation 状态 API、前端任务运行列表、notify 文案。

### D. 数据源与产物

#### D1 产物新鲜度校验（P0/P1）
- 现状：无机制阻止旧闻成"结论"（实证 run 861）；report_quality 的 topic_alignment/numeric 评分已存在
  但仅 advisory、不阻断。
- 期望：finalize 前对 news 类任务做新鲜度校验（报告引用新闻的最晚日期 vs 运行日，缺失即降级 partial
  并显式声明）；report_quality band<阈值 时状态与通知如实反映。
- 验收：旧闻充当日结论的报告会被标记并提示"数据截至 X"。
- 涉及：finalization 校验器 + report_quality 触发规则。

#### D2 数据源备用与停滞告警（P1，对齐参考 3.4）
- 现状：ths_flash 金银索引停滞（8/29）无告警、无自动换源（实证 run 861；MEMORY 已有 fin-data 备用
  源经验：web-quote/realtime-quotes 兜底）。
- 期望：新闻源适配层支持备用源自动切换（源健康度/最新索引日期探测，停滞超 N 天告警并尝试备用）；
  与现有 fin-data 多源兜底模式一致。
- 验收：模拟 ths_flash 停滞 → run 自动尝试备用新闻源，或产出"源停滞"明确声明而非静默旧闻。
- 涉及：agent_tools news 适配器 + 源健康探测。

#### D3 通知渠道配置化（P1）
- 现状：task 73 notify.channel=未指定 → 产物仅落盘不推送；notify 参数在 creator 中常为 null。
- 期望：创建向导/任务详情提供渠道配置（IM/邮件/webhook），缺省时任务列表提示"未配置通知"；
  渠道缺失在 unresolved 记账并在 UI 显性提示（对齐参考 output.channel + clarification）。
- 验收：新建任务不配渠道时 UI 有提示且可后补；配置后 run 完成推送摘要（summarize 已有）。
- 涉及：automation_task.notify_channel 的表单链路、前端任务编辑。

### E. 治理与可观测

#### E1 creator 质量指标（P1，实证 D1 附带）
- 现状：creator 失败（prose/围栏）只写进 task.json unresolved，UI/运营不可见，无法统计。
- 期望：creator 调用落指标：LLM 输出格式失败率、fallback 命中率、万金油维度率、平均必答问题数；
  建任务/构建页可见或至少日志+看板可查。
- 验收：一周内可出 creator 失败率趋势；task 73 类构建在指标上有据可查。
- 涉及：构建日志结构化 + 指标落点（沿用现有 charge_llm_result/observability 通道）。

#### E2 反馈闭环（P2，对齐参考 3.5）
- 现状：无评分/点击/回复回流。
- 期望（最小可行）：报告底部"有用/无用 + 一句话追问"→ 沉淀为该任务 params/偏好（如"多关注白银"），
  下次构建或执行注入；远期支持策略自动微调。
- 验收：对任务给一次反馈 → 下次运行提示词/数据要求体现该偏好。
- 涉及：产物 UI + 反馈落点 + 任务偏好存储 + 执行期注入（依赖 B2）。

---

### F. 跨链路通用约束（automation + chat 共享）

#### F1 新闻/资讯类双源硬约束：内部源优先 + web 搜索必须（P0，用户 2026-09-06 确立）
- 现状/实证：run 864（task 76 金银快讯）child 白名单含 `news`（自带停滞探测与网页切换）与
  `web_search`/`web_fetch`（automation_config tool_groups 全开），但 child 按
  AUTOMATION_CHILD_SYSTEM_PROMPT 引导走 `fin_data_catalog → fin_data_query` 直查底层端点，
  ths_flash 停滞时得到空结果即写"当日无"收尾，**内置 web 兜底全程未触发**；chat 侧 executor 虽有
  "先换源"降级阶梯但非强制。用户据此确立：资讯/快讯/新闻/消息类取数，无论 automation 还是普通 chat，
  都必须"内部数据源新闻优先 + web_search 新闻源补充"。
- 期望（约束语义）：
  ① 先查内部新闻源（ths_flash / aspd 7×24 等 fin-data 源），内部源结果优先采用；
  ② **无论内部源是否有结果，都必须再执行一次 web_search 补充当日外部新闻**——web 为强制项，非内部源
     空时的可选兜底；
  ③ 双源结果都入产物并标注来源与口径（内部源 vs web，含日期）；内部源停滞/为空时，web 是唯一事实来源；
     禁止仅凭内部源空结果写"当日无"，禁止"当日无"不带任何搜索证据；
  ④ 适用面：automation child、chat executor（含资讯类问答）、news 工具层与 gate 验收统一口径。
- 验收：克隆 run 864 场景（ths_flash 停更）重跑——child 至少一次 web_search，报告含当日外部新闻来源；
  chat 发"今天金银有什么新闻"类问题——回复含 web 当日来源，不只回内部库旧闻。
- 涉及：`app/agent_prompts.py`（AUTOMATION_CHILD_SYSTEM_PROMPT + chat executor/研究模式提示词，
  工具路由与强制项措辞）；`app/automation_policy.py`（gate：新闻类 required_dimension 的结论若含
  "无/当日无"且证据中无任何 web_search/web 来源 → 判 retryable 缺口）；`app/agent_tools.py` news
  停滞切换（可选服务端强制，agent 无感）；chat 侧 executor 降级阶梯升级为强制（可选）。
- 定位：与 D2（数据源备用告警）互补——D2 治源（自动切备用+告警），F1 治 agent 行为（双源必须，
  不依赖单一源健康度）。

## 6. 分期路线（建议）

| 期 | 内容 | 预估 | 依赖 |
|---|---|---|---|
| P0 止血 | A1 解析容错、A2 词表补盲与"不确定不给维度"、A3 AGENTS.creator.md 重写、A4 质量门槛、A7 creator 模型选型、B1 当日语义、C1 gate 终局、C2 预算预留、C3 终态上浮、D1 新鲜度校验、F1 新闻双源约束 | 3–5 工作日 | 无（A3 已落地但单独无效，须配 A1/A7；A1/A2 小改） |
| P1 质量 | A5 推断元数据回流、D2 数据源备用告警、D3 通知配置、E1 creator 指标 | 1–1.5 周 | P0 的 A4 基础 |
| P2 演进 | A6 定义版本化、B2 动态提示词引擎、E2 反馈闭环 | 待 P0/P1 验证后评估 | B2 依赖 E2 数据与 C2 预算分层 |

**金标准验收用例**：以 task 73 输入（「第一手关于金银的新闻」daily 18:00）克隆任务，P0 完成后应满足：
1. 构建成功且 required_dimensions ≥2、非万金油模板（A2/A3/A4）；
2. task.json data_requirements 含"当日新闻 + 时间窗"验收项（B1/D1）；
3. 运行日新闻源停滞时：产物明说"当日无 + 搜索依据"，不把 8 月旧闻当 9 月结论（B1/D1）；
4. run 终态如实标记（emergency/partial 上浮），不再出现 success 掩盖（C3）；
5. token 消耗不触发 emergency 成稿（C2），且整体较 run 861 有量级下降（C1）；
6. 新闻源停滞时 child 至少一次 web_search，产物含当日外部新闻来源（F1 双源约束）。

---

## 7. 风险与约束

- **并行改动**：codex 子代理 P1-1（策略版本/automation task 双真源）正在改 app/automation.py、
  automation_runner.py、scripts_runner.py、strategy_contract.py、strategy_platform.py、
  docs/strategy-platform-architecture.md、tests/test_strategy_platform.py——上述条目如涉同文件须串行。
- **热生效面**：AGENTS.creator.md 每次调用实时读取，改动立即影响全部 creator 调用（5 处，见对话记录），
  上线前需用真实样例冒烟（A3）。
- **语义红线**：creator 不写执行步骤/工具名（系统分层纪律）；"高自由度 analysis_plan"（参考 3.1.2）
  与 myfund"creator 不碰执行、planner/harness 决定执行"的架构冲突——本文以 B2 动态提示词承接
  "高自由度"诉求，不在 creator 引入步骤编排，避免双源。
- **数据源**：ths_flash 停滞属上游，D2 只能缓解声明与换源，根治依赖 fin-data 侧补数（不在本期）。

---

## 附：与参考设计差距速查表

| 参考能力 | myfund 现状 | 差距级别 | 对应条目 |
|---|---|---|---|
| 意图解析 + 澄清对话 | LLM 抽取，clarification 仅限 objective/schedule | 中 | A1-A3、E1 |
| 分层策略定义（做 what 不做 how） | TaskDraft 单层 + 双层 Markdown | 低（架构已对齐） | — |
| 策略版本化/回滚 | 无 | 高 | A6 |
| 动态提示词引擎 | 无（构建期固化） | 高 | B2 |
| 数据源备用/自动切换 | 部分（fin-data 多源兜底，新闻源无） | 中 | D2 |
| 执行预算/资源上限 | 有总预算但无分层预留 | 中 | C2 |
| LLM 输出解析容错 | 无（整单判废） | 高（实证） | A1 |
| 通知多渠道 | 单一 notify 通道，未配置即不推送 | 中 | D3 |
| 用户反馈闭环 | 无 | 高 | E2 |
| 执行质量可观测 | report_quality 存在但不回流 | 中 | C3、E1 |
