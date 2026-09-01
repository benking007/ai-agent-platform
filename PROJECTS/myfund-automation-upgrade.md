# myfund 自动化引导升级：卡片配置化 + 条件自定义 + 自选基金 3 卡

> 日期：2026-08-30（实施/验证 2026-08-31）
> 状态：已实施完成（代码已提交）+ Lane C 验证通过（2026-08-31）
> 上游：v4-pro 三策略设计（`PROJECTS/myfund-fund-automation-strategies.md`，归档于工作区）

## 一、需求

1. **引导卡可配置化**：自选页「为自选开启自动化」的卡片（现前端 `AUTO_CARDS` 硬编码）改到模板管理（task_template）中配置，TemplatesAdmin 可增删改/启停/调参
2. **条件预设 + 自定义**：W3 类条件卡的预设条件可配置（现前端 templates.js 死板），并支持用户自定义文字条件
3. **自选基金 3 张引导卡**（v4-pro 策略设计）：F1 基金盘前解读（daily 08:40）、F2 估算预警（interval 30m + 防抖）、F3 穿仓分析（手动/周一 cron）

## 二、接口契约（前后端对齐）

### 2.1 模板引导卡配置 `card_config`（task_template 新增 JSON 列）

```json
{
  "icon": "cal|bell|trend|chart|shield",
  "freq": "daily|30m|manual",
  "time": "08:30",
  "plan_type": "repeat",
  "conditions": [{"key": "ema21", "label": "跌破 EMA21"}, {"key": "custom", "label": "自定义"}],
  "order": 1
}
```
- 无 card_config 或 card_config.enabled=false 的模板不作为引导卡渲染
- `_row_to_api` 增加 `card_config` 字段；TemplateCreate/Update 增加可选 `card_config: Optional[dict]`
- seed 默认模板写入：W3/W6（股票卡，兼容现有 3 张卡）+ F1/F2/F3（基金卡）
- GET /api/templates 响应每项含 card_config（前端据此渲染）

### 2.2 新任务类型（automation.py TASK_TEMPLATES / AGENT_PROMPTS / task_type 校验）

| task_type | 名称 | 调度建议 | needs_harness | 脚本 |
|---|---|---|---|---|
| F1_FUND_PREVIEW | 基金盘前解读 | daily 08:40 | true (executor) | fetch_watchlist_funds → fetch_fund_profiles → fetch_market_quotes → compute_exposure → render_report |
| F2_EST_ALERT | 估算预警 | interval 30m | true | fetch_estimates → compute_alert（纯数值判定，防抖 .alert_state.json）→（命中）executor 播报 |
| F3_LOOKTHROUGH | 穿仓分析 | manual（可 cron 周一） | true | fetch_watchlist_funds → fetch_fund_profiles(全持仓) → compute_concentration → compute_overlap → compute_style_drift → render_report |

### 2.3 共享模块 `app/fund_lookthrough.py`（sync，三策略共用）

| 函数 | 作用 |
|---|---|
| `list_user_funds(user_id)` | watchlist_item type=fund 列表 |
| `load_profile(code)` | 单基金穿透档案（iFund detail+holdings + tushare portfolio/nav + classify_strategy） |
| `estimate_sync(code)` | asyncio.run(fund_estimate.estimate) 桥接 |
| `industry_exposure(profiles)` / `stock_exposure(profiles)` | sw_l1 行业暴露 / 穿透个股暴露（Σ w_i·hold_ratio） |
| `overlap_matrix(profiles)` / `concentration(profiles)` | 余弦重叠 / 行业 HHI、CR5 |
| `port_weighted_estimate(profiles, weights=None)` | 组合加权估算（v1 等权，预留 weights） |

单基金 profile 快照契约：`{code, name, strategy, fund_type, benchmark, nav_prev, nav_date, position_stock/bond/cash, top10:[{asset_code,name,hold_ratio,sw_l1..l3}], holdings_asof, est_change_pct, est_time, source}`

### 2.4 动态标的注入

任务创建时把 `user_id` 写入 `params.user_id`；F1/F2/F3 脚本运行时按 user_id 查自选基金（不静态存 symbols）。build_planner 为 F1/F2/F3 生成任务包时用 templates/task_scripts/ 预置脚本（方式 A：预设脚本模板复制+参数化，不依赖 creator LLM 现写）。

## 三、前端设计

1. `Watchlist.jsx`：
   - 删除硬编码 `AUTO_CARDS`，改为从 `templatesApi.list()` 拉模板，按 `card_config.enabled` + category（股票卡/基金卡）过滤渲染
   - 股票 tab 渲染股票卡（W3×2 + W6），基金 tab 渲染基金卡（F1/F2/F3）
   - 接口失败时 fallback 内置默认卡（不空页面）
2. `TaskWizard.jsx`：
   - 条件步骤：预设条件从 `template.card_config.conditions` 渲染勾选（多选）；新增「自定义条件」文本输入框（如"跌破 38.6 元"），提交时自定义文本并入 params/prompt
3. i18n：F1/F2/F3 卡文案、自定义条件 label、基金 tab 引导区标题

## 四、实施批次

- **Lane A（后端，cursor）**：P0 fund_lookthrough.py + tasksdk 补封装；P1 三套 pipeline 脚本 + task.json 模板（templates/task_scripts/ 预置 F1/F2/F3 fetch/compute/render）；P2 automation.py 加 F1/F2/F3 + AGENT_PROMPTS + task_type 校验 + templates.py card_config（表/API/seed）+ build_planner 支持 F1/F2/F3 生成
- **Lane B（前端，cursor）**：Watchlist.jsx 卡片配置化渲染 + TaskWizard 条件预设/自定义 + 基金 tab 3 卡 + client.js/i18n
- **Lane C（验证）**：联调后跑 run_tests.sh + 前端 build + 真实基金冒烟（F1/F2/F3 各建一个任务验证 pipeline）

## 五、测试计划

- test_fund_lookthrough.py：穿透/重叠/HHI/加权估算各 1 例（mock）
- compute_alert 防抖状态机：首次/冷却/方向反转
- card_config 序列化/seed 兼容；模板 CRUD 带 card_config
- 冒烟：真实自选基金建 F1/F2/F3 任务 → run → 产物/播报

## 六、已知风险

- 全持仓依赖 tushare portfolio，缺则降级前十大 + 提示覆盖率
- 场外 T+1：报告标「昨日披露净值 + 今日预估」
- F2 权重 v1 等权（持有份额未知），预留 params.weights 二期
- 通知 summarize 不得截断关键数字（阈值/百分比）

## 七、实施与验证记录（2026-08-31）

### 7.1 提交记录

| commit | 说明 |
|---|---|
| `fix(automation) f1fbec0` | executor 截断修复（4 文件） |
| `test(automation) 6c074a6` | f123_smoke.py |
| `feat(automation) 2381f0d` | 配套收尾（18 文件） |
| `test(myfund) 9fd356e` | 补录 24 个测试资产 |

### 7.2 验证结果

- 后端全量单测：57 模块 0 失败（~96s；已知 1 个 summarize 时序 flake，重跑可过）
- 前端 build 通过，且与线上 health 哈希一致（`index-BVabCLFJ.js`）
- 真实基金冒烟（000001 / 002963 / 018388），三者均走调度器触发真实 pipeline（scheduler → run_automation_task → scripts_runner → executor → notify）：
  - F1_FUND_PREVIEW：success，产物 6067B
  - F2_EST_ALERT：success，静默未触发（预期）
  - F3_LOOKTHROUGH：success，产物 3184B

### 7.3 实施中发现并修复的缺陷

**缺陷**：executor 长报告输出被截断，误判「无 answer」。

**根因（双重）**：
1. 未显式传 `max_tokens` → DeepSeek 服务端默认 4096，长报告截断（`finish=length`）
2. `deepseek-v4-flash` 为带推理模型（`reasoning_content`），思考消耗 max_tokens 预算，长输入时 `content` 被截断为空

**修复**：
- `run_agent` / `run_agent_sync` 支持 `max_tokens` 透传
- executor 角色上限 8192（`_EXECUTOR_MAX_TOKENS`）
- 快照注入 LLM 前裁剪全持仓明细（`_trim_snapshot_for_llm`，保留前 20 条）
- `llm._build_body` 默认 `thinking={"type":"disabled"}`（`extra_config` 可覆盖）

**效果**：修复后 executor 耗时 72s → 16s。另补 max_tokens 模型侧可配（fc34946）：run_agent 的 max_tokens=None 时按「model 表字段（admin 模型管理页可配）→ _output_cap 默认值」解析，绝不向 API 透传 None；DEFAULT_MODELS 预设 flash/vision=4096、pro=8192，seed 自动为已存在但 max_tokens 为空的默认模型行补默认值（当前生产库已补齐）。模型生成参数全面可配（eb009ea）：model 表新增 top_p/seed 列，DEFAULT_MODELS 预设 temperature（flash/vision 0.2、pro 0.3，金融分析低温区间）、top_p 0.9、seed 42，admin 面板可见可改；llm 请求体按「显式 > 表字段 > extra_config」带入 temperature/top_p/seed。

### 7.4 遗留待办

- git 历史清理（filter-repo，需授权）仍在待办。
