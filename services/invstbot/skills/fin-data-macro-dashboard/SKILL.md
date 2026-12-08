---
name: fin-data-macro-dashboard
description: 宏观分析看板（composite 层 14 端点）——美林时钟/五维评分/9 大模块趋势/异动归因/原始序列/指标目录/数据新鲜度。当用户问「宏观怎么样」「美林时钟定位」「美国还是中国处于什么周期」「CPI/PPI/GDP/非农/M2/财政赤字/房地产/进出口 趋势」「宏观异动归因」「今天宏观有什么」「某个宏观指标的原始序列/历史数据」「宏观数据新鲜度/滞后」时使用。需本机 fin-data 服务已启动。**API 根地址**：默认 http://localhost:8000，可通过环境变量 FIN_DATA_BASE_URL 配置。所有端点只读库，不触发采集。
---
> 已对上的读请求按开放库在线样本字段返回，小数保持上游原类型。公开库还没有的路径临时仍读 fin-data，标成待金融库纳入，入口保留。


# fin-data-macro-dashboard（宏观分析看板）

## 何时使用

- 用户问**宏观总览/周期定位**：「宏观怎么样」「美林时钟」「经济周期」「美国衰退了吗」「中国处于什么象限」
- 用户问**某维度趋势**：「通胀/就业/货币信用/财政/房地产/外部部门/金融条件/领先预期 走势」
- 用户问**异动归因**：「今天宏观数据有什么大变动」「非农为什么异动」「PCE 异动归因」
- 用户问**原始数据**：「CPI 同比历史序列」「美国 CPI 最近 10 年」「某指标数据齐不齐/滞后多久」
- 用户问**当日简报**：「今天宏观简报」

数据源：FRED（美）/ tushare + 问财（中）→ us_macro_monthly / cn_macro_monthly 落库。所有端点**读库优先 + 30min 缓存**（失败 5min），不触发实时采集。

---

## API（Base URL 以配置为准，默认 http://localhost:8000，前缀 /api/v1/composite）

### 总览与点评类

#### `GET /macro-overview` — 总览（首查这个）
无参。返回：`cards`（7 组卡片：增长/通胀/就业/货币/利率/财政/房地产，中美混合）、`tags`（问题标签：如"美国通胀韧性"）、`summary`（一段摘要）、`score`/`level`（综合分与等级）、`dimension_scores`（五维分）、`radar`、`matrix`（**美林时钟象限**：中美各 4 象限定位，含无法定位说明）、`brief`（当日简报文本）。

#### `GET /macro-diagnostics` — 评分明细
无参。五维分位评分（增长/通胀/就业/货币/外部）逐项明细：值/分位/样本数/方向。

#### `GET /macro-attribution` — 异动归因
| 参数 | 必填 | 说明 |
|------|------|------|
| `days` | ❌ | 回溯天数，默认 7，1-31 |

返回近期宏观数据异动（如非农/PPI/零售/GDP/PCE 月变动超阈值）的归因列表。

#### `GET /macro-brief` — 当日简报
无参。返回当日宏观简报文本（与 reports/macro_brief_YYYYMMDD.md 同源）。

### 模块趋势类（9 个，结构一致：`items` = 指标序列列表）

每个 item：`country`(us/cn) + `indicator` + `label` + `points`[{date,value}] + `unit`。序列按时间升序。中美混合返回，按 country 区分。

| 端点 | 覆盖指标 |
|------|---------|
| `GET /macro-growth` | GDP同比/环比折年、工业增加值、固投、社零、PMI 等 |
| `GET /macro-inflation` | CPI/PPI/核心CPI/PCE/核心PCE 同比 |
| `GET /macro-employment` | 非农、失业率、劳动参与率、时薪同比 |
| `GET /macro-money` | M1/M2/社融同比、联邦基金利率、美联储资产负债表、10Y-2Y 倒挂 |
| `GET /macro-fiscal` | 联邦收入/支出/赤字/债务、中国一般公共预算/政府性基金收入 |
| `GET /macro-property` | 新屋开工/营建许可/成屋销售/新屋销售/Case-Shiller/30Y抵押利率、中国商品房销售/开发投资 |
| `GET /macro-external` | 出口/进口同比、贸易差额、经常账户、USDCNY、DXY |
| `GET /macro-fincond` | 金融条件热力图（`heatmap` 字段，1 年分位）+ 曲线倒挂监控（`inversion`）+ 利率序列 |
| `GET /macro-leading` | 中国官方 PMI、美国 ISM（S&P 口径）、OECD CLI、消费者信心等领先指标 |

### 数据类（新增 3 端点，供原始数据/运营查询）

#### `GET /macro-series` — 原始历史序列
| 参数 | 必填 | 说明 |
|------|------|------|
| `country` | ❌ | us / cn，默认 us |
| `indicator` | ✅ | 指标名（用 macro-indicators 查全量清单） |
| `limit` | ❌ | 点数上限，默认 240，≤1200 |

返回 `points`[{indicator,date,value,unit,source,revision,reported_at,collected_at}]。指标不存在 → points=[] + note，不伪造。

#### `GET /macro-indicators` — 指标目录
| 参数 | 必填 | 说明 |
|------|------|------|
| `country` | ❌ | us（42 项）/ cn（15 项），默认 us |

每项：indicator / latest_date / latest_value / points（总点数）/ unit / source / collected_at。**查"有哪些指标"先调这个**。

#### `GET /macro-freshness` — 数据新鲜度
| 参数 | 必填 | 说明 |
|------|------|------|
| `country` | ❌ | us / cn，默认 us |
| `months` | ❌ | fresh 阈值（滞后月数），默认 6，0-36 |

每项：indicator / latest_date / lag_months / status（fresh|stale|empty）/ latest_value / unit / source。按滞后降序。**判断"哪些指标缺数据"先调这个**。

### 资金流动全景图类（cn-economy-flow 整合，2026-08-25 新增）

#### `GET /macro-economy-flow` — 中国经济资金流动全景图
| 参数 | 必填 | 说明 |
|------|------|------|
| `subject` | ❌ | 主体 id（如 households / moF / local-gov / soe / private-firms），给则返回单主体视图 |
| `year` | ❌ | 年度切片（如 2025），缺省用**最新**可用切片 |

**无参**：返回最新年度全量——`year`（切片年份）、`meta`（版本快照说明）、`nodes`（18 个主体节点：id/name/category/tagline/stats/role/flowsIn/flowsOut）、`categoryMeta`（6 类配色：government/centralBank/financial/market/entity/fund）、`flows`（40 条资金流边：source/target/label/amount 亿元/stock 存量/note）、`directives`（2 条政策指令虚线）、`reports`（intro + 5 大主体解读报告 + residentPain 居民痛感分析 + patientCapital 耐心资本报告）。

**给 subject**：返回单主体视图——`node` + `inflow`/`outflow`（关联资金流边）+ `inflowTotal`/`outflowTotal` + `report`（主体解读）。

#### `GET /macro-economy-flow/compare` — 跨年对比
| 参数 | 必填 | 说明 |
|------|------|------|
| `from_year` | ✅ | 基准年度（如 2025） |
| `to_year` | ✅ | 对比年度（如 2026） |

返回：`flowDiffs`（资金流金额变化：amountA/amountB/delta/deltaPct/onlyIn）+ `statDiffs`（节点 stats 文本变化）。两年度都需存在切片。

数据来源：cn-economy-flow（GitHub 开源项目）整合为**按年度切片的静态快照**（`data/economy_flow/<year>.json`，如 `2025.json`；**2025 年度/年末公开统计**：财政部/人民银行/统计局口径），只读 JSON 文件，30min 缓存，**非实时采集**。用于宏观叙事/资金流向/部门关系的定性分析，与 macro-* 的量化序列互补。

**年度切片生成**：`scripts/build_economy_flow_year.py <year>` 自动快照 A 类字段（tushare cn_m/cn_sf/gdp + cn_macro_monthly：M2/M1/M0/社融/GDP/10Y/汇率）与 B 类字段：
- 财政部官网年度收支（`crawl/crawl_mof_fiscal.py` → `mof_fiscal_<year>.json`）：一般公共预算收入/支出、税收收入、土地出让收入
- 外储/顺差/保费（`crawl/crawl_annual_macro.py` → `annual_macro_<year>.json`）：外汇储备（外管局）、货物贸易顺差（海关）、原保险保费收入（金融监管总局）

C/D 类人工字段沿用模板。cron：
- `economy_flow_year_snapshot`（id 54）每年 1 月 5 日 09:00 生成上一年切片骨架
- `mof_fiscal_yearly`（id 55）每年 2 月 1 日 09:30 爬财政部年度收支
- `annual_macro_yearly`（id 56）每年 2 月 1 日 10:00 爬外储/顺差/保费
- `insurance_assets_yearly`（id 57）每年 3 月 1 日 10:30 爬险资配置（资金运用余额/债券/股票基金，`insurance_assets_<year>.json`）
- 爬取完成后人工跑 `--force` 刷 B 类进切片

前端「资金流动全景」页有年份切换器 + 「跨年对比」页（数据从 `/api/findata/...` 反代拉取）。

**自动化程度（数据字段分级）**：
- **A 可自动**：货币信用（M2/M1/社融/存款余额→tushare cn_m/cn_sf）、宏观序列（GDP/PMI/CPI/PPI/固投/社零/国债10Y→cn_macro_monthly）、市场（A股总市值/债券托管/汇率）——可 cron 每年自动快照
- **B 半自动**：财政（收支/税收/国债发行/转移支付/专项债/土地出让金→财政部预算执行报告）、金融（保费/险资运用/社保存款）、对外（外储/顺差→外管局/海关）——爬取+人工核口径
- **C 人工录入**：估算类（国企资产/体制内人员/养老金替代率/民营就业占比）——无统一权威源或本身就是估算
- **D 纯人工**：tagline/role/flowsIn/flowsOut 文本/note/reports/directives/size——叙事资产，LLM 可辅助起草但需人工审定

**典型问法**：「中国经济资金流全景」「钱怎么流动的」「财政部钱花哪了」「居民的钱去哪了」「国企拿了多少贷款」「为什么中投境外投资大于硬科技」「M2 从哪来」「资金在政府/国企/银行体系内循环」→ `macro-economy-flow`（无参或带 subject/year）。

---

## 典型问法 → 端点

| 用户问法 | 端点 |
|---------|------|
| 宏观整体怎么样/周期/美林时钟/象限 | macro-overview |
| 美国/中国处于什么阶段 | macro-overview（matrix 象限） |
| 通胀/CPI/PPI/PCE 趋势 | macro-inflation |
| 就业/非农/失业率 | macro-employment |
| M2/社融/利率/倒挂 | macro-money |
| 财政/赤字/债务/政府收入 | macro-fiscal |
| 房地产/房价/开工 | macro-property |
| 出口/进口/汇率/贸易 | macro-external |
| 金融条件/热力图/利率环境 | macro-fincond |
| 领先指标/PMI/ISM/预期 | macro-leading |
| 今天宏观有什么异动/为什么涨跌 | macro-attribution |
| 今日宏观简报 | macro-brief（或 macro-overview 的 brief 字段） |
| 某指标历史序列/原始数据 | macro-series |
| 有哪些宏观指标/指标最新值 | macro-indicators |
| 数据齐不齐/滞后多久/缺哪些 | macro-freshness |
| 中国经济资金流全景/钱怎么流动/各部门资金关系 | macro-economy-flow（无参） |
| 某主体资金流入流出/解读（财政部、居民、国企、地方、民企） | macro-economy-flow?subject=<id> |
| 资金在政府/国企/银行体系内循环、居民钱去哪了 | macro-economy-flow（reports.residentPain） |
| 两个年度资金流变化/跨年对比 | macro-economy-flow/compare?from_year=2025&to_year=2026 |

---

## 注意事项

- **评分口径**：分位需 ≥30 样本才出（不足如实 null）；中国侧因问财缺口部分维度评分 null、象限可能"无法定位"——如实转述，不编造
- **数据缺口（如实）**：中国 CPI/PPI 仅 1 点（问财 401 限制，freshness 中 stale）；中国财政/地产/进出口明细空；ISM 是 **S&P Global 口径**（非 ISM 官方）；OECD 中国 CLI 无
- **口径**：中国未季调、美国季调（overview 的 note 会标注）
- 时间：序列点 date 为月份首日（YYYY-MM-01），obs_date 口径
- 模块端点 items 中可能混入 0-1 点的中国指标（缺口）——渲染时跳过空序列，但如实保留
- 不触发采集：任何端点只读库；数据刷新靠 cron（fred_macro_daily 08:45 / macro_daily_brief 08:55）
- **macro-economy-flow**：静态快照（按年度切片 `<year>.json`，最新为 2025），非实时——引用时注明口径与年份；税收 17.64 万亿 = 个税 1.62 万亿（居民→财政）+ 企税/增值税 16.02 万亿（民企→财政），同一笔税收两种视角**不可相加**；flows 中 amount 为年度流量、stock 为存量口径（标注「年末存量」）；A 类字段可自动化、B 类半自动、C/D 类人工维护（详见端点章节分级）
- 与 fin-data-macro（tushare 原始宏观数据技能）互补：本技能是看板聚合层，原始单指标可交叉验证
