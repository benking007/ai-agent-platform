---
name: fin-data-fund-market-dashboard
description: 基金市场看板（composite 层 13 端点）——公募基金市场总览/类型结构/业绩风险榜/指数基金/新发资金流 + 公司分析/持仓赛道/风格/基金经理/周报 + AI 洞察（赛道押注/抱团预警/日报）。当用户问「基金市场怎么样」「公募基金总览/总规模」「基金类型分布」「基金业绩排行」「ETF/指数基金规模」「基金新发/资金流」「基金公司排名/集中度」「基金持仓行业配置/重仓股」「基金风格 大盘小盘价值成长」「基金经理排名/规模」「基金周报」「哪些基金押注某个赛道」「基金抱团/拥挤预警」「基金市场日报」时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。所有端点只读，不触发采集。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-fund-market-dashboard（基金市场看板）

## 何时使用

- 用户问**市场总览**：「基金市场怎么样」「公募基金多少只/总规模多大」「基金公司谁最大」
- 用户问**结构与业绩**：「基金类型分布」「债券/货币/权益基金规模」「基金业绩排行」「最牛基金」
- 用户问**指数与资金**：「ETF 规模」「指数基金资金流」「最近新发了哪些基金」
- 用户问**增强维度**：「基金公司排名/集中度」「基金重仓什么行业」「抱团股」「大盘还是小盘风格」「明星基金经理」
- 用户问**AI 洞察**：「哪些基金在押注 AI/半导体赛道」「基金抱团预警」「基金市场日报/周报」

数据源：**ifund SQLite 只读直连**（funds 27,408 / fund_details 26,038 / fund_nav 620 万点 / fund_holdings / fund_manager_tenure 86,210）+ tushare 补缺（ETF 份额、daily_basic 市值、新发对照）。所有端点**读当日快照优先（fund_market_snapshot 表，cron 工作日 08:42 预热）→ 内存 30min 缓存 → 实时聚合兜底**，不触发采集。

---

## API（Base URL 以配置为准，默认 http://localhost:8000，前缀 /api/v1/composite）

### 市场组（5 端点）

#### `GET /fund-market-overview` — 市场总览（首查这个）
无参。返回：`total_funds`（总数 27,408）、`total_scale`（有规模合计，亿）、`equity_ratio`（股票+混合占比）、`money_ratio`、`top10_concentration`、`type_distribution`（原始类型 × 归类 × 数量 × 规模）、`top_companies`（公司 top10）、`summary`（规则摘要）、`note`。

#### `GET /fund-market-types` — 类型结构
无参。按 fund_type 关键词归 9 大类（股票/混合/债券/货币/QDII/FOF/REITs/商品/指数，匹配不到归其他）：每类 `count`/`scale`/`avg_return_1y`/`avg_return_3y`/`avg_sharpe_1y`。

#### `GET /fund-market-performance` — 业绩风险榜
| 参数 | 必填 | 说明 |
|------|------|------|
| `type` | ❌ | 基金类型筛选（关键词） |
| `period` | ❌ | 1m/3m/6m/1y/3y/ytd，默认 1y |
| `sort` | ❌ | return/drawdown/sharpe，默认 return |
| `limit` | ❌ | 默认 20，≤100 |

返回榜单：fund_code/name/type/company/period 收益/回撤/夏普/规模。**非默认参数不走快照，走实时聚合**。

#### `GET /fund-market-etf` — 指数基金
无参。ETF/指数基金总数/总规模、规模 top20、近 N 日份额变化流入流出（tushare etf/share-size）。tushare 超时 → 该部分空 + note，不伪造。

#### `GET /fund-market-flows` — 新发与资金流
无参。近 90 天新发（ifund establish_date）按类型分布 + 明细；tushare fund_basic 对照（E+O 口径，note 标明不覆盖）；份额变化推算申赎。tushare 超时 → 空 + note。

### 增强组（5 端点）

#### `GET /fund-market-companies` — 公司分析
无参。177 家公司：只数/规模/平均 1y、3y 收益/夏普；CR5/CR10 集中度；公司 top20 + 产品线 top5。口径：公司名为 ifund 原文，规模为最新披露。

#### `GET /fund-market-holdings` — 持仓赛道
无参。最新完整季（当前 2026Q2，约 16.2 万行股票持仓）行业配置（申万一 l1/l2 聚合持有市值/基金数/占比）、重仓股 top50、赛道热度 top20、抱团 top20。未映射行业归「未分类」+ note。

#### `GET /fund-market-style` — 风格分析
无参。重仓 top50 股票经 tushare daily_basic（流通市值/PE_TTM）标注：大盘/中盘/小盘（>500亿/50-500亿/<50亿）+ 价值/成长（PE<15/15-30/>30）；输出风格分布（数量/市值占比）+ 风格基金 top10。标注缺失归「未知」+ note。

#### `GET /fund-market-managers` — 基金经理
无参。在任经理 4,131 人：任期分布（<1年/1-3年/3-5年/≥5年）、在管≥5 只人数、经理榜 top30（管理规模/在管基金数/平均任期/最佳与最新任期收益）。**管理规模为 fund_details.fund_manager 字符串 LIKE 匹配，有误差**（note 如实）。

#### `GET /fund-market-report` — 基金市场周报
无参。规则拼装 markdown 6 节（总览/类型/业绩榜/新发/ETF/风险提示），全部读快照。

### AI 洞察组（3 端点，规则引擎非 LLM，含 `rules` 字段说明阈值）

#### `GET /fund-market-ai-themes` — 赛道押注识别
无参。规则：基金 top1 赛道（sw_l2）占比 ≥40% 且规模 ≥5 亿 → 押注基金（全集 1,417 只，输出 top20）；拥挤赛道 top20（重仓占比≥30% 的基金数）；押注 vs 市场基准偏离 top10。

#### `GET /fund-market-ai-herding` — 抱团预警
无参。抱团股 top20（重仓 top50 按持有基金数）；赛道抱团 top15（重仓基金数 × 平均占比综合分）；预警信号 `signals`（level: warn/info）——如 heavy_herding_ge200（持有≥200 家股票数）、top3 赛道集中度≥60%、抱团 top5 同行业。

#### `GET /fund-market-daily-brief` — 基金市场日报
无参。markdown 4 节（市场总览/今日要点/AI 洞察摘要/风险提示），9 路快照输入；无历史对比时如实标注，不伪造变化。

---

## 典型问法 → 端点

| 用户问法 | 端点 |
|---------|------|
| 基金市场怎么样/公募基金总览/总规模/多少只 | fund-market-overview |
| 基金类型分布/九大类/货币基金规模 | fund-market-types |
| 基金业绩排行/最牛基金/回撤榜 | fund-market-performance |
| ETF/指数基金规模/份额变化 | fund-market-etf |
| 新发基金/基金资金流/申赎 | fund-market-flows |
| 基金公司排名/谁最大/集中度 | fund-market-companies |
| 基金重仓什么行业/重仓股/赛道热度 | fund-market-holdings |
| 基金风格/大盘小盘/价值成长 | fund-market-style |
| 基金经理/明星经理/谁管理规模大 | fund-market-managers |
| 基金周报 | fund-market-report |
| 哪些基金押注 X 赛道/半导体/AI | fund-market-ai-themes |
| 基金抱团/拥挤预警/抱团股 | fund-market-ai-herding |
| 基金市场日报 | fund-market-daily-brief |

---

## 口径陷阱 / 缺口（如实告知，不伪造）

- **规模非实时**：fund_details.scale 为 ifund 最新披露（fetch_time 2026-07-31 ~ 08-01 档），非盘中/非实时。
- **持仓季度**：当前最新完整季 2026Q2；2026Q3 仅 315 行未完成时自动回退 Q2 并 note。
- **风格标注**：港股/非 A 股重仓无 tushare daily_basic → 「未知」，占比如实（当前约 10%）。
- **tushare 补缺不稳定**：ETF 份额/新发对照/风格标注在 tushare 超时/限频时为空，**不伪造**，note 标注。
- **经理规模口径**：fund_manager 字符串匹配，同名/共管误差存在。
- **押注清单含债券基金**：按股票持仓规则未滤类型，债券基金股票部分高度集中也会入选。
- **快照新鲜度**：当日快照由 cron 工作日 08:42 预热；周末/未预热时读上一交易日快照（snap_date 标注）。

---

## 联动（跨板块）

- 基金持仓行业配置 ↔ 宏观行业/景气（macro-dashboard 的 macro-growth/property）
- ETF/指数基金 ↔ 债券看板（bond-dashboard 的 ETF 部分）、贵金属看板（GDX 等黄金 ETF 持仓）
- 基金抱团 ↔ 资金流（flow-hsgt 北向/南向）、情绪（sentiment）
