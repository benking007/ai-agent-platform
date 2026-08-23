# apps/dashboard CHANGELOG

按 `git log --oneline -- apps/dashboard`（从旧到新）整理，同类合并，每条一行。日期为该批 commit 日期（东八区）。

## 2026-05 · 并入 monorepo 与 fin-data 前端合并

- `87288e1` 从独立仓库并入 `ai-agent-platform` monorepo 的 `apps/dashboard/`（含 `7668095` 公共 aoth 库并入、`70c7dcf` 安全/质量审查修复）。
- `9c0dbcc` / `3a6124e` markdown 预览改为模态框（agent 报告/会话/数据），修复表格渲染丢行。
- `b523da2` 将 fin-data Web 前端合并进 dashboard（退役 fin-data 自有 `/static`）；`67dd9b8` / `a27415a` iframe 嵌入模式（cookie 凭证 + 横导航）→ 后改为内联 SPA 去掉 iframe。
- `baf1b29` fin-data 代理剥离 X-Forwarded-* + token fallback；`bc84d6f` 静态目录改名并 env 驱动挂载；`c0af3c4` 缓存刷新 `20260509a`。
- `e37d8c1` 「财经」tab 并入 fin-data tab；`80822e2` / `13c3e92` 下线扩展插件统计卡、技能计数过滤 dot 目录。
- `c79ebd3` 品牌 rename「OpenCode → fin-Agent」；`766b870` / `fbeb54c` debrand im-hub → agim。
- `b412b88` / `dfa8bee` / `f2d2ad9` stock-tracker / ash-daily 单一真源迁移收尾（api/agents.py 对齐新 AGENTS_PATH 默认值 + symlink 安全路径检查）。

## 2026-06 · ASPD 接入与任务页

- `2e1bb0b` / `2ccb183` / `0342d5c` ASPD 接入：总览 + skills 分类 + 系统页、主页 ASPD 摘要、fin-data SPA 加 ASPD 一级 nav、快捷入口 + 检索页 ASPD 跳转引导。
- `909c05e` / `ab9d65e` / `6aadfd9` onepage 挂载与数据层迁移、批量同步本地代码与运行数据、下线 ash-daily。
- `a10bf97` / `665a442` Phase3 质量巡检 + dashboard 任务页（类型/状态中文化：全量构建/增量补全/回填/刷新）。

## 2026-08-19 · AI 金融分析师

- `79bb7ba` 右侧栏 AI 金融分析师 chat；`d80c279` 左侧框选『问问分析师』按钮注入 AI 输入框；`c92e7af` / `179b7c9` 多会话（新建/列表/刷新恢复，SQLite 持久化）+ 会话列表默认收起。
- `5f8d409` / `aa4e5ea` AI 分析师工具轮次上限调整为 50；`174104a` 最大输出 2000→240000 token（长报告不截断）。
- `e69ad51` markdown 渲染升级（marked 本地化 + 代码高亮 + XSS 防护）；`9c0dbcc` 报告 markdown 模态预览。
- 稳定性与模型配置：`b7abd18` / `4bc4e4d` 大模型配置模态窗 + 供应商预设独立 key + 底部模型显示；`ad261dd` 默认模型改 deepseek-v4-flash；`f8ff73a` / `9e1c723` 上下文预算放大至 800K 并每轮压缩；`8abe0b7` / `296519e` / `4895cf0` / `e01d2dc` / `46241dd` / `1c0f146` / `89a2c6d` SSE 断流/400/键位/误判等修复与稳定性升级。
- `3d25073` cron 失败告警按任务 + 60 分钟窗口去重；`e8f074a` session sqlite 异常路径关连接 + agent 文件读取限制在目标子目录；`d55a341` 测试日志隔离与 rid 自查。

## 2026-08-20 · 贵金属看板

- `3921195` 贵金属看板一期（宏观驱动/沪金主力/快讯流/比价模块）；`179f9cc` 二期资金持仓卡 + 主力动态化。
- `8c39fb1` / `8d57d21` 贵金属增强（快讯情绪打分/异动归因、交叉比价、晨报）。
- `fe83459` 贵金属数据曲线改 ECharts 组件（本地 vendor，SVG 保留降级）；`d2211ee` / `3b5a420` 资金持仓/库存卡点击切换走势、比价卡与沪金主力卡尾部数据解读。

## 2026-08-21 · 债券与宏观看板

- 债券：`1945fc5` MVP（总览/曲线对比/期限利差/美债国际/宏观/资讯流）；`cd6a232` 阶段二资金面（DR007）；`c5d45e9` / `ce58147` 数据形势总结（8 块 → 11 块全覆盖）；`1f68c1b` 宏观扩展 + 比价 + 日历；`a0aa894` 中债官网官方源；`1b38275` 库模型完善；`d9a1baa` API 库优先改造 + 历史子图。
- 宏观：`cf3001b` MVP（总览卡 + 问题标签 + 摘要 + 4 模块图）；`73829d6` 阶段2（财政/房地产/外部/金融条件/领先 5 模块 + 金融条件热力图 + 曲线倒挂监控）；`815a21c` 阶段3 AI化（评分徽章 + 雷达 + 象限 + 异动 tab）；`655b1e4` 图表空白修复（dispose 重建 + 直达轮询兜底）。
- `261290b` 贵金属数据稳定性增强（realtime_quote_cache 三级降级、资金持仓卡补实时值）。

## 2026-08-22 · 基金市场与 A股市场看板

- `d593d3e` 基金市场看板 MVP（overview/types/performance/etf/flows 5 tab）；`0c61110` 阶段2（公司/持仓/风格/经理/周报 5 tab）；`ae60d3e` 阶段3 AI化（赛道押注/抱团预警/日报 3 tab）；`aedb13b` / `fb59732` AI 选基（第 14 tab）+ 反馈闭环（👍👎/解读卡/历史 chips）。
- `b8796a8` A股市场看板 MVP（A股分类 6 tab）；`b34763d` 阶段2（个股筛选/龙虎榜深度/估值风险/供需行动/智能洞察，11 tab）；`c06364f` 阶段3 AI化（智能日报/涨停复盘/轮动地图/情绪周期，15 tab）。
- `bfc4ed0` 基金名称点击弹出 ifund 详情（240 处 data-fund-code 链接 + detailChannel 事件通道）。
- `0bb15f9` 股票名称点击→确认弹窗→onepage 个股报告自动填码（data-stock-code 全表接入）。
