# stock-tracker

A股 实战投资策略跟踪 agent —— 角色书 + 代码 + 长期记忆 + 持仓 source-of-truth。
本目录是 **ai-agent-platform 仓库内的单一真源**（自 2026-05-09 起统一）。

外部入口通过 symlink 共享同一份物理工作树：
- `/root/.config/opencode/agents/stock-tracker/` → 此目录
- `/root/.claude/agents/stock-tracker/` → 此目录
- `/root/.codex/agents/stock-tracker/` → 此目录（codex 入口「只读不扮演」）

历史上独立仓库 `github.com/benking007/stock-tracker.git` 已 archived，不再使用；
git 操作直接在 ai-agent-platform 仓库里做。

git 行为：**只存设计层面的内容**；每日的 context 备份、策略输出 JSON、会话日志、
日报全部 gitignore，保持本地。

## 仓库结构

| 文件 / 目录 | 用途 | 版本化？ |
|---|---|---|
| `AGENT.md` | 角色书 + 工作纪律（每次召唤先读）| ✅ |
| `ARCHITECTURE.md` | 架构与四维注意力机制设计文档（早期 v2.0，已迁入仓库） | ✅ |
| `MEMORY.md` | 长期蒸馏的"我学到了什么" | ✅ |
| `scripts/` | 工具脚本（`findata_paper_sync.py` 等）| ✅ |
| `leaders_pool.md` / `leaders_pool_semiconductor.md` | 龙头池 / 行业子池 | ✅ |
| `data/holdings.json` | **当前持仓 source-of-truth**（与 paper_trade 双写）| ✅ |
| `context.md` | 当前会话状态（高频写入）| ❌ |
| `data/context-*.md` | 每日备份 | ❌ |
| `data/red_k_pick_*.json` | 每日策略输出 | ❌ |
| `sessions/` / `reports/` | 会话与日报 | ❌ |

## 当前生效策略

**reversal-v2 方案 A（超跌反转）** — 2026-06-17 启用 v2、2026-08-04 启用方案 A（150 亿 + vol<1.2 + 业绩双增 + MACD 金叉确认）。red-k-pick v1.0 已于 2026-06-17 暂停。完整文档见 `reports/reversal_v2_strategy.md`，当前说明见 `AGENT.md` 顶部。

## 重要纪律：持仓变更必须双写

stock-tracker 的持仓存在两个地方：
1. `data/holdings.json` —— agent 侧的 source-of-truth，也是 context.md 渲染依据
2. fin-data 后台 `paper_positions` 表 —— 真正参与 refresh / snapshot / 收益统计

**任何建仓 / 平仓决策必须同时更新两边**。详细命令见 `AGENT.md` 的
"持仓变更必须双写到 paper_trade" 小节，或 `scripts/findata_paper_sync.py --help`。

## 如何被召唤

通过 Claude Code 主线程的 Agent 工具（`subagent_type: stock-tracker`）调起。
没有外部 CLI 入口；agent 行为由 AGENT.md 定义，代码工具由 `scripts/` 提供。
