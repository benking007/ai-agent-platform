# Harness 配置页设计（主/子代理执行参数 + 工具注入清单统一管理）

- 日期：2026-09-06；状态：设计稿（随第二批实施）；基线：4249c42
- 背景：用户指出「自动化管理」（automation-engine）含子代理相关配置，「门控管理」（chat-gates）含主代理配置，且子代理工具注入清单分散——应合并为同一页面管理，归类门控管理位置，命名「Harness 配置」。

## 现状勘察（4249c42）

| 页面/路由 | 现状配置 | 归属 |
|---|---|---|
| /admin/chat-gates ChatGateAdmin | DEFAULT_CHAT_GATE_CONFIG 7 项：max_concurrent_jobs、main_wall_timeout_sec、finalization_timeout_sec、tool_timeout_sec、max_rounds、llm_error_400_max_attempts、tool_failure_streak_limit | **主代理**（chat harness/单 agent 运行时门控） |
| /admin/automation-engine AutomationEngineAdmin | AutomationEngineConfigForm：wall_timeout_sec、token_budget_input/output、orchestrator_rounds、child_count、child_timeout_soft/hard、max_rounds、final_reserve_sec、tool_groups（组开关）等 | **子代理/自动化执行**（rounds/child/预算）+ **工具注入组开关** |
| /admin/automations AutomationAdmin | 自动化任务运营统计与任务管理 | 任务域（不动） |

- 工具注入清单现状：tool_groups 组开关（automation_config 可存），组成员定义在 automation_policy.py:51 写死（审计 P1：组/成员顺序固定，DB 只能开关整组）。

## 设计决策

| # | 决策 | 内容 |
|---|---|---|
| D1 | 承载页 | 新入口「Harness 配置」= /admin/harness（Sidebar 管理区）；/admin/chat-gates 与 /admin/automation-engine 302 重定向到 /admin/harness（保旧链接兼容）；AutomationEngineAdmin/ChatGateAdmin 菜单项移除（页面文件保留供重定向旧路由渲染时内部跳转） |
| D2 | 页面结构 | HarnessConfigPage 分三区：A. 主代理（Harness 主体）执行参数（chat_gate 7 项 + 标题文案重写为主代理语义）；B. 子代理（外援）执行参数（child_count/child_timeout/child_max_rounds/orchestrator_rounds/wall/token/final_reserve）；C. 工具注入清单（组开关可调 + 每组工具成员只读清单 + 说明：news/web 双源组、只读组、写工具组标注） |
| D3 | 存储 | 不合并 DB：chat_gate config 与 automation_engine config 各自存储/API 不变；Harness 页为聚合视图（读写走既有两套 API），避免迁移存量与运行读取路径风险 |
| D4 | 聚合端点 | 新增 GET /api/admin/harness-config → { chat_gate, automation_engine, tool_groups: {name, enabled, members[]} }；members 由后端从工具组定义（automation_policy 收敛出元数据导出函数，暂不挪库）只读返回；PUT 仍分走 /chat-gates 与 /automation-engine 既有端点 |
| D5 | 文案 | nav.chatGateConfig →「Harness 配置」（i18n key 新加 nav.harnessConfig / admin.harnessTitle 等）；分区标题主/子代理语义化（用户模型：主代理=分析主体、子代理=外援加速） |
| D6 | 权限 | 沿用 admin 门控（与管理页一致）；工具注入清单仅 admin 可见 |

## 范围边界（本批）
- 前端：新页 + 菜单 + 重定向 + 三区表单/清单；测试 npm test；build
- 后端：GET /api/admin/harness-config 聚合端点 + 工具组成员元数据导出（只读）；不改既有 config 写路径；后端 97+ 模块全量
- 不含：审计第二批的大范围参数化（路由权重/feasibility/stall/quality 阈值入 config——另批）；工具组成员动态化（另批）

## 验收
1. 管理菜单见「Harness 配置」，旧两路由跳转至新页；
2. 一页可见并保存主代理 7 参数、子代理执行参数、工具注入组开关与成员清单；
3. chat-gate 与 automation-engine 既有保存/加载不受影响（页面写回各自 API）；
4. npm test 全绿 + build 成功；后端全量 0 失败。
