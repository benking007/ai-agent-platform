---
name: fin-data-index
description: 当用户泛化询问「最近市场有什么」「今天有什么机会」「盘面情况」等时，本技能仅做导引：列出金融数据库可用的子能力，由 Agent 再选择 1～2 个细分技能加载并查询。不直接查库，不编造数据。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-index（金融数据查询导引）

## 何时使用

- 用户问法较**泛**：如「最近市场有什么情况」「今天有哪些机会」「盘面怎么样」「有什么值得看的」。
- 用户未明确指定要查「快讯 / 题材 / 涨停池 / 机构买卖 / 情绪异动 / 人气股 / 实时行情 / 条件选股 / 市场情绪 / 红K统计 / 行业龙头 / 模拟盘」中的某一类。

此时先加载本技能，根据用户意图**再选下面某一项或几项**加载并执行。

---

## 导引优先级（必读）

**多数自然语言与选股相关**，导引时请**优先考虑条件选股 API**，再用其他分析类 API 承接或补充：

- **首选**：若用户问法涉及「有哪些股票 / 什么标的 / 选股 / 形态 / 创新高 / 板块 / 主题 / 条件」等，**优先推荐并加载 fin-data-realtime-conditions**（实时条件选股），由该技能与后端关键词匹配承接。
- **其次**：再按用户具体措辞判断是否还需快讯、题材、涨停池、机构买卖、情绪异动、人气股、实时行情、市场情绪、红K统计等，选择 1～2 个 **fin-data-*** 技能配合使用。

---

## 金融数据子能力与对应技能

（**实时条件选股** 排首位，便于优先匹配选股类意图。）

> **🔌 重要路由纪律（2026-06-06 加）**：当用户问个股行情/财务/资金/估值四大类时，**优先 fin-data 子 skill**。**若环境提供妙想 MCP 且 `mx_data` 工具存在则可用，否则略过**；即便妙想可用也不要直接走它。原因：fin-data 本地直连无 API 配额消耗、字段稳定可控；妙想走外部 API（消耗 MX_APIKEY 配额，是钱）。妙想仅在三类场景适用（且工具必须存在）：(1) 用户问"基本面综述"等跨多维度合一；(2) 妙想独家数据（关系图谱/关联公司/高管经历）；(3) 上述 fin-data 兄弟实测覆盖不到。**对照表**：现价→fin-data-realtime-quotes / PE+PB→fin-data-stock-daily-basic / ROE+毛利→fin-data-fina-indicator / 三大表→fin-data-fina-statement / 分钟资金→fin-data-aspd-moneyflow / 研报→fin-data-aspd-research / F10 文本→fin-data-aspd-f10 / 五档→fin-data-aspd-quote-realtime。

| 子能力 | 技能名 | 典型问题 |
|--------|--------|----------|
| **实时条件选股** ⭐ 优先 | **fin-data-realtime-conditions** | 创新高、箱体突破、老鸭头、主题/行业/市值选股、形态选股 |
| 同花快讯 | **fin-data-flash** | 盘前快讯、某日快讯、按关键词搜快讯 |
| 优品题材 | **fin-data-topic** | 某日题材、板块逻辑、代表股、搜题材 |
| 选股通全/涨停池 | **fin-data-pool** | 昨日涨停、炸板、强势股、跌停、新股次新 |
| 机构买卖 | **fin-data-org-trade** | 某日机构买卖、龙虎榜机构、按股票/原因搜 |
| 情绪异动解读 | **fin-data-emo-mover** | 某日异动解读、按股票/关键词搜解读 |
| 人气股 | **fin-data-popular** | 某日人气榜、某股近期人气排名 |
| 实时行情 | **fin-data-realtime-quotes** | 指数/个股当前价、大盘怎么样 |
| **市场情绪分析** | **fin-data-sentiment** | 当前市场情绪、操作建议、五因子评分、情绪报告 |
| **红K线统计** | **fin-data-kline** | 连红排行榜、30日涨幅榜、某股红K表现、全市场红K摘要 |
| **行业龙头池** ⭐ NEW | **fin-data-industry-leaders** | 某行业龙头清单、一股多池反查、龙头池新增/剔除 diff、自动候选池、龙头共识回测 |
| **策略模拟盘** ⭐ NEW | **fin-data-paper-trade** | 模拟盘总览/收益率/胜率、持仓/成交流水、触发策略跑批、到期平仓；当前挂 low-position-pick v3.2.1 |
| **策略/观察池** | **fin-data-strategies** | 机构共识、人气+资金共振、题材龙头、情绪强度、快讯驱动、行业龙头多源共振 等组合观察池 |
| **基金 / 条件选基** | **fin-data-fund-basic** / **fin-data-fund-nav** / **fin-data-fund-portfolio** | 查基金代码、基金基础信息、净值、持仓；基金属于金融数据库 / 投资体系的一部分。`ttfund-natural-language` 本仓 myfund 未上线，**不得假设可用** |
| **美股 / 港股 / 全球证券** | **fin-data-us-quote** / **fin-data-us-fina** / **fin-data-hk-basic** / **fin-data-hk-quote** / **fin-data-hk-fina** | 美股报价与财务走 `fin-data-us-*`；港股（如 00700.HK）走 `fin-data-hk-*`；全球财经资讯走 `fin-data-aspd-news-global`。**finnhub 通道未配置，不得作为兜底路由** |
| **ASPD 导引** ⭐ | **fin-data-aspd-index** | 若用户对 A 股直连补充能力问得**泛**（"对这只股看一下"/"全面了解"），先来这个 router 选 1-2 个 ASPD 细分 |
| **个股研报 / PDF** ⭐ ASPD | **fin-data-aspd-research** / **fin-data-aspd-research-pdf** | 某股最近研报、机构评级、卖方一致预期 EPS、研报全文 PDF；东财 reportapi（免 key） |
| **个股巨潮公告** ⭐ ASPD | **fin-data-aspd-announcements** | 某股最近公告、按关键词搜公告、按日期区间过滤；按真实 orgId 查 cninfo（比 Tushare `anns_d` 按个股更省请求） |
| **一致预期 EPS / 前向 PE** ⭐ ASPD | **fin-data-aspd-eps-forecast** | 机构一致预期 EPS（未来 1-3 年）+ 行业平均，用于算前向 PE / PEG / PE 消化；同花顺 10jqka |
| **分钟级主力资金流** ⭐ ASPD | **fin-data-aspd-moneyflow** | **盘中**实时主力 / 大单 / 超大单净流入（分钟级）+ 日级 120 日；Tushare moneyflow 只有日级粗粒度 |
| **公司面文本（F10 9 大类）** ⭐ ASPD | **fin-data-aspd-f10** | 公司概况 / 财务分析 / 股东研究 / 行业分析 全文（通达信 TCP）；Tushare 无文本面接口 |
| **五档实时盘口** ⭐ ASPD | **fin-data-aspd-quote-realtime** | 茅台现在 5 档买卖 / 买一价 / 卖一量、批量看 N 只股盘口；通达信 TCP（fin-data-realtime-quotes 只 1 档） |
| **7×24 全球财经资讯** ⭐ ASPD | **fin-data-aspd-news-global** | 最近全球大新闻、今天财经头条（**替代已下线的财联社快讯 cls.cn**） |

---

## 操作步骤

1. **解析用户意图**：从泛化问法中判断可能关心的维度（**选股/形态/条件/主题** 优先视为条件选股；若出现 **基金 / 基金代码 / 选基 / 条件选基 / 基金筛选**，优先导引至 **fin-data-fund-basic** / **fin-data-fund-nav**（`ttfund-natural-language` 本仓 myfund 未上线，不得假设可用）；若出现 **情绪 / 仓位 / 建议 / 风险偏好 / 五因子 / 情绪报告**，优先导引至 **fin-data-sentiment**；若出现 **连红 / 红K / 强势股 / 30日涨幅 / 红K摘要**，优先导引至 **fin-data-kline**；若出现 **行业龙头 / 某行业的龙头是谁 / 一股多池 / 龙头池新增剔除 / 自动候选**，优先导引至 **fin-data-industry-leaders**；若出现 **模拟盘 / 策略业绩 / 当前持仓 / 策略跑批 / 收益率 / 胜率**，优先导引至 **fin-data-paper-trade**；其次为信息/题材/强势股/资金/情绪/人气/实时报价）。若出现 **美股 / 纳斯达克 / 标普 / 道指 / 明确美股 ticker**，优先导引至 **fin-data-us-quote** / **fin-data-us-fina**；若出现 **港股 / .HK**，优先导引至 **fin-data-hk-basic** / **fin-data-hk-quote** / **fin-data-hk-fina**；全球财经资讯走 **fin-data-aspd-news-global**。**finnhub 通道未配置，不得作为兜底路由**。勿用 A 股 `sh/sz` 代码格式硬查。**ASPD 系列优先级**：若出现「研报 / 评级 / 一致预期 / EPS 预测 / PE 消化 / 前向 PE」→ `fin-data-aspd-research` + `fin-data-aspd-eps-forecast`；「巨潮公告 / 业绩说明会 / 持续督导」→ `fin-data-aspd-announcements`；「分钟级主力 / 盘中资金流」→ `fin-data-aspd-moneyflow`；「F10 / 公司概况 / 大股东文本 / 行业分析全文」→ `fin-data-aspd-f10`；「五档 / 买一价 / 卖一量 / 盘口深度」→ `fin-data-aspd-quote-realtime`；「全球财经 / 7×24 资讯 / 替代财联社」→ `fin-data-aspd-news-global`。
2. **选择 1～2 个子技能**：**选股相关或意图不明时，优先选 fin-data-realtime-conditions**；**基金相关**优先选 **fin-data-fund-basic** / **fin-data-fund-nav**；**情绪判断**优先选 **fin-data-sentiment**；**红K统计**优先选 **fin-data-kline**；**行业龙头池**优先选 **fin-data-industry-leaders**；**策略模拟盘**优先选 **fin-data-paper-trade**；**美股**选 **fin-data-us-quote** / **fin-data-us-fina**；**港股**选 **fin-data-hk-basic** / **fin-data-hk-quote** / **fin-data-hk-fina**；**全球资讯**选 **fin-data-aspd-news-global**（**finnhub 通道未配置，不得作为兜底路由**）；其余按上表加载其他 fin-data-* 技能，按各技能 When to use 与 Steps 执行查询。
3. **汇总与摘要**：将子技能返回的结果做简短汇总，标明数据来源与日期；**禁止编造数据库中不存在的记录**。

---

## 前置条件

- **A 股 / 港股 / 美股本地栈**：数据服务已启动：`extensions/fin-data` 下 `python3 -m uvicorn query_api:app --host 0.0.0.0 --port 8000`。**API 根地址**：默认 `http://localhost:8000`，可通过环境变量 `FIN_DATA_BASE_URL` 配置。
- **finnhub 通道未配置**：`/api/v1/finnhub/health` 的 `configured=false`，四处 env 均无 `FINNHUB_API_KEY`。**不得把 `fin-data-finnhub` 作为兜底路由**；美股走 `fin-data-us-*`，港股走 `fin-data-hk-*`，全球资讯走 `fin-data-aspd-news-global`。
