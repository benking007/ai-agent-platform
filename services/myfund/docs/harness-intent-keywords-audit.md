# Harness 意图关键词 → 注入映射审计(2026-09-09,基线 0684d73)

> **历史审计快照。** 其中 screen 执行链、模块与门禁描述已于 2026-09-09
> 完成退役；保留原文仅用于追溯当时结论，不代表当前产品路径。

只读审计产物(3 个 codex lane 合并),文件域:orchestration_core.py / chat.py / agent_orchestrator.py / intent_classifier.py / screen_intent.py / guide_bundle.py / knowledge_routes.py / model_routing.py / screen_flags.py。

## 一、真实注入「分析框架/研究编排」的关键词(orchestration_core.py)

### A1. 资产研究主开关与深度(注:进入研究编排=注入 dimensions/guide/child-wave)

| 正则 | 关键词原文 | 命中→注入 | 行号 |
|---|---|---|---|
| `_ASSET_ANALYSIS_INTENT_RE` | 分析/研究/评估/诊断/比较/对比/**筛选**/配置/复盘/估值/基本面/持仓/组合/策略/建议/机会/风险/相关性/回撤/收益/完整报告/深度报告/收集/汇总/监测/跟踪/追踪/新闻/资讯/快讯/规则/**指标**/**信号**/**触发**/结论 | asset_research=True → F/C 编排,dimensions+guide+child/wave(默认 F:1子/2波; C:2子/3波) | 1456 |
| `_RESEARCH_ACTION_RE` | 分析/研究/评估/诊断/比较/对比/筛选/配置/复盘/策略/建议/判断/核验/计算/规则/信号/触发/结论/完整报告/深度报告 | 抑制 quick;与金融词共触发 fallback asset type | 1462 |
| `_COMPREHENSIVE_RESEARCH_RE` | 全面/深度/完整/详实/系统性/多维/多源/交叉/组合/持仓/配置/同业/产业链/上中下游/情景/压力测试/归因/**筛选**/排名/报告 | 直接 depth=comprehensive(C) | 1467 |
| `_FINANCIAL_RESEARCH_CONTEXT_RE` | 投资价值/配置价值/投资机会/买入/卖出/加仓/减仓/股价/市值/市盈率/市净率/财报/盈利/分红/股息/净值/收益率/回撤/行业/板块/赛道/资产/证券 | asset type 兜底 financial_research | 1675 |

### A2. 评分加分/降级词(影响 single vs orchestrated)

| 正则 | 词 | 效果 | 行号 |
|---|---|---|---|
| `_DEPTH_RE` | 全面分析/深度(分析研究评估)/完整分析 | +2 分 | 1244 |
| `_CROSS_SOURCE_RE` | 多源/多渠道/交叉核验/多个来源/两(2多)轮核验/行情×公告研报新闻资金(成对出现) | +2 分 | 1245 |
| `_COMPARE_RE` | 比较/对比/横向/产业链/上中下游/同业 | +1 分 | 1250 |
| `_LONG_REPORT_RE` | 长报告/完整报告/详细报告/深度报告/完整详实/结构化 Markdown/对比表 | +1 分 | 1251 |
| `_QUICK_LOOKUP_RE` | 价格/现价/行情/涨跌/涨幅/净值/估值/成交量/代码/公告/研报;现在(当前今天)N 多少(涨跌);最近表现(走势) | → single(Q)(被 A1 研究词抑制则升级 F/C) | 1255 |
| `_EXPLICIT_SINGLE_SOURCE_RE` | 只(仅)查(看用基于参考)…行情公告研报新闻资金流净值网页来源数据源/单一来源 | → 评分 single(最终仍可能 orchestrated) | 1262 |
| `_QUANTIFIED_TARGET_RE` | 2-9/两…九 只(个类) A股港股美股股票基金 ETF 标的代表 | target_count=N,≥2 → C | 1267 |
| `_EXPLICIT_MULTI_TARGET_RE` | 比较(对比横向综合)…这些/上述/以下/两者/三者/它们/多个 | target_count≥2 → C | 1272 |
| 硬编码 | 多只(个) 股票(基金 ETF 标的) | ≥2 → C | 1392 |
| 代码识别 | `[A-Z0-9.$:]+` 全匹配 / 边界搜索 | 增加 target_count | 1337 |

### A3. 显式深度词(continuation retarget 才生效)

| 词 | → depth |
|---|---|
| 简答/简单(简短简要精简)回答…/快速答…/速答 | quick(0子/1波,但 asset_research 仍 true) |
| 重点(分析看回答)/聚焦/专项分析 | focused(F) |
| 深入/深度/全面/完整(分析研究评估) | comprehensive(C) |

### A4. 结构化规则合同(命中后**替代** guide 维度,注入"指标/运算符/信号"维度)

| 正则 | 词 | 行号 |
|---|---|---|
| `_RULE_SCOPE_PREFIX_RE` | 按照/根据/基于 | 1472 |
| `_RULE_CUE_RE` | 按/按照/根据/基于/规则/条件/信号/触发/判断/结论 | 1473 |
| 指标提取 | 大写字母+数字(周期),如 MA(20日)/RSI14/MACD | 1475-1485 |
| 运算符别名 | >=/≥/大于等于… >/高于/大于/突破/上穿… </低于/跌破… =/等于… | 1487 |
| 信号词 | 金叉/死叉/超买/超卖/多头等(需含字母或中文,非纯数字) | 1495+ |

### A5. reasons 全集(审计线索)

depth_intent:+2 / multiple_targets:N:+2 / cross_source_verification:+2 / comparison_or_value_chain:+1 / long_report:+1 / quick_lookup_guard:single / single_source_guard:single / threshold:N/3 / task_creation_guard:single / explicit_factor_lookup:single / guide_fallback:type:reason / adaptive_goal:quick_or_non_asset_single / adaptive_asset_research:focused|comprehensive / structured_rule_contract:N / continuation_depth_override|inherited:depth

## 二、真实「自选股/自选基金/持仓/分组」上下文机制(chat.py / agent_orchestrator.py / agent_prompts.py)

**核心结论:不存在「关键词命中→立即查库把自选/持仓/分组列表塞进 prompt」的硬编码注入。** 现状是"系统规则提示模型去调用 watchlist_* 工具"。

| 关键词/条件 | 触发 | 实际注入 | 行号 |
|---|---|---|---|
| 我的自选/我的基金/我的持仓/自选基金/自选股 | `WATCHLIST_RESOLUTION_RULE`(常驻 invest system prompt) | 注入**规则文本**("先使用只读自选清单能力取得完整范围"),非清单数据;是否真调 watchlist 工具由模型决定 | agent_prompts.py:68 |
| (①自选基金\|我的(自选)?基金\|我的持仓\|基金持仓\|自选.{0,8}基金)+(②含"基金")+(③持仓\|穿透\|集中度\|相关性\|重复暴露\|隐性暴露\|风险\|调整\|配置\|重叠) | `is_watchlist_fund_portfolio_review` | planner prompt 额外注入"完整自选基金组合、每任务先读完整清单"指令;**禁止 fast path**;仍不直接注入列表,依赖 planner 生成带 watchlist_funds 的任务 | agent_prompts.py:79;chat_orchestration_planning.py:719/850 |
| body.symbols(API 显式传,非文本词) | chat → AgentRunSpec | user prompt 追加"关联标的: …"+ system prompt symbols;只 trim 不校验格式 | chat.py:513/2526 |
| 续聊旧 symbols | prior_symbols | 不继承给主 agent(仅 shadow/显式子代理解析);失败任务 resume 才恢复 | chat.py:2395/2626 |
| 分组名(如"养老组") | **无判定函数** | 无"分组名→group_id→注入组列表"分支;依赖模型 watchlist_groups→watchlist_list 两步 | — |
| 扫描…自选池 | screen_intent | 走确定性筛选,universe 用模板声明,**不读用户 watchlist**(语义不忠实) | screen_intent.py:232 |
| screen group_keys/groups | _prepare_chat_screen_stage | 注入的是筛选候选的申万 L1 行业分组,非用户自选分组 | agent_orchestrator.py:737 |
| 资产类型词(portfolio/fund) | asset_registry | 注入 guide 类型/模块/必答维度;portfolio 目前 generic_fallback;不注入真实持仓 | asset_registry.v1.json:7 |
| preferences.agent_persona | — | persona 字符串前置 system prompt(非关键词) | chat.py:374 |
| 持仓/成本/风险承受(记忆类) | memory_search 工具描述 | 模型自行调用才返回记忆;无默认注入 | agent_tools.py:2654 |

## 三、真实 screen 层:15 模板指纹(screen_intent.py,2026-09-09 新增,权威+fail-closed)

广义筛选意图词(至少命中一项才查模板):扫描.{0,16}(全市场|A股|市场|自选池|股票池|股票|个股|标的|周线|板块) / 筛选(任意位置) / 选出(挑出找出)…股票(个股标的公司候选行业板块)(双向) / 选股 / 范围词(全市场自选池自选股池股票池候选池)×条件词(符合满足条件突破均线成长估值现金流放量RSI新高周线板块连续)≤20字。

| 模板 | 指纹 | 状态 |
|---|---|---|
| breakout_20d 20日平台突破 | 平台.{0,4}突破 / (20\|二十)\s*日.{0,5}(新高\|突破) / 放量.{0,4}突破 | **可执行** |
| multi_ma_bullish 均线多头 | 均线.{0,4}(多头\|开花) / 多头.{0,3}排列 / MA5…MA10…MA20…MA60 | **可执行** |
| growth_accelerator 成长加速 | 成长.{0,3}加速 / 净利(润)增速.{0,8}(提升\|加速) / 营收(增速)?.{0,8}加速 / 利润(增速)?.{0,8}加速 | **可执行** |
| hist_valuation_cheap 历史低估值 | 历史.{0,5}低分位 / 低估值 / (PE\|市盈率).{0,10}分位 | 拒绝 c2_unsupported(数据未齐) |
| cash_cow_real 现金奶牛 | 现金奶牛 / 经营现金流.{0,16}(净利\|净利润) | 拒绝 c2_unsupported |
| ma_quarter_break 季度线突破 | (季度线\|季线).{0,6}(突破\|上穿) / (MA250\|250日均线).{0,6}突破 / 放量.{0,5}突破.{0,5}年线 | 拒绝 not_deterministic |
| weekly_turn_corner 周线拐点 | 周线.{0,5}拐点 / 周线.{0,10}MACD / 周线.{0,10}MA20 | 拒绝 |
| ten_day_slash 十日急跌 | (10\|十)日.{0,8}(大跌\|跌幅).{0,12}(15%\|RSI) / RSI.{0,8}(30\|三十) | 拒绝 |
| big_money_flow 大资金流入 | 大资金.{0,5}流入 / 成交额.{0,10}(2倍\|200%).{0,12}(5亿\|亿元) / 行业.{0,8}资金流入 | 拒绝 |
| sudden_heavy_volume 突然放巨量 | 突然.{0,3}(放量\|放巨量) / 巨量.{0,4}异动 / 量比.{0,8}2(.5)?.{0,12}换手 | 拒绝 |
| continuous_climbing 连续爬升 | 连续.{0,3}(爬升\|下行) / 连(涨\|跌).{0,6}(4\|四)天 | 拒绝 |
| market_breadth 市场宽度 | 市场.{0,3}宽度 / 涨跌.{0,3}家数 / 上涨家数.{0,12}下跌家数 | 拒绝 |
| high_low_alert 新高新低 | 新高.{0,4}新低 / (60\|六十)日.{0,4}(新高\|新低) | 拒绝 |
| sector_traffic_light 板块红绿灯 | (板块\|行业).{0,3}红绿灯 / 行业集中度.{0,10}(红\|黄\|绿) | 拒绝 |
| ma_flat_lie 均线平躺 | 均线.{0,3}(平躺\|走平) / 年线.{0,3}(平躺\|走平) | 拒绝 |

特例:季度线/季线/MA250/250日均线/年线 命中时从 breakout_20d/ma_quarter_break 双命中中移除前者。
Fail-closed:无筛选意图→None;有意图无模板→screen_template_unmatched;多模板→ambiguous;唯一但不可执行→c2_unsupported/not_deterministic;declaration 缺失→declaration_missing;gate 拒绝→binding_gate_rejected。均不回落逐只研究。

## 四、影子层(intent_classifier.py,只审计不注入)

| 判定(按序) | 词 | → intent |
|---|---|---|
| 0 @auto(需空格) | `^@auto` | task_creation |
| 1 execution profile | profile kind | 按映射(screen/aggregate/portfolio/asset_analysis) |
| 2 显式代码/分析词 | 6位代码.SH/SZ/BJ/OF、5位.HK;分析/评价/诊断/还能拿/值不值/研究/研判/怎么看/值得买 | asset_analysis |
| 3 screen | 扫描(?:A股)?全市场 / 自动选股 / 筛选.{0,32}(标的股票个股) | screen |
| 4 portfolio | 我的持仓/持仓组合/自选组合/投资组合 | portfolio |
| 5 aggregate | 市场概览/大盘概览/市场汇总/全市场表现 | aggregate |
| 6 兜底 | — | asset_analysis |

## 五、无关键词注入的模块

- guide_bundle.py:旁路观察,不注入 prompt(无词表,无"研报→研报指南"映射)
- knowledge_routes.py:知识图谱 HTTP API,不在聊天判定链
- model_routing.py:仅图片标记→vision model;无语义切模型
- screen_flags.py:纯 gate(env+allowlist),不解析自然语言

## 六、关键风险清单(合并)

1. 研究意图词过宽(筛选/指标/信号/触发/结论/持仓/组合/配置)会把选股/扫描/资讯/持仓话术升级为综合研究编排——chat 逐只空转的根因之一
2. 结构化规则命中后**替代** guide 维度(可能丢行情/财务 baseline)
3. "简要/重点"等显式深度词在初次 adaptive 判定不生效(仅 continuation retarget 路径)
4. "估值"语义跳变:查估值→Q,分析估值→F
5. target_count 叠加风险(占位符+asset_count 可能高估目标数)
6. 自选/持仓无硬编码注入:依赖模型自觉调 watchlist 工具;分组名无解析;"自选池"筛选不读真实 watchlist;自选≠持仓(无成本/权重)
7. 基金持仓歧义:"分析易方达蓝筹基金持仓"可能被扩成"全自选基金组合";否定句无处理
8. 真实 screen 层与 shadow 词表不一致(如"选股"shadow 不识别);"筛选几只看哪个好"会真实 fail-closed 拒绝且不回落
9. 多模板组合硬拒绝(如均线多头+成长加速→ambiguous,无 tie-break)
10. shadow 识别的实体/symbols 不回写正式 symbols;日志显示识别但 prompt 未绑定
11. body.symbols 无格式校验+非 screen 时多处重复注入(user prompt+system prompt+planner/child)
12. model_routing:文本提到 .png/.jpg 即切 vision(无附件也切)
13. allowlist 大小写敏感;只开主 flag 不开 allowlist 不生效
14. 12/15 模板不可执行但可精确识别(用户会收到"已匹配但暂不支持")
