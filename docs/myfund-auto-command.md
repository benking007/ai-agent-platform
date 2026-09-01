# myfund 聊天显式命令 @auto（自动化任务创建）设计文档 v0.1

> 状态：**已实施（2026-09-01 最终定稿）**。最终语义（用户拍板，最简方案）：**@auto = 显式触发「任务构建者」**——`@auto` 剥离前缀后走普通 single 路径（INVEST prompt 全文含任务构建者段），仅注入一行 AUTO_TASK_HINT 提示（运行 prompt，不污染存库）；任务构建者原有能力全复用：对照【现有自动化】查重复 → ask_user JSON 澄清卡 → proposal JSON 提案卡。
> 迭代清理（重要）：detect_auto_intent / auto_hint / auto_create 特殊模式（tools gate / 纠错重试 / AUTO_CREATE prompts）**全部删除**；前端 AutoConfirmModal 弹窗删除。根因复盘：171 会话成功路径 = 普通 single + INVEST 任务构建者段（detect_auto_intent 实测对 171 消息返回 False，根本没走）；@auto 失败根因 = auto_create 模式 strip 掉任务构建者段。**教训：不造新机制，复用原有能力；@auto 只是触发开关。**
> 测试：test_auto_command.py 16 用例，run_tests.sh 66 模块 0 失败；真实 LLM 实测普通消息 → ask_user 澄清卡（与 171 一致）。
> 背景：用户反馈聊天创建自动化任务靠「识别关键词」不准，希望用显式命令（如 `@auto xxxxx`）精准唤起自动化创建流程。

## 1. 问题与目标

- 现状：chat 中 agent 凭自然语言理解是否生成 `{"proposal":{...}}` 提案（agent_prompts.py 约束），识别不准时可能：不生成提案、生成多余对话、或输出普通问答。
- 目标：`@auto <任务描述>` 显式命令 → **强制**进入自动化任务提案流程，不再依赖关键词猜测。
- 非目标：不做命令补全/参数语法解析（任务描述仍为自然语言，交给 agent 结构化）；不改提案卡与批准流程。

## 2. 命令规范

- 格式：消息以 `@auto` 开头（后跟空格或直接跟内容），如 `@auto 每天 9:00 检查 600519 是否跌破 MA21`。
- 解析规则（后端 chat 入口）：
  - 消息 `strip()` 后以 `@auto` 开头 → 剥离前缀（`@auto` 及其后的空白），剩余文本作为任务指令，标记 `mode=auto_create`；
  - `@auto` 单独发送（剥离后为空）→ 进入提案模式但指令为空，agent 引导用户补充；
  - `@auto` 出现在消息**中间/末尾**不触发（只识别开头）；大小写不敏感（`@auto`/`@Auto`）。
- 备选格式（未定）：`/auto`（斜杠命令）——若采用，解析规则同上。

## 3. 后端设计

| 模块 | 改动 |
|---|---|
| `chat.py` | POST /api/chat 增加 `mode=auto_create`（复用现有 mode 参数通道，deep_research/single 之外的第三个值）；消息预处理：若 prompt 以 `@auto` 开头则剥离前缀并强制 mode=auto_create（后端识别，任何入口生效） |
| `agent_runtime.py` / `agent_prompts.py` | 新增 auto_create 指令分支：任务指令 = 剥离后的文本；行为：需要时用 ask_user 澄清（复用现有澄清卡）→ **必须**输出一次 `{"proposal":{...}}`（复用现有 JSON 格式：name/task_type/schedule_type/schedule_value/description/symbols/timezone）；**禁止**普通问答输出；未产出 proposal 视为失败 |
| 失败处理 | 任务结束（done）且未出现 proposal 事件 → 返回明确错误事件（前端展示「未能生成提案，请补充任务要求，如：@auto 每天 9 点盯 600519 均线」）；不静默 |
| 复用 | proposal 建任务链路（automation.py：pending_approval → approve → building）、确认接口、提案卡全部不动 |

- 注意：agent_prompts.py 现有约束「普通投资问答不要输出 proposal JSON」与 auto_create 分支互斥；auto_create 分支内反其道而行——只准输出 proposal/ask_user。

## 4. 前端设计

| 模块 | 改动 |
|---|---|
| 输入框（ChatStream） | placeholder 增加提示：`@auto 创建自动化任务，如 @auto 每天 9 点盯 600519`；可选：输入 `@auto` 时快捷提示 |
| 提案卡/澄清卡 | 完全复用现有（ProposalCard / AskCard / RuntimeCard） |
| 错误展示 | 复用现有错误渲染，展示「未能生成提案」文案 |

## 5. 交互流程（时序）

1. 用户输入 `@auto 每天 9 点检查 600519 均线` → 发送
2. 后端剥离前缀 → mode=auto_create → agent 启动（专用指令）
3. agent 需要时输出 ask_user 澄清卡（如「监控频率？」「触发条件？」）→ 用户回答
4. agent 输出 `{"proposal":{...}}` → 前端提案卡（待批准）
5. 用户批准 → 现有 approve 流程建任务（building → active）
6. 失败分支：agent 未产出 proposal → 前端错误提示

## 6. 测试计划

- 后端：`test_auto_command.py`——前缀解析（`@auto x` / `@Auto x` / 单独 `@auto` / 中间出现不触发）；mode=auto_create 传参；agent 未产出 proposal 时返回失败事件（mock agent 输出）；proposal 事件透传。跑 `./run_tests.sh` 全量。
- 前端：npm test（现有）+ build；手工验证输入提示与提案卡。

## 7. 分阶段

| 阶段 | 内容 | 工作量 |
|---|---|---|
| M1 | 后端 `@auto` 识别 + auto_create 模式 + 专用 prompt + 失败提示 + 测试 | 中 |
| M2 | 前端 placeholder 提示 + 可选快捷输入 | 小 |
| M3（可选） | `/auto` 别名、命令历史 | 小 |

## 8. 开放问题（待拍板）

1. 命令格式：`@auto`（用户原话）还是 `/auto`？（建议 @auto，更醒目、不与斜杠命令冲突）
2. auto_create 模式下是否保留澄清能力？（建议保留——任务指令往往缺频率/标的/条件，澄清一次比失败重试好）
3. 前端提示做到什么程度？（M2 最小：placeholder；加分：输入 @auto 后联想示例）
4. 是否支持多任务批量（一次 @auto 生成多个提案）？（建议不做，一次一个，聚焦精准）

## 9. 风险

| 风险 | 缓解 |
|---|---|
| agent 在 auto_create 模式仍输出普通问答 | 专用 prompt 强约束 + 未产出 proposal 即失败提示（不静默） |
| 现有 chat 回归 | 前缀解析只在 @auto 开头时激活，普通消息零影响；全量测试 |
| proposal 格式漂移 | 复用现有 JSON schema 与解析（stripMarkedJson），不新造格式 |
