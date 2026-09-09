# myfund 意图判定收敛方案（详细版）

日期：2026-09-09
前置：审计文档 harness-intent-keywords-audit.md（2026-09-09，基线 0684d73）。A 系列已确认降级、重写中，本方案不涉及 A 系列。
范围：自选/持仓/分组上下文、screen 层、shadow 层、相关风险项。
思路：行为语义规则写入 HARD_RULES.md（模型每轮读取、管理员可改）；必须确定性的查库、安全、格式校验、可执行性判定留在代码；词表不再当规则来源，只做低成本预筛。

## 一、分层结论

| 类别 | 去向 | 理由 |
|---|---|---|
| 行为语义规则（何时取自选、范围怎么定、匹配失败怎么办） | HARD_RULES.md 新增数据范围与语义节 | 这是"模型该怎么做"的约束，用自然语言描述，正则覆盖不了所有问法 |
| 范围解析（自选/分组/持仓转真实清单） | 代码，新增 scope_resolution.py | 清单是数据库事实，必须查库，不能依赖模型 |
| screen 模板可执行性（15 个模板哪些能跑） | 保留代码 | fail-closed 必须确定性判断 |
| 安全门禁（密码、密钥、越狱） | 保留代码 | 不能交给模型 |
| body.symbols 格式校验 | 保留代码，新增 validate_symbols | 防止脏数据进入判定与 prompt |
| 意图词表（shadow、screen、自选词） | 收进 asset_registry.v1.json，降级为预筛 | 语义判定交给模型后，词表不再是结论来源 |
| 输入 gate、快通道成本闸门 | 保留，输入改为消费分类结果 | 成本闸门仍需确定性 |

## 二、可写入 HARD_RULES.md 的内容（A 系列之外）

落地方式：在 HARD_RULES.md 新增数据范围与语义一节，以下每条为一段。load_hard_rules() 每次调用自动注入 system prompt 最前部，管理员改文件即生效，无需重启。

### R1 自选范围解析

来源：agent_prompts.py 的 WATCHLIST_RESOLUTION_RULE。

用户提到我的自选、我的基金、我的持仓、自选基金、自选股等自选范围时，必须先调用只读自选清单能力，取得当前用户的完整清单，再开始分析。消息里附带的关联标的只能用于交叉核对，不能当成自选范围本身。不要向用户索要已经在自选清单里的标的。

### R2 组合复盘范围

来源：is_watchlist_fund_portfolio_review 的语义，对应风险 7。

用户询问自选基金组合的持仓穿透、集中度、相关性、重复暴露、风险、配置时，分析对象是整个自选基金组合，不是消息里提到的某一两只基金。不得因消息提到某只基金就把范围缩小成它。若用户说除了 X 之外，范围是全集减去 X，不是只剩 X。

### R3 持仓与自选的区别

来源：风险 6。

我的持仓在没有真实持仓数据（成本、权重、数量）时，不得自行编造成本或权重。自选清单不等于持仓。涉及持仓成本、收益、风险承受度时，先尝试读取持仓或记忆能力；读不到就明确说明缺数据，不猜测。

### R4 扫描筛选的范围

来源：screen 层自选池语义不忠实的问题。

用户要求扫描或筛选我的自选池、自选股池时，范围是当前用户的自选清单，不是全市场。只有用户明确说全市场、A股、市场时，才扩大到全市场范围。

### R5 分组名解析

来源：分组名无判定函数的问题。

用户用分组名（如养老组）指代范围时，先解析该分组并取组内标的。无法解析时向用户确认，不得臆测分组内容。

### R6 个人化信息只用取到的

来源：memory 语义。

持仓、成本、风险承受度、关注标的等个人化信息，只有通过记忆、持仓、自选等能力实际取到的才可使用。取不到时说明缺口，不编造。

### R7 筛选匹配失败的坦白

来源：screen fail-closed，对应风险 8、14。

当筛选请求命中了系统模板但暂不支持确定性执行时，明确告诉用户已匹配到 XX 筛选但当前暂不支持，说明原因。不得擅自改成逐只研究，也不得假装筛选完成。

### R8 引导用语

来源：风险 14 的用户体验问题。

用户收到暂不支持类答复时，可顺带给出可用的替代问法（如改为分析某几只具体标的），避免用户停在死胡同。

## 三、仍需正则或确定性代码的部分

### C1 安全门禁（保留，不迁移）

INPUT_GATE 类正则（密码、密钥、验证码、越狱、编码串拦截）维持代码层。安全不能依赖模型自觉。收敛动作：无，仅确认不迁移。

### C2 范围解析器（新增，核心）

新建 app/scope_resolution.py。输入意图范围加 user_id，输出 resolved_scope：

- watchlist 全量清单（自选基金、自选股、持仓，带类型）
- 分组到组内标的的映射（落地 R5）
- 排除项（落地 R2 的"除了 X"）

只读 watchlist 工具，失败返回空并降级提示。

收敛动作：chat 边界在意图判定为 portfolio、watchlist、screen 范围时调用，结果回写 decision.entities 和 symbols，解决 shadow 不回写的问题（风险 10）。

### C3 screen 模板执行与 fail-closed（保留代码，删意图门）

15 个模板的指纹表、可执行性、双命中消歧、declaration 缺失判定留在 screen_intent.py，属于确定性执行细节。

收敛动作：删除 _SCREEN_ACTION_PATTERNS 和 _SCREEN_SCOPE_CONDITION_RE 这套广义筛选意图门。是不是筛选意图上收到意图判定层（模型或 shadow），screen_intent 只做命中了哪个模板、能不能执行。universe 增加 watchlist 收窄来源（落地 R4，由 C2 提供清单）。

### C4 意图判定收敛（shadow 转正或模型判定）

classify_routing_decision 输出结构化决策（intent、scope 请求、fast_path 允许），供 chat 边界消费：

- screen 进入 C3 模板匹配
- portfolio 或 watchlist 触发 C2 范围解析
- asset_analysis 交给 A 系列新实现

收敛动作：先双跑对比（shadow 与现有路由），一致率达标后 bind。词表（_ANALYSIS_TERMS、_SCREEN_PATTERNS、_PORTFOLIO_TERMS、_AGGREGATE_TERMS 等）收进 asset_registry.v1.json 的 intent_lexicon，代码删除硬编码。是否用模型判语义取决于 A 系列新实现，本方案预留接口。

### C5 body.symbols 规范化（新增 validate_symbols）

对应风险 11：多处重复注入且零校验。

收敛动作：

- 新增 validate_symbols(symbols)：trim、去重、格式校验（6 位加市场后缀、5 位.HK、$美股等），非法项剔除或拒绝
- 注入点收敛：screen 路径清空 symbols 的行为保留；非 screen 路径的 user prompt、system prompt、planner、child 改为统一从规范化后的一份传入
- 续聊旧 symbols 与 resume 恢复逻辑保持，但统一经过 validate_symbols

### C6 fast path 成本闸门（保留确定性）

_single_fast_path_eligible 的规则（comprehensive 禁 fast path、target_count 不为 1 禁、组合复盘禁）是成本与正确性闸门，保留。输入改为消费 C4 分类结果与 C2 范围解析结果，不再自读用户文本词表。删除对 is_watchlist_fund_portfolio_review 的硬编码依赖，改为读 decision.intent。

### C7 资产类型低成本预筛（registry 收口）

detect_asset_types 仍需确定性判断是不是资产问题、是哪类资产。词表收进 asset_registry.v1.json（已具备），作为值不值得进研究编排或模型判定的低成本预筛，不再承担语义结论。

## 四、收敛后的调用链

1. 用户消息进入，先过 C1 安全门禁
2. body.symbols 过 C5 validate_symbols 规范化
3. C4 意图判定（模型或 shadow），输出 intent、scope_request、fast_path_allowed
4. 按意图分流：
   - screen 进入 C3 模板匹配，universe 由 C2 决定是全市场还是 watchlist 收窄（R4）
   - portfolio 或 watchlist 触发 C2 范围解析器查库，回写 entities，再进规划（规则依据 R1、R2、R3、R5、R6）
   - asset_analysis 交给 A 系列新实现
5. C6 fast path 成本闸门消费 C4 结果决定执行深度

HARD_RULES.md 的角色：在判定与执行全过程中作为注入的顶层约束文本（R1 到 R8），约束模型侧行为；代码侧由 C2、C3、C5、C6 做确定性兜底。

## 五、分步实施与验收

| 步骤 | 内容 | 验收 |
|---|---|---|
| S0 | HARD_RULES.md 新增数据范围与语义节（R1 到 R8 定稿） | 管理员 API 可读写；resolve_system_prompt 输出包含新节 |
| S1 | asset_registry.v1.json 增加 intent_lexicon，代码词表收口（行为不变） | 现有意图相关单测全绿 |
| S2 | 新增 validate_symbols 并统一注入点 | 脏 symbols 单测（非法、重复、续聊） |
| S3 | 新增 scope_resolution 并接入意图判定 | 三例人工验证：扫自选池、组合复盘（除 X）、分组名 |
| S4 | shadow 转正双跑后 bind；C3 删意图门；C6 改消费决策 | 双跑一致率不低于 99%（抽 200 条）；screen、自选 fixture 不变 |
| S5 | 删除 agent_prompts 硬编码规则文本，迁移到 HARD_RULES | 后端单测全绿 |

## 六、风险与回滚

1. HARD_RULES 是软约束，模型可能不遵守。兜底在 C2、C3 确定性层，规则只是第一道；保留语义不忠实抽查。
2. shadow 转正可能带回归。S4 先双跑对比，环境变量随时退回只观察模式。
3. 范围解析依赖数据库。只读工具，失败返回空范围并降级提示，不阻断请求。
4. body.symbols 校验过严可能误伤合法输入。白名单化校验，非法项只剔除并告警，不整体拒绝。
5. 与 A 系列重写并行。只动 B 层，C4 预留接口，A 稳定后接入。

## 七、改动文件清单

- HARD_RULES.md：新增数据范围与语义（R1 到 R8）
- asset_registry.v1.json：新增 intent_lexicon
- app/scope_resolution.py：新增（范围解析）
- app/intent_classifier.py：转正 bind、读词表源、输出 scope 请求
- app/screen_intent.py：删广义筛选意图门；universe 支持 watchlist 收窄
- app/chat_orchestration_planning.py：fast path 消费 decision；scope_instruction 由数据驱动
- app/agent_prompts.py：删写死规则文本，改为引用 HARD_RULES
- app/chat.py：接入 validate_symbols；shadow bind 开关
- validate_symbols 可放在 asset_identity.py 或独立工具文件

## 八、风险覆盖对照

| 风险编号 | 内容 | 覆盖 |
|---|---|---|
| 6 | 自选/持仓无硬编码注入、分组名无解析、自选池不读 watchlist | R1、R3、R4、R5 加 C2 |
| 7 | 基金持仓歧义、否定句无处理 | R2 加 C2 排除项 |
| 8 | shadow 词表与 screen 不一致、fail-closed 无回落 | C4 统一判定加 R7 |
| 9 | 多模板组合硬拒绝无消歧 | C3 保留（执行细节，另行处理） |
| 10 | shadow 实体不回写 symbols | C2 回写 decision.entities |
| 11 | body.symbols 无校验、多处重复注入 | C5 |
| 12 | 文本提 .png 即切 vision | 未覆盖（model_routing 侧，另行处理） |
| 13 | allowlist 大小写与开关 | 未覆盖（screen_flags 侧） |
| 14 | 12/15 模板不可执行但可识别 | R7、R8 体验兜底 |
