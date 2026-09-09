# myfund「全市场条件选股」路由判别 + 分析指南注入去重 设计（v0.4 定稿）

> **状态：已退役，仅作历史设计归档（2026-09-09）。** screen 路由与候选绑定
> 已从 chat/automation 产品执行链移除；下文不再是当前实施计划。

- 版本：v0.4（2026-09-08），吸收 codex 三轮 review（含第三轮最小修订集 6 条）；设计定稿，进入实施排期
- **设计红线（稳定性优先，实施期逐条核验）**：
  ① 非 screen 任务执行路径与输出零变化（canonical JSON golden bytes 级）；
  ② 一切路由/去重变更在 feature flag + shadow + 灰度后生效，可回退；
  ③ 缺省安全：字段缺失按旧行为；显式非法值在保存/创建处失败；脏 card_config 只失效 screen 路由，不阻断普通模板读取；
  ④ 已识别 screen 而能力未就绪 → typed unsupported 终态（禁模型调用/重试/generic partial/记忆/计费）；
  ⑤ 不改写历史 automation version / strategy revision / package 快照（迁移走新版本+显式 rebind/rebuild）；
  ⑥ shadow 全链路隔离：分类/适配/序列化/埋点任一步失败被吞掉并记录，不改变原 route/状态码/响应时限。

---

## 1. 目标
1. 全市场条件选股/扫描类任务识别为独立**意图**（与 depth 正交），走批量筛选路由；
2. 分析指南同 run 不重复全文注入，每个消费者实际收到所需内容（非"已加载"标记）；
3. 意图分类以可测规则/显式元数据为主；非 screen 任务行为零变化。

## 2. 意图与执行配置模型

```
RequestIntent = task_creation | asset_analysis | screen | aggregate | portfolio   // 入口态，不持久化
depth         = quick | focused | comprehensive                                     // 仅对分析段/asset 研究有意义
ExecutionProfileV1 = { execution_kind, subject_type, subject_scope, pipeline,
                       requires_advice_safety, analysis_topk, schema_version }      // 持久化执行配置（原子）
execution_kind ∈ screen_only | screen_then_analyze | screen_then_aggregate |
                 market_aggregate | portfolio_diagnosis | single_asset_research
```

- `task_creation` 仅入口 guard；**创建出的可执行任务必须持久化 ExecutionProfileV1**；
- intent 与 depth 正交；非 screen 任务 AdaptiveResearchDecision.as_dict() 输出与现有 canonical JSON
  **逐字节一致**（新路由数据走独立 RoutingDecisionV1 envelope，不塞 as_dict）；
- 命名统一 single_asset_research。

### 2.1 ExecutionProfileV1 投影链（权威源与迁移）
```
task_template.card_config（作者维护，保存时必填+枚举校验）
  → TaskDraft（TaskDraftSemantics 白名单+execution_profile 字段）
  → automation_task.definition（模板创建即快照）
  → strategy_revision.definition_json（绑定策略的任务以**不可变 revision** 为权威，strategy_platform.py:457）
  → 磁盘 package（已构建任务 package 优先，scripts_runner.py:483）
  → runtime（agent_orchestrator/runner 消费）
```
- 投影为**显式映射**，各环节以最近一次合法投影为准；字段投影目前是手工白名单（automation.py:525、
  build_planner.py:524）——改为统一 profile 投影函数，单点维护；
- 迁移规则：历史任务经**新 task version / 新 strategy revision（rebind）/ package rebuild / 受控 runtime
  overlay** 迁移；**不得改写历史快照**；迁移期缺失 execution_kind 的旧任务按旧行为执行（screen 路由不生效），
  记录 legacy_missing_execution_profile；
- 字段拆分：analysis_subject 不再混用，拆 `subject_type(asset|sector|portfolio|market)` +
  `subject_scope(candidate_ref|universe|watchlist)` + `analysis_topk`；
- 校验策略：保存/创建处强校验（显式非法失败）；历史脏 card_config 只失效 screen 路由，不阻断模板读取；
  schema_version 记录后，写入验证随版本逐步收紧。

## 3. 判别流程、分类器与续接状态机

### 3.1 判定优先级（顺序即状态机）
1. **task_creation guard**（@auto 语义，永不进 screen）；
2. 正在执行任务：取 ExecutionProfileV1（automation 触发/续跑）；
3. 当前句显式否定/重定向 → 按新目标重判；
4. continuation-only → 继承上轮 RoutingDecisionV1 + CandidateSnapshot；
5. 剥离 @auto 后的**原始用户文本**（stored_message；不得用混入自动化上下文的 prompt_message）跑纯分类器；
6. 未命中 → 现有 adaptive asset research 原路。

### 3.2 续接状态机（RoutingDecisionV1 持久化：intent + candidate_snapshot_id/hash/as_of + reason_codes）
| 输入 | 行为 |
|---|---|
| "继续/接着"（无新目标条件） | 继承上轮 intent + 快照 |
| "把刚才前三只深入分析" | 复用 CandidateSnapshot，不重筛 |
| "再看另一只 XX" | 转 single_asset_research（原句重判，脱离快照） |
| "重新筛一下" | 丢弃旧快照，生成新 ScreenSpec（同条件重跑） |
| "继续筛选并增加条件 X" | 生成新 ScreenSpec；合并旧条件 = 显式规定（默认：同 as_of 下追加 AND） |
| "追加条件并指定子集 XX" | 新 ScreenSpec + 子集限定（universe 收窄为指定标的） |
| 快照为空/失败/过期 | 回执原因；不静默重筛 |
| K>N（分析请求超过快照数） | 分析可用 N 只 + 列出未覆盖候选，等待指定 |
| "不筛了，看 XX" | 转 single_asset_research |
| 无效/歧义 | 回 adaptive 原路（负例优先） |

- hook 点：chat.py:1654/1908 意图层插入于 retarget_research_decision 之前；
  判定输入 = 剥离 @auto 的原始句（chat 管线 @auto 在路由前剥离，原句存 stored_message）；
- 不修改 AdaptiveResearchDecision.as_dict()（orchestration_core.py:61），RoutingDecisionV1 独立持久化。

### 3.3 纯分类器
- 输入：原始句（剥离 @auto）+ adapter 解析实体（security_catalog/自选读取在 adapter 层；纯函数只收不可变输入）；
- 输出：`{intent, primary_reason_code, evidence_codes[], resolved_entities[]}`；
- 词法边界：NER 由 adapter 提供；分析性动词整句判定；否定句显式优先；混合意图 → screen_then_analyze
  （不靠负例排除）；
- golden table：15 模板固定导出 fixture + ≥30 正负例（否定/比较/续问/混合/单股/代码），confusion matrix 单测。

## 4. 生产模板迁移表（v0.4 修正：screen_only=5，全列 ExecutionProfileV1 字段）

| 模板 | execution_kind | subject_type | subject_scope | pipeline | requires_advice_safety |
|---|---|---|---|---|---|
| breakout_20d | screen_only | asset | universe | screen_list | 否 |
| multi_ma_bullish | screen_only | asset | universe | screen_list | 否 |
| growth_accelerator | screen_only | asset | universe | screen_list | 否 |
| hist_valuation_cheap | screen_only | asset | universe | screen_list | 否 |
| cash_cow_real | screen_only | asset | universe | screen_list | 否 |
| ma_quarter_break | screen_then_analyze | asset | topk | screen_list | 是（prompt 含"可试仓"） |
| weekly_turn_corner | screen_then_analyze | asset | topk | screen_list | 是 |
| ten_day_slash | screen_then_analyze | asset | watchlist→topk | screen_list | 是 |
| big_money_flow | screen_then_analyze | sector | group | screen_group | 否 |
| sudden_heavy_volume | screen_then_analyze | sector | group | screen_group | 否 |
| continuous_climbing | screen_then_aggregate | sector | group | screen_group | 否 |
| market_breadth | market_aggregate | market | universe | aggregate | 否 |
| high_low_alert | portfolio_diagnosis | portfolio | watchlist | aggregate | 是 |
| sector_traffic_light | portfolio_diagnosis | portfolio | watchlist | aggregate | 否 |
| ma_flat_lie | single_asset_research | asset | single | — | 否（禁入 screen） |

- 保存/发布强校验；同 kind 不同 subject 走不同执行器；requires_advice_safety=是 的分析段保留完整指南边界；
- 仓库内提交**脱敏 fixture**：15 模板 key + prompt hash + expected ExecutionProfileV1，纳入 CI。

## 5. ScreenSpecV1 与 StagePlanV1（独立阶段产物）

### 5.1 职责划分
- 持久化事实源 = TaskDraft 既有 `universe`（TaskUniverse）+ `conditions`（含全部现存形态：
  list 形态、`{logic,preset}`、`{logic,preset,custom,action}`——编译器全适配）；
- ScreenSpecV1 = 确定性**编译产物**（运行时生成，不落库为独立持久模型）；
- 执行边界：myfund 负责解析/编译/校验；fin-data 负责批量执行 `POST /api/v1/screen/execute`；
  现有 GET `/api/v1/realtime/conditions` **行为与错误语义不变**（不收窄），仅规定新编译器可将单 preset
  完全匹配作为优化快路；
- **ScreenSpec 与最终 execution_kind 不一一绑定**：screen_only / screen_then_analyze /
  screen_then_aggregate / 部分 portfolio 任务都可产出 ScreenSpec 作为阶段一。

### 5.2 ScreenSpecV1
```
{ schema_version:1, stage:"screen", kind:"screen_only"|"screen_then_analyze"|"screen_then_aggregate",
  universe: TaskUniverse, as_of:"YYYY-MM-DD"(交易日归一，回执显式给实际 as_of),
  logic:"AND"|"OR", predicates:[{field_id, op, window, unit, value, missing:"drop"|"flag"}],
  sort:{field_id, direction}, limit, scope:"A" }
```
- 谓词注册表：field_id↔数据源（kline_local/财务/因子库/资金/实时 conditions）；source 由注册表决定，
  自由文本不得提供；AND/OR、谓词上限、fail-closed（不支持的谓词整体拒绝，回执列未支持子句+已解析部分）；
- 复权/窗口/日期/单位（万元 vs 元）/聚合/排序/limit 语义显式；模板保存时预编译校验；
- 执行回执：每谓词 executed/unsupported、数据时间、总扫描数、截断、部分失败、空结果原因。

### 5.3 StagePlanV1（二阶段调度契约）
```
StagePlanV1 = { stage:"analyze"|"aggregate", depends_on: snapshot_id,
  assignments:[{subject_type, subject_scope(candidate_ref|group_keys|symbols),
                analysis_topk, guide_type, profile_ref}] }
```
- stage barrier：阶段一（确定性筛选）冻结 CandidateSnapshot 后才生成 StagePlanV1；
- 子任务 assignment 需承载 stage/depends_on/subject/symbols（现归一化丢弃，见 §6 改造）；
- 批量 assignment（Top-K 默认 ≤10 单 assignment 承载），非每股一 child。

## 6. 两阶段执行与失败策略

```
阶段一：ScreenSpecV1 → CandidateSnapshot {candidates:[{subject_key,score,evidence}],
        as_of, conditions_ast, coverage, truncated_count, empty_reason?}
阶段二（stage barrier 后）：StagePlanV1 → 候选绑定 assignment → 批量派发
```
- 失败策略（稳定性红线）：
  - 能力关闭/编译失败 → typed unsupported 终态（reason_code+已解析部分），**禁 generic harness/重试/降级 partial**；
  - 阶段二失败 → 仅回 typed partial（保留 CandidateSnapshot 引用）或严格候选绑定的单 agent；
    **禁止拿原始全市场 prompt 回退 asset research**；
  - 空集/部分失败 → 回执空因/标注，不静默；
- 续问：CandidateSnapshot 入 run 目录，RoutingDecisionV1 引用（§3.2），"前 K 只深入分析"不重筛；
- 全量候选塞 symbols 超限 → 快照+Top-K 机制（不注入全量）。

## 7. 指南注入去重：GuideBundle v0.4（运行快照）

### 7.1 原则
- **父流程一次读取** source，生成带 `content_hash(sha256)/revision_id` 的不可变 bundle 运行快照；
  所有子 agent 只消费该快照；压缩恢复按 hash 读运行产物（不重读源）；
- 源解析沿用现有函数式 resolver 链（analysis_guidance.py:63：strategy revision 优先→资产 guide→generic
  fallback）；Bundle 不得改变该优先级；contract/module/全文三类读取在**父侧聚合为一次源读取**；
- 指标拆三个独立计数：`source_read_count` / `view_build_count` / `consumer_injection_count`
  （"物理读取"=源指南读取，非子进程读 bundle artifact）。

### 7.2 双 hook 与注入路径
- hook-1（plan 前）：构建不可变 GuideSnapshotSet（候选 guide_type），planner 只收 manifest（索引+版本）不收全文；
- hook-2（plan 后、child dispatch 前）：从 snapshot 生成 assignment-specific view
  （common core + market profile + sections），经受信 system 上下文注入；
- run_agent 已支持 system_extra（agent_runtime.py:1442）——补 automation 包装层透传
  （automation_runner.py:783）；chat 侧与 agent_orchestrator.py:633/2080/2143 对齐；
- screen_then_analyze：候选快照后、阶段二 plan 前按 subject 加载。

### 7.3 Bundle 分层与兼容
- common core（数据治理/来源/AH美股差异/建议边界/输出结构，不可裁剪）+ market profile（A/H/美/ETF）+
  assignment sections + output contract/required_dimensions + 元信息（version/sections/built_at/run_id）；
- 缓存：top-level run single-flight（键=run_id+guide_type+market+sections+hash），无全局"最近 hash"；
  同 run 热更新不换 hash；下一 run 自然换；
- 工具：`load_analysis_guide(guide, sections?, version?)` 向后兼容单参；现有单 run_agent 同参去重
  （agent_runtime.py:663）保留最内层兜底；
- screen_only / market_aggregate：全量个股指南注入 = 0（<1KB screen policy：时点/口径/空值/来源/建议边界）。

## 8. 发布顺序（稳定性 rollout）
```
0. 兼容读取：schema 只加不收紧；历史脏数据不阻断读取（flag 全关）
1. 隔离 shadow：判别器/编译器旁路（全 try/except 限时），记录 RoutingDecisionV1 差异，不改执行
2. 小批迁移/重建：15 模板回填 ExecutionProfileV1（card_config）+ 新 task version/rebind/rebuild（不改写历史）
3. 收紧验证：按 schema_version 开启保存/创建强校验
4. 开启路由：screen_only 5 模板灰度（feature flag）→ portfolio/aggregate → stage barrier +
   screen_then_analyze/aggregate（GuideBundle 正确性必须先于此）→ 自由文本（golden table 达标后）
5. guide 指标优化（source_read/view_build/consumer_injection 审计）
```
- 全程独立 feature flag（路由开关/bundle 开关）；flag 关闭新路由但**不撤销已执行的迁移/校验**——
  故迁移放在 flag 开启前的小批、可控步骤；
- typed unsupported 分支在 AgentRunSpec 创建前（§6）。

## 9. 分期
| 阶段 | 内容 | 依赖 |
|---|---|---|
| A | ExecutionProfileV1 六处契约（§2.1）+ 15 模板回填 fixture + 兼容读取 | — |
| B | 隔离 shadow（判别器/编译器旁路 + RoutingDecisionV1 埋点） | A |
| C | 能力层：POST screen/execute + ScreenSpec/StagePlan compiler + GuideBundle 双 hook | B |
| D | screen_only 灰度（5 模板）+ job181 fixture 复跑（CI fixture，非 live） | A–C |
| E | stage barrier + screen_then_analyze/aggregate + portfolio/aggregate 灰度 | D |
| F | 自由文本 + guide 指标审计 | E |

## 10. 验收（发布阻断测试 + 常规测试；CI 只用 fixture）
发布阻断（不过不发布）：
1. 模板保存验证：缺/非法 ExecutionProfileV1 保存被拒；历史脏 card_config 不阻断读取；
2. TaskDraft 白名单透传 execution_profile；strategy revision/rebind/package 重建后 profile 一致；
3. @auto 前端 buildAutoMeta → proposal（可信 meta 胜出）→ definition 全链路 profile 不丢；
4. 已识别 screen + 能力关闭 → typed unsupported（断言无模型调用/无 generic partial/无记忆沉淀）；
5. 非 screen：adaptive decision canonical JSON golden bytes 与基线一致（test_chat_depth_inheritance 扩展）。
常规：
6. 分类器 confusion matrix（15 模板 fixture + ≥30 正负例）；ma_flat_lie/@auto 创建永不进 screen；
7. screen_only：全量指南 consumer_injection_count=0；
8. source_read_count ≤1 per (run, guide, market, sections, hash)；同 run 热更新不换 hash/下 run 换；
   多进程 single-flight 无串扰（并发测试）；
9. 压缩/repair 按 hash 重水化（test_runtime_context.py 扩展 seam）；
10. compiler：job181 三谓词逐谓词 evidence；空集/截断/部分失败回执；全 legacy conditions 形态适配；
11. orchestrator：stage barrier、Top-K 批量、续问不重筛（§3.2 全态表）。

## 11. 风险与边界
- 稳定性专项（并入红线）：非 screen 不全局强制必填；不改写历史版本；as_dict 原形；分类器用原始句；
  脏 card_config 只失效 screen；shadow 全隔离；unsupported 终态不进 generic harness；Stage2 失败 typed
  partial 或候选绑定单 agent；realtime GET 不收窄；迁移与 flag 分离；
- as_of 交易日归一显式回执；screen 端点 A 股限定（港股/美股走原路由并明确不支持）；
- 自由文本只收 DSL 子集（未支持子句+已解析+修正示例）；交易建议类模板分析段保留完整指南边界。
