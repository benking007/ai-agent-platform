# 市场产品、镜像采集与方法边界

本模块使用 `compat/market_products.py` 的固定绑定、`fin_data/routes/open_market_product_routes.py` 的内部只读查询，以及 `core/open_market_products.py` 的原生数据和计算。接口目录的标题、分组、路径、方法来自300项原文；实际schema只声明已经落地的字段。`partial` 表示具备可核对原生来源/计算，不表示所有证券、全部历史窗口或原文全部列都已回填。

## 运行边界

- HTTP查询只读本地，不初始化表、不调用Tushare、不自动回填、不在事件循环上扫描全市场。
- A股/HK价格优先既有canonical及mirror一致性读。独立官方完整采集快照可以补齐未覆盖窗口。A股成交量为手、金额千元；HK为股、港币元。指数历史量手、金额千元，按实际公开合同转股/元。
- 只有完整翻页成功后才原子发布快照。无快照、缺因子、重复事实、错误身份、错误页长等都不能冒充成功空结果。真实完整请求返回0条事件，与未采集明确区分。
- 每快照记录provider/API、单位、范围、记录数和采集时间；原始数据与明示的方法版本一起留存。覆盖是一次成功的供应商查询窗口，不是历史时点可得性（PIT）证明。快照16MB上限；不能通过截断绕过。
- A/HK前复权使用用户查询末日最后实际交易日的因子为同一锚。HK原生因子是 `cum_adjfactor`，不能误读成A股字段。热身前历史缺因子时只能缩短热身；请求窗口内缺因子直接未ready，不向前填充。
- A股管理层只在职位原文严格等于董事长/总经理/总裁时输出核心管理层，不猜副职、代理、候选和变更原因。
- 普通指数只接受治理master及现有明确8个宽基角色；SW指数由 `index_classify` 的行业编码与指数编码桥接，不按名称拼关系。普通 `index_weight` 月度权重不是成员实际加入/退出日期，api157当前只发布SW2021的明确 `in_date/out_date`。
- 当前行业成员有效日期不是当时已知的版本。行业估值按有效期全体成分，PE_TTM/PB/PS_TTM正值算术均值；换手按流通股本加权，缺任一有效成员指标不能假装完整。

## 明确单位与不映射项

资金流api019保留万元；大宗api100量万股、金额万元（原字段 `marginShortBalance` 实为成交金额）；质押api116保留万股。不能套用一个通用乘10000规则。

HK财报171–173按官方文档[389](https://tushare.pro/document/2?doc_id=389)、[390](https://tushare.pro/document/2?doc_id=390)、[391](https://tushare.pro/document/2?doc_id=391)的“人民币元”长表逐中文科目映射，不使用股票交易币种HKD替代。按报告期筛选，不猜公告日、报告类别、季度累计期间；重复科目版本须先核验。`营运收入`和`营业额`分别保留；未明确的现金净额与汇率影响不混淆。

HK179/180来自 `hk_daily_adj`：换手率百分数、总/流通股本股、总/流通市值港币元。实数检查00700收盘430.4元 × 总股数9092644829 = 总市值3913474334401.6；成交56903938股 ÷ 总股数 ×100 =0.6258%，与来源四舍五入0.63%一致。期间换手率用5/21/63/126实际交易日累计，非均值或复合收益。

指数实时接口147的供应商成交量单位未明确，当前不开放 `dealStockAmount`，不猜一个100倍换算。api300股息率原文样例百分数与实际供应商分数存在歧义，暂只开放PE静态/TTM、PS静态/TTM和PB。上市状态事件、股本变更法律生效日、预测估值、解套分数等不从日线或当前名称推断。

014只发布真实dividend除权日的税前现金/送股/转增字段；单次因子和配股尚无可靠口径，保持缺省。138/139/140复用严格财务内核SW有效成员与已公告canonical数据，只在全体成员同年年报完整时计算等权均值；年报累计等于TTM，中报累计不会冒充TTM。任何字段缺一位成员就不发布该字段；若无可发布指标返回未ready。

## 固定镜像任务

显式迁移见 `services/fin_data/migrations/20261105_open_market_products.sql`，或由操作员运行 `--init`。不随HTTP启动执行。

```sh
PYTHONPATH=services/fin_data python services/fin_data/crawl/crawl_open_market_products.py \
  --sqlite /tmp/open-market-acceptance.db --init \
  --config services/fin_data/config/open-market/sample.json \
  --token-file /operator/credential.txt --max-calls 30 \
  --report /tmp/open-market-report.json
```

JSON任务仅允许固定数据集、证券角色和完整日期窗口。示例配置是2026-11-05实测范围，生产须按所需实际日期生成任务。凭证只在进程内存与官方HTTPS请求体中使用，报告只含任务、状态、调用数、快照ID，不含Key。默认复用已完成的覆盖窗口；`--force` 重新采集。异常、重复整页、超出调用/记录/大小上限都会失败且不发布半截窗口。退出码非0表示存在失败任务。

既有日线镜像复用：操作员在正常配置数据库完成既有mirror迁移后，加入 `--sync-mirrors`，会调用原来的mirror/canonical worker；A股canonical失败或未完整映射不发布新快照。隔离 `--sqlite` 明确禁止 `--sync-mirrors/--init-mirrors`，避免本地验收误写配置中的远程数据库。collector不替HTTP做read-through。

全市场先采 `closing-market.json` 的官方daily和stk_limit完整分页；再运行离线筛选：

```sh
PYTHONPATH=services/fin_data python services/fin_data/crawl/crawl_open_market_products.py \
  --build-screenings 2026-11-05
```

离线筛选从完整实际成交股票集合逐只验证价格及因子，任何源失败不发布；热身不足的周期明确不具备筛选资格。实际生产仍需操作员完成所需全市场历史日线/因子回填。本轮没有在远程数据库执行迁移或回填。

## 透明计算版本

### daily-technical-v1

MA=3/5/6/10/12/20/24/30/50/60/120/250实际交易日算术均值。EMA以首N日SMA种子递归，MACD12/26/9且柱=2×(DIF-DEA)。ATR/DMI采用Wilder14；RSI5/6/14；BOLL20日均值±2倍总体标准差；KDJ9日、初始50、1/3平滑。BBI=MA3/6/12/24平均，BBI-BOLL11±3σ；ENV10±6%；DMA10-50/AMA10；MTM12；TRIX三层EMA12及9日均值。全部只用当前及历史输入；热身不足省略值，不填0。OBV/PVT基准为热身起点0，不能冒充供应商全历史累积值。其他量价指标周期在 `open_market_technical.py` 固定函数中定义。

### platform-factor-v1（085）

- `closePriceReturn = adjusted_close / previous_adjusted_close - 1`，小数。
- `closePosition = (2C-H-L)/(H-L)`；同高低时缺值。
- `volumeOpenPriceCorr`为近20个实际交易日成交量与同锚复权开盘价的Pearson相关；零方差不输出。
- 原厂横截面排名、中性化及迭代公式未公开的字段不声称复刻。

### platform-daily-screen-v1（086–088）

短/中/长周期均线分别为5/10/20、10/20/60、20/60/120。所有突破边界只取本日前N日，不把本日或未来放入“前高/箱体”。

趋势信号：1短中长均线多头；2收盘上穿中期均线；3收盘突破前N日最高；4日内触及中线1%且收盘守住、非阴线；5相邻N日窗口最高与最低同时提高；6短线向上穿中线。评分=命中条件数/6×100，明确是平台公式，不是原厂专有评分。

价格形态仅支持5向上、6向下突破此前20/60/120日箱体、状态2已确认。双底/头肩/形成中等不接受筛选，不返回伪造结果。

量价信号：1成交量≥前N日均量2倍且突破箱顶；2≤0.7倍并回踩守住中线；3≥2倍但涨跌绝对值<1%；4≥1.5倍且跌破箱底。反馈按日涨幅阈值±0.5%、±3%；评分为50+25×(正向1/2命中数−负向3/4命中数)，限制0–100。量股、额元、均量四舍五入为股；不支持未经定义的换手异常5。

资金筛选089：大/超大净额为原始买卖差；主力=大+超大，中小=中+小，金额万元。总净额直接保留来源 `net_mf_amount`，不能把分组和冒充该口径。金额上下限约束主力绝对净额。没有独立价格完整性证明前不支持401–404价量联合筛选。

090原文的数字信号码与字段对照缺失（正文 `$36`），本期只接受空 `signalCodes` 和明确 `stockCodes`，返回已实现指标及MA5/20/60排列、MA5/20、MACD DIF/DEA、KDJ K/D交叉。不猜原文606/801等数字含义。

### 行业实时关联129与轮动141

129先取明确有效期成员，再按固定证券清单分批采RT，必须全体成员覆盖且逐只验证时间；行业汇总以完整集合计算，分页切分成分股，不把行业元数据当普通行分页。通过42只银行成员真实数据回放，第2页10条，9涨/32跌/1平。rt_k的trade_time是非默认字段，collector显式请求，不能用采集时间替代报价时间。盘前按已验证交易日历使用上一实际交易日。

141为platform-industry-rotation-v1透明平台方法：完整当日A股上涨数/交易数×100为温度；近20交易日Pearson(行业High,Low)×20交易日收益为相关×动量。不是供应商未公开因子。显式日期，最多31自然日，缺全市场或行业热身未ready。真实银行2026-11-05温度87.3990，相关×动量0.0087725。

## 验证记录

105高管持股变动只开放官方`stk_holdertrade`中`holder_type=G`、`cur_stage=实施`且`begin_date=close_date`的单日实际变动。`changeDate`使用真实执行日；公告晚于执行日时仍按执行日筛选，不把区间末日当单日。`sharesChange`为股、增持正/减持负，`avgPrice`为人民币元。职务、亲属关系、变动前持股和原因未经源证明的列不返回。采集完整G历史并独立缓存，查询不联网；当前已知披露事实不是公告时点PIT。

实数603267.SH郑红于2026-11-03增持287000股，11-04公告，成交均价34.8327元。同日流通股本23108.0892万股，287000/(23108.0892×10000)×100=0.1241989%，与官方0.1242%相符，排除将股数再乘10000。完整证据见`market-executive-verification-20261106.json`。

- `market-provider-verification-20261105.json`：12次官方小样本，确认价格/因子/单位/行业角色。
- `market-local-collection-20261105.json`：9次官方完整窗口请求，仅写隔离SQLite。
- `market-local-query-verification-20261105.json`：11项实际镜像查询通过，包括A/HK复权技术指标、指数和HK单位验算。
- `market-global-collection-20261105.json`：12次分页收集一交易日全市场daily和限价。
- `market-deep-verification-20261105.json`：只读复制5999只治理主档与36天日历后，全市场分布、86只涨停、三因子、技术信号、HK三表实际查询通过。
- `market-hk-event-collection-20261105.json`：HK三表、增发成功；`margin_target`本次上游拒绝，标为source_pending。不能用 `margin_secs`“当日出现”捏造融资/融券类别或实际纳入日。

以上记录区分“具原生实现”“实际样本验证”“全市场全历史回填完成”。本轮仅进行了有界远程只读查询和隔离本地写入，未对远程数据库执行任何DDL/写入/回填。

- `market-actual-http-verification-20261106.json`：真实官方镜像经真实源router→gateway模型与计费链路7项HTTP通过，含105真实单日高管变动（实时域使用明确历史回放时钟、隔离测试会话）。
- `market-industry-rt-verification-20261106.json`、`market-rotation-verification-20261106.json`：42只银行成员完整实数分页与透明轮动计算。

指数估值150/151经2026-11-06官方doc128与000300.SH实数再次核验：index_dailybasic.total_mv是人民币元，保持原值；只有股票daily_basic.total_mv才是万元。两条来源同名列不得共用转换倍率。
