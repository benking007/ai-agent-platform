# Changelog

本仓库所有显著变更均记录于此（Keep a Changelog 风格，按主题合并同类提交）。

> 注：仓库尚无 release tag，段落按提交日期划分；「未发布」收录最新一批仍在演进的提交（2026-08-21 之后：看板 AI 化、XTick、dashboard 联动）。历史实际始于 2026-04-10（monorepo 前身 fin-data 独立库），故在 2026-07 之后补充「2026-04 ~ 2026-06」段落。

## [未发布]

### 增强
- **A 股日频 P1 硬门**：`daily_basic` 写后校验 close / turnover_rate_f / source 非空率（低于 0.99 则任务失败、不推进水位；ps_ttm 只告警）；晚间 quality 增加 triad `mirror_only`（全日样本才 fail）；生产拒绝重建空的 `market_*` 壳。

### 新功能
- **XTick 实时补充源接入**：`crawl_xtick.py` 8 类任务（快讯 / 涨跌停 / 情绪 / 集合竞价 / 1 分钟线 / 资金流 / 成交额 / 基本面），补齐 Tushare 等源覆盖缺口（默认停用，父代理验证后启用）。
- **A股市场看板阶段 3（AI 化）**：智能日报（6 节 + LLM 摘要 5s 降级）、涨停复盘（池 / 连板 / 炸板率 / 昨涨停表现）、轮动地图（31 行业 × 1/5/20/60 日 rank）、情绪周期（温度计 / 估值分位 / 拐点信号），前端 15 tab。
- **dashboard 个股 / 基金联动**：股票名称点击 → 确认弹窗 → onepage 个股报告自动填码加载（`/onepage?code=`）；基金名称点击 → ifund 详情弹窗（240 处 `data-fund-code` 链接，业绩榜 / ETF / 资金流 / 风格 / 赛道押注 / AI 选基全覆盖）。

## [2026-08]

### 新功能
- **单库合并（6 库 → 1）**：fin-data 收敛为唯一业务库，前缀分域（`core_` / `market_` / `fundamental_` / `flow_` / `text_` / `ops_`），旧表写开关 `FIN_DATA_LEGACY_WRITE` + 归档（cz 策略等指向 retired 表）。
- **数据迁移 Phase 1-3**：schema 建表与标的 / 日历 / 财务 / 资金流 / 题材 / 情绪收敛、港美标的字典补全、大表幂等对账；增量管道优化（批量拉取 + 限频 + 断点续传）；调度时间调整。
- **任务引擎与质量巡检**：`ops.jobs` + worker + `/api/v1/jobs`，质量巡检 / 自动补全 / 告警，dashboard 任务管理面板（类型 / 状态中文化）。
- **A股市场看板 MVP / 阶段 2**：6 端点（overview / indices / sectors / flows / sentiment / news）+ 快照 / 宽度 / 指数估值表 + crawl 工作日 16:30；阶段 2 增个股筛选 / 龙虎榜深度 / 估值风险 / 供需行动 / 智能洞察 5 端点，前端 11 tab。
- **基金市场看板 MVP / 阶段 2**：ifund SQLite 只读直连 + tushare 补缺，总览 / 类型 / 业绩榜 / ETF / 资金流；阶段 2 增公司 / 持仓 / 风格 / 经理 / 周报，前端 10 tab；修复聚合阻塞（asyncio.to_thread 线程池）。
- **AI 选基**：`fund-market-ai-pick`（规则 NLU + DeepSeek 解析 → 硬筛 → 多因子打分 → 数据引用理由），反馈闭环 `ai_pick_feedback`（like / dislike / reshuffle）+ LLM 组合解读。
- **宏观看板 MVP → 阶段 3**：us / cn_macro_monthly 落库 + FRED 采集器；财政 / 房地产 / 外部 / 金融条件 / 领先 5 模块（美 39 指标 / 中 12 指标）；阶段 3 AI 化：5 维分位评分 + 美林时钟定位 + 异动归因 + 每日宏观简报（cron 08:55）；宏观端点补齐（series / indicators / freshness）。
- **债券看板 MVP → 阶段 3**：bond-overview / curve / spreads 三端点（中债官网 + 问财 + 美债 + Shibor + 期货 + ETF + 汇率）；阶段 2 资金面 DR007 / HYG、LQD；阶段 3 持久化（`bond_daily_snapshot` + 采集 cron + 库优先 + 新鲜度巡检 + 晨报）；宏观扩展（工业增加值 / 社零 / 固投 / M1）+ 债汇联动 + 数据日历；credit-spread / macro / etf 历史端点；yfinance 依赖三级降级。
- **贵金属看板一期 → 二期 + 治理**：宏观驱动 / 沪金主力 / 快讯流 / 比价模块；ETF 持仓 / DXY / 上期所仓单持久化（`gold_pm_daily_snapshot` + `gold_etf_holdings_history`）、COT 周历史、交叉比价（金铂 / 金铜 / 金油 + 矿业指数）、每日晨报（钉钉 + 邮件）、ECharts 图表组件；`realtime_quote_cache` DB 缓存层（Yahoo → 腾讯 → DB 三级降级）。
- **美股看板 / 温度与牛熊回测**：`us_market_board` / `us_temperature` 看板模块 + us_backtest 牛熊回测引擎（skills/fin-data-us-backtest）。
- **onepage 2.0**：个股 OnePage 全量模块（五维评分 / 五卡 / 直连 LLM / 缓存），挂载 tushare_fina 数据层。
- **AI 金融分析师 chat**：右侧栏 chat（SSE 流、多会话 SQLite 持久化、上下文预算 800K 自动压缩、工具轮次上限 50、大模型供应商预设 + 独立 key）；快捷入口「问问分析师」。
- **ASPD 持久化 P0 / P1**：一致预期 + 研报入库，公告 + F10 入库；红K 统计改 T 日 15:30 跑批并修复数据链路。
- **文档**：DATA_DICTIONARY 收编至 97 表；新增 GOLD_PM / BOND_PM / A_SHARE_PM / FUND_PM 专题与 endpoint 速查；fin-data 独立仓库废弃归档，部署指引改指 monorepo。

### 增强
- 增量管道性能（批量拉取 / 限频 / 断点），yfinance 全局节流 + 429 指数退避。
- 债券 / 贵金属巡检增强（单源指标合理性检查，如 10Y 中债 >15bp 日变动告警）。
- 黄金 API 全面打通（gold-extra-history 五 metric、COT 周持仓、快照明细）。

### 修复
- 基金市场看板假死（慢聚合阻塞事件循环）、宏观图表空白（ECharts 悬空实例）、解禁市值单位 bug、快照链旧值回环。
- 黄金 / 债券空数据降级（GDX/GDXJ、矿业 ETF、yfinance 超时兜底 + 缓存）。
- AI 分析师断流 / 误判取消 / 400 透传 / 熔断 / request-id；cron 告警按窗口去重。
- 安全工程：P1-4 持仓 / 敏感文件移出版本库并补 .gitignore，健康检查 / 批量 UPDATE / 索引优化。

## [2026-07]

### 维护
- 下线 ash-daily subagent（从未运行，无调度注册）。

## [2026-04 ~ 2026-06]（更早历史）

### 2026-06

- **聚合 dossier 综述层（9 端点）**：Phase 1-3 落地 stock / market / industry / commodity / hk-stock / us-stock / fund dossier + market-strategy / stock-signals，一站式综述查询；元数据 LRU+TTL 缓存（fund-dossier 提速 5x）。
- **ASPD A股直连数据源**：week1-3 交付 9 端点（研报列表 / PDF / 全球资讯 / 资金流 / 巨潮公告 / 同花顺一致预期 / F10 / mootdx 实时盘口 / 逐笔），em 防封基建 + mootdx 长连接保活 + 单元测试；dashboard 接入 ASPD 导航 / 摘要 / 检索跳转。
- **日线镜像层（data_mirror）**：Phase A-D（日线 read-through → 复权因子 → us_daily + fund_nav → 季度财务 + 申万行业，10 表全套）+ 盘后增量 cron + 历史回填 CLI。
- **红K 线统计修复**：5 周静默错误数据 3 件套修复、增量模式、元数据缓存提速；选股通池抓取失败率治理（chunked upsert + ping reconnect）。
- **黄金智能体增强**：夜盘门控改黄金 T+D、事件驱动告警层（--alert）、积存金短线三时段监控、日报叠加国内金价换算。

### 2026-05

- **monorepo 建立（2026-05-08）**：ai-agent-platform init，fin_data / dashboard / stock-tracker 子树并入；共享 aoth lib 收编，verify_unified.py 入库。
- **dashboard 前端合并**：fin-data SPA 内联进 dashboard（去 iframe），新增 Agent Runtimes 面板（claude-code / opencode / codex）、markdown 预览弹窗、品牌统一（OpenCode → fin-Agent → agim）。
- **agents 单一真源迁移**：stock-tracker / ash-daily / gold 系列迁入 monorepo，_template 脚手架落位，多入口只读接入（Claude Code / codex）。
- **安全审查 phase 1-3**：token 鉴权（localhost 免鉴权）、CORS 白名单、异常清理与查询 DoS 上限、realtime 端点异步 + 专用线程池。
- **策略**：red-k-pick v1.0（替代 low-position-pick + leader-pick）、paper-trade 桥接外部策略、retention 清理机制、美股牛熊回测（us_backtest）。

### 2026-04（fin-data 前身独立库历史）

- **项目初始化与情绪分析**：初始提交（2026-04-10），雪球数据采集 + SnowNLP 情感分析 + 五因子模型 + 操作建议 + 专业 HTML 报告；情绪分析并入 fin-data 体系（sentiment_cache / sources 注册 / cron）。
- **红K 线统计**：`crawl_kline_stats` + kline_stats 表 + 专属 API（排行榜 / 个股 / 市场摘要）+ 原始日线入库本地计算 + 增量模式。
- **行业龙头池**：子项目骨架 + 大量主题种子（AI 大主题 / 芯片半导体 / 机器人 / 生物医药 / 光伏 / 新能源车与锂电 / 汽车智能化 / 港股龙头），出入池策略闭环（decay / 自动降级 / 共振入池 / ST 检测 / diff / review），cron 接入 + 回测脚本。
- **SQLite → MySQL（阿里云 RDS）迁移**：迁移框架 + MySQL 适配层（索引 / 保留字反引号 / 前缀索引 / 连接池，每请求 26s → <100ms）、yp_topic 去重与 UNIQUE 索引。
- **前端重构**：Claude 风格全新 SPA（暗色模式 / 移动端响应式）、系统管理全功能 + 贵金属行情页 + 条件选股页补齐、定时任务密码闸门、破缓存（no-cache + 版本号）。
- **金十 MCP 接入**：标准 MCP over HTTP（去 mcporter 依赖）、token 归一化与自检、SSE 解析器修复；贵金属 1s 自动刷新 + 涨跌红绿闪烁。
- **稳定性**：/health 端点 + 全局异常处理 + SQLite WAL + systemd 守护；stock-tracker × OpenClaw 冲突修复（策略隔离 + 分层）。

## 分组维度说明

- 变更按主题归类：fin-data 基础 / fin-data 看板（A股 / 基金 / 宏观 / 金债 / 美股）/ XTick 数据源 / dashboard 前端 / agents / docs。
- 同类提交已合并（如「债券看板阶段 1-3」「贵金属治理多批」），以里程碑可追溯为准，未逐条罗列。
- 全仓共 326 个 commit（2026-04-10 起至 0bb15f9），无 release tag。
