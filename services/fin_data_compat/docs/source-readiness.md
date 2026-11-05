# 开放平台 300 项接口源码就绪盘点

盘点日期：2026-11-05。范围为当前 ai-platform 工作树与独立 ifund 检出。仅做静态代码核查，未查询生产库，未测试供应商权限、实际行数或新鲜度。

保持完整参考的 `api-NNN`、方法、路径、层级和顺序。JSON `evidence` 给出仓库、相对路径、行号、锚点及事实；`reference_fields` 保留原文数据字段，`published` 单列当前绑定及实际字段子集。同名不作为可用证据。

## 当前结论

300项目录：当前注册 **3项完整合同、30项字段子集、267项未发布**。mappingVersion=3；发布状态按运行时registry的method/path核对，此快照不是生产上线声明。

| 就绪状态 | 数量 | 定义 |
| --- | ---: | --- |
| 可直接复用 | 3 | 当前已发布合同可复用，不代表额外推测字段。 |
| 需读视图或字段核验 | 156 | 有明确查询/表/源候选，需固定只读视图或字段/单位/范围/时点核验；已发布partial仍有未核验原文列。 |
| 需计算或聚合 | 86 | 有基础材料或相近算法，但需建立定义明确的计算/聚合，不能直接改名发布。 |
| 待数据建设 | 46 | 核查范围内未找到能证明该合同语义的专用数据/索引链；需新建或补证，不代表生产库已查证为空。 |
| 原文歧义 | 9 | 原文语义/方法/字段与现有源无法直接等价，须先澄清。 |

“待数据建设”不是已查生产库为空；90个TS原始白名单和即时抓取端点存在，也不是稳定数据产品证明。普通指数日线的查询包装尤其不等于已有规范表采集写入。

## 建设顺序

1. **复用已治理固定源**：交易日历；股票主表/日线/日指标；非货币基金净值；基金资料、真实分红拆分、披露持仓。已发布子集继续复用，扩列逐项验算。
2. **补已有本地材料的固定读视图**：财务三表/财务指标、SW日线/估值、ETF日线、公告元数据、宏观月序列、债券曲线。读请求不触发采集、网络回退或动态SQL；无需重新开发同一采集器。
3. **固化目前仅即时查询的源**：普通指数/成分、公司行为、研报/预测、实时行情/资金流、债券与期货分钟。先核验授权、覆盖和单位，再采集落库。
4. **实现计算产品**：单季/TTM、PIT同行业排名、行业/指数/基金暴露、技术筛选、相关系数、一致预期和估值模型。必须先有同口径/同时点输入，再写公式版本与黄金样本。
5. **新建专用链路**：ESG、部分事件、国内就业社保和专门国际宏观、基金持有人/财报、产业链、LME、通用债券，以及公告/研报向量索引。相近数据不能替代。

## 当前发布字段子集

| ID | 接口 | actual data字段 | 仍需处理 |
| --- | --- | --- | --- |
| api-001 | 交易日历衍生 (full) | pubDate, before1Day, before2Day, before3Day, before4Day, before1Week, before2Week, before1Month, before2Month, before3Month, before6Month, before1Year, before2Year, before3Year, firstCtWeek, lastCtWeek, firstCtMonth, lastCtMonth, firstCtYear, lastCtYear, after1Day, after2Day, after3Day | 保持节假日/自然日完整窗口回归。 |
| api-002 | 交易日历列表 (full) | 根data标量/日期数组 | 保持节假日/自然日完整窗口回归。 |
| api-004 | 综合标的搜索 (partial) | code, shortName, type, mkt | 逐项核验拼音/全称/基金及其他资产类型后扩展，不以简称冒充全称。 |
| api-005 | 是否为交易日 (full) | 根data标量/日期数组 | 保持节假日/自然日完整窗口回归。 |
| api-007 | 股票基本信息 (partial) | stockCode, stockName, exchangeCode, boardName, listDate, delistDate, stockType | 补公司/分类卫星并逐项确认状态码。 |
| api-010 | 全市场股票列表 (partial) | stockCode, stockName, exchangeCode, boardName, listDate, delistDate, stockType | 补公司/分类卫星并逐项确认状态码。 |
| api-012 | 股票未复权日行情 (partial) | stockCode, date, prevClosePrice, openPrice, highPrice, lowPrice, closePrice, volume, amount | 精确按日join并核验前复权锚、量额和币种。 |
| api-013 | 股票前复权日行情 (partial) | stockCode, date, prevClosePrice, openPrice, highPrice, lowPrice, closePrice, volume, amount | 精确按日join并核验前复权锚、量额和币种。 |
| api-016 | 股票估值指标 (partial) | stockCode, date, marketCap, marketCapFloat, turnoverFree, pe, pb, ps | 继续保持TTM及时点核验；股息率、扣非盈利和自由现金流分母另行确认。 |
| api-024 | 股票换手率 (partial) | stockCode, date, turnover | 按同口径分母和交易日计算各窗口，明确停牌处理。 |
| api-033 | 现金流表 (partial) | stockCode, stockName, publishDate, reportDate, reportType, fiscalPeriod, cfo, cashInflowOperating, cashRecvSales, cashRecvTaxRefund, cashPaidGoodsServices, cashPaidEmployees, cashPaidTax, cashOutflowOperating, cfi, cashInflowInvesting, cashOutflowInvesting, cashPaidFixedAssets, cff, cashInflowFinancing, cashOutflowFinancing, cashRecvBorrowing, cashPaidDebt, fxEffectOnCash, netCashIncrease, cashBeginPeriod, cashEndPeriod | 维持原始值核验并逐列扩展；批量/PIT需另建版本数据，不能使用归一化回退值。 |
| api-034 | 利润表 (partial) | stockCode, stockName, publishDate, reportDate, reportType, fiscalPeriod, totalOperatingRevenue, revenue, interestIncome, interestExpense, costOfRevenue, costOfGoodsSold, sellingExpense, adminExpense, financeExpense, taxAndSurcharge, assetImpairmentLoss, fairValueChangeIncome, investmentIncome, operatingProfit, nonOperatingIncome, nonOperatingExpense, profitBeforeTax, incomeTax, netProfit, netProfitParent, netProfitMinority, epsBasic, epsDiluted, otherComprehensiveIncomeAt, totalComprehensiveIncome | 维持原始值核验并逐列扩展；批量/PIT需另建版本数据，不能使用归一化回退值。 |
| api-035 | 资产负债表 (partial) | stockCode, stockName, publishDate, reportPeriodEnd, reportType, fiscalPeriod, totalAssets, totalCurrentAssets, cashAndEquiv, notesReceivable, accountsReceivable, prepayments, otherReceivables, inventory, totalNonCurrentAssets, longTermEquityInvest, investmentProperty, fixedAssets, constructionInProgress, intangibleAssets, goodwill, deferredTaxAssets, totalLiabilities, totalCurrentLiab, shortTermBorrowing, notesPayable, accountsPayable, advanceReceipts, employeePayable, taxPayable, otherPayables, totalNonCurrentLiab, longTermBorrowing, bondsPayable, deferredTaxLiab, totalEquity, equityParent, capitalReserve, surplusReserve, retainedEarnings, minorityInterest, totalLiabilitiesEquity | 维持原始值核验并逐列扩展；批量/PIT需另建版本数据，不能使用归一化回退值。 |
| api-076 | 股票估值的最新指标 (partial) | stockCode, f2250, f2280, f2290 | 扩列前确认估值时点、单位与负盈利处理。 |
| api-156 | 指数基本信息 (partial) | indexCode, indexName, exchangeCode, currencyCode | 补指数资料卫星，保持与股票角色隔离。 |
| api-176 | 港股基本信息 (partial) | stockCode, stockName, stockNameEn, exchangeCode, boardName, currencyCode, listDate, delistDate | 补港股公司卫星，保持股票/ETF/指数隔离。 |
| api-232 | 基金的现任基金经理及回报 (partial) | fundCode, fundManagerName, employmentBeginDate, tenureReturn, fundName | 治理经理实体和年化方法再扩字段。 |
| api-233 | 基金基本信息 (partial) | fundCode, fundName, establishDate, listDate, fundType, isQdii, isFof, exchangeCode, listStatus, delistDate, expireDate, custodianName, investmentObjective, managementCompanyName, fundNameFull, investmentStrategy | 逐列登记来源和空值，补基金角色。 |
| api-235 | 基金分类 (partial) | fundCode, fundName, fundTypeL1Code, fundTypeL1Name | 治理分类树后扩展，未验证层级不返回。 |
| api-236 | 全市场基金列表 (partial) | fundCode, fundName, establishDate, listDate, fundType, isQdii, isFof, exchangeCode, listStatus, delistDate, expireDate, custodianName, investmentObjective, managementCompanyName, fundNameFull, investmentStrategy | 逐列登记来源和空值，补基金角色。 |
| api-237 | 基金发行上市 (partial) | fundCode, fundName, issueStartDate, parValue, subscribeOpenDate, redeemOpenDate, managementFee, custodyFee | 不得把issue_amount改称募集目标。 |
| api-239 | 基金经理基本信息 (partial) | fundCode, fundName, fundManagerName, isIncumbent, startDate, endDate | 治理实体和真实履历，不制造个人业绩。 |
| api-243 | 基金费率 (partial) | fundCode, fundName, dataSource, chargeCategoryDesc, chargeRateMin, chargeRateMax, chargeUnit | 补规则维度/生效期并确认百分数。 |
| api-245 | 基金历史净值 (partial) | fundCode, date, nav, navAcc, fundName | 扩覆盖时保持类型质量门槛，货币收益另建。 |
| api-246 | 基金历史复权净值 (partial) | fundCode, date, navAdj, fundName | 扩覆盖时保持类型质量门槛，货币收益另建。 |
| api-249 | 基金回报率 (partial) | fundCode, return1m, return3m, return6m, return1y, return3y, returnYtd, fundName | 补as-of及日/周收益，保留快照版本。 |
| api-250 | 基金经理任职收益 (partial) | fundCode, fundManagerName, returnAnn, endDate, workingDays, employmentStatus, fundName | 治理经理实体和年化方法再扩字段。 |
| api-253 | 归因分析 (partial) | fundCode, fundName, returnSinceInception, returnYtd, return1m, return3m, return6m, return1y, return3y, return5y, volatilityAnn1y, volatilityAnn3y, volatilityAnn5y, sharpeRatio1y, sharpeRatio3y, sharpeRatio5y, maxDrawdown1y, maxDrawdown3y, maxDrawdown5y | 补可靠as-of/基准/无风险利率再扩。 |
| api-256 | 基金分红 (partial) | fundCode, exDividendDate | 逐字段核验元数据和单位再扩。 |
| api-257 | 基金拆分折算 (partial) | fundCode, splitExDate, splitRatio | 逐字段核验元数据和单位再扩。 |
| api-258 | 基金的持仓股票 (partial) | fundCode, stockCode, stockName, holdingShares, marketValue, navRatio | 扩历史时保留报告期和资产角色。 |
| api-261 | 基金的持仓债券 (partial) | fundCode, bondName, marketValue, weightNavPct | 扩历史时保留报告期和资产角色。 |
| api-266 | 基金份额变动 (partial) | fundCode, fundName, endDate, dataSource, dataSourceDesc, endShare | 建设流量明细源，不按总量差额拆流量。 |

- **api-004 当前口径**：本期支持type=11的治理沪深京人民币A股，按代码或简称做文字包含搜索，key省略或空值列全量，真实总数及相邻页码。其他资产类型、拼音、全称、风险等级和销售状态尚未开放，不以简称冒充全称。

- **api-016 当前口径**：单股票、必填日期区间；pe/ps采用本地market_daily_basic的pe_ttm/ps_ttm，pb保持原口径，市值元及自由流通换手率百分数。TTM以估值观测日已披露信息为准，不把之后披露财报用于当日口径；静态pe/ps不作替代。市值由万元乘10000。扣非PE、自由现金流估值、股息率口径和批量尚未开放。

以上是当前响应data对象/元素的schema顶层字段，不是原文全部覆盖。请求过滤子集见JSON `published.current_request_fields`；未支持字段不能靠默认值、未来数据或同名外源补齐。基金NAV不包括货币收益；任职组段不拆共管人个人收益；份额总量快照不推申赎流量；风险快照没有可靠as-of时不能冒充PIT。

## 尚未发布接口的前30优先队列

依据现存可核验材料、研究价值、共享源复用面和风险排序。已发布partial的扩字段另见上表；该队列不是上线承诺。

| 优先 | ID / 原始方法路径 | 状态 | 来源定位 | 下一步 |
| ---: | --- | --- | --- | --- |
| 1 | **api-042 财务指标（每股指标）**<br>`POST /stock/per-share-indicators` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 逐列核验公式/报表口径并建固定视图，未验证列不发布。 |
| 2 | **api-043 财务指标（成长能力）**<br>`POST /stock/financial-indicators-growth` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 逐列核验公式/报表口径并建固定视图，未验证列不发布。 |
| 3 | **api-044 财务指标（盈利能力）**<br>`POST /stock/financial-indicators-profitab` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 逐列核验公式/报表口径并建固定视图，未验证列不发布。 |
| 4 | **api-045 财务指标（营运能力）**<br>`POST /stock/financial-indicators-operatin` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 逐列核验公式/报表口径并建固定视图，未验证列不发布。 |
| 5 | **api-046 财务指标（偿债能力）**<br>`POST /stock/financial-indicators-solvency` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 逐列核验公式/报表口径并建固定视图，未验证列不发布。 |
| 6 | **api-047 财务指标（收现能力）**<br>`POST /stock/financial-indicators-cash-col` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 逐列核验公式/报表口径并建固定视图，未验证列不发布。 |
| 7 | **api-009 股票曾用名**<br>`POST /stock/former-names` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:77` | 核验日期/原因并落事件表，固定排序和分页。 |
| 8 | **api-011 股票所属公司的基本信息**<br>`POST /stock/company/profiles` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:147` | 治理公司主键/证券关系并建固定本地源。 |
| 9 | **api-048 业绩快报**<br>`POST /stock/earnings-bulletins` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:565` | 建设固定快报源，分清预告/快报/正式报表。 |
| 10 | **api-062 上市公司审计意见**<br>`POST /stock/audit_opinion` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:481` | 建固定审计事件源，保留年度、机构和披露日期。 |
| 11 | **api-094 业绩报告披露时间表**<br>`POST /stock/report-schema` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:585` | 落版本化披露日历并建固定视图。 |
| 12 | **api-097 上市公司股东户数**<br>`POST /stock/holder-cnt` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:801` | 区分报告期/披露日并固定历史视图。 |
| 13 | **api-099 股票所属行业**<br>`POST /stock/industries` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 统一行业版本并固化成员有效期。 |
| 14 | **api-110 公司分红派息信息**<br>`POST /stock/dividends` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:643` | 固定只读事件，区分预案/实施及登记/除权日。 |
| 15 | **api-119 股份回购**<br>`POST /stock/repurchase-plans` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:720` | 固定读视图，区分计划上下限和实际量额。 |
| 16 | **api-136 行业列表**<br>`GET /industries` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_index_routes.py:85` | 固化完整分类树和父子层级。 |
| 17 | **api-128 行业历史日行情**<br>`POST /industry/quote` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_index_routes.py:349` | 固定SW本地视图，核验版本和量额。 |
| 18 | **api-133 行业平均估值指标**<br>`POST /industry/val-indicators` | 需读视图或字段核验 | `ai-platform:services/fin_data/composite_routes/industry_valuation.py:506` | 建立严格本地行业估值视图并逐列验算。 |
| 19 | **api-148 指数历史日行情**<br>`POST /index/quotes` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_index_routes.py:114` | 先证明采集写入，再建固定本地读视图。 |
| 20 | **api-157 指数样本**<br>`POST /index/sample-history` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_index_routes.py:260` | 落权重快照和成员历史并固定查询。 |
| 21 | **api-168 上市公司的公告**<br>`GET /announcements` | 需读视图或字段核验 | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 固定列表源及主键/分页/时区。 |
| 22 | **api-224 基金未复权日行情**<br>`POST /fund/daily-quotes` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_etf_routes.py:305` | 建交易价格严格视图，核验量额/角色。 |
| 23 | **api-234 基金代码关联**<br>`POST /fund/code-associations` | 需读视图或字段核验 | `ifund:backend/app/fund_etf_linkage/crud.py:16` | 建有角色的关联视图，区分联接目标与份额。 |
| 24 | **api-240 基金业绩比较基准配置**<br>`POST /fund/performance-benchmarks` | 需读视图或字段核验 | `ifund:backend/app/fund_detail/fetch/mapper.py:76` | 建基准成分版本表，保留文本和生效日。 |
| 25 | **api-247 货币基金收益情况**<br>`POST /fund/currency-yield-history` | 需读视图或字段核验 | `ifund:backend/app/fund_nav/fetch/worker.py:172` | 核验或新增专用收益采集与份额类别字段。 |
| 26 | **api-264 基金持仓的行业分布**<br>`POST /fund/hold-industry` | 需计算或聚合 | `ifund:backend/app/open_data/router.py:239` | 补字典，按报告期和行业层级汇总并建反向索引。 |
| 27 | **api-077 股票估值的历史指标**<br>`GET /stock/finance/valuation-hist` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/open_data_routes.py:170` | 基于固定日指标源补历史窗口，禁止快照回填。 |
| 28 | **api-202 SHIBOR利率**<br>`POST /economic/shibor` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_rate_routes.py:123` | 建严格镜像读源，核验百分数和日期。 |
| 29 | **api-290 可转债基础信息**<br>`POST /convertibles/basic` | 需读视图或字段核验 | `ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:50` | 固定主数据并核验正股/规模/利率单位。 |
| 30 | **api-294 债券收益率曲线**<br>`POST /bonds/yield-curve` | 需读视图或字段核验 | `ai-platform:services/fin_data/composite_routes/bond_market.py:1184` | 建曲线字典，不以插值伪造未发布期限。 |

统一验收：固定只读源无采集/网络回退；参数错误、稳定排序、精确总数、证券角色、单位/百分数、时区和披露时点均明确；隔离库黄金样本、缺失/修订/边界测试通过后，才登记实际公开schema。财务PIT须核验全部修订历史，货币基金须建设独立万份收益/7日年化源。

## 原文先确认

| ID | 疑点 | 处理 |
| --- | --- | --- |
| api-014 股票前复权因子 | 标题是因子，响应却是分红配股事件；累计adj_factor不等价。 | 先澄清事件/因子定义，再分开公司行为与累计因子。 |
| api-038 资产负债表（单季度） | 资产负债表是时点存量，单季度不能解释为累计值差分。 | 确认按季末快照或其他口径，禁止直接差分。 |
| api-061 资产负债表（ttm） | 资产负债表TTM的期末/平均含义不明。 | 先明确每列含义，禁止四季度存量求和。 |
| api-067 股票综合得分 | 旧评分deprecated，参考权重/标准化/宇宙未知。 | 明确原评分法或独立标识平台方法，不冒充等价分数。 |
| api-079 股票财务分项最新评分 | 旧评分deprecated，参考权重/标准化/宇宙未知。 | 明确原评分法或独立标识平台方法，不冒充等价分数。 |
| api-091 股票解套信号明细 | 原文解套触发/失效/统计规则未知，相近信号不能替代。 | 先确定策略/持仓/收益统计口径。 |
| api-092 股票解套信号统计 | 原文解套触发/失效/统计规则未知，相近信号不能替代。 | 先确定策略/持仓/收益统计口径。 |
| api-115 公司十大股东 | 标题为十大股东，路径为流通股东，两套源不能混用。 | 确认普通/流通口径，再映射各自源。 |
| api-281 公司的主营产品 | 主营候选存在，原文stockOde疑似拼写错误，产品码未对应。 | 确认兼容字段和产品口径/分母再映射。 |

工具ID重复、枚举/示例问题等原始 `sourceWarnings` 也逐项保留，不自动判为缺数据。原始合同与实际schema应继续区分。

## 完整300项核对表

详细证据/实际schema子集/原文字段及静态路由清单见 [source_readiness.json](../contracts/source_readiness.json)。`ai-platform` 路径相对本仓库；`ifund` 路径相对独立ifund仓库。行号为辅助定位，代码调整以锚点为准。

| ID | 接口 / 原始方法路径 | 目录层级 | 就绪 / 发布 | 证据 | 判断 |
| --- | --- | --- | --- | --- | --- |
| api-001 | 交易日历衍生<br>`GET /trade-calender/special-date` | 基础数据 | 可直接复用 / full | `ai-platform:services/fin_data/routes/open_calendar_routes.py:18`<br>`ai-platform:services/fin_data_compat/compat/calendar_expansion.py:72` | 完整本地日历及派生算法已接线。 |
| api-002 | 交易日历列表<br>`GET /trade-calender/special-date/cn/list` | 基础数据 | 可直接复用 / full | `ai-platform:services/fin_data/routes/open_calendar_routes.py:18`<br>`ai-platform:services/fin_data_compat/compat/calendar_expansion.py:77` | 完整本地日历及派生算法已接线。 |
| api-003 | 实体识别<br>`POST /entity-recognition` | 基础数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/core/instrument_api.py:371` | 主表查询不提供相关度/多实体消歧。 |
| api-004 | 综合标的搜索<br>`GET /search` | 基础数据 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_search_routes.py:15`<br>`ai-platform:services/fin_data/core/instrument_api.py:371` | 本轮已发布type=11治理A股代码/简称文字包含搜索及准确分页；拼音/全称/其他资产类型尚未开放。 |
| api-005 | 是否为交易日<br>`GET /trade-calender/cn/is-trade-date` | 基础数据 | 可直接复用 / full | `ai-platform:services/fin_data/routes/open_calendar_routes.py:18`<br>`ai-platform:services/fin_data_compat/compat/registry.py:50` | 完整本地日历及派生算法已接线。 |
| api-006 | 市场涨跌分布<br>`GET /market/change-ratio-status` | 市场数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/realtime_market_breadth.py:144` | 沪深实时家数已有，沪深京范围和原文分桶/涨跌停口径不同。 |
| api-007 | 股票基本信息<br>`POST /stock/basic-info` | 沪深京数据 / 基础信息 / 证券资料 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:58`<br>`ai-platform:services/fin_data_compat/compat/registry.py:49` | 已发布治理master字段子集，原文事件型listStatus/公司资料不能推断。 |
| api-008 | 证券特别提示<br>`POST /stock/special-notices` | 沪深京数据 / 基础信息 / 证券资料 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:95`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:264` | ST/异常提示候选不等于含生效终止撤销的特别提示事件。 |
| api-009 | 股票曾用名<br>`POST /stock/former-names` | 沪深京数据 / 基础信息 / 证券资料 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:77` | namechange查询存在，尚无固定本地只读源。 |
| api-010 | 全市场股票列表<br>`GET /stock/all` | 沪深京数据 / 基础信息 / 证券资料 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:58`<br>`ai-platform:services/fin_data_compat/compat/market_expansion.py:118` | 已发布治理master字段子集，原文事件型listStatus/公司资料不能推断。 |
| api-011 | 股票所属公司的基本信息<br>`POST /stock/company/profiles` | 沪深京数据 / 基础信息 / 公司资料 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:147` | 公司资料查询存在，原文工商/公司ID等列未逐项确认。 |
| api-012 | 股票未复权日行情<br>`POST /stock/unadjusted-quotes` | 沪深京数据 / 股票行情 / 未复权行情 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:130`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 已发布OHLC量额/前复权子集，额外估值和日指标未全部核验。 |
| api-013 | 股票前复权日行情<br>`POST /stock/adjusted-quotes` | 沪深京数据 / 股票行情 / 复权行情 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:130`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 已发布OHLC量额/前复权子集，额外估值和日指标未全部核验。 |
| api-014 | 股票前复权因子<br>`POST /stock/adjustment-factors` | 沪深京数据 / 股票行情 / 复权行情 | 原文歧义 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:349`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:643` | 标题是因子，响应却是分红配股事件；累计adj_factor不等价。 |
| api-015 | 股票强弱与趋向指标<br>`GET /stock/str-trend-ind` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/factors/pro_tech_factors.py:284`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 技术源/部分算法已存在，全部周期/列/复权定义未验证。 |
| api-016 | 股票估值指标<br>`POST /stock/val-indicators` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:170`<br>`ai-platform:services/fin_data_compat/compat/market_expansion.py:124` | 本轮PE_TTM/PS_TTM、PB、市值和自由流通换手子集已发布；不回退静态PE/PS，不用观测日之后披露财报。 |
| api-017 | 股票日行情指标<br>`POST /stock/perfor-metrics` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/open_data_routes.py:130`<br>`ai-platform:services/fin_data/factors/window_factors.py:447` | 已有行情和窗口因子，连续涨跌/新高低需统一窗口计算。 |
| api-018 | 股票涨跌停数据<br>`POST /stock/limit-up-down` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_aux_routes.py:219`<br>`ai-platform:services/fin_data/routes/tushare_stock_routes.py:349` | 涨跌停榜单存在，连续板与复权昨收未成同一合同。 |
| api-019 | 股票日资金流向<br>`POST /stock/daily-fund-flows` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:300`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:68` | 历史资金流候选存在，大小单阈值和金额单位未统一。 |
| api-020 | 股票强弱与趋向指标<br>`POST /stock/str-trend-ind` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/factors/pro_tech_factors.py:284`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 技术源/部分算法已存在，全部周期/列/复权定义未验证。 |
| api-021 | 股票摆动与超买超卖指标<br>`POST /stock/osc-indicators` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/factors/pro_tech_factors.py:284`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 技术源/部分算法已存在，全部周期/列/复权定义未验证。 |
| api-022 | 股票量价与压力支撑指标<br>`POST /stock/price-vol-ind` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/factors/pro_tech_factors.py:284`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 技术源/部分算法已存在，全部周期/列/复权定义未验证。 |
| api-023 | 股票成交量指标<br>`POST /stock/vol-indicators` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/factors/pro_tech_factors.py:284`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 技术源/部分算法已存在，全部周期/列/复权定义未验证。 |
| api-024 | 股票换手率<br>`POST /stock/turnover-rates` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:170`<br>`ai-platform:services/fin_data_compat/compat/market_expansion.py:127` | 单日换手子集已发布，各周/10日均值尚未计算。 |
| api-025 | 股票及所属申万行业区间涨幅<br>`POST /stock/sw-industry-return` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/open_data_routes.py:130`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:349` | 股票/SW行情与成员可用，跨窗口收益和PIT行业归属需联合。 |
| api-026 | 每日股票涨跌停列表<br>`POST /stock/up-down-list` | 沪深京数据 / 股票行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_aux_routes.py:219`<br>`ai-platform:services/fin_data/routes/tushare_stock_routes.py:349` | 涨跌停榜单存在，连续板与复权昨收未成同一合同。 |
| api-027 | 龙虎榜上榜股票明细<br>`POST /stock/dt-details` | 沪深京数据 / 股票行情 / 交易信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:138` | top_list候选为股票汇总，原因码及量额需核验。 |
| api-028 | 龙虎榜营业部交易明细<br>`POST /stock/dt-broker-det` | 沪深京数据 / 股票行情 / 交易信息 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:152`<br>`ai-platform:services/fin_data/routes/tushare_flow_routes.py:138` | 机构席位统计不能证明全部营业部买卖明细覆盖。 |
| api-029 | 沪深京最新实时日行情<br>`GET /stock-quote/realtime` | 沪深京数据 / 股票行情 / 实时行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/realtime_routes.py:124` | 即时腾讯报价已有，但非仅本地读，扩展周期另需计算。 |
| api-030 | 沪深京股票及关联的板块最新实时日行情<br>`GET /stock-quote/realtime-merge` | 沪深京数据 / 股票行情 / 实时行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/realtime_routes.py:124`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 股票/板块源分别存在，没有同as-of联合快照。 |
| api-031 | 股票实时资金流向<br>`GET /stock-quote/capital-flow` | 沪深京数据 / 股票行情 / 实时行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:260` | 分钟资金流即时候选存在，主力/大/超大定义待核验。 |
| api-032 | 沪深京最新实时扩展日行情<br>`POST /stock-quote/realtime-ext` | 沪深京数据 / 股票行情 / 实时行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/realtime_routes.py:124` | 即时腾讯报价已有，但非仅本地读，扩展周期另需计算。 |
| api-033 | 现金流表<br>`POST /stock/cash-flows` | 沪深京数据 / 财务数据 / 三大报表当期数据 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_financial_routes.py:107`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 本轮已发布原始合并累计三表子集；仅最新已存修订、单股票报告期筛选，非PIT/单季/全部原文列。 |
| api-034 | 利润表<br>`POST /stock/income-statements` | 沪深京数据 / 财务数据 / 三大报表当期数据 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_financial_routes.py:107`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 本轮已发布原始合并累计三表子集；仅最新已存修订、单股票报告期筛选，非PIT/单季/全部原文列。 |
| api-035 | 资产负债表<br>`POST /stock/balance-sheets` | 沪深京数据 / 财务数据 / 三大报表当期数据 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_financial_routes.py:107`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 本轮已发布原始合并累计三表子集；仅最新已存修订、单股票报告期筛选，非PIT/单季/全部原文列。 |
| api-036 | 利润表（单季度）<br>`POST /stock/income-statements-q` | 沪深京数据 / 财务数据 / 三大报表单季度数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 累计流量三表可用，单季须同口径相邻累计值差分。 |
| api-037 | 现金流表（单季度）<br>`POST /stock/cash-flows-q` | 沪深京数据 / 财务数据 / 三大报表单季度数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 累计流量三表可用，单季须同口径相邻累计值差分。 |
| api-038 | 资产负债表（单季度）<br>`POST /stock/balance-sheets-q` | 沪深京数据 / 财务数据 / 三大报表单季度数据 | 原文歧义 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 资产负债表是时点存量，单季度不能解释为累计值差分。 |
| api-039 | 杜邦分析<br>`POST /stock/dupont-analysis` | 沪深京数据 / 财务数据 / 财务衍生指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 杜邦需要统一归母利润、平均资产与权益等分母。 |
| api-040 | 个股财务指标申万行业排名(单季度)<br>`POST /stock/fin-ind-sw-rnk-q` | 沪深京数据 / 财务数据 / 财务衍生指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 财务/成员分开存在，无同披露时点单季度行业截面。 |
| api-041 | 财务衍生指标<br>`POST /stock/fin-der-inds` | 沪深京数据 / 财务数据 / 财务当期指标数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 财务指标子集已存，canonical有明确NULL列，不等于全合同。 |
| api-042 | 财务指标（每股指标）<br>`POST /stock/per-share-indicators` | 沪深京数据 / 财务数据 / 财务当期指标数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 财务指标子集已存，canonical有明确NULL列，不等于全合同。 |
| api-043 | 财务指标（成长能力）<br>`POST /stock/financial-indicators-growth` | 沪深京数据 / 财务数据 / 财务当期指标数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 财务指标子集已存，canonical有明确NULL列，不等于全合同。 |
| api-044 | 财务指标（盈利能力）<br>`POST /stock/financial-indicators-profitab` | 沪深京数据 / 财务数据 / 财务当期指标数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 财务指标子集已存，canonical有明确NULL列，不等于全合同。 |
| api-045 | 财务指标（营运能力）<br>`POST /stock/financial-indicators-operatin` | 沪深京数据 / 财务数据 / 财务当期指标数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 财务指标子集已存，canonical有明确NULL列，不等于全合同。 |
| api-046 | 财务指标（偿债能力）<br>`POST /stock/financial-indicators-solvency` | 沪深京数据 / 财务数据 / 财务当期指标数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 财务指标子集已存，canonical有明确NULL列，不等于全合同。 |
| api-047 | 财务指标（收现能力）<br>`POST /stock/financial-indicators-cash-col` | 沪深京数据 / 财务数据 / 财务当期指标数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 财务指标子集已存，canonical有明确NULL列，不等于全合同。 |
| api-048 | 业绩快报<br>`POST /stock/earnings-bulletins` | 沪深京数据 / 财务数据 / 业绩预告 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:565` | 快报包装已存在，持久化/修订及字段映射待核验。 |
| api-049 | 财务指标（单季度成长能力）<br>`POST /stock/financial-indicators-grow-q` | 沪深京数据 / 财务数据 / 财务单季度指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 累计比率不能差分得到单季比率。 |
| api-050 | 财务衍生指标(单季度)<br>`POST /stock/fin-der-inds-q` | 沪深京数据 / 财务数据 / 财务单季度指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 累计比率不能差分得到单季比率。 |
| api-051 | 财务指标（单季度每股指标）<br>`POST /stock/per-share-indicators-q` | 沪深京数据 / 财务数据 / 财务单季度指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 累计比率不能差分得到单季比率。 |
| api-052 | 财务指标（单季度盈利能力）<br>`POST /stock/fin-indicators-profitab-q` | 沪深京数据 / 财务数据 / 财务单季度指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 累计比率不能差分得到单季比率。 |
| api-053 | 财务指标（单季度营运能力）<br>`POST /stock/fin-indicators-operatin-q` | 沪深京数据 / 财务数据 / 财务单季度指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 累计比率不能差分得到单季比率。 |
| api-054 | 财务指标（单季度偿债能力）<br>`POST /stock/fin-indicators-solvency-q` | 沪深京数据 / 财务数据 / 财务单季度指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 累计比率不能差分得到单季比率。 |
| api-055 | 财务指标（单季度收现能力）<br>`POST /stock/fin-indicators-cash-coll-q` | 沪深京数据 / 财务数据 / 财务单季度指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 累计比率不能差分得到单季比率。 |
| api-056 | 资产负债表（时点）<br>`POST /stock/balance-sheets-pit` | 沪深京数据 / 财务数据 / 三大报表时点数据 | 待数据建设 / unpublished | `ai-platform:services/fin_data/crawl/crawl_financial_statement.py:284`<br>`ai-platform:services/fin_data/routes/open_financial_routes.py:107` | 现采集按报告类型/期末覆盖更新；最新三表只读源明确不能提供全修订历史PIT。 |
| api-057 | 利润表（时点）<br>`POST /stock/income-statements-pit` | 沪深京数据 / 财务数据 / 三大报表时点数据 | 待数据建设 / unpublished | `ai-platform:services/fin_data/crawl/crawl_financial_statement.py:284`<br>`ai-platform:services/fin_data/routes/open_financial_routes.py:107` | 现采集按报告类型/期末覆盖更新；最新三表只读源明确不能提供全修订历史PIT。 |
| api-058 | 现金流表（时点）<br>`POST /stock/cash-flows-pit` | 沪深京数据 / 财务数据 / 三大报表时点数据 | 待数据建设 / unpublished | `ai-platform:services/fin_data/crawl/crawl_financial_statement.py:284`<br>`ai-platform:services/fin_data/routes/open_financial_routes.py:107` | 现采集按报告类型/期末覆盖更新；最新三表只读源明确不能提供全修订历史PIT。 |
| api-059 | 利润表（ttm）<br>`POST /stock/income-statements-ttm` | 沪深京数据 / 财务数据 / 三大报表TTM数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 累计流量可提供TTM原料，尚无同口径公开计算。 |
| api-060 | 现金流表（ttm）<br>`POST /stock/cash-flows-ttm` | 沪深京数据 / 财务数据 / 三大报表TTM数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 累计流量可提供TTM原料，尚无同口径公开计算。 |
| api-061 | 资产负债表（ttm）<br>`POST /stock/balance-sheets-ttm` | 沪深京数据 / 财务数据 / 三大报表TTM数据 | 原文歧义 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 资产负债表TTM的期末/平均含义不明。 |
| api-062 | 上市公司审计意见<br>`POST /stock/audit_opinion` | 沪深京数据 / 财务数据 / 财务附注 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:481` | 审计意见包装已存在，本地历史和意见码待核验。 |
| api-063 | 主要供应商及客户情况<br>`POST /stock/major-sup-cust` | 沪深京数据 / 财务数据 / 财务附注 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:545` | 主营构成不证明主要供应商/客户名单和占比已有。 |
| api-064 | 财务指标（ttm偿债能力）<br>`POST /stock/fin-indicators-solvency-ttm` | 沪深京数据 / 财务数据 / 财务ttm指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | TTM比率需统一流量/平均或期末分母，不能直接重命名。 |
| api-065 | 财务指标（ttm盈利能力）<br>`POST /stock/fin-indicators-profitab-ttm` | 沪深京数据 / 财务数据 / 财务ttm指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | TTM比率需统一流量/平均或期末分母，不能直接重命名。 |
| api-066 | 财务衍生指标(ttm)<br>`POST /stock/fin-der-inds-ttm` | 沪深京数据 / 财务数据 / 财务ttm指标数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | TTM比率需统一流量/平均或期末分母，不能直接重命名。 |
| api-067 | 股票综合得分<br>`GET /stock/score` | 沪深京数据 / 特色数据 / 个股诊断 | 原文歧义 / unpublished | `ai-platform:services/fin_data/routes/decision_routes.py:102` | 旧评分deprecated，参考权重/标准化/宇宙未知。 |
| api-068 | 股票的年度营业收入(成长能力)<br>`POST /stock/growth-operating-revenues` | 沪深京数据 / 特色数据 / 个股诊断 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 年度营收可从三表筛选，但须统一正式年报和更正版本。 |
| api-069 | 股票盈利能力的最新指标<br>`GET /stock/finance/profit-ability` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 财务指标/三表子集可供最新历史视图，额外列未验证。 |
| api-070 | 股票盈利能力的历史指标<br>`GET /stock/finance/profit-ability-hist` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 财务指标/三表子集可供最新历史视图，额外列未验证。 |
| api-071 | 股票成长能力的最新指标<br>`GET /stock/finance/growth-ability` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 财务指标/三表子集可供最新历史视图，额外列未验证。 |
| api-072 | 股票成长能力的历史指标<br>`GET /stock/finance/growth-ability-hist` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 财务指标/三表子集可供最新历史视图，额外列未验证。 |
| api-073 | 股票财务实力的最新指标<br>`GET /stock/finance/financial-strength` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 财务指标/三表子集可供最新历史视图，额外列未验证。 |
| api-074 | 股票财务实力的历史指标<br>`GET /stock/finance/financial-strength-ht` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 财务指标/三表子集可供最新历史视图，额外列未验证。 |
| api-075 | 股票财务实力的扩展历史指标(按季度)<br>`GET /stock/financial-strength-ext-hist` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 财务指标/三表子集可供最新历史视图，额外列未验证。 |
| api-076 | 股票估值的最新指标<br>`GET /stock/finance/valuation` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:170`<br>`ai-platform:services/fin_data_compat/compat/market_expansion.py:130` | 最新已存PE_TTM/PS_TTM/PB对象子集已发布。 |
| api-077 | 股票估值的历史指标<br>`GET /stock/finance/valuation-hist` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/open_data_routes.py:170` | 基础历史估值已存，最新对象不等于完整历史合同。 |
| api-078 | 股票财务指标的同行业对比<br>`GET /stock/finance/industry-compare` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 同行对比需统一会计/周期/可得日并聚合。 |
| api-079 | 股票财务分项最新评分<br>`GET /stock/financial-subitem-score` | 沪深京数据 / 特色数据 / 个股诊断 / 财务面 | 原文歧义 / unpublished | `ai-platform:services/fin_data/routes/decision_routes.py:102` | 旧评分deprecated，参考权重/标准化/宇宙未知。 |
| api-080 | DCF估值模型结果<br>`POST /stock/dcf-result` | 沪深京数据 / 特色数据 / 个股诊断 / dcf估值模型 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 有DCF输入素材，无已验证的增长/WACC/终值模型。 |
| api-081 | 股票投资风险<br>`POST /stock/investment-risks` | 沪深京数据 / 特色数据 / 公司分析 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/stock_dossier.py:114`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:545` | 有综述/主营/公告素材，无对应结构化结论持久库。 |
| api-082 | 股票基本面分析<br>`POST /stock/fundamentals` | 沪深京数据 / 特色数据 / 公司分析 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/stock_dossier.py:114`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:545` | 有综述/主营/公告素材，无对应结构化结论持久库。 |
| api-083 | 股票发展前景<br>`POST /stock/prospects` | 沪深京数据 / 特色数据 / 公司分析 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/stock_dossier.py:114`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:545` | 有综述/主营/公告素材，无对应结构化结论持久库。 |
| api-084 | 股票主营业务与投资主题<br>`POST /stock/business-investment-themes` | 沪深京数据 / 特色数据 / 公司分析 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/stock_dossier.py:114`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:545` | 有综述/主营/公告素材，无对应结构化结论持久库。 |
| api-085 | 行情技术指标(数据挖掘)<br>`POST /stock/market-technical-indicators` | 沪深京数据 / 特色数据 / 择时信号 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/screen_executor.py:482`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 筛选器/信号已存在，原枚举/阈值/公式不能靠名称等同。 |
| api-086 | 股票趋势结构筛选<br>`POST /stock/trend-structure` | 沪深京数据 / 特色数据 / 择时信号 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/screen_executor.py:482`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 筛选器/信号已存在，原枚举/阈值/公式不能靠名称等同。 |
| api-087 | 股票价格形态筛选<br>`POST /stock/price-pattern` | 沪深京数据 / 特色数据 / 择时信号 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/screen_executor.py:482`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 筛选器/信号已存在，原枚举/阈值/公式不能靠名称等同。 |
| api-088 | 股票量价信号筛选<br>`POST /stock/volume-price` | 沪深京数据 / 特色数据 / 择时信号 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/screen_executor.py:482`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 筛选器/信号已存在，原枚举/阈值/公式不能靠名称等同。 |
| api-089 | 资金流向选股<br>`POST /stock/fund-flow-s` | 沪深京数据 / 特色数据 / 择时信号 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/screen_executor.py:482`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 筛选器/信号已存在，原枚举/阈值/公式不能靠名称等同。 |
| api-090 | 股票技术信号与K线形态筛选<br>`POST /stock/technical-signals` | 沪深京数据 / 特色数据 / 择时信号 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/screen_executor.py:482`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 筛选器/信号已存在，原枚举/阈值/公式不能靠名称等同。 |
| api-091 | 股票解套信号明细<br>`POST /stock/unwind-signal-details` | 沪深京数据 / 特色数据 / 解套信号 | 原文歧义 / unpublished | `ai-platform:services/fin_data/factors/window_factors.py:447`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 原文解套触发/失效/统计规则未知，相近信号不能替代。 |
| api-092 | 股票解套信号统计<br>`POST /stock/unwind-signal-stat` | 沪深京数据 / 特色数据 / 解套信号 | 原文歧义 / unpublished | `ai-platform:services/fin_data/factors/window_factors.py:447`<br>`ai-platform:services/fin_data/composite_routes/stock_signals_dossier.py:106` | 原文解套触发/失效/统计规则未知，相近信号不能替代。 |
| api-093 | 股票ESG综合评级<br>`POST /stock/esg_rating` | 沪深京数据 / 特色数据 / esg | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 核查财务/因子后未见明确ESG机构评级历史。 |
| api-094 | 业绩报告披露时间表<br>`POST /stock/report-schema` | 沪深京数据 / 公司行为 / 基本信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:585` | 已有披露计划包装，计划变更/实际日待验证。 |
| api-095 | 上市公司违规处罚<br>`POST /stock/violation-penalties` | 沪深京数据 / 公司行为 / 基本信息 | 待数据建设 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有公告素材但无对应处罚/合同/诉讼结构化事件链。 |
| api-096 | 上市公司重大合同<br>`POST /stock/major-contracts` | 沪深京数据 / 公司行为 / 基本信息 | 待数据建设 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有公告素材但无对应处罚/合同/诉讼结构化事件链。 |
| api-097 | 上市公司股东户数<br>`POST /stock/holder-cnt` | 沪深京数据 / 公司行为 / 基本信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:801` | 股东户数查询存在，本地覆盖与扩展列待核验。 |
| api-098 | 上市公司的诉讼仲裁<br>`POST /stock/arbitration-cases` | 沪深京数据 / 公司行为 / 基本信息 | 待数据建设 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有公告素材但无对应处罚/合同/诉讼结构化事件链。 |
| api-099 | 股票所属行业<br>`POST /stock/industries` | 沪深京数据 / 公司行为 / 基本信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:285`<br>`ifund:backend/app/stock_industry/crud/industry_crud.py:232` | SW查询和已持仓行业映射存在，版本/全市场PIT覆盖待核验。 |
| api-100 | A股大宗交易明细<br>`POST /stock/block-trades` | 沪深京数据 / 公司行为 / 交易信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:99` | 大宗交易包装已有，尚无固定公开只读投影。 |
| api-101 | 融资融券交易明细<br>`POST /stock/margin-trades` | 沪深京数据 / 公司行为 / 交易信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:225` | 个券两融包装存在，字段及万元/亿元单位待核验。 |
| api-102 | 融资融券市场每日度统计<br>`POST /stock/mgn-trd-totals` | 沪深京数据 / 公司行为 / 交易信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:197` | 交易所两融日汇总已有，维度/单位待核验。 |
| api-103 | 融资融券标的证券日保证金比例<br>`POST /stock/margin-requirement-ratios` | 沪深京数据 / 公司行为 / 交易信息 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:250` | 标的资格列表不证明保证金比例历史。 |
| api-104 | 融资融券标的详情<br>`POST /stock/margin-securities` | 沪深京数据 / 公司行为 / 交易信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:250` | 标的候选存在，扩展状态/比例字段待验证。 |
| api-105 | 高管持股变动明细<br>`POST /stock/exec-shrhld-chg` | 沪深京数据 / 公司行为 / 公开人员信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:274`<br>`ai-platform:services/fin_data/routes/tushare_stock_routes.py:165` | stk_holdertrade是股东增减持，能否精确筛高管待核验。 |
| api-106 | 公司管理层名录<br>`POST /stock/mgmt-dirs` | 沪深京数据 / 公司行为 / 公开人员信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:165` | 管理层查询已有，人员ID/履历/任期待核验。 |
| api-107 | 董事长与总经理变更<br>`POST /stock/core-mgmt-chg` | 沪深京数据 / 公司行为 / 公开人员信息 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:165` | 名录快照不能直接给出董事长/总经理变更事件。 |
| api-108 | 公司关联交易明细<br>`POST /stock/related-txns` | 沪深京数据 / 公司行为 / 关联交易 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有报表/公告素材，无已证明关联交易或配股增发全过程事件源。 |
| api-109 | 配股发行信息<br>`POST /stock/rights-issues` | 沪深京数据 / 公司行为 / 投融资分红 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有报表/公告素材，无已证明关联交易或配股增发全过程事件源。 |
| api-110 | 公司分红派息信息<br>`POST /stock/dividends` | 沪深京数据 / 公司行为 / 投融资分红 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:643` | 本地分红记录存在，税前后/每10股与每股需逐项验证。 |
| api-111 | 公开增发配售结果<br>`POST /stock/pub-off-place` | 沪深京数据 / 公司行为 / 投融资分红 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有报表/公告素材，无已证明关联交易或配股增发全过程事件源。 |
| api-112 | 配股认购结果<br>`POST /stock/rights-issue-res` | 沪深京数据 / 公司行为 / 投融资分红 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有报表/公告素材，无已证明关联交易或配股增发全过程事件源。 |
| api-113 | 股票增发<br>`POST /stock/offerings` | 沪深京数据 / 公司行为 / 投融资分红 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 有报表/公告素材，无已证明关联交易或配股增发全过程事件源。 |
| api-114 | 公司股本变动<br>`POST /stock/capital-stock-changes` | 沪深京数据 / 公司行为 / 股本股东 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/open_data_routes.py:170` | 股份数日快照不等于股本变更原因/生效事件。 |
| api-115 | 公司十大股东<br>`POST /stock/top-10-circulating-shareholde` | 沪深京数据 / 公司行为 / 股本股东 | 原文歧义 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:303`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:302` | 标题为十大股东，路径为流通股东，两套源不能混用。 |
| api-116 | 股权质押明细<br>`POST /stock/pledge-details` | 沪深京数据 / 公司行为 / 股本股东 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:747` | 质押明细包装已有，主体/解押日/股份单位待验证。 |
| api-117 | 股权冻结明细<br>`POST /stock/freeze-details` | 沪深京数据 / 公司行为 / 股本股东 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:747`<br>`ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 质押非冻结，未见冻结专用结构化事件链。 |
| api-118 | 机构持股统计<br>`POST /stock/insti_holding` | 沪深京数据 / 公司行为 / 股本股东 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:303`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:302` | top10候选不等于全部机构持股统计。 |
| api-119 | 股份回购<br>`POST /stock/repurchase-plans` | 沪深京数据 / 公司行为 / 股本股东 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:720` | 本地回购源存在，预案/实施状态需区分。 |
| api-120 | 公司吸收合并<br>`POST /stock/absorp-mergers` | 沪深京数据 / 公司行为 / 并购重组 | 待数据建设 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 公告素材不等于合并/要约收购结构化过程库。 |
| api-121 | 要约收购<br>`POST /stock/tender-offers` | 沪深京数据 / 公司行为 / 并购重组 | 待数据建设 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 公告素材不等于合并/要约收购结构化过程库。 |
| api-122 | 机构调研活动明细<br>`POST /stock/institutional-research` | 沪深京数据 / 公司行为 / 公司调研 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:278` | stk_surv白名单存在，权限/主体/日期和本地历史待核验。 |
| api-123 | 行业的最新实时日行情<br>`GET /industry-quote/realtime` | 板块 / 基础行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/services/realtime_market_breadth.py:144`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:349` | SW/实时聚合/DC/THS源候选存在，板块代码和实时计算不同。 |
| api-124 | 概念的最新实时日行情<br>`GET /concept-quote/realtime` | 板块 / 基础行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/services/realtime_market_breadth.py:144`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:349` | SW/实时聚合/DC/THS源候选存在，板块代码和实时计算不同。 |
| api-125 | 行业预测<br>`GET /industry/forecasts` | 板块 / 基础行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/industry_dossier.py:260`<br>`ai-platform:services/fin_data/aspd_routes/em.py:101` | 行业素材/研报存在，预测结构和版本未建设。 |
| api-126 | 行业的最新实时日行情V2<br>`POST /industry-quote/realtime-v2` | 板块 / 基础行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/services/realtime_market_breadth.py:144`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:349` | SW/实时聚合/DC/THS源候选存在，板块代码和实时计算不同。 |
| api-127 | 概念的最新实时日行情V2<br>`POST /concept-quote/realtime-v2` | 板块 / 基础行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/services/realtime_market_breadth.py:144`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:349` | SW/实时聚合/DC/THS源候选存在，板块代码和实时计算不同。 |
| api-128 | 行业历史日行情<br>`POST /industry/quote` | 板块 / 基础行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:349`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | SW日线估值已有mirror/canonical，缺严格不回退的公开源。 |
| api-129 | 行业及关联成分股的最新实时日行情<br>`GET /industry-quote/stock-realtime` | 板块 / 衍生行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/realtime_market_breadth.py:144`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 板块成员与报价各自可查，同时间组合未治理。 |
| api-130 | 概念及关联成分股的最新实时日行情<br>`GET /concept-quote/stock-realtime` | 板块 / 衍生行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/services/realtime_market_breadth.py:144`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 板块成员与报价各自可查，同时间组合未治理。 |
| api-131 | 行业换手率<br>`POST /industry/turnover-rates` | 板块 / 衍生行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:349`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 行业换手率需明确总量比或加权均值及分母。 |
| api-132 | 行业行情统计<br>`POST /industry/market-stats` | 板块 / 衍生行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:349`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 原料存在，成员范围/统计窗口/停牌规则待定义。 |
| api-133 | 行业平均估值指标<br>`POST /industry/val-indicators` | 板块 / 衍生行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/industry_valuation.py:506`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:349` | 行业估值聚合已有，平均/中位/总量比与原文字段未全对齐。 |
| api-134 | 行业超额收益<br>`POST /industry/excess-alpha` | 板块 / 衍生行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:349`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:114` | 行业/指数有候选，超额收益基准和公式未固定。 |
| api-135 | 股票所属概念<br>`GET /stock/concept-classifications` | 板块 / 基础数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:300`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:293` | THS/DC成员查询存在，概念体系及历史成员待核验。 |
| api-136 | 行业列表<br>`GET /industries` | 板块 / 基础数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:85`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 分类及成员查询存在，可建树但版本/代码待验证。 |
| api-137 | 概念列表<br>`GET /concepts` | 板块 / 基础数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:293`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:300` | 多套概念字典候选并非同一编码。 |
| api-138 | 行业财务指标概览<br>`GET /industry/financial-overview` | 板块 / 财务数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 行业财务需按PIT成员、权重和同口径公司财务聚合。 |
| api-139 | 行业财务数据(ttm)<br>`POST /industry/finance-ttm` | 板块 / 财务数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 行业财务需按PIT成员、权重和同口径公司财务聚合。 |
| api-140 | 财务指标（偿债能力）<br>`POST /industry/fin-ind-solvency-avg` | 板块 / 财务数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:140`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 行业财务需按PIT成员、权重和同口径公司财务聚合。 |
| api-141 | 行业轮动因子<br>`GET /industry/rotation` | 板块 / 特色数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:349`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 行情/部分因子存在，轮动模型及标准化未定义。 |
| api-142 | 行业与ETF映射<br>`POST /industry/etf-mapping` | 板块 / 特色数据 | 需计算或聚合 / unpublished | `ifund:backend/app/fund_etf_linkage/crud.py:16`<br>`ifund:backend/app/open_data/router.py:239` | 联接/持仓素材不证明行业概念ETF映射已经成库。 |
| api-143 | 概念与ETF映射<br>`POST /concept/etf-mapping` | 板块 / 特色数据 | 需计算或聚合 / unpublished | `ifund:backend/app/fund_etf_linkage/crud.py:16`<br>`ifund:backend/app/open_data/router.py:239` | 联接/持仓素材不证明行业概念ETF映射已经成库。 |
| api-144 | 行业概念映射<br>`POST /industry/concept-mappings` | 板块 / 特色数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:285`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:68` | 两套成员存在，行业概念映射权重/规则尚未定义。 |
| api-145 | 行业景气度<br>`GET /industry/prosperity-index` | 板块 / 分析与预测 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/industry_dossier.py:260`<br>`ai-platform:services/fin_data/aspd_routes/em.py:101` | 综述/研报不等于景气指数或分析师预测模型。 |
| api-146 | 分析师行业景气度<br>`POST /industry/prosperity-index` | 板块 / 分析与预测 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/industry_dossier.py:260`<br>`ai-platform:services/fin_data/aspd_routes/em.py:101` | 综述/研报不等于景气指数或分析师预测模型。 |
| api-147 | 指数最新实时日行情<br>`POST /index-quote/realtime` | 指数 / 基础行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:189` | 实时指数包装已有，权限和本地快照未建设。 |
| api-148 | 指数历史日行情<br>`POST /index/quotes` | 指数 / 基础行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:114`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 查询存在但普通CN指数未有已证明canonical投影。 |
| api-149 | 指数行情技术指标<br>`GET /index/technical-indicators` | 指数 / 技术指标 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:204`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 指数技术包装存在，尚未固化并核验周期/公式。 |
| api-150 | 指数估值信息<br>`GET /index/valuation` | 指数 / 技术指标 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_aux_routes.py:120` | 部分指数估值候选存在，最新/历史范围并非全指数。 |
| api-151 | 指数估值信息<br>`POST /index/valuation` | 指数 / 技术指标 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_aux_routes.py:120` | 部分指数估值候选存在，最新/历史范围并非全指数。 |
| api-152 | 指数区间涨幅<br>`GET /index/range-gains` | 指数 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:114` | 日线候选存在，区间锚和收益算法待建设。 |
| api-153 | 指数量价与压力支撑指标<br>`POST /index/price-vol-ind` | 指数 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:204`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 指数技术包装存在，尚未固化并核验周期/公式。 |
| api-154 | 指数摆动与超买超卖指标<br>`POST /index/osc-indicators` | 指数 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:204`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 指数技术包装存在，尚未固化并核验周期/公式。 |
| api-155 | 指数强弱与趋向指标<br>`POST /index/str-trend-ind` | 指数 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:204`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 指数技术包装存在，尚未固化并核验周期/公式。 |
| api-156 | 指数基本信息<br>`POST /index/basic-info` | 指数 / 指数资料 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:58`<br>`ai-platform:services/fin_data/core/instrument_api.py:371` | 指数master四字段子集已发布，编制/基期等未核验。 |
| api-157 | 指数样本<br>`POST /index/sample-history` | 指数 / 指数资料 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:260` | 成分权重查询已有，历史有效期与本地存储待核验。 |
| api-158 | 指数行业暴露<br>`POST /index/industry-exposure` | 指数 / 特色数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:260`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | 权重和行业成员分离，需同as-of暴露聚合。 |
| api-159 | 指数财务数据<br>`POST /index/finance` | 指数 / 财务数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:260`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:505` | 指数财务必须成分/权重聚合，不能用个股或简单均值替代。 |
| api-160 | 新闻与资讯<br>`GET /news` | 新闻与观点 / 基础数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/api_routes.py:203`<br>`ai-platform:services/fin_data/aspd_routes/em.py:224` | 新闻存储和即时源存在，授权/ID/时间/正文未统一。 |
| api-161 | 实体的相关新闻<br>`GET /news/entity-related` | 新闻与观点 / 基础数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/api_routes.py:203`<br>`ai-platform:services/fin_data/core/instrument_api.py:371` | 有新闻搜索和主数据，无实体关系/相关度索引。 |
| api-162 | 研究报告<br>`POST /report/research` | 研报 / 基础数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:101`<br>`ai-platform:services/fin_data/aspd_routes/em.py:140` | 研报列表/PDF已有，缺固定本地主键和元数据治理。 |
| api-163 | 研究机构列表<br>`POST /report/institutions` | 研报 / 基础数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:101` | 页内机构名称不是完整机构字典。 |
| api-164 | 研报舆情<br>`POST /research/sentiment` | 研报 / 特色数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:101` | 研报素材存在，舆情打分模型和聚合未定义。 |
| api-165 | 研报向量搜索<br>`POST /report/vector-search` | 研报 / 特色数据 | 待数据建设 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:140` | PDF缓存不证明正文切片/embedding/向量索引。 |
| api-166 | 股票研报预测评级<br>`GET /report/stock-forecast-ratings` | 研报 / 投资评级 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:101`<br>`ai-platform:services/fin_data/aspd_routes/ths.py:20` | 评级/EPS候选存在，预测年度/机构/评级码待验证。 |
| api-167 | 股票研报预测评级变动<br>`GET /report/earnings-forecast-rating-cha` | 研报 / 投资评级 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:101` | 变动需同机构同标的历史评级，不是跨机构比较。 |
| api-168 | 上市公司的公告<br>`GET /announcements` | 公告 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13`<br>`ai-platform:services/fin_data/crawl/crawl_tushare_announcements.py:51` | 公告元数据本地可读，原文全部列未核验。 |
| api-169 | 上市公司的公告原文<br>`GET /announcements/content` | 公告 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | URL存在不证明正文/PDF/OCR已归档。 |
| api-170 | 公告向量搜索<br>`POST /announcement/vector-search` | 公告 / 特色数据 | 待数据建设 / unpublished | `ai-platform:services/fin_data/clients/aspd_local_announcements.py:13`<br>`ai-platform:services/fin_data/crawl/crawl_tushare_announcements.py:51` | 有元数据但无已证明公告向量全链。 |
| api-171 | 港股现金流量表<br>`GET /hk-stock/cash-flows` | 港股 / 财务数据 / 三大报表 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_hk_routes.py:416`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 港股三表包装存在，canonical指标不证明完整三表入库。 |
| api-172 | 港股资产负债表<br>`GET /hk-stock/balance-sheets` | 港股 / 财务数据 / 三大报表 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_hk_routes.py:416`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 港股三表包装存在，canonical指标不证明完整三表入库。 |
| api-173 | 港股利润表<br>`GET /hk-stock/income-state` | 港股 / 财务数据 / 三大报表 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_hk_routes.py:416`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | 港股三表包装存在，canonical指标不证明完整三表入库。 |
| api-174 | 港股简称变更<br>`GET /hk-stock/name-change` | 港股 / 基础数据 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/instrument_api.py:371`<br>`ai-platform:services/fin_data/routes/tushare_hk_routes.py:302` | 当前港股主数据/因子不包含更名转板完整历史。 |
| api-175 | 港股股票转板<br>`GET /hk-stock/transfers` | 港股 / 基础数据 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/instrument_api.py:371`<br>`ai-platform:services/fin_data/routes/tushare_hk_routes.py:302` | 当前港股主数据/因子不包含更名转板完整历史。 |
| api-176 | 港股基本信息<br>`POST /hk-stock/basic-info` | 港股 / 基础数据 | 需读视图或字段核验 / partial | `ai-platform:services/fin_data/routes/open_data_routes.py:58`<br>`ai-platform:services/fin_data/core/instrument_api.py:371` | 港股master部分字段已发布，额外公司资料未核验。 |
| api-177 | 港股前复权日行情<br>`GET /hk-stock/adjusted-quotes` | 港股 / 港股行情 / 复权行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_hk_routes.py:277`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:241` | 港股价格/复权候选存在，固定窗口因子/锚尚未验证。 |
| api-178 | 港股区间涨跌幅<br>`GET /hk-stock/range-change` | 港股 / 港股行情 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/data_mirror/_read_source.py:241` | HK规范日线可作输入，收益需复权/交易日规则。 |
| api-179 | 港股换手率<br>`GET /hk-stock/turnrate` | 港股 / 港股行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/data_mirror/_read_source.py:241`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | HK日线不含完整股份分母/换手/估值字段。 |
| api-180 | 港股估值信息<br>`GET /hk-stock/valuations` | 港股 / 港股行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/data_mirror/_read_source.py:241`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | HK日线不含完整股份分母/换手/估值字段。 |
| api-181 | 港股强弱及趋向指标<br>`GET /hk-stock/str-trend-ind` | 港股 / 港股行情 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/data_mirror/_read_source.py:241`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | OHLC可算技术指标，但原文全套公式和窗口未实现。 |
| api-182 | 港股摆动及超买超卖指标<br>`GET /hk-stock/osc-ind` | 港股 / 港股行情 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/data_mirror/_read_source.py:241`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | OHLC可算技术指标，但原文全套公式和窗口未实现。 |
| api-183 | 港股量价与压力支撑指标<br>`GET /hk-stock/price-vol-ind` | 港股 / 港股行情 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/data_mirror/_read_source.py:241`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | OHLC可算技术指标，但原文全套公式和窗口未实现。 |
| api-184 | 公司分红派息信息<br>`GET /hk-stock/dividends` | 港股 / 公司行为 / 融资分红 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_hk_routes.py:302`<br>`ai-platform:services/fin_data/core/instrument_api.py:371` | 累计因子/当前master不证明分红股本事件历史。 |
| api-185 | 港股股本变动<br>`GET /hk-stock/cap_changes` | 港股 / 公司行为 / 股本与股东 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_hk_routes.py:302`<br>`ai-platform:services/fin_data/core/instrument_api.py:371` | 累计因子/当前master不证明分红股本事件历史。 |
| api-186 | echarts转图片Base64(标准)<br>`POST /generate-chart` | 工具 / 图标 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data_compat/contracts/reference_catalog.json:31` | 对应图表渲染是工具建设，非缺金融数据。 |
| api-187 | echarts转图片Base64(组件)<br>`POST /generate-nex-chart` | 工具 / 图标 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data_compat/contracts/reference_catalog.json:31` | 对应图表渲染是工具建设，非缺金融数据。 |
| api-188 | 国债收益率<br>`POST /economic/gover-bond-yield` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/bond_market.py:1184` | 本地曲线固定期限子集存在，指标/编号未完全对应。 |
| api-189 | 货币供应量<br>`POST /economic/money-supplies` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_macro_routes.py:62`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | TS查询/部分本地序列存在，存量/增量/同比/绝对额不同。 |
| api-190 | 社融规模存量<br>`POST /economic/social-financing-sto` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_macro_routes.py:62`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | TS查询/部分本地序列存在，存量/增量/同比/绝对额不同。 |
| api-191 | 货币市场质押式回购指标<br>`POST /economic/money-market-repo-in` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/bond_market.py:1543`<br>`ai-platform:services/fin_data/composite_routes/bond_market.py:1289` | 已有DR007/回购候选，全部期限/成交统计未证实。 |
| api-192 | 城乡社会消费品零售总额指标<br>`POST /macro/retail-sales-area` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | 本地宏观子序列存在，分类/城乡/绝对额维度多于已存。 |
| api-193 | 人民币汇率查询<br>`POST /macro/exchange-rates` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_spot_fx_routes.py:83`<br>`ai-platform:services/fin_data/core/macro_store.py:355` | 汇率候选存在，中间价/即期/方向和币种集合不同。 |
| api-194 | 固定资产投资指标<br>`POST /macro/fixed-asset-investment` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | 本地宏观子序列存在，分类/城乡/绝对额维度多于已存。 |
| api-195 | 货物贸易指标<br>`POST /macro/goods-trad` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | 本地宏观子序列存在，分类/城乡/绝对额维度多于已存。 |
| api-196 | 社会融资规模增量指标<br>`POST /macro/social-financing-flow` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_macro_routes.py:62`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | TS查询/部分本地序列存在，存量/增量/同比/绝对额不同。 |
| api-197 | 财政支出指标<br>`POST /macro/fiscal-expenditur` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | 本地宏观子序列存在，分类/城乡/绝对额维度多于已存。 |
| api-198 | 房地产投资指标<br>`POST /macro/real-estate-inves` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | 本地宏观子序列存在，分类/城乡/绝对额维度多于已存。 |
| api-199 | 人民币信贷收支指标<br>`POST /macro/rmb-credi` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_macro_routes.py:62`<br>`ai-platform:services/fin_data/core/macro_store.py:355` | SF/M及部分序列不等于完整信贷收支分项。 |
| api-200 | 多期限DR资金利率<br>`POST /economic/china-dr-rates` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/bond_market.py:1543` | 仅证明DR007本地快照，无其他期限保证。 |
| api-201 | BPM6国际收支<br>`POST /economic/safe-bpm6` | 宏观经济 / 国内宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | 美国经常账户不等于中国BPM6全表。 |
| api-202 | SHIBOR利率<br>`POST /economic/shibor` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_rate_routes.py:123` | 利率镜像/包装存在，期限和回退待核验。 |
| api-203 | AA+中短期票据收益率<br>`POST /economic/credit-note-yield` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/bond_market.py:1289` | 信用曲线存在，AA+中短票曲线族与期限待核验。 |
| api-204 | 国开债收益率<br>`POST /economic/cdb-yield` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/bond_market.py:1184` | 国开10Y等子集存在，全部期限尚未覆盖。 |
| api-205 | 就业与社会保险<br>`POST /economic/employment-insurance` | 宏观经济 / 国内宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | 美国就业序列不能代国内就业社保全口径。 |
| api-206 | 制造业PMI<br>`POST /economic/manufacturing-pmi` | 宏观经济 / 国内宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_macro_routes.py:62`<br>`ai-platform:services/fin_data/core/macro_store.py:839` | TS查询/部分本地序列存在，存量/增量/同比/绝对额不同。 |
| api-207 | 居民消费价格指数<br>`GET /economic/cn-cpi` | 宏观经济 / 国内宏观 / 价格指数 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:92`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:95` | CPI/PPI包装/本地同比存在，原文分类指数/基期待验证。 |
| api-208 | 工业出厂价格分类指数<br>`GET /economic/cn-ppi` | 宏观经济 / 国内宏观 / 价格指数 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:92`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:95` | CPI/PPI包装/本地同比存在，原文分类指数/基期待验证。 |
| api-209 | 场内基金资金流向<br>`POST /fund/flow` | 宏观经济 / 行情衍生数据 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_etf_routes.py:305`<br>`ifund:backend/app/open_data/router.py:357` | 成交/份额是不同原料，快照不等于资金流。 |
| api-210 | 全球权益市场估值指标<br>`POST /macro/equity-valuations` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_aux_routes.py:120`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:114` | 国内估值候选不证明全球市场统一估值序列。 |
| api-211 | 外资买入美国债券<br>`POST /economic/tic-foreign-bonds` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-212 | 贸易加权有效汇率<br>`POST /economic/bis-effective-rate` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-213 | WSTS半导体销售<br>`POST /economic/wsts-semiconductor-sales` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-214 | 德国10年实际收益率<br>`POST /economic/bundesbank-real-yield` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-215 | EIA月度原油产量<br>`POST /economic/eia-monthly-crude` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-216 | EIA月度STEO能源<br>`POST /economic/eia-monthly-steo` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-217 | FRED美国宏观指标<br>`POST /economic/fred-macro-indicators` | 宏观经济 / 国际宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:40`<br>`ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单/变换/本地存储存在，原值和变换值需逐指标核验。 |
| api-218 | EIA周度炼厂开工率<br>`POST /economic/eia-weekly-refinery` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-219 | EIA周度库存<br>`POST /economic/eia-weekly-stock` | 宏观经济 / 国际宏观 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/macro_store.py:355` | FRED白名单及采集未发现该专门合同链，相近宏观不可替代。 |
| api-220 | WTI原油价格<br>`POST /economic/wti-oil` | 宏观经济 / 国际宏观 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/gold_cross_ratios.py:73`<br>`ai-platform:services/fin_data/core/macro_store.py:355` | CL=F是期货，不能证明官方WTI现货已落库。 |
| api-221 | 上市公司互动问答<br>`GET /stock/consultations` | 大模型语料 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:148`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:149` | irm_qa_sh/sz白名单存在，权限/全文/本地历史待核验。 |
| api-222 | 上市公司经营评述<br>`GET /stock/operating-reviews` | 大模型语料 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:545`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 主营构成不是经营评述全文。 |
| api-223 | 基金公司的公告<br>`POST /fund/announcements` | 大模型语料 | 待数据建设 / unpublished | `ifund:backend/app/open_data/router.py:149`<br>`ai-platform:services/fin_data/clients/aspd_local_announcements.py:13` | 基金资料/股票公告不证明基金公司公告已有。 |
| api-224 | 基金未复权日行情<br>`POST /fund/daily-quotes` | 基金 / 基金行情 / 未复权行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_etf_routes.py:305`<br>`ai-platform:services/fin_data/data_mirror/_read_source.py:235` | ETF价格日线有规范投影，缺独立平台固定读源。 |
| api-225 | 基金前复权日行情<br>`POST /fund/adjusted-quotes` | 基金 / 基金行情 / 复权行情 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_etf_routes.py:305`<br>`ai-platform:services/fin_data/routes/tushare_etf_routes.py:365` | 有场内价格/因子候选，不能用复权NAV替代价格。 |
| api-226 | ETF最新实时日行情<br>`GET /fund-quote/realtime` | 基金 / 基金行情 / 实时行情 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_etf_routes.py:387` | 实时ETF查询存在，权限/本地快照未建设。 |
| api-227 | 基金技术指标<br>`POST /fund/technical-indicators` | 基金 / 基金行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fund_routes.py:583`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 场内技术因子候选已有，全部公式/周期未验证。 |
| api-228 | 基金强弱与趋向指标<br>`POST /fund/str-trend-ind` | 基金 / 基金行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fund_routes.py:583`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 场内技术因子候选已有，全部公式/周期未验证。 |
| api-229 | 基金摆动与超买超卖指标<br>`POST /fund/osc-indicators` | 基金 / 基金行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fund_routes.py:583`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 场内技术因子候选已有，全部公式/周期未验证。 |
| api-230 | 基金量价与压力支撑指标<br>`POST /fund/price-vol-ind` | 基金 / 基金行情 / 行情衍生数据 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fund_routes.py:583`<br>`ai-platform:services/fin_data/factors/derived_factors.py:274` | 场内技术因子候选已有，全部公式/周期未验证。 |
| api-231 | 基金融资融券交易明细<br>`POST /fund/margin-trade` | 基金 / 基金资料 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_flow_routes.py:225` | 两融查询可候选ETF，证券角色/范围/单位待核验。 |
| api-232 | 基金的现任基金经理及回报<br>`POST /fund/current-manager-returns` | 基金 / 基金资料 / 基金概况 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:266`<br>`ai-platform:services/fin_data_compat/compat/registry.py:66` | 组段任期/回报子集已发布，共管不拆个人收益。 |
| api-233 | 基金基本信息<br>`POST /fund/basic-info` | 基金 / 基金资料 / 基金概况 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:149`<br>`ai-platform:services/fin_data_compat/compat/registry.py:57` | master/detail/ext子集已发布，原文ID/风格/风险不能猜测。 |
| api-234 | 基金代码关联<br>`POST /fund/code-associations` | 基金 / 基金资料 / 基金概况 | 需读视图或字段核验 / unpublished | `ifund:backend/app/fund_etf_linkage/crud.py:16` | 有联接存储，A/C/场内外等全部关联未核验。 |
| api-235 | 基金分类<br>`POST /fund/categories` | 基金 / 基金资料 / 基金概况 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:300`<br>`ai-platform:services/fin_data_compat/compat/fund_expansion.py:142` | 一级分类子集已发布，多级代码树未核验。 |
| api-236 | 全市场基金列表<br>`POST /fund/all` | 基金 / 基金资料 / 基金概况 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:149`<br>`ai-platform:services/fin_data_compat/compat/registry.py:58` | master/detail/ext子集已发布，原文ID/风格/风险不能猜测。 |
| api-237 | 基金发行上市<br>`POST /fund/listings-record` | 基金 / 基金资料 / 基金状态与变动 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:339`<br>`ai-platform:services/fin_data_compat/compat/fund_expansion.py:148` | 发行/开放/面值/固定费率子集已发布，目标/结果未核验。 |
| api-238 | 基金申购赎回状态<br>`POST /fund/subscription-redemption-status` | 基金 / 基金资料 / 基金状态与变动 | 需读视图或字段核验 / unpublished | `ifund:backend/app/open_data/router.py:149` | 开放日期不等于当前申赎状态/限额/暂停原因。 |
| api-239 | 基金经理基本信息<br>`POST /fund-manager/basic-info` | 基金 / 基金资料 / 基金经理信息 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:266`<br>`ai-platform:services/fin_data_compat/compat/fund_expansion.py:151` | 姓名/任职原文子集已发布，未拆共管履历，教育等未映射。 |
| api-240 | 基金业绩比较基准配置<br>`POST /fund/performance-benchmarks` | 基金 / 基金资料 / 基金投资配置 | 需读视图或字段核验 / unpublished | `ifund:backend/app/fund_detail/fetch/mapper.py:76`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:153` | 有基准文本/TS候选，比例和指数代码需结构化。 |
| api-241 | 基金投资标的及比例<br>`POST /fund/investment-targets` | 基金 / 基金资料 / 基金投资配置 | 需读视图或字段核验 / unpublished | `ifund:backend/app/fund_detail/fetch/mapper.py:76` | 有目标/策略文本，标的比例结构未确认。 |
| api-242 | 基金获奖信息<br>`POST /fund/award-records` | 基金 / 基金资料 / 基金事件与公告 | 待数据建设 / unpublished | `ifund:backend/app/fund_detail/fetch/mapper.py:76` | 基金评级不是获奖事件。 |
| api-243 | 基金费率<br>`POST /fund/fee-structures` | 基金 / 基金资料 / 基金费率与规模 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:313`<br>`ai-platform:services/fin_data_compat/compat/fund_expansion.py:145` | 固定三类费率子集已发布，无阶梯申赎及生效历史。 |
| api-244 | 基金公司综合评价<br>`POST /fund-company/evaluations` | 基金 / 基金资料 / 基金公司 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:149` | 公司名称/基金规模素材不等于综合评价或全公司规模。 |
| api-245 | 基金历史净值<br>`POST /fund/nav/history` | 基金 / 基金业绩表现 / 净值数据 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:128`<br>`ai-platform:services/fin_data_compat/compat/registry.py:53` | 非货币确认类型NAV子集已发布，单位/累计/复权独立。 |
| api-246 | 基金历史复权净值<br>`POST /fund/adjusted-navs` | 基金 / 基金业绩表现 / 净值数据 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:128`<br>`ai-platform:services/fin_data_compat/compat/registry.py:55` | 非货币确认类型NAV子集已发布，单位/累计/复权独立。 |
| api-247 | 货币基金收益情况<br>`POST /fund/currency-yield-history` | 基金 / 基金业绩表现 / 净值数据 | 需读视图或字段核验 / unpublished | `ifund:backend/app/fund_nav/fetch/worker.py:172`<br>`ifund:backend/app/open_data/router.py:128` | 严格源主动拒货币类型，万份/7日年化不能把nav硬映射。 |
| api-248 | 基金评价同类平均指标<br>`POST /fund/eval-peer-avg-ind` | 基金 / 基金业绩表现 / 收益与排名 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:300`<br>`ifund:backend/app/open_data/router.py:384` | 有类型/收益快照，缺完整同类样本和一致as-of。 |
| api-249 | 基金回报率<br>`POST /fund/return-rate` | 基金 / 基金业绩表现 / 收益与排名 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:384`<br>`ai-platform:services/fin_data_compat/compat/registry.py:62` | 收益子集已发布，采集日不是可靠收益截止日。 |
| api-250 | 基金经理任职收益<br>`POST /fund-manager/performance` | 基金 / 基金业绩表现 / 基金经理业绩 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:266`<br>`ai-platform:services/fin_data_compat/compat/registry.py:67` | 组段任期/回报子集已发布，共管不拆个人收益。 |
| api-251 | 基金经理区间回报<br>`POST /fund-manager/interval-returns` | 基金 / 基金业绩表现 / 基金经理业绩 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:266`<br>`ifund:backend/app/open_data/router.py:128` | 任职/NAV已有，跨基金个人收益实体/聚合未定义。 |
| api-252 | 基金经理历史管理基金业绩<br>`POST /fund-manager/hist-performance` | 基金 / 基金业绩表现 / 基金经理业绩 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:266`<br>`ifund:backend/app/open_data/router.py:128` | 任职组段可作输入，个人历史管理关系需治理。 |
| api-253 | 归因分析<br>`POST /fund/performance-attribution` | 基金 / 基金业绩表现 / 业绩指标与基准 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:384`<br>`ai-platform:services/fin_data_compat/compat/fund_expansion.py:157` | 收益/风险快照子集已发布，不是完整归因/alpha/beta/PIT。 |
| api-254 | 业绩比较基准行情<br>`POST /fund/perf-benchmark-quote` | 基金 / 基金业绩表现 / 业绩指标与基准 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:153`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:114` | 配置/指数行情有候选，复合基准序列和生效权重未固定。 |
| api-255 | 基金与指数回报相关系数<br>`POST /fund/index-return-correlations` | 基金 / 基金业绩表现 / 业绩指标与基准 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:128`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:114` | 净值/指数原料可用，相关需共同日期和收益定义。 |
| api-256 | 基金分红<br>`POST /fund/dividend` | 基金 / 基金业绩表现 / 基金份额与分红 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:221`<br>`ai-platform:services/fin_data_compat/compat/registry.py:59` | 真实事件子集已发布，税前后/公告/登记等不能推断。 |
| api-257 | 基金拆分折算<br>`POST /funds/share-splits` | 基金 / 基金业绩表现 / 基金份额与分红 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:221`<br>`ai-platform:services/fin_data_compat/compat/registry.py:61` | 真实事件子集已发布，税前后/公告/登记等不能推断。 |
| api-258 | 基金的持仓股票<br>`POST /fund/portfolio-stock-holdings` | 基金 / 基金投资组合 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:239`<br>`ai-platform:services/fin_data_compat/compat/registry.py:63` | 披露季度/量额/比例子集已发布，额外债券属性未验证。 |
| api-259 | 基金的资产分布<br>`POST /fund/portfolio-asset-holdings` | 基金 / 基金投资组合 | 需读视图或字段核验 / unpublished | `ifund:backend/app/fund_detail/fetch/worker.py:42`<br>`ifund:backend/app/fund_detail/fetch/mapper.py:99` | 资产比例已存，但采集未显式传报告期且未保存原报告期/分母，刷新日非报告日。 |
| api-260 | 基金的持仓基金<br>`POST /fund/portfolio-fund-holdings` | 基金 / 基金投资组合 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_fund_routes.py:281`<br>`ifund:backend/app/fund_etf_linkage/crud.py:16` | 联接/FOF补充路径存在，不能证明全量按季持仓基金。 |
| api-261 | 基金的持仓债券<br>`POST /fund/portfolio-bond-holdings` | 基金 / 基金投资组合 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:239`<br>`ai-platform:services/fin_data_compat/compat/registry.py:65` | 披露季度/量额/比例子集已发布，额外债券属性未验证。 |
| api-262 | 行业持仓的基金列表<br>`POST /fund/industry-hold-fund` | 基金 / 基金投资组合 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:239`<br>`ifund:backend/app/stock_industry/crud/industry_crud.py:232` | 股票持仓/部分行业映射存在，反查/行业暴露需全覆盖聚合。 |
| api-263 | 概念持仓的基金列表<br>`POST /fund/concept-hold-fund` | 基金 / 基金投资组合 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:239`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:68` | 持仓/概念候选存在，重叠计数和时点/阈值未定义。 |
| api-264 | 基金持仓的行业分布<br>`POST /fund/hold-industry` | 基金 / 基金投资组合 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:239`<br>`ifund:backend/app/stock_industry/crud/industry_crud.py:232` | 股票持仓/部分行业映射存在，反查/行业暴露需全覆盖聚合。 |
| api-265 | 基金持有人结构信息<br>`POST /fund/holder-structures` | 基金 / 基金持有人 | 待数据建设 / unpublished | `ifund:backend/app/open_data/router.py:239`<br>`ifund:backend/app/open_data/router.py:149` | 基金持仓资产不等于份额持有人结构。 |
| api-266 | 基金份额变动<br>`POST /fund/shares-changes` | 基金 / 基金持有人 | 需读视图或字段核验 / partial | `ifund:backend/app/open_data/router.py:357`<br>`ai-platform:services/fin_data_compat/compat/fund_expansion.py:154` | 仅主角色截止总份额子集已发布，不能推申赎转入转出。 |
| api-267 | 概念持仓的基金列表（批量）<br>`POST /fund/concept-hold-fund/batch` | 基金 / 特色数据 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:239`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:68` | 持仓/概念候选存在，重叠计数和时点/阈值未定义。 |
| api-268 | 行业持仓的基金列表（批量）<br>`POST /fund/industry-hold-fund/batch` | 基金 / 特色数据 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:239`<br>`ifund:backend/app/stock_industry/crud/industry_crud.py:232` | 股票持仓/部分行业映射存在，反查/行业暴露需全覆盖聚合。 |
| api-269 | 基金持仓股票及行业涨幅<br>`POST /fund/holdings-stocks-industries` | 基金 / 特色数据 | 需计算或聚合 / unpublished | `ifund:backend/app/open_data/router.py:239`<br>`ifund:backend/app/stock_industry/crud/industry_crud.py:232` | 持仓/行情原料存在，需要同报告期与收益截止join。 |
| api-270 | ETF申购赎回清单基本信息<br>`POST /fund/etf-sub-redemption-list` | 基金 / ETF基金 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:114`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:122` | PCF篮子包装存在，主表/成分替代标志/单位待核验。 |
| api-271 | ETF申购赎回成份股信息<br>`POST /fund/etf-constituent-stocks` | 基金 / ETF基金 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:114`<br>`ai-platform:services/fin_data/routes/tushare_extended_routes.py:122` | PCF篮子包装存在，主表/成分替代标志/单位待核验。 |
| api-272 | 场内基金溢价率<br>`POST /fund/etf-premium-rates` | 基金 / ETF基金 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_etf_routes.py:305`<br>`ifund:backend/app/open_data/router.py:128` | 交易价/NAV分离，溢价需同日同角色对齐。 |
| api-273 | 基金主要财务指标<br>`POST /fund/financial-indicators` | 基金 / 基金财务数据 | 待数据建设 / unpublished | `ifund:backend/app/open_data/router.py:149`<br>`ifund:backend/app/fund_detail/fetch/mapper.py:99` | 资料/资产比例不证明基金财报已采集。 |
| api-274 | 基金主要财务指标(季度）<br>`POST /fund/financial-indicators-q` | 基金 / 基金财务数据 | 待数据建设 / unpublished | `ifund:backend/app/open_data/router.py:149`<br>`ifund:backend/app/fund_detail/fetch/mapper.py:99` | 资料/资产比例不证明基金财报已采集。 |
| api-275 | 发债企业基本信息<br>`POST /chain/bond-issuers` | 产业链 / 基础信息 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_stock_routes.py:147`<br>`ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:245` | 上市公司/债报价不证明发债企业信用代码主表。 |
| api-276 | 证券基础信息(产业链）<br>`POST /chain/sec-basic-info` | 产业链 / 基础信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/core/instrument_api.py:371`<br>`ai-platform:services/fin_data/routes/tushare_stock_routes.py:147` | 基础证券/公司候选存在，产业链companyId未治理。 |
| api-277 | 行业信息(产业链）<br>`POST /chain/industry-info` | 产业链 / 基础信息 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_index_routes.py:85`<br>`ai-platform:services/fin_data/routes/tushare_index_routes.py:285` | SW树候选存在，产业链行业体系可能不同。 |
| api-278 | 供应链产品信息<br>`POST /chain/product-info` | 产业链 / 基础信息 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:545`<br>`ai-platform:services/fin_data/composite_routes/industry_dossier.py:260` | 主营文字不证明标准产品码/上下游关系图谱。 |
| api-279 | 产业链关系<br>`POST /chain/pro-relation` | 产业链 / 关系图谱 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:545`<br>`ai-platform:services/fin_data/composite_routes/industry_dossier.py:260` | 主营文字不证明标准产品码/上下游关系图谱。 |
| api-280 | 公司相关产业链图谱<br>`POST /chain/pro-ind-maps` | 产业链 / 关系图谱 | 待数据建设 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:545`<br>`ai-platform:services/fin_data/composite_routes/industry_dossier.py:260` | 主营文字不证明标准产品码/上下游关系图谱。 |
| api-281 | 公司的主营产品<br>`POST /chain/com-main-pro` | 产业链 / 经营分析 | 原文歧义 / unpublished | `ai-platform:services/fin_data/routes/tushare_fina_routes.py:545` | 主营候选存在，原文stockOde疑似拼写错误，产品码未对应。 |
| api-282 | 个股一致预期综合指标<br>`POST /consensus/stk-metric` | 一致预期 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/aspd_routes/ths.py:20`<br>`ai-platform:services/fin_data/factors/local_factors.py:443` | EPS/机构数候选不等于多科目/离散度/F12m全预测。 |
| api-283 | 一致预期分析师动能<br>`POST /consensus/stk-anlst-mom` | 一致预期 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/factors/local_factors.py:443`<br>`ai-platform:services/fin_data/aspd_routes/em.py:101` | 预期因子存在，多窗口动能/排名/评分法未证明相同。 |
| api-284 | 个股一致预期数据<br>`POST /consensus/stk-estimate` | 一致预期 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/aspd_routes/ths.py:20`<br>`ai-platform:services/fin_data/factors/local_factors.py:443` | EPS/机构数候选不等于多科目/离散度/F12m全预测。 |
| api-285 | 证券投资评级<br>`POST /consensus/stk_rating` | 一致预期 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/aspd_routes/em.py:101`<br>`ai-platform:services/fin_data/factors/local_factors.py:443` | 评级原料存在，综合系数/目标分布/情绪需聚合。 |
| api-286 | 期货分钟行情<br>`POST /futures/kline-minute` | 期货 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:133` | 分钟包装存在，权限/夜盘交易日/单位和本地存储未验证。 |
| api-287 | 上期所金属库存日报<br>`POST /futures/shfe-metal-d` | 期货 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/metals_futures.py:52`<br>`ai-platform:services/fin_data/routes/tushare_futopt_routes.py:197` | 本地金属仓库/仓单源存在，仓单非库存、单位范围不同。 |
| api-288 | 上期所金属库存周报<br>`POST /futures/shfe-metal-w` | 期货 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/composite_routes/metals_futures.py:52`<br>`ai-platform:services/fin_data/routes/tushare_futopt_routes.py:197` | 有日仓单/部分库存，周报不能将日数据求和。 |
| api-289 | LME金属库存<br>`POST /futures/lme-metal` | 期货 | 待数据建设 / unpublished | `ai-platform:services/fin_data/composite_routes/metals_futures.py:52` | 国内仓库不等于LME全球库存/注销仓单，未见专用链。 |
| api-290 | 可转债基础信息<br>`POST /convertibles/basic` | 债券 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:50` | CB主数据包装存在，非已治理本地全字段。 |
| api-291 | 债券基础信息<br>`POST /bonds/basic` | 债券 | 待数据建设 / unpublished | `ai-platform:services/fin_data/core/instrument_api.py:371`<br>`ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:245` | 证券主表/报价不能证明通用债券完整条款/兑付资料。 |
| api-292 | 债券票面利率历史<br>`POST /bonds/coupons` | 债券 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:153` | 仅证明CB票息子集，通用债券频率/浮息基准未证实。 |
| api-293 | 债券信用评级历史<br>`POST /bonds/ratings` | 债券 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_extended_routes.py:89` | cb_rating白名单为CB候选，不是全债评级历史证明。 |
| api-294 | 债券收益率曲线<br>`POST /bonds/yield-curve` | 债券 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/composite_routes/bond_market.py:1184`<br>`ai-platform:services/fin_data/composite_routes/bond_market.py:1289` | 本地曲线子集存在，curveCode和全部期限未核验。 |
| api-295 | 可转债发行预案<br>`POST /cb/plans` | 债券 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:70` | 实际发行候选不保证董事会到核准预案全过程。 |
| api-296 | 可转债日行情<br>`POST /cb/daily` | 债券 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:166` | 日线包装存在，固定本地源和量额单位待核验。 |
| api-297 | 可转债估值指标<br>`POST /cb/valuation` | 债券 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:50`<br>`ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:166` | 有条款/价格候选，YTM/久期/凸性需现金流和计息规则。 |
| api-298 | 债券久期估值<br>`POST /bonds/duration` | 债券 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:245`<br>`ai-platform:services/fin_data/routes/tushare_cbbond_routes.py:153` | 柜台报价和CB票息不是全债久期估值。 |
| api-299 | 现货每日行情<br>`POST /macro/spot-quotes` | 现货 | 需读视图或字段核验 / unpublished | `ai-platform:services/fin_data/routes/tushare_spot_fx_routes.py:44` | SGE子集候选明确，不支持任意商品spotCode。 |
| api-300 | 股票估值因子<br>`POST /stock/valuation-factors` | 因子库 / 股票 | 需计算或聚合 / unpublished | `ai-platform:services/fin_data/routes/open_data_routes.py:170`<br>`ai-platform:services/fin_data/routes/tushare_fina_routes.py:140` | 估值/财务有输入，EV/FCF/CAPE/前瞻PEG需其他输入和计算。 |

## 核查范围与复核

静态解析fin-data 88个带路由文件、454个路由装饰器，并核对动态TS白名单90个调用名；ifund解析15个带路由文件。清单见JSON `audit_inventory`。运营/交易/健康/管理接口不会仅因存在就成为开放数据合同。

复核：将300项的id/method/path/categoryPath与reference_catalog.json全等比较；验证每个证据路径存在且锚点定位；以当前registry重新核对published。生产覆盖、授权、新鲜度必须另做逐批验收记录。

离线一致性测试：`PYTHONPATH=services/fin_data_compat python -m pytest services/fin_data_compat/tests/test_source_readiness.py`。测试动态核对当前注册表及实际schema、300项参照身份、仓库内证据锚点和30项未发布优先队列；扩接口后须同步本盘点。ifund属于独立仓库，单独人工核验记录及源文件摘要保存在JSON `external_evidence_review`，CI不需要外部检出。

ifund严格源部署补丁见 [ifund-open-data.patch](../patches/ifund-open-data.patch)，应用补丁后仍需按部署说明做独立来源验收。
