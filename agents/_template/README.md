# Agent 模板与建新流程

> 这是新建长期跟踪类 agent 的脚手架。**README 只是流程文档，cp 时不要带走它**——只复制 `AGENT.md` / `context.md` / `MEMORY.md` 到新 agent 目录。

## 模板里有什么

| 文件 | 用途 | 复制到新 agent？ |
|---|---|---|
| `AGENT.md` | 角色书骨架（带占位符 `{Agent Name}` / `{核心领域 1}` 等） | ✅ |
| `context.md` | 当前状态快照骨架 | ✅ |
| `MEMORY.md` | 长期记忆索引骨架 | ✅ |
| `README.md` | 本文件，建新流程说明 | ❌（只属于模板） |

## 建新长期跟踪 agent 标准流程

约定（自 2026-05-09）：物理工作树落在 ai-agent-platform 仓库内，opencode / Claude Code 入口通过 symlink 共享。

### Step 1：在真源创建目录

```bash
NEW=<your-agent-name>
cd /root/workspace/ai-agent-platform/agents
cp AGENT.md context.md MEMORY.md _template/  # 用模板的 3 个文件骨架
mkdir -p $NEW
cp _template/AGENT.md _template/context.md _template/MEMORY.md $NEW/
```

或更简：

```bash
cd /root/workspace/ai-agent-platform/agents
mkdir $NEW
cd $NEW
cp ../_template/AGENT.md ../_template/context.md ../_template/MEMORY.md .
```

注意：**不要 cp -r 整个 _template/，会把 README.md 也带进去**。

### Step 2：建两条 symlink（让 opencode / Claude Code 都能召唤）

```bash
ln -s /root/workspace/ai-agent-platform/agents/$NEW /root/.config/opencode/agents/$NEW
ln -s /root/workspace/ai-agent-platform/agents/$NEW /root/.claude/agents/$NEW
```

### Step 3：写 Claude Code subagent 入口配置

```bash
cp /root/.claude/agents/_template.md /root/.claude/agents/$NEW.md
# 编辑 frontmatter：name / description；内容里把 <your-name> 替换为实际名字
```

> 这一步**只在 .claude/agents/ 下**，没有 symlink——因为 Claude Code subagent 加载是按这个 .md 的 frontmatter 路由的。opencode 那边不需要这个文件，它直接读 agent 目录里的 AGENT.md frontmatter。

### Step 4：把 AGENT.md / context.md / MEMORY.md 里的占位符替换成实际内容

模板里的 `{Agent Name}`、`{datetime}`、`{核心领域 1}` 等都是要替换的占位符。

`AGENT.md` 顶部建议加一段「**工作目录（单一真源）**」说明，便于 agent 自己每次召唤时知道真源位置。参考 `agents/stock-tracker/AGENT.md` 的写法。

### Step 5（可选）：如果有 cron 调度

在 `/root/.config/opencode/cron/jobs.json` 里加 entry，`agentId` 填新 agent 的 name。

如果有数据准备脚本（类似 stock-tracker 的 `scripts/reversal_lib.py` / `red_k_pick.py`），脚本放 `services/fin_data/` 或 agent 自身 `scripts/` 里更合适，输出路径用相对路径指向 `agents/$NEW/data/`。

### Step 6：在仓库根 README / 全局 CLAUDE.md 里登记

如果是个长期会被多次召唤的 agent，建议在以下位置加一行登记：
- `/root/.agim-workspaces/opencode/AGENTS.md` 的"当前已知 agent"段
- `/root/.agim-workspaces/opencode/memory/reference_agents_dir.md`
- `/root/.agim-workspaces/claude-code/RESOURCES.md`（如适用）

dashboard 会自动从 ai-agent-platform/agents/ 扫到，不需要单独配置。

## 长期跟踪 vs 一次性 subagent 的区别

并非所有 subagent 都需要走这套流程。

- **长期跟踪类**：有持久状态（持仓、观察池、累计统计、跨会话记忆），如 `stock-tracker` / `gold-tracker` / `gold-intraday`。**用这个模板，迁入 ai-agent-platform 真源**。
- **一次性 / 工具型 subagent**（Claude Code 内置如 Explore / general-purpose / Plan / code-reviewer）：无状态文件，召唤时即生即灭。直接用 Agent 工具的 `subagent_type` 调用，不在 `agents/` 目录里。

判断：会不会写 `context.md`？会写就用模板；不会写就不要。

## 参考实例

- `agents/stock-tracker/`：完整长期跟踪 agent（含 sessions / reports / data / scripts / 双写 fin-data paper_trade），架构文档在 `ARCHITECTURE.md`
- `agents/gold-tracker/`：黄金基本面按日跟踪 agent（四模块加权评分 + 日报推送），与 `gold-intraday`（短线择时）互补
