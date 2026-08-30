# myfund 与 agim 解耦规划

日期：2026-08-29
状态：完成
目标：myfund 完全脱耦本机 agim——agim 停机/删除后 myfund 全功能可用。

## 一、现状与决策

### 耦合点（已探查）
| 模块 | 耦合方式 |
|---|---|
| scripts/agim_ask.mjs | 硬耦合：AGIM_REPO=/root/workspace/agim，import agim dist 全套（registry/mcp-registry/agim-paths/agim-agent factory+tools），读 ~/.agim/config.json |
| app/chat.py | bgjob wrapper（agim 组件）+ agim_ask.mjs + 解析 [agim_ask] event + AGIM_HOME/bgjobs |
| app/automation_runner.py / creator.py / build_planner.py / scripts_runner.py | invoke_agim_ask（agim CLI） |
| app/notify.py | ~/.agim/wechat-credentials.json；qrcode 库路径兜底 /root/workspace/agim/node_modules |
| app/config.py | AGIM_HOME / BGJOB_SCRIPT / AGIM_CLI_ENTRY |

### 方案决策：自建轻量运行时，不做 vendor 移植
实测 agim-agent factory 的相对 import 依赖树 = **139 个文件**，覆盖 agim 整个 core（accounts/approval/skills/session/workspace/loop…），且运行时仍依赖 ~/.agim/config.json 与 AGIM_HOME。vendor 化等于把 agim 搬进 myfund，agim 升级时 139 文件需手动跟进，维护成本不可接受。

**自建方案**：myfund 用 Python 直连 DeepSeek（openai-compat）+ 自建 function-calling 循环 + fin-data HTTP 工具集 + 自建 job runner。myfund 本来就是 fin-data 的消费者（proxy.py 已有 HTTP 代理），直连 HTTP 比 MCP 更稳，且激活 model 表里闲置的 base_url/api_key/max_tokens/temperature/extra_config 字段。

### 必须保留的 myfund 自有资产
- 角色约束文件 AGENTS.*.md（invest/creator/executor/summarize）与 persona 注入
- 输入门禁（check_input_gate）
- token usage 计费契约（charge_llm_result）
- 事件协议 [event] JSON 结构（kind/text/icon/label）——前端 ChatStream 按此解析，自建运行时输出同格式，前端零改动
- fin-data HTTP 代理（proxy.py 全部路由，这是 myfund 自身资产）

## 二、目标架构（解耦后）

```
myfund (Python)
├── app/llm.py             # DeepSeek openai-compat httpx 客户端，读 model 表配置
├── app/agent_runtime.py   # function-calling 循环：system prompt + 工具定义 + 事件流
├── app/agent_tools.py     # 工具集：包装 fin-data HTTP 端点 + web_search/web_fetch
├── app/agent_prompts.py   # 角色 prompt 常量 + 别名映射（P4 自 agim_ask.mjs 移植）
├── app/jobs.py            # 自建 job runner（start/status/tail，日志落 data/jobs/）
├── app/chat.py            # 调用链改为 llm+agent_runtime+jobs
├── app/automation_*.py    # invoke_agent（同一入口）
├── app/build_planner.py   # 同上
├── app/scripts_runner.py  # 同上
└── app/notify.py          # 凭据迁 data/wechat-credentials.json
```

零依赖：不 import agim 代码、不读 ~/.agim/config.json、不用 bgjob、不连 agim 的 MCP。
notify 对 `~/.agim/wechat-credentials.json` 仅作向后兼容读取，缺失不报错。

## 三、实施批次

### P1 基础层
- 新建 app/llm.py：openai-compat 客户端（streaming + 非流式），消费 model 表
- 新建 app/jobs.py：start/status/tail，日志目录 data/jobs/{job_id}/
- app/config.py：删除 AGIM_HOME/BGJOB_SCRIPT/AGIM_CLI_ENTRY；新增 MYFUND_JOB_DATA_DIR

### P2 运行时核心
- app/agent_runtime.py：function-calling 循环
- app/agent_tools.py：核心工具集

### P3 chat 切换
- chat.py：run_agim_diagnosis → 自建 pipeline；event 解析适配自建输出

### P4 automation 迁移与清理（本轮完成）
- automation_runner/creator/build_planner/scripts_runner 切 invoke_agent
- 角色 prompt 移植到 app/agent_prompts.py
- notify.py 凭据迁移 + qrcode 依赖自检（myfund venv 安装 qrcode[pil]）
- 删除 scripts/agim_ask.mjs
- config.py 删除 AGIM_HOME / AGIM_CLI_ENTRY / AGIM_NODE / MYFUND_AGIM_ENABLED
- main.py health 去掉 agim_enabled
- 回归测试 + 本文档更新

## 四、验收标准
1. `systemctl stop agim` + `mv ~/.agim ~/.agim.bak` 后：chat 问价正常、深度分析正常、图片分析正常
2. 自动化任务创建/执行正常
3. 全部回归测试绿
4. 全仓 grep 无 AGIM_/agim_ask/bgjob 实质引用（除历史文档 / 工具名 agim_now / 凭据向后兼容路径）

## 五、风险
- 工具面等价性：自建工具集 20-30 个 vs 原 MCP 全量，典型金融问询覆盖即可，特殊工具按需补
- thinking/reflect 体验：自建事件流保留 thinking→tool→answer 结构，step-reflect 细节简化
- 计费一致性：usage 从 llm.py 响应直接取，与原契约对齐

## 六、P4 验收结果（2026-08-29）

### 文件清单
- 新建：`app/agent_prompts.py`、`scripts/p4_smoke.py`
- 修改：`app/agent_runtime.py`、`app/automation_runner.py`、`app/automation_creator.py`、`app/build_planner.py`、`app/scripts_runner.py`、`app/notify.py`、`app/config.py`、`app/main.py`、`app/uploads.py`、`requirements.txt`、相关 unittest、`AGENTS.*.md` / `HARD_RULES.md` 头部说明
- 删除：`scripts/agim_ask.mjs`

### 移植的 prompt 常量
`INVEST_SYSTEM_PROMPT` / `CREATOR_SYSTEM_PROMPT` / `EXECUTOR_SYSTEM_PROMPT` / `SUMMARIZE_SYSTEM_PROMPT` / `JUDGE_SYSTEM_PROMPT`（原 mjs 无 JUDGE 常量，按 scripts_runner 契约补齐）+ `AGENTS_ROLE_BY_INPUT` / `gate_for_role` / `clean_answer`

### 冒烟
- 单测：creator/executor/summarize/judge 均走 `backend=flash`；creator `auto→flash`
- judge 真实：`{"hit": true, "reason": "快照价格为8.5元，低于10元"}`
- executor 真实短任务：第二次同步调用原先会 `Event loop is closed`，已在 `run_agent_sync` 每次结束后关闭共享 httpx client
- 微信凭据：`data/wechat-credentials.json` 缺失不 500；可回退环境变量或旧 `~/.agim` 文件

### 回归
- `bash run_tests.sh`：39 modules, failed: 0
- `app/` `scripts/` 无 `agim_ask` / `AGIM_CLI` / `invoke_agim_ask` 实质依赖
- 残留：工具名 `agim_now`（agent_tools 公开接口不动）、prompt 原文「可以用 agim_now」、notify 旧路径向后兼容、docs/ 历史文档、`scripts/fin_data_mcp.mjs` 等注释、测试里无害的 `MYFUND_AGIM_ENABLED=0`
