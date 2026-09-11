# 金银比收敛对冲信号落地说明

日期：2026-09-11  
仓：`services/myfund`  
状态：已注册、可被 registry / guide 解析器加载；未 commit。

## 落地形态与理由

新增独立 `asset_type=gsr_convergence`，guide 文件 `GOLD_GSR_CONVERGENCE_GUIDE.md`。

**为何新增类型而不是改 `gold`：**  
registry 是「一资产类型一 guide」。`gold` 已绑定 `GOLD_ANALYSIS_GUIDE.md`（单边/多模块贵金属研究）。本信号是相对价值对冲，阈值与输出四段与黄金单边框架不同。改挂或写入 gold guide 会改变现有黄金问法行为，违反最小影响。

**未走独立 agim SKILL.md：**  
skill-creator 面向 `~/.agim/skills/` 包；本需求要求进入 myfund 的 asset registry + `guides_files` 解析链，才能被 `resolve_types` / `load_analysis_guide` 命中。

**触发词尽量专指：**  
未把裸「金银比」登记为本类型关键词，避免抢走 gold 框架的比价模块。`GSR` / `对冲组合` / `金银比收敛` 等专词命中本类型；「现在金价多少」「金银比现在多少」仍只命中 `gold`。含「金银」的专词（如「金银比收敛」）会同时命中 `gold`，本类型排在 gold 之前，故 `resolve_types` 首项为本 guide。

## Guide 路径与章节

路径：`/root/workspace/ai-agent-platform/services/myfund/GOLD_GSR_CONVERGENCE_GUIDE.md`

| 章节 | 作用 |
|---|---|
| 文首 | 触发 / 不触发 / 不替代黄金单边 |
| 0. 数据获取清单 | `gold-factors`（一次六因子）+ `silver-factors`；强制引用 `readiness`/`read_guide` |
| 1. 目的与输入 | 三必需 + 三增强，缺失按官方口径 |
| 2. 核心规则 | C1>65 / C2>60 / C3 官方 state=正常；分级；增强调整 |
| 3. 输出结构 | 二级标题命中 report contract；三级模块 A–D |
| 4. 使用说明 | 日频收盘后、状态机、人工硬约束 |
| 5. 输出示例 | `___` 占位 + 「结构示意」 |

Contract 模块：`A 因子快照` / `B 结论` / `C 操作框架` / `D 风险提示`。

## 触发词

`金银比收敛` `金银比对冲信号` `金银比对冲` `收敛对冲信号` `收敛对冲` `GSR-Convergence` `GSR收敛` `GSR对冲` `对冲组合` `做空黄金` `做多白银` `白银对冲` `GSR`

## 生效与重启

- `get_asset_registry()` 按 JSON mtime 热加载；guide 正文每次读取。
- `load_analysis_guide` 的 tool enum、以及 `ORCHESTRATED_GUIDE_TYPES` 在进程 import 时冻结。线上对话要把新类型写进工具清单，需下次进程重启。
- 按「非必要不重启」**未执行** `scripts/safe_restart.sh`。机制命中由单测与下方脚本证据证明。

## 测试结果（`./run_tests.sh`，2026-09-11）

全部 OK：

- `tests.test_gsr_convergence_guide`
- `tests.test_asset_registry`
- `tests.test_guides_files`
- `app.tests.test_report_quality`
- `tests.test_orchestration_core`
- `tests.test_agent_tools`（含 `load_analysis_guide("gsr_convergence")` 全文回读；工具 schema 哈希更新为 `f85a32fd…`，因 enum 新增该类型）
- `tests.test_chat_orchestration_m2`
- `app.tests.test_guide_bundle`

## 命中证据（模拟含触发词请求）

| 请求 | `resolve_types` |
|---|---|
| 请评估对冲组合 | `('gsr_convergence',)` |
| 金银比收敛现在能否建仓 | `('gsr_convergence', 'gold')` |
| 收敛对冲信号今天触发了吗 | `('gsr_convergence',)` |
| 现在金价多少 | `('gold',)` |
| 金银比现在多少 | `('gold',)` |

`guide_registration("gsr_convergence")` → `GOLD_GSR_CONVERGENCE_GUIDE.md`；contract 解析出 A–D 四模块。

## 文件清单

- `GOLD_GSR_CONVERGENCE_GUIDE.md`（新增）
- `asset_registry.v1.json`（增 `gsr_convergence`，`registry_version=2026-09-11`）
- `tests/test_asset_registry.py`（增触发词/互不抢 gold 用例）
- `tests/test_gsr_convergence_guide.py`（新增，schema + contract + 命中）
- `tests/test_agent_tools.py`（enum 哈希 + load 新 guide）
- `docs/gsr-convergence-hedge.md`（本说明）
