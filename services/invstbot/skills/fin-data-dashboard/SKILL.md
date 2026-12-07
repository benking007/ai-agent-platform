---
name: fin-data-dashboard
description: 金融三大看板（贵金属/债券/宏观）查询的**导引技能**——当用户问「贵金属看板」「债券看板」「宏观分析」「今天宏观怎么样」「债市/金市/宏观整体情况」「看板数据」等板块级问法，或不确定数据该走哪个 fin-data 技能时，先加载本技能路由到 fin-data-pm-dashboard / fin-data-bond-dashboard / fin-data-macro-dashboard 之一（或多板块交叉）。本技能不直接查库，只做路由与通用约定说明。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-dashboard（三大看板导引）

## 何时使用

- 用户问法涉及**看板/板块级概况**：「贵金属看板」「债券看板」「宏观分析」「看板」「整体情况」「形势总结」
- 用户问法**跨板块**：「金价和国债收益率一起看」「宏观和债券怎么联动」
- Agent 不确定用户要的数据属于哪个板块（贵金属 vs 债券 vs 宏观）时，先加载本技能再路由

## 路由表（先读这里）

| 用户意图关键词 | 路由到技能 | 首查端点 |
|--------------|-----------|---------|
| 金价/金银比/金铜比/金油比/矿股/GLD/白银/CFTC/贵金属 | **fin-data-pm-dashboard** | gold-market-extra + gold-cross-ratios |
| 国债/收益率曲线/中债/美债/信用利差/中票/城投/DR007/债券ETF/TLT/债市情绪 | **fin-data-bond-dashboard** | bond-overview |
| 宏观/美林时钟/CPI/PPI/非农/M2/财政/房地产/进出口/金融条件/PMI/ISM/宏观异动 | **fin-data-macro-dashboard** | macro-overview |
| 基金/公募/基金公司/基金业绩/持仓/赛道押注/抱团/基金经理/基金周报 | **fin-data-fund-market-dashboard** | fund-market-overview |
| 伦敦金银**实时价**（单点价格） | fin-data-precious-metals / gold | — |
| 黄金多空**评分/择时** | gold-trend-score / gold-short-term | gold-context |
| 宏观原始数据（tushare 层） | fin-data-macro | — |
| 债市收益率原始数据 | fin-data-rate-bond | — |

## 通用约定（三大看板共享）

- **API 根地址**：默认 `http://localhost:8000`，可用环境变量 `FIN_DATA_BASE_URL` 覆盖；前缀 `/api/v1/composite`
- **读库优先**：所有看板端点只读库（不触发采集）；数据由 cron 每日更新（贵金属 08:40、债券 08:40、宏观 FRED 08:45/简报 08:55）
- **缓存**：30min 成功 / 5min 失败；二次请求响应带 `_cached: true` 字段
- **降级链（实时价格）**：Yahoo → 腾讯 → realtime_quote_cache DB 缓存；全挂才空，`source` 字段会标 `db_cache`，不伪装新鲜
- **口径如实**：数据缺口（如中国 CPI 问财受限、OECD CLI 无源）如实返回空 + note，禁止编造；回答用户时同样如实转述
- **时效**：日频数据滞后 1 个自然日属正常（T+1）；盘中价格实时
- 看板数据仅供研究参考，不构成投资建议

## 多板块交叉推荐（用户问"联动"时）

- 金价 × 实际利率/美债：fin-data-pm-dashboard（gold-context 含 TIPS 实际利率）+ fin-data-bond-dashboard（bond-curve?curve=us）
- 宏观周期 × 债券曲线：fin-data-macro-dashboard（macro-fincond/macro-money）+ fin-data-bond-dashboard（bond-curve）
- 基金持仓行业配置 × 宏观景气：fin-data-fund-market-dashboard（fund-market-holdings/ai-themes）+ fin-data-macro-dashboard（macro-growth）
- 基金抱团 × 资金流/情绪：fin-data-fund-market-dashboard（fund-market-ai-herding）+ fin-data-flow-hsgt / fin-data-sentiment
- 宏观异动 × 金价异动：macro-attribution + gold-move-attribution 并读

## 注意事项

- 本技能**只路由不查库**：加载后必须再加载对应板块技能获取端点细节（参数/返回字段）
- 用户问法含糊时（如"今天市场怎么样"）先问清板块，或按 宏观→债券→贵金属 优先级给全（三板块 overview 各查一次，成本低）
- 各板块技能名固定：`fin-data-pm-dashboard` / `fin-data-bond-dashboard` / `fin-data-macro-dashboard` / `fin-data-fund-market-dashboard`
