# 金银综合分析落地说明

日期：2026-09-11  
仓：`services/invstbot`  
状态：独立类型 `gold_silver_analysis` / 「金银综合分析」已注册；guide 覆盖相对价值信号 + 黄金/白银单边买卖视角（模块 A–G）。未 commit。

## 落地形态与理由

独立 `asset_type=gold_silver_analysis`，单一事实源 `skills/gold-silver-analysis/SKILL.md`（技能目录可扫描 + 分析框架 `guide.file` 共用）。

**为何独立类型而不是改 `gold`：**  
registry 是「一资产类型一 guide」。`gold` 已绑定 `GOLD_ANALYSIS_GUIDE.md`（更完整的贵金属多模块研究）。本框架覆盖金银相对价值对冲 + 黄金/白银单边买卖视角 + 近 7 日边际补充；相对价值阈值与 `gold` 框架不同。改挂或写入 gold guide 会改变现有黄金问法行为。单边视角只用本清单已有数据，不另造阈值。

**单一文件双通道：**  
正文落在 `skills/gold-silver-analysis/SKILL.md`：技能管理页可扫描编辑，`asset_registry.guide.file` 指向同一文件，`load_analysis_guide` / `list_skills` / `read_skill` 共用。

**触发词尽量专指：**  
未把裸「金银比」「金银」登记为本类型关键词，避免抢走 gold 框架。裸「GSR」已去掉——它与 stock 美股代码规则 `\b[A-Z][A-Z0-9.-]{0,14}\b` 交叉，会误带 `stock`。显式短语「GSR收敛」「GSR对冲」「GSR-Convergence」仍命中本类型。「现在金价多少」「金银比现在多少」仍只命中 `gold`。含「金银」的专词（如「金银综合分析」「金银比收敛」）会同时命中 `gold`，本类型排在 gold 之前，故 `resolve_types` 首项为本 guide。

## Guide 路径与章节

路径：`/root/workspace/ai-agent-platform/services/invstbot/skills/gold-silver-analysis/SKILL.md`

| 章节 | 作用 |
|---|---|
| 文首 | 标题「金银综合分析」；触发 / 不触发 / 覆盖相对价值 + 黄金/白银单边买卖视角；免责不构成投资建议 |
| 0. 数据获取清单 | `gold-factors` + `silver-factors`；`news` 近 7 日快讯；`data_index_search` 后取 macro-overview / macro-indicators / macro-freshness / gold-news-sentiment；强制引用 `readiness`/`read_guide` |
| 1. 目的与输入 | 三必需 + 三增强 + 近 7 日消息/数据，缺失按官方口径 |
| 2. 核心规则 | C1>65 / C2>60 / C3 官方 state=正常；分级；增强调整；消息面不改写触发 |
| 3. 输出结构 | 二级标题命中 report contract；三级模块 A–G（F 黄金单边、G 白银单边） |
| 4. 使用说明 | 日频收盘后、状态机、覆盖相对价值+单边视角、人工硬约束、免责 |
| 5. 输出示例 | `___` 占位 + 「结构示意」 |

Contract 模块：`A 因子快照` / `B 结论` / `C 操作框架` / `D 风险提示` / `E 近 7 日消息面与数据面` / `F 黄金单边视角` / `G 白银单边视角`。

## 触发词

新增：`金银综合分析` `金银分析` `金银综合` `金银研判`

保留：`金银比收敛` `金银比对冲信号` `金银比对冲` `收敛对冲信号` `收敛对冲` `GSR-Convergence` `GSR收敛` `GSR对冲` `对冲组合` `做空黄金` `做多白银` `白银对冲`

已去掉：裸 `GSR`

## 生效与重启

- `get_asset_registry()` 按 JSON mtime 热加载；guide 正文每次读取。
- `load_analysis_guide` 的 tool enum、以及 `ORCHESTRATED_GUIDE_TYPES` 在进程 import 时冻结。线上对话要把新类型写进工具清单，需进程重启。
- 更名后执行 `scripts/safe_restart.sh`，使运行中进程加载新 key。

## 文件清单

- `skills/gold-silver-analysis/SKILL.md`
- `asset_registry.v1.json`（key/label/file/触发词同步）
- `tests/test_asset_registry.py`
- `tests/test_gold_silver_analysis_guide.py`
- `tests/test_agent_tools.py`（enum 哈希 + load 新 guide）
- `docs/gold-silver-analysis.md`（本说明）
