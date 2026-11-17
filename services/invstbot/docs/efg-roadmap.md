# E/F/G 阶段规划侦察路线（v1.1）

> **状态：screen 相关路线已退役，仅作历史规划归档（2026-09-09）。** 文中
> CandidateSnapshot、stage barrier、screen client 与灰度计划不再对应当前产品链。

- 侦察日期：2026-09-09
- 只读基线：`HEAD=27a65f7e2b9f453bcc4bbad71c99d73e36c9c459`
- 设计事实源：`docs/screen-routing-guide-dedup-design.md` v0.4 全文，尤其 §4、§5、§6、§8、§9、§10
- 代码范围：`services/invstbot` 与相邻 `services/fin_data` 的 screen 执行端点
- 边界：本轮仅生成本文档；不改业务代码、不改 DB、不 commit/push
- v1.1 修订：按 2026-09-09 最终可见 worktree overlay 刷新 C1/C2、模板声明、allowlist、job181 与测试环境事实；未把未提交/未复跑内容写成 HEAD 已完成。

证据分层：上面的 SHA 是已提交基线；另有未提交 worktree overlay。v1.1 核验时 overlay 包含 fin-data 的 as_of、PE 分位和两个后续 screen-only 模板字段实现，以及 myfund 的模板结构化投影、task/kind allowlist、job181、sort/labels 和 `breakout_20d`/`multi_ma_bullish`/`growth_accelerator` 三个完整声明。本文把它们标作“在途”，不等同于 HEAD 已落地、生产已迁移或最终测试已通过。

## 1. 结论先行

1. 设计 v0.4 §9 的正式阶段只有 **A–F，没有 G**。当前讨论中的 “E/F/G” 不能直接当成设计阶段名：
   - 讨论口径 `E=screen_only 灰度` 对应设计 **D**；
   - 讨论口径 `F=自由文本 screen + guide 指标审计` 对应设计 **F**；
   - 讨论口径 `G=聚合/portfolio_diagnosis + C3b 注入切换` 被设计拆在 **E**（聚合/portfolio）与 **C 的 GuideBundle 未完成部分**（C3b）中。
2. 提交名中的 `D1/shared/D2/D3` 也不是设计 §9 的 D：它们实现的是 CandidateSnapshot/assignment 契约、automation/chat stage barrier 与续问，主要覆盖设计 **C 的 StagePlan 周边**及设计 **E 的一部分**。
3. 已落地组件包括：ExecutionProfileV1 核心投影、分类器 shadow、ScreenSpecV1 compiler、fin-data `POST /api/v1/screen/execute`、C3a GuideSnapshot observation、CandidateSnapshot、automation barrier、chat 候选绑定与续问。
4. 按 §9 每一行的完整目标和 §10 验收判断，**当前没有一行可以宣布全阶段完成**：A 仍缺其余 12 模板 fixture/声明，B 缺 compiler shadow，C 缺共享 StagePlanV1 与 C3b，D 虽已有 3 个完整声明及 job181 本地复跑材料，但缺最终测试证据、真实 CI workflow 和五模板逐只灰度，E 只完成 asset 两阶段骨架，F 尚未进入权威路由。
5. 当前 overlay 中严格声明完整且 C1/C2 字段已对齐的目标模板为 `breakout_20d`、`multi_ma_bullish`、`growth_accelerator`（3/15）。后两者是“完整声明已登记、待测试/灰度”，不是已上线；首批生产 allowlist 仍只能放 `breakout_20d`，不能把 3 个声明完成解释成 5 模板已可灰度。

## 2. 阶段命名映射

| 名称来源 | 名称 | 实际含义 | 本文采用的称呼 |
|---|---|---|---|
| 设计 v0.4 §9 | A | ExecutionProfileV1 六处契约、15 模板 fixture、兼容读取 | 设计 A |
| 设计 v0.4 §9 | B | classifier/compiler 隔离 shadow 与 RoutingDecisionV1 埋点 | 设计 B |
| 设计 v0.4 §9 | C | POST screen/execute、ScreenSpec/StagePlan compiler、GuideBundle 双 hook | 设计 C |
| 设计 v0.4 §9 | D | 5 个 screen_only 模板灰度、job181 CI fixture 复跑 | 设计 D（讨论口径 E） |
| 设计 v0.4 §9 | E | stage barrier、screen_then_analyze/aggregate、portfolio/aggregate 灰度 | 设计 E（讨论口径 G 的聚合部分） |
| 设计 v0.4 §9 | F | 自由文本 screen、guide 三指标审计 | 设计 F（讨论口径 F） |
| 当前提交名 | C1/C2/C3a | ScreenSpec compiler / fin-data endpoint / GuideSnapshot observation | 组件名，不是 §9 阶段 |
| 当前提交名 | D1/shared/D2/D3 | assignment/CandidateSnapshot / client+flags / automation barrier / chat binding+续问 | 实现批次名，不是设计 D |
| 讨论口径 | G | aggregate/portfolio_diagnosis + C3b 灰度 | 拆回设计 E + C3b |

后续派工、PR 和发布记录必须同时标注设计阶段与组件名，例如：`design-D / screen-only-canary`、`design-C / C3b`，禁止只写“D 阶段”。

## 3. 阶段—现状对照表

| 设计阶段 | 目标 | 已落地 | 缺口 | 阶段结论 |
|---|---|---|---|---|
| A | ExecutionProfileV1 经 template → TaskDraft → automation definition → strategy revision → package → runtime 投影；15 模板脱敏 fixture；兼容读取 | HEAD 中 `app/execution_profile.py` 已定义契约/投影/解析优先级；`app/automation.py`、`app/build_planner.py`、`app/strategy_contract.py`、`app/scripts_runner.py` 已透传；legacy 缺字段仍兼容；非 screen canonical JSON 有 byte golden。worktree 在途代码另补了结构化 screen 字段投影，并为 `breakout_20d`、`multi_ma_bullish`、`growth_accelerator` 登记完整声明 | 生产只读盘点仍只有 `breakout_20d` 具备既有 profile，其余为迁移前数据；overlay 的启动补缺不是已执行生产迁移。仍缺其余 12 模板 registry/fixture，显式 profile 的跨字段完整性和 strategy revision `definition_hash` 一致性未封口 | **3 个完整声明在途，设计 A 未完成** |
| B | 纯分类器与 compiler 全链路隔离 shadow，记录 RoutingDecisionV1 差异，异常/超时不影响旧路径 | `app/intent_classifier.py` 有纯分类器、300ms 上限、异常隔离；chat 用原始 `stored_message`；automation/chat 都记录 shadow；`AdaptiveResearchDecision.as_dict()` 未改 | `run_routing_shadow()` 只做 entity adapter/classify/serialize/compare，没有尝试 ScreenSpec 编译；没有 15 模板 + ≥30 正负例 confusion matrix；当前混合语句含“分析”会被 guard 成 `asset_analysis`，与设计要求的 `screen_then_analyze` 不一致 | **classifier shadow 已落地，设计 B 未完成** |
| C | C2 POST、ScreenSpecV1/StagePlanV1 compiler、GuideBundle 双 hook 与运行快照 | C1 `app/screen_spec.py`、C2 fin-data endpoint 已落地；worktree 已同步 `ma_slope`、`ma5_vs_ma60`、`revenue_growth_acceleration`、`netprofit_growth_yoy`，并实现 as_of 数据日回退与 PE 分位；`app/screen_client.py`、CandidateSnapshot、assignment stage 字段已落地；C3a 在 chat planner 前 observation | 上述 overlay 尚无最终可信 PASS 汇总；没有共享、第一类的 `StagePlanV1` 模型/validator，automation/chat 各有一套 plan/binder；C3a 未接 automation；GuideSnapshot 未形成可按 hash 重水化的 bundle artifact；C3b view/injection 未实现 | **C1/C2 能力扩展在途，设计 C 未完成** |
| D | `screen_only` 5 模板灰度；job181 脱敏 fixture 在 CI 复跑 | automation/chat 已有主 flag + task/kind allowlist，按 run/job 冻结；`breakout_20d`、`multi_ma_bullish`、`growth_accelerator` 已登记完整声明，C1/C2 字段对齐；job181 的两侧 fixture、myfund 单测和 loopback HTTP 脚本已在 overlay | 后两模板尚未进入生产 allowlist/逐只 canary；`hist_valuation_cheap` 与 `cash_cow_real` 仍不完整；job181 fin-data replay 排序仍是 `close_vs_high desc` 而主口径为 `volume_ratio desc`，job181 fixtures 未覆盖“次日开盘关注”标签；仓库没有实际 CI workflow，最终测试证据也未留存 | **3 个完整声明待灰度，设计 D 未完成** |
| E | stage barrier；screen_then_analyze/aggregate；portfolio/aggregate 灰度 | automation D2、chat D3 已确保 asset 候选先冻结再派发；Top-K candidate binding、typed terminal、续问快照复用已落地；已有当前申万 L1 membership 映射 helper | barrier 只识别 3 个 screen kind，`market_aggregate`/`portfolio_diagnosis` 不进入新路径；group 只是候选映射，不是聚合执行能力且不是 point-in-time；watchlist/portfolio 权重未冻结成输入；多个模板的谓词/嵌套 AST/周线/财务序列缺失；`requires_advice_safety` 只存不消费；C3b 未就绪 | **asset 两阶段骨架部分完成，聚合/portfolio 未完成** |
| F | 自由文本进入权威 screen 路由；guide source/view/injection 三指标审计 | 分类器能在 shadow 识别少量高置信句式；ScreenSpec custom parser 有少量严格规则；三计数字段已定义 | shadow 决策没有 `execution_kind`/完整 `screen_request`，不能直接执行；首轮自由文本没有 universe+conditions 编译链；golden/confusion matrix 不达设计数量且混合意图规则错误；C3b 未注入，现有计数不覆盖 legacy `load_analysis_guide` 的真实读取/消费 | **未进入产品执行阶段** |

## 4. 现有事实与验收阻断

### 4.1 模板可执行性

以 `docs/template-screen-migration-table.md` 的生产只读盘点为准：

- overlay 中严格完整声明且 C1/C2 字段已对齐：`breakout_20d`、`multi_ma_bullish`、`growth_accelerator`，3/15；只有第一项是当前生产 canary 目标，后两项待测试证据和逐只灰度。
- 谓词层完整但仍缺边界能力：`ten_day_slash`（watchlist→snapshot）、`sudden_heavy_volume`（sector group/聚合）。
- 5 个 screen_only 的逐项状态：
  - `multi_ma_bullish`：已登记 `is_multi_ma_bullish + ma_slope + ma5_vs_ma60` 及升序 sort；默认 `screening`，自选池分支仍须先冻结为 snapshot；
  - `growth_accelerator`：已登记营收/净利加速度、净利润同比阈值及降序 sort；
  - `hist_valuation_cheap`：C2 已实现 PE 历史分位，但生产历史完整性不足；模板还缺 PB 历史分位、PB 正值、上市年龄；
  - `cash_cow_real`：缺连续三年经营现金流/净利润序列与最近季度同比，单期 `free_cash_flow>0` 不能替代原模板。
- C2 在至少一个谓词可执行时允许其他谓词 `unsupported` 后继续筛选。对 AND 模板这会放宽条件、产生假阳性；上线门槛必须要求所有 required predicate 均 `executed=true`，或将 C2 改成整个 spec fail-closed。

### 4.2 job 181 fixture

- fin-data 已有 SQL/loader 与 `test_screen_fixture_job181.py`；myfund 已有消费侧四份 JSON、barrier 单测和 `scripts/screen_job181_integration.sh`。后者可贯通 template → C1 → loopback HTTP C2 → CandidateSnapshot → deterministic response。
- 当前没有最终 overlay 的可信 pytest/黑盒 PASS 汇总，也没有 `.github/workflows/job181-cross-service.yml`；这些材料尚未成为自动 PR 门禁。
- 排序主口径已选 `volume_ratio desc`，myfund `template.json`/`expected_screen_spec.json` 已一致；fin-data replay 单测仍传 `close_vs_high desc`，且唯一命中样本会掩盖真实顺序差异，待测试侧同步。
- 输出主口径包含“标签”列与“次日开盘关注”。独立 stage-barrier 用例已覆盖 sort/labels 运行时，但 job181 的模板和 `expected_*.json` 未携带/断言 labels；黑盒联调不能据此宣称标签验收通过。

当前 fixture 结构：

```text
services/invstbot/tests/fixtures/screen/job181/
  template.json              # key、prompt_hash、ExecutionProfileV1、universe、conditions、sort
  expected_screen_spec.json  # C1 canonical 输出
  expected_receipt.json      # C2 候选、逐谓词 evidence、coverage、resolved as_of
  expected_result.json       # 无 planner/child/guide 注入的 screen_only 输出摘要
```

CI 必须断言：三谓词均执行、候选不因 unsupported 被放宽、requested/resolved/data as_of 口径明确、`volume_ratio desc` 对多候选的真实顺序、标签列逐行含“次日开盘关注”、模型调用数为 0、child workspace 不存在、全量分析指南注入数为 0。

### 4.3 classifier golden 与自由文本 screen

当前不是“已有 classifier，只差开 flag”，而是存在四个硬前置：

1. 设计要求混合意图进入 `screen_then_analyze`；当前分类器把任何分析动词优先判成 `asset_analysis`，已有测试还固化了这一行为。
2. `RoutingDecisionV1` shadow envelope 只有 intent/reason/evidence/entities；执行所需的 `execution_kind`、universe、conditions、sort/limit/as_of 不在输出中。
3. 首轮自由文本只做意图判别，没有把原句确定性编译为 DSL；现有 custom parser 只支持少量 full-match 句式，主要用于已有条件的追加。
4. 当前 classifier 单测只有少量正负样例，没有 15 模板固定导出 fixture、≥30 正负例、confusion matrix 与发布阈值。

因此 golden 达标必须先于任何自由文本 authoritative flag。建议发布门槛：硬负例零误路由；允许 DSL 内 precision ≥ 98%、recall ≥ 90%；15 模板期望 profile/intent 全匹配；`@auto`、单股代码/名称、显式否定、重定向、混合意图、续问均单独出矩阵。数值为本路线建议，需产品/架构确认后固化。

### 4.4 C3b 现状

- `app/guide_bundle.py` 文件头和测试明确写的是 C3a observation-only。
- 缓存键当前只有 `(run_id, guide_type)`，尚未覆盖设计中的 market/sections/hash 维度。
- bundle 内容只在内存 `_CachedGuideBundle`，没有运行 artifact、manifest、按 hash repair/rehydrate。
- `view_build_count` 与 `consumer_injection_count` 方法存在但未被调用；当前 metrics 不能代表 legacy `load_analysis_guide` 的实际物理读取或实际 consumer 数。
- `agent_runtime.run_agent()` 已有 `system_extra`，但 automation wrapper 没有完整透传；chat 现有 `system_extra` 主要用于报告 material，不是 assignment-specific guide view。
- screen route 的 C3a 已移到快照冻结后、planner 前；非 screen 保持旧顺序。这是 C3b 的有利前置，但不是注入切换完成。

## 5. 未完成阶段规格

### 5.1 设计 A/B/C 收口（所有灰度的共同前置）

**目标**

- 用一个结构化 registry 管理 15 模板的 key、prompt hash、ExecutionProfileV1、Screen/Aggregate 能力声明和迁移状态；fixture 从 registry 固定导出，不再靠零散硬编码。
- 明确 bound strategy revision、package、runtime effective definition 的唯一权威与 hash 关系。
- 补齐 compiler shadow、as_of 数据可用回退和共享 StagePlanV1。

**依赖**

- 已就绪：ExecutionProfileV1 基础模型和投影 helper、C1/C2、CandidateSnapshot、typed client；overlay 中 3 个 screen-only 完整声明及对应 C1/C2 字段已同步。
- 未就绪：其余 12 模板 registry/fixture、最终测试证据、definition hash 读时校验、共享 StagePlanV1/C3b。

**验收标准**

1. registry 的 15 条记录必须逐条包含 prompt hash 与期望 ExecutionProfileV1；能力未就绪的模板标 `blocked`，不能用近似谓词冒充 ready。
2. 模板保存/创建：显式 profile 缺字段或跨字段组合非法时拒绝；legacy 无字段仍按旧行为读取。
3. 新 task version → 新 strategy revision/rebind → rebuilt package 的 profile 一致；历史 revision/package 不改写。
4. 对 bound task，必须证明：`content_fingerprint(definition_json) == strategy_revision.definition_hash == run snapshot.definition_hash`；package 若与 revision identity/hash 不匹配则要求 rebuild 或 typed failure，不能静默覆盖 profile。
5. shadow 命中 screen 时同时尝试可隔离的编译预检并记录 parsed/unsupported；异常、超时、序列化失败仍不改变旧响应。
6. as_of 契约同时区分 requested date、resolved market data date 与每个 source 的 data freshness；CandidateSnapshot 只使用实际 resolved as_of，禁止未来数据。
7. `StagePlanV1`、跨字段 validator 与 candidate binder 成为 automation/chat 共用事实源；移除两边语义漂移的可能。

**灰度与回退**

- 本收口阶段不扩业务路由；新进程保持两个主 flag 关闭，或仅以 task/kind allowlist 精确开放 `breakout_20d`。旧进程若早于 allowlist 代码、barrier=`1` 且 allowlist 为空，必须按广域开启风险处理，不能套用新代码的空 allowlist fail-closed 语义。
- registry/fixture 是声明与测试事实源，不自动改 DB。生产迁移必须另走新模板版本、新 strategy revision、显式 rebind/rebuild。
- as_of 或 hash 校验失败返回 typed terminal；不得回落到 generic agent 补数据。

### 5.2 设计 D：screen_only 灰度（讨论口径 E）

**目标**

- 先以 `breakout_20d` 完成 job181 canary，再逐模板补齐能力并扩至 5 个 screen_only。
- screen-only 永远在 CandidateSnapshot 后确定性返回，不创建 planner/child，不注入全量个股分析指南。

**依赖**

- 已就绪：C1/C2、screen client、CandidateSnapshot、automation/chat deterministic stop、task/kind allowlist、job181 本地 fixture/runner，以及 3 个完整 screen-only 声明。
- 缺失：A/B/C 全量收口、job181 排序/标签 fixture 修正与真实 CI、最终测试证据、后两模板独立 canary、其余两个 screen-only 模板完整能力，以及 required-predicate fail-closed 发布 gate。

**验收标准**

1. job181 fixture 贯通 template → C1 → C2 → snapshot → response，按 `volume_ratio desc` 验证多候选顺序并验证“次日开盘关注”标签列，且可在无 live DB/外网的 CI 复跑。
2. 五个模板分别证明：所有原 prompt 条件、universe、sort、limit 均完整表达，所有 required predicate `executed=true`；partial unsupported 不得发布。
3. `screen_only` planner/child/model/legacy generic harness 调用数均为 0；无 child workspace；失败/空集/截断有 typed receipt。
4. `consumer_injection_count=0`；在 C3b 未接入前，以“未调用任何 agent/guide consumer”作为结构性等价证明。
5. flags false 与非 allowlist 模板保持 legacy golden；已启动 run 使用创建时 flag snapshot，不受进程中途 env 变化影响。

**建议灰度与回退**

- 保留现有 surface 总开关，使用已落地的 `MYFUND_SCREEN_TASK_ALLOWLIST` 与 `MYFUND_SCREEN_KIND_ALLOWLIST` 精确限域；如需比例灰度，再加稳定 user/task hash 分桶，而不是随机抽样。
- 顺序：内部 job181 fixture → `breakout_20d` 内部用户 → 1% → 10% → 50% → 100%；每档至少覆盖一个完整交易日和最小样本量后晋级。
- `multi_ma_bullish`、`growth_accelerator` 已完成声明，但仍按“独立 fixture 通过一只、allowlist 加一只”推进；其余两模板先补完整能力。禁止一次性把 5 个 key 全开。
- 回退：从 allowlist 移除模板或关闭对应 surface flag；只影响新 run，不删 profile、不回写历史 revision、不删除已冻结快照。

### 5.3 设计 C 的 C3b：GuideBundle 注入切换

该项虽常被称作讨论口径 G 的一部分，但按依赖必须早于 design-E 的 `screen_then_analyze` 灰度。

**目标**

- 父流程一次读取指南源并冻结内容 artifact；planner 只读 manifest，child 在 dispatch 前接收 assignment-specific view。
- 三指标覆盖真实路径：`source_read_count`、`view_build_count`、`consumer_injection_count`。

**依赖**

- 已就绪：C3a resolver 优先级、内存 single-flight、GuideSnapshot identity、`run_agent(system_extra=...)`、screen route 的候选后置观察点。
- 缺失：artifact/manifest、hash 重水化、view builder、automation wrapper 透传、consumer 注入、实际指标埋点、独立注入 flag。

**验收标准**

1. 同一 run 的 source 内容只物理读取一次；contract/module/full-text 都从同一快照构建。
2. artifact 包含 content hash、revision id、market、sections、built_at、run id；repair/压缩按 hash 读取 artifact，不重读源。
3. 每个 assignment 的 view 只含 common core + market profile + required sections；候选边界不能被 guide 扩大。
4. `source_read_count <= 1`；view 与实际 consumer 一一可审计；screen_only/market_aggregate 全量指南注入为 0。
5. strategy revision guide → asset guide → generic fallback 的优先级与旧链一致；flags false 的旧输出/首次 `load_analysis_guide` 契约不变。
6. automation/chat、retry、repair、多进程并发和同 run 热更新/跨 run 更新均有测试。

**建议 flag 与灰度窗口**

- 建议新增 `MYFUND_GUIDE_BUNDLE_INJECTION_MODE=off|shadow|on` 与 allowlist/稳定分桶；mode 在 run 创建时冻结。
- `shadow` 期：至少 3 天且 ≥300 个 eligible multi-consumer runs，先对齐旧路径真实读取次数与 view 预览，不注入。
- `on` canary：内部 allowlist/约 1%，至少 24 小时且 ≥50 runs；随后 10%（≥48 小时且 ≥200 runs）、50%（≥72 小时且 ≥500 runs）、100%。样本不足时按时长和样本量两者都满足再晋级。
- 晋级硬门：跨 run/hash 串扰为 0、screen_only 误注入为 0、source-read 超标为 0、required section 缺失为 0、非 screen golden 无变化。
- 回退：新 run 切回 `off` 的 legacy guide 路径；已启动 run 保持冻结 mode/hash，禁止同一 run 混用 bundle 与源文件重读。

### 5.4 设计 E：stage barrier + aggregate/portfolio（讨论口径 G 的能力部分）

**目标**

- 收口已落地的 asset Top-K stage barrier；再补 sector group、market aggregate、portfolio diagnosis 的确定性契约和执行器。
- stage 2 只消费冻结 Candidate/Group/Portfolio snapshot，不重新筛选、不扩大标的。

**依赖**

- 已就绪：automation/chat barrier、typed terminal、CandidateSnapshot、assignment-local asset binding、续问复用、当前 SW L1 mapping helper。
- 缺失：共享 StagePlanV1、C3b、point-in-time group、aggregate/portfolio 专用 schema/执行器、watchlist/portfolio snapshot binding、advice safety runtime enforcement、目标模板数据能力。

**模板/能力拆分**

| 模板族 | 当前可复用 | 必须新增的确定性能力 | 上线前阻断 |
|---|---|---|---|
| `ma_quarter_break` / `weekly_turn_corner` / `ten_day_slash` | asset screen + Top-K binding | 年线 slope、周线 MA/MACD/振幅；watchlist→snapshot；advice safety | C3b、完整谓词、候选绑定 fixture |
| `big_money_flow` / `sudden_heavy_volume` | asset-level C2；后者谓词层完整 | 成交额/倍数；按 as_of 的 SW L1 映射；组级计数、集中度、TOP3、代表股 | 当前 `is_new=Y` 只是当前映射；不能用于历史 as_of 结论 |
| `continuous_climbing` | 连涨分支部分谓词 | 连跌天数；`(up AND gain) OR (down AND loss)` 的双 spec 或嵌套 AST；sector 聚合 | flat AND/OR 不能表达原逻辑，禁止四条件平铺 OR |
| `market_breadth` | 可复用 A 股资产/行情数据 | 专用 MarketAggregateSpec/receipt；涨跌家数/比例、中位数、>3%、非 ST 涨跌停、指数对照；ST/上市 60 日过滤 | `market_aggregate` 不是 ScreenKind；C2 只做资产扫描且不执行这些 filters |
| `high_low_alert` | 可复用 portfolio snapshot 基础设施和行情 | watchlist/持仓冻结；60 日 high/low；组合计数比较；70%/50% advice safety | C2 拒绝 dynamic/watchlist；无 60 日 low 与组合聚合 |
| `sector_traffic_light` | 可复用 portfolio snapshot 与 sector mapping | 持仓权重事实源、点时行业映射、行业占比与红黄绿分类 | “占比”按市值/成本/股票数尚未定；模板 safety 标记与“减磅”文案冲突 |

**验收标准**

1. StagePlanV1 顶层与 assignment 的 stage/depends_on/ref/subject/topk/group 全部跨字段校验；automation/chat 共用实现。
2. stage 1 snapshot 原子落盘并校验 hash 后，才允许创建 stage-2 planner/child；任何失败都没有 stage-2 side effect。
3. retry/follow-up/finalizer 只看 bound subjects；planner raw symbols、原 prompt、全局 symbols 均不能扩展范围。
4. sector group 必须按 as_of point-in-time 完整映射；缺失/多重归属 typed unsupported，不能丢候选或用模型猜。
5. market/portfolio 使用专用契约，不伪装成空 predicates 的 ScreenSpec；watchlist/positions 先在 myfund 冻结为 owner-bound snapshot。
6. `requires_advice_safety=true` 实际改变受信 system policy/输出 gate，并有测试；不能只在 profile 中存字段。
7. stage-2 分析类在 C3b 达标后才可灰度；aggregate-only 不注入全量个股指南。

**建议 flags 与回退**

- 当前两个 surface 布尔开关粒度过粗。建议至少拆：`MYFUND_SCREEN_STAGE2_ENABLED`、`MYFUND_SECTOR_AGGREGATE_ENABLED`、`MYFUND_MARKET_AGGREGATE_ENABLED`、`MYFUND_PORTFOLIO_DIAGNOSIS_ENABLED`，并叠加 template allowlist。
- 开启顺序：asset `screen_then_analyze` → sector `screen_then_analyze` → `screen_then_aggregate` → `market_aggregate` → `portfolio_diagnosis`。每类先 fixture/internal，再稳定分桶扩量。
- 回退逐 kind 关 flag；已冻结 snapshot 保留审计。已权威识别且正在执行的 run 发生能力失败时返回 typed unsupported/partial，禁止回到 generic 全市场研究。

### 5.5 设计 F：自由文本 + guide 指标审计（讨论口径 F）

**目标**

- 仅对 golden 覆盖的 DSL 子集启用自由文本 screen；解析不到完整条件时返回包含未支持子句、已解析部分和修正示例的 typed unsupported。
- 将 C3b 三指标作为发布审计，而非仅保留计数字段。

**依赖**

- 已就绪：shadow classifier、entity adapter、C1 strict parser、C2、续问 snapshot state machine、C3a 指标 seam。
- 缺失：混合意图修正、≥30 golden/confusion matrix、完整 RoutingDecisionV1 持久模型、首轮 text→ScreenRequest adapter、C3b 实际审计。

**验收标准**

1. 判定优先级严格遵守设计 §3.1：task creation → stored profile → 否定/重定向 → continuation → 原始文本 classifier → adaptive fallback。
2. `screen_then_analyze` 混合意图成为正例；单股/代码、否定、@auto、歧义保持负例优先。
3. classifier golden 达发布阈值后才允许 active；shadow 与 active 使用同一纯函数、同一原始 `stored_message`。
4. free-text adapter 只能产生注册过的 field/op/window/unit；source 不接受文本输入；未支持任何一项则整 spec fail-closed。
5. RoutingDecisionV1 持久化 intent、execution_kind、snapshot id/ref/hash/as_of、reason codes；续问复用/重筛 truth-table 全覆盖。
6. guide metrics 按 run/guide/market/sections/hash 汇总并能关联实际 consumer；screen-only 0 注入，分析类 required view 无缺失。
7. 非 screen canonical JSON/output golden bytes 与基线一致。

**建议 flag 与回退**

- 建议新增 `MYFUND_FREE_TEXT_SCREEN_ROUTING_MODE=shadow|canary|on`；canary 必须叠加受支持 grammar allowlist 与稳定 user 分桶。
- 初期只允许 `screen_only` 且谓词全支持的句式；混合分析、sector、aggregate、portfolio 在各自 design-E 能力达标后逐类放行。
- 回退到 `shadow`：新请求恢复 adaptive 旧路并继续记录差异；已经冻结 snapshot 的续问仍按 run 创建时的决策/flag snapshot 处理，避免半程换路。

## 6. 建议派工序列（1–8）

| 步骤 | 工作与完成门 | 文件域/owner | 并行机会与冲突约束 |
|---|---|---|---|
| 1 | **固化可共享基线**：在干净 worktree 对 `origin/main..HEAD` 的 8 个本地 commit 跑既有门禁并 review；确认后由有权限的人普通 push。当前 dirty 的 as_of WIP 与模板结构化投影/backfill WIP 都不混入这 8 个 commit | Git/CI owner；不改业务文件 | 可与步骤 2/3 的设计 review 并行；实际 push 必须等 clean CI。本文档不执行 push |
| 2 | **收口 C2 as_of WIP**：明确 requested/resolved/source data as_of；保留财务等 source-specific freshness；补无 kline、非交易日、跨源/实时用例；更新 myfund receipt/snapshot 契约 | `services/fin_data/services/screen_executor.py`、`services/fin_data/tests/test_screen_execute.py`；`services/invstbot/app/screen_client.py`、CandidateSnapshot tests | 与步骤 3 文件不重叠，可并行；`screen_executor.py` 只允许单 owner，避免覆盖当前未提交修改 |
| 3 | **权威与 hash 一致性**：定义 bound revision/package precedence，读时验证 `definition_json ↔ definition_hash`，run snapshot 对齐；package 不匹配要求 rebuild/typed failure | `app/execution_profile.py`、`app/strategy_contract.py`、`app/strategy_platform.py`、`app/scripts_runner.py` 及对应 tests | 可与步骤 2 并行；这些 shared contract 文件单 owner 串行 |
| 4 | **收口模板 registry + 15 fixture + classifier corpus**：review 在途的 screen 字段投影和 3 个完整声明，把其余生产盘点转为通用结构化 registry 并记录 blocked/ready；固定 prompt hash/profile；同时补 ≥30 classifier golden 与 compiler shadow，但保持只审计 | 模板 lane：`app/templates.py`、`app/automation.py`、`app/screen_spec.py`、建议新增 `app/template_screen_registry.py`、`tests/fixtures/screen_templates/`；分类 lane：`app/intent_classifier.py`、`app/tests/test_intent_classifier.py` | 两 lane 可并行；现有在途四文件及 `tests/test_templates.py` 由原 owner 收口，禁止覆盖；fixture schema/profile 字段先由 shared owner 冻结。不得在启动时无版本地自动改写 15 个生产模板 |
| 5 | **design-D screen_only**：先修正 job181 的 fin-data 排序与 labels fixture/断言、跑通本地和真实 CI，再只给 `breakout_20d` 做 allowlist canary；随后为已完整声明的 `multi_ma_bullish`、`growth_accelerator` 各建 fixture 并逐只灰度，最后补 `hist_valuation_cheap`、`cash_cow_real` | C1：`app/screen_spec.py`；C2：`services/fin_data/services/screen_executor.py`；模板/flags/orchestrator tests | fixture/test 数据可并行准备；C1/C2 registry 与 executor 主文件各自单 owner。每模板 fixture 通过后再改灰度状态 |
| 6 | **C3b 先行**：持久化 GuideBundle artifact，建 assignment view，接 automation/chat `system_extra`，打通三指标和 repair；完成 shadow→1%→10%→50%→100% 窗口 | `app/guide_bundle.py`、`app/agent_runtime.py`、`app/automation_runner.py`、两个 orchestrator 的 guide seam、runtime/guide tests | C3b core 可与步骤 5 的 fin-data 能力开发并行；接 orchestrator 时与步骤 7 的 consumer 集成串行 |
| 7 | **design-E 分层能力**：先抽共享 StagePlanV1/binder；随后分三 lane 做 sector group、market aggregate、portfolio diagnosis；最后串行接 automation/chat 并按 kind 灰度 | shared：建议 `app/stage_plan.py`、`candidate_snapshot.py`；sector/market：fin-data 新 aggregate 模块/路由；portfolio：myfund portfolio/watchlist resolver；consumer：两个 orchestrator | Market 与 Portfolio 新执行器可并行；Sector 数据层可并行。`candidate_snapshot.py`、StagePlan、orchestrator integration 由 shared owner 串行 |
| 8 | **design-F 权威自由文本**：修正 mixed intent，完成 text→ScreenRequest/DSL adapter、RoutingDecisionV1 durable schema、confusion matrix；先 screen_only grammar canary，最后才开放 analyze/aggregate/portfolio 语句 | `app/intent_classifier.py`、建议新增 `app/screen_text_adapter.py`、`app/chat.py`、routing/continuation fixtures | golden/corpus 可从步骤 4 提前并行积累；active 接线必须等待步骤 5–7 对应 capability ready，避免“识别成功但执行缺失” |

## 7. 关键风险与决策点

1. **阶段名漂移**：提交 D1–D3、讨论 E/F/G 与设计 A–F 已经错位。PR/flag/dashboard 必须带双标签，否则最容易误判 design-D 已完成。
2. **假阳性筛选**：C2 partial unsupported 会放宽 AND 条件，是 screen-only 上线的最高业务风险。required predicate 全执行必须成为发布阻断，而不是报告提示。
3. **时点一致性**：当前 as_of WIP 解决“交易日有日历但无 kline”的方向正确，但把所有 per-predicate `data_as_of` 统一成行情日会掩盖财务公告/资金/实时源真实新鲜度；契约应分 global resolved date 与 source freshness。
4. **行业映射未来函数**：当前 `is_new=Y` 是最新申万映射，不是历史 as_of 映射；用于历史回放会产生 point-in-time 污染。
5. **revision/package/hash 漂移**：写入时虽计算 definition hash，但读取 bound revision 时未见对 `definition_json` 重算校验；runtime profile 又可能由 package 覆盖。未明确权威前不能做批量 rebind。
6. **flag 与运行态爆炸半径**：overlay 已有 task/kind allowlist，但还没有 user 分桶；更重要的是，早于 allowlist 部署的旧进程会忽略该收窄语义。barrier=`1` 且 allowlist 为空时必须先确认进程版本，旧进程按广域开启风险处理。
7. **Guide 指标假完成**：计数字段存在不等于审计生效；现有 C3a 不统计 legacy 工具真实读取，也没有 view/injection。C3b 必须先于分析类灰度。
8. **聚合不是分组**：把候选映射到 SW L1 只解决 group identity，不解决分母、覆盖率、权重、计数、排序、代表股与缺失策略。
9. **portfolio 语义未决**：`sector_traffic_light` 的“占比”事实源仍需产品明确；其 advice safety 标记与“减磅”文案冲突。未决前保持 typed unsupported。
10. **advice safety 只存未用**：当前代码只投影 `requires_advice_safety`，未见执行路径消费。含试仓/买入/止损/止盈/仓位的模板不能仅凭 profile 标记上线。
11. **CI/发布可见性**：HEAD 的 8 个实现 commit 尚未 push，远端仍是 `6cfc320`。后续若从远端开分支，会直接丢失本路线的多数“已就绪依赖”。

## 8. v1.1 修订留下的状态

- 仅修订文档；未修改业务代码、测试 fixture、脚本、配置或 DB。
- 保留并只读引用用户/外部已有的在途实现；未覆盖并发修改。
- 未 commit、未 push。
- job181 fixture/runner 已存在，但排序字段尚未在 fin-data replay 侧统一，labels 尚未进入 job181 fixture，且当前最终 overlay 没有可信 PASS 汇总；design-D 的 CI/灰度门仍未通过。
