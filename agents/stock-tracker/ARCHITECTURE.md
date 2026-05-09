# Stock-Tracker Agent — 架构与注意力机制文档

> 文档历史：v2.0 (2026-04-24) → 搬迁到 ai-agent-platform 仓库 (2026-05-09)
>
> 当前生效策略：**red-k-pick v1.0**（自 2026-05-01；low-position-pick v3.2/v4.0 与 leader-pick v1.0 已退役，详见 `AGENT.md` 顶部）。本文描述的"四维注意力"骨架在 red-k-pick 下沿用，仅"数据准备层"的脚本变更（见下方 cron 时序）。

## 真源位置

物理工作树：`/root/workspace/ai-agent-platform/agents/stock-tracker/`，受 `ai-agent-platform.git` 管控。

入口（symlink，全部指向上面的物理位置）：
- `/root/.config/opencode/agents/stock-tracker/`（opencode cron 唤醒入口）
- `/root/.claude/agents/stock-tracker/`（Claude Code subagent 入口）
- `/root/.codex/agents/stock-tracker/`（codex 只读入口——读取/分析数据，不扮演角色，不写 context/sessions）

历史上独立仓库 `github.com/benking007/stock-tracker.git` 已 archived，不再使用；git 操作直接在 ai-agent-platform 仓库里做。

## 概述

Stock-Tracker 是一个专注于 A 股实战投资策略跟踪的 AI 子 Agent，代号 **ST**。它每天早上收盘后（15:30）被 opencode cron 唤醒，执行选股、持仓跟踪和复盘任务。

## 架构

```
┌─────────────────────────────────────────────┐
│               opencode Cron                  │
│  15:20 red_k_pick.py        (fin-data, 当前) │
│  15:30 stock-tracker-daily-pick  (Agent)     │
│  17:00 Fri stock-tracker-weekly-review        │
│                                              │
│  已退役（保留参考）:                          │
│    15:20 low_position_pick_v4.py             │
│    15:25 leader_paper_trade.py               │
└──────┬──────────────────────────────────────┘
       │ 唤醒
       ▼
┌─────────────────────────────────────────────┐
│           Stock-Tracker Agent (ST)           │
│  Model: deepseek/deepseek-v4-pro            │
│                                              │
│  ┌──────────┐  ┌──────────┐  ┌───────────┐  │
│  │ context  │  │ AGENT.md │  │ 四维注意力  │  │
│  │ .md      │◄─┤ 注意力   │◄─┤ 引擎      │  │
│  │ (工作台)  │  │ 规则     │  │ (v2.0新)  │  │
│  └──────────┘  └──────────┘  └─────┬─────┘  │
│                                     │         │
│              ┌──────────────────────┤         │
│              ▼                      ▼         │
│  ┌──────────────────┐  ┌──────────────────┐  │
│  │ 数据层注意力      │  │ 异常检测注意力    │  │
│  │ (独立验证原始数据) │  │ (策略健康度)     │  │
│  └──────────────────┘  └──────────────────┘  │
│              ▼                      ▼         │
│  ┌──────────────────┐  ┌──────────────────┐  │
│  │ 时间衰减注意力    │  │ 跨 session归纳   │  │
│  │ (观察池清理)     │  │ (策略计数器)     │  │
│  └──────────────────┘  └──────────────────┘  │
│                                              │
│  输出: 日报 / session记录 / context更新      │
└─────────────────────────────────────────────┘
```

## 四维注意力机制（v2.0）

### 第一维：入口注意力
每次被唤醒时，ST 先读取三份核心文档：
- `context.md` — 工作台（持仓、观察池、策略计数器）
- `AGENT.md` — 角色和规则
- `data/leader_pick-{date}.json` + `data/low_position_pick_v4_{date}.json` — 策略产出

### 第二维：数据层注意力（v2.0 新增）
ST 不再盲从策略输出，而是独立拉取原始数据验证"市场信号温度"：
- 条件选股 `realtime-conditions` — 均线多头、站上年线、量比放大的个股数量
- 龙虎榜 `org-trade` — 今日机构交易数量和规模
- 人气 `popular` — 人气前 50 的变化趋势
- 红K线 `kline-stats` — 趋势股的覆盖面

如果策略说"无核心股"但原始数据显示市场信号充足，ST 会标记 **"策略输出与数据不一致"** 并记录到异常检测。

### 第三维：异常检测注意力（v2.0 新增）
- 连续 5 个交易日无核心输出 → 策略存疑，自动触发健康度报告
- 连续 3 个交易日无 leader-pick 文件 → 数据源异常
- 所有异常记录在 `context.md` 的 **"策略运行计数器"** 中

### 第四维：时间衰减注意力（v2.0 新增）
观察池中的标的会随时间衰减：
- ≥10 个交易日未建仓 → 自动降一级优先级
- ≥15 个交易日 → 标记"已滞留，考虑移除"
- 每次 session 至少决定 1 次"移除或保留"

## 数据流

```
fin-data API                           Stock-Tracker
─────────────                         ─────────────
industry_leaders                         ▲
  │                                      │ 读取
  ▼                                      │
leader_paper_trade.py ──→ leader_pick-{date}.json ──┘
  15:25 cron                                │
                                           │ 读取
low_position_pick_v4.py ──→ v4_{date}.json ──┘
  15:20 cron                                │
                                           ▼
                                    四维注意力引擎
                                           │
                              ┌────────────┼────────────┐
                              ▼            ▼            ▼
                         context.md    日报.md     session.md
```

## 策略参数

| 参数 | 值 | 说明 |
|------|-----|------|
| 模型 | deepseek/deepseek-v4-pro | 推理模型 |
| 最大持仓 | 5 只 | 分散风险 |
| 单只仓位上限 | 2 成 | 控制单票敞口 |
| 止盈线 | +10% | 到达后评估是否卖出 |
| 止损线 | -5% | 到达后必须执行 |
| 持有周期（low-position） | 5 个交易日 | 到期评估 |
| 持有周期（leader-pick） | 30 个交易日 | 龙头股持有 |

## 关联策略

| 策略 | 版本 | 说明 |
|------|------|------|
| low-position-pick | v4.0 | 行业龙头池母池 + A+B 双通道题材匹配 + 多源资金确认 |
| low-position-pick | v3.2 | 旧版（候选源为题材成分股，已逐步迁移至v4.0） |
| leader-pick | v1.0 | 行业龙头多源共振选股 |

## 文件结构

```
agents/stock-tracker/
├── AGENT.md              ← 注意力规则和参数（本文件描述的对象）
├── context.md            ← 工作台（持仓、观察池、策略计数器、待办）
├── MEMORY.md             ← 历史教训和策略规则
├── data/
│   ├── leader_pick-{date}.json       ← leader-pick 产出
│   ├── low_position_pick_v4_{date}.json ← v4.0 产出
│   ├── simulated_positions.json      ← 模拟持仓
│   └── context-{date}.md             ← context 备份
├── reports/
│   └── YYYY-MM-DD-{daily|weekly}.md  ← 日报/周报
├── sessions/
│   ├── YYYY-MM-DD-{type}.md          ← 会话记录
│   └── archive/                      ← 归档（30天前的sessions）
└── scripts/
    ├── leader_paper_trade.py         ← leader-pick 执行脚本
    ├── leader_pick.py                ← 龙头选股核心逻辑
    └── 其他辅助脚本
```

## 定时任务

| 时间 | 任务 | 类型 |
|------|------|------|
| 15:20 交易日 | low_position_pick_v4.py | fin-data cron |
| 15:25 交易日 | leader_paper_trade.py | fin-data cron |
| 15:30 交易日 | ST 每日选股 | Agent cron |
| 17:00 周五 | ST 周复盘 | Agent cron |
| 16:30 交易日 | industry_leaders_daily | fin-data cron |

## 变更历史

| 日期 | 版本 | 变更 |
|------|------|------|
| 2026-04-24 | v2.0 | 四维注意力机制上线；模型切换至 deepseek-v4-pro；v4.0 策略部署 |
| 2026-04-21 | v1.1 | leader-pick 集成；AGENT.md 重构 |
| 2026-04-07 | v1.0 | 初始版本 |
