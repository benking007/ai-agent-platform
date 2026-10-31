# 数据源参考（global-market-data）

2026-08 实测。额度可能变动，使用前可用 `gmd.py sources` 检查状态。

## 数据源总览

| 源 | Key | 免费额度 | 覆盖 | 可靠性 |
|----|-----|---------|------|--------|
| yfinance（Yahoo 非官方） | 无 | 不限（约 6 req/min 反爬软限制） | 全球股票/ETF/指数/期货/外汇/加密，20+年日线 | 中——非官方，Yahoo 随时可能收紧反爬（2026 年 crumb/session 问题反复出现）；研究可用，生产勿用 |
| Twelve Data | 免费注册 | 800 credits/天，8 req/min | 全球 50+ 交易所、外汇、加密；100+ 技术指标；财务（真实key） | 高——官方 REST，免费版数据延迟约 15 分钟 |
| FMP（Financial Modeling Prep） | 免费注册 | 约 250 requests/天（2026 实测文档口径） | 美股三表（免费档一次最多 5 期）、概况、报价、EOD 日线 | 高——官方 API；**已取消 demo key** |
| SEC EDGAR | 无 | 官方公开，建议 ≤10 req/s | 全部美国上市公司文件与 XBRL 数据 | 高——美国政府官方 |
| FRED | 免费注册 | 120 req/min、无日上限 | 80 万+ 美国宏观序列 | 高——圣路易斯联储官方 |
| IMF WEO | 无 | SDMX 3.0 CSV | 各国 GDP/通胀/失业率/经常账户/债务 | 高——IMF 官方 |
| OECD EO | 无 | SDMX CSV | 各国 GDP/失业率/经常账户 | 高——OECD 官方 |
| Eurostat | 无 | JSON-stat | 欧元区/成员国 GDP、HICP、失业率 | 高——欧统局官方 |
| US Treasury | 无 | 官方 CSV | 日度国债收益率曲线 1M–30Y | 高——美国财政部官方 |
| Finnhub | 免费注册 | 60 次/分钟 | 个股新闻约 1 年、大盘新闻、推荐趋势、IPO、基本面指标、开盘/休市 | 中——官方 REST；K 线/目标价/标准化三表/分红长序列要付费 |
| Naver Finance | 无 | 建议 0.15–0.3 秒/请求 | 韩国 KOSPI/KOSDAQ 行情、估值、16 科目财报、指数、ETF；日K 自 1990 年 | 高——2026-10 中国大陆实测可用；须 Referer |

## 各源实测要点

### Naver Finance（naver_provider）— 韩股行情/财报
- **免 key**。必须带 `Referer: https://m.stock.naver.com/`；脚本已内置
- **代码识别**：6 位数字（如 `005930` 三星电子）、Yahoo 后缀 `005930.KS` / `.KQ`、`KOSPI` / `KOSDAQ` 指数
- **命令**：`bars` / `quote` / `overview` / `financials` / `kr-list`；auto 下韩股只走 Naver，不降级 Yahoo/Twelve
- **日K**：`api.stock.naver.com/chart/domestic/item/{code}/day`；指数同路径 `/index/KOSPI/day`；**仅日频**（周K/月K 实测为空）；历史深度实测 1990 至今
- **报价**：`/stock/{code}/basic`；**估值/规模**：`/stock/{code}/integration`（PER/PBR/市值/外资持股/52 周/预期 PER-EPS）
- **财报**：`/stock/{code}/finance/annual|quarter`；16 个韩文科目（营收/营业利润/净利润/ROE/EPS/PER 等）；**每列带 `is_consensus`**：`Y`=分析师一致预期，`N`=已公布实际值——输出字段 `is_consensus`，报告里预期必须标注
- **全市场清单**：`kr-list --market KOSPI|KOSDAQ --type stock|etf|etn|all`；`pageSize` 上限 100 须翻页；KOSPI 普通股约 942、KOSDAQ 约 1821
- **单位坑**：财报科目为 **억원**（亿韩元）；EPS/BPS/股利为 **원**；列表 `marketValue` 为억원、`accumulatedTradingValue` 为 **백만원**（差 100 倍）；优先用 `*Raw` 字段（基础 KRW）
- **官方备选（未封装，需自行申请 key）**：OpenDART（`opendart.fss.or.kr`，法定财报原文）、KRX Open API（`openapi.krx.co.kr`，官方行情）。`data.krx.co.kr` / `pykrx` 网页端 2026 实测已不可用

### yfinance（yf_provider）
- 日线 `history(period='max')` 可拿 20+ 年；分钟线仅最近 60 天
- `auto_adjust=False`：`close` 为原始价，`adj_close` 为复权价；K 线输出**最新在前**
- 财务三表来自 Yahoo 整理（原始来源 SEC XBRL）：`income_stmt / balance_sheet / cashflow`（年度）+ `quarterly_*`（季度），指标行为英文名，列为各期截止日
- **期权链** `Ticker.options`（到期日列表）+ `option_chain(expiry)`（calls/puts，字段：contractSymbol/strike/bid/ask/volume/openInterest/impliedVolatility/inTheMoney）
- **分红** `Ticker.dividends`、**拆股** `Ticker.splits`、**盈利日历** `Ticker.earnings_dates`（EPS Estimate/Reported EPS/Surprise(%)）、**机构持仓 TOP10** `Ticker.institutional_holders`（Holder/Shares/Value/pctHeld/pctChange）
- 新闻在 `Ticker.news`，标题在 `content.title`（2026 结构）
- 搜索 `yf.Search(query, max_results=N)` → `res.quotes`
- 期货符号带 `=F` 后缀：原油 `CL=F`、黄金 `GC=F`、白银 `SI=F`、铜 `HG=F`、天然气 `NG=F`、小麦 `ZW=F`；指数带 `^`：`^GSPC/^IXIC/^DJI/^VIX`；加密 `BTC-USD/ETH-USD`；美元指数 `DX-Y.NYB`

### Twelve Data（td_provider）
- **已实测用户免费 key（2026-08-27）**：行情 time_series/quote/price、100+ 技术指标、symbol_search、商品（GC/CL 等）、分钟线——免费档全部可用（各 1 credit）
- **汇率 ✅** `/exchange_rate?symbol=USD/CNY`（1 credit，无 status 字段，按 rate 判断）、**报价 ✅** `/quote`（成功体无 status，按 `close` 判断；52 周高低在 `fifty_two_week.high/low`）、**数据起始日 ✅** `/earliest_timestamp`
- **免费档不可用（实测 403/404）**：`/market_movers`（涨跌榜，需 Pro）、`/instruments`（404）、财务全套（income_statement/statistics 需 Pro、earnings/profile 需 Grow）
- 技术指标：GET /{indicator} 传 `symbol, interval, time_period, outputsize`；部分（MACD/BBANDS/STOCH/STOCHRSI/TRIX/PPO/T3/ULTOSC/MAMA）需 `series_type=close`；**不要传 type 参数**（会 401）
- 商品符号直接用 `GC/CL/HG` 等（TD 风格，无 =F）
- demo key 仅 AAPL 演示；免费版数据延迟约 15 分钟

### SEC EDGAR（sec_provider）
- **必须带 User-Agent**（含联系方式），否则 403；脚本已内置
- `company_tickers.json`：全量 ticker→CIK 映射（约 2MB，每次在线拉取）
- `submissions/CIK##########.json`：2026 改版后文件列表在 `filings.recent`（含 accessionNumber/form/filingDate/primaryDocument/reportDate），历史分页在 `filings.files`
- 文件 URL：`https://www.sec.gov/Archives/edgar/data/<cik>/<accession无横线>/<文件名>`；用 index.json 定位原始文件
- **Form 4（内部人）**：匹配 `4` 与 `4/A`。`primaryDocument` 可能是 XSL 渲染路径（下载返回 HTML），必须用 index.json 找根目录的 `.xml` 原始文件解析；交易代码 A=授予/获得、M=行权、S=卖出、P=买入、D=卖出（捐赠）、G=赠与；`acquired_disposed` A=买入 D=卖出
- **13F-HR（机构持仓）**：匹配最新一份 `13F-HR` 或 `13F-HR/A`。信息表 XML 文件名常为 `<数字>.xml` 或 `xxx_infotable.xml`，内容根元素 `<informationTable>`
- 常见机构 CIK：伯克希尔 1067983、贝莱德 1364742、先锋 1062172、桥水 1350694、摩根大通 19617
- 13F 按"机构"查询（CIK），不按股票；反向查"谁持有某股"需全量 13F（未封装）
- **companyfacts 关键科目**：`financials --source sec` 从 `data.sec.gov/api/xbrl/companyfacts` 抽收入/利润/资产负债/现金流几个字段，**不是**完整三表

### Finnhub
- 申请 https://finnhub.io/register，`config set finnhub_key`
- **免费档实测可用（2026-09-14，用户 key）**：
  - 个股新闻 ✅ `/company-news`（免费约 1 年；`news AAPL`）
  - 大盘新闻 ✅ `/news?category=general|forex|crypto|merger`（`news` 不带代码）
  - 分析师推荐 ✅ `/stock/recommendation`（`recommendations`，月度 strongBuy~strongSell）
  - IPO 日历 ✅ `/calendar/ipo`（`ipo`）
  - 概况+估值 ✅ `/stock/profile2` + `/stock/metric`（`overview` auto 末档；`--source finnhub` 可锁定。含 peTTM/pb；市值与股本 Finnhub 原单位为百万，已乘 1e6）
  - 开盘/休市 ✅ `/stock/market-status`、`/stock/market-holiday`（`market-status`）
  - 报价 `/quote`、盈利意外 4 季、内部人、申报三表、SEC 文件列表也可 200，skill **不封装**（已有 Twelve/FMP/SEC）
- **免费档 403（不要接）**：`/stock/candle`、目标价、评级变动、宏观日历、标准化三表、分红/拆股、新闻情绪、股东名单、汇率、ETF 持仓、指数成分、电话会纪要、ESG
- 公司新闻窗口脚本按 365 天拉；大盘新闻接口不带 from/to，一次约 100 条最新

### FMP（fmp_provider）
- **API 已迁移到 stable 路径**（2025-08-31 后旧 `/api/v3/` 停用，返回 403 "Legacy Endpoint"）：`https://financialmodelingprep.com/stable/<端点>?symbol=X&apikey=KEY`——**symbol 必须用 query 参数**（path 形式 `/stable/income-statement/AAPL` 会 404）
- **已实测用户免费 key（2026-08-27）**：
  - 三表 ✅：`/stable/income-statement`、`/stable/balance-sheet-statement`、`/stable/cash-flow-statement?symbol=X&period=annual|quarter`；**免费档 limit 最大 5**（超限报 "Premium Query Parameter"），即一次最多取 5 期（约 5 年）
  - 概况 ✅ `/stable/profile?symbol=X`（字段：companyName/marketCap/beta/price/volume 等，**免费档无 pe/pb 字段**）
- **盈利预测 ✅** `/stable/analyst-estimates?symbol=X&period=annual&limit=10`（免费档**仅年度**，返回 FY2022~FY2031 等 10 期营收/EBITDA/EBIT/净利润/EPS 的低-高-均值区间；`period=quarterly` 需付费档）——`gmd.py estimates` 命令
- **盈利日历 ✅** `/stable/earnings-calendar`（未来）与 `/stable/earnings?symbol=X`（历史实际 vs 预期）
- **分红 ✅** `/stable/dividends?symbol=X`；**拆股 ✅** `/stable/splits?symbol=X`（2026-09 实测免费档可用）
- **ETF 档案**：免费档 `etf/info` 402；用 `/stable/profile?symbol=SPY`（无费率/晨星）
- **商品**：`GCUSD`/`SIUSD`/`BTCUSD`/`ETHUSD` 日线免费档可用；`CLUSD`/`HGUSD`/联邦基金期货 402
- **高管 ✅** `/stable/key-executives?symbol=X`、**可比公司 ✅** `/stable/stock-peers?symbol=X`——`executives` / `peers` 命令
- **免费档不可用（实测 2026-08/09）**：`/stable/rating`、新闻（`news/stock` 等 402）、机构持仓（402）、`etf/info`（402）
- 报价 ✅ `/stable/quote?symbol=X`（字段：changePercentage 驼峰）
  - 日线 ✅ `/stable/historical-price-eod/full?symbol=X`（**返回 list**，字段无 adjClose，用 close 顶替；仅日线无分钟线）
- demo key 已失效（`Invalid API KEY`），必须真实注册 key：https://site.financialmodelingprep.com/developer/docs
- 免费档约 250 requests/天；路由：`financials` = FMP → SEC companyfacts → yfinance；`dividends`/`splits`/`earnings` 历史 = FMP → yfinance；可用 `--source` 强制

### DealCharts（dealcharts_provider）— 基金/ETF 持仓，免费无 key
- 数据来自 **SEC NPORT-P**（美国所有注册共同基金/ETF 的季度完整持仓披露，官方数据），DealCharts 解析为结构化 JSON，**无鉴权、无速率限制、CC-BY 4.0**（2026-08 实测）
- 搜索（**按基金名称/关键词，不是 ticker**）：`https://dealcharts.org/.netlify/functions/search?query=vanguard+total+stock`（VOO 这类 ticker 搜不到）
- 持仓：`https://dealcharts.org/llm/facts/fund/{fund-key}.json` → holdings 数组：issuer_name/title/**isin**（无 cusip 字段，博客示例过时）/value_usd/pct_val/units/asset_cat/inv_country；含 dates（reporting_period_end/filing_date）与 summary（total_positions/total_value_usd）
- 资产类别码：EC=普通股 EP=优先股 DBT=债券 STIV=短期投资 DE=衍生品
- 局限：季度披露、约 60 天滞后；不做实时；搜索质量依赖名称
- 命令：`holdings <名称>`、`fund_search <关键词>`

### 商品期货 vs 现货（commodity 命令）

`gmd.py commodity --list` 看已封装目录。`--kind auto|futures|spot|sge`；`auto` 用该品种默认腿（金银/加密=现货，其余=期货）。**同一 `--kind` 内才换源，期货不会降级成现货。**

| 品种 | 默认 | 期货 | 现货 |
|------|------|------|------|
| WTI | 期货 | Yahoo `CL=F` | FRED `DCOILWTICO`（EIA Cushing） |
| Brent | 期货 | Yahoo `BZ=F` → FMP `BZUSD` | FRED `DCOILBRENTEU`（不要用 BZUSD 顶 EIA 现货） |
| 天然气 | 期货 | Yahoo `NG=F` | FRED `DHHNGSP`（亨利港） |
| 取暖油 | 期货 | Yahoo `HO=F` | FRED `DHOILNYH` |
| 汽油 | 期货 | Yahoo `RB=F`（RBOB） | FRED `DGASUSGULF`（美湾常规汽油，不是 RBOB） |
| 黄金 | 现货 | 新浪 `GC`（COMEX 日K） | Twelve `XAU/USD` → FMP `GCUSD` → Yahoo `XAUUSD=X`。另有 `--kind sge` 上金所 Au99.99（元/克）。LBMA 定盘 FRED 已下架 |
| 白银 | 现货 | 新浪 `SI`（COMEX 日K） | Yahoo `XAGUSD=X` → FMP `SIUSD`。Twelve `XAG/USD` 404 |
| 铂 / 钯 | 期货 | Yahoo `PL=F` / `PA=F` | Yahoo `XPTUSD=X` / `XPDUSD=X` |
| 铜 | 期货 | Yahoo `HG=F`（COMEX，不是 LME） | 无日度源 |
| 铝 | 期货 | Yahoo `ALI=F`（CME，不是 LME） | 无日度源 |
| 小麦/玉米/大豆/豆油/豆粕 | 期货 | CBOT/KCBT `ZW=F` `KE=F` `ZC=F` `ZS=F` `ZL=F` `ZM=F` | 无日度源；USDA 现货报告走 global-commodity-data |
| 棉/糖/咖啡/可可 | 期货 | ICE `CT=F` `SB=F` `KC=F` `CC=F` | 无日度源 |
| 活牛/瘦肉猪 | 期货 | CME `LE=F` `HE=F` | 无日度源 |
| BTC / ETH | 现货 | 未封装 | Twelve → FMP → Yahoo |

未封装（不要顶替）：LME 铝镍锌锡铅日度价、JKM LNG、铁矿石、动力煤、国内商品期货（上金所黄金除外）。FMP 免费档 `CLUSD`/`HGUSD`/`NGUSD` 402。Twelve 商品期货符号需付费档，不写进期货链。黄金/白银期货**只走新浪**，不要 `bars GC=F`。

`bars gold` / `quote GC=F` 会报错并指向 `commodity`。现货黄金用 `commodity gold --kind spot`。

### FRED（fred_provider）
- 无 key 时 macro / 指数 bars 直接报错并给出注册指引（不静默）
- **指数与行情日收盘**（`bars`/`quote` auto 命中后只走 FRED，不降级 Yahoo）：
  - 指数：`SP500`（授权约 10 年）、`NASDAQCOM`、`NASDAQ100`、`DJIA`（约 10 年）、`DJTA`、`NIKKEI225`
  - 波动率：`VIXCLS`、`VXNCLS`
  - 美元：`DTWEXBGS` 广义美元（**不是** ICE DXY）、`DTWEXEMEGS` 新兴市场美元
  - 即期汇率：`DEXUSEU`（EUR）、`DEXUSUK`（GBP）、`DEXUSAL`（AUD）、`DEXCHUS`（CNY）、`DEXJPUS`（JPY）、`DEXCAUS`（CAD）、`DEXMXUS`、`DEXKOUS`、`DEXINUS`、`DEXSZUS`
  - 能源现货：`DCOILWTICO` / `DCOILBRENTEU` / `DHHNGSP` / `DHOILNYH` / `DGASUSGULF`（与 `commodity --kind spot` 同一序列）
  - 字段只有日收盘；`open/high/low/volume` 为 null。FRED 无 Russell 2000、无 ICE DXY、无 LBMA 黄金定盘（已下架）
- 常用宏观序列别名：GDP/CPIAUCSL(CPI)/CPILFESL(core_cpi)/UNRATE/FEDFUNDS/DGS10(10年美债)/DFII10(10年TIPS)/T10YIE(10年盈亏平衡通胀)/T10Y2Y(期限利差)/M2SL/PAYEMS(非农)/DCOILWTICO(原油现货)/DTWEXBGS(广义美元)/NAPM(pmi/ism)/UMCSENT(umich)/PCEPI(pce)/PCEPILFE(core_pce)/ICSA(claims)/DFEDTARU(target)
- `--units pch/chg/pc1` 可换算为环比/同比/年化
- `macro --source imf`：IMF WEO（`gdp`=`NGDP_RPCH`，`inflation`=`PCPIPCH`，`unrate`=`LUR`），`--country USA`
- `macro --source oecd`：OECD Economic Outlook（`gdp`=`GDPV_ANNPCT`，`unrate`=`UNR`）
- `macro --source eurostat`：欧统局（`gdp`/`hicp`/`unrate`），`--geo EA`
- `consensus`：Yahoo 分析师一致预期/修订/目标价，不是 FactSet
- `fedwatch`：yfinance `ZQ=F`，隐含利率 = 100 − 价格，不是 CME 付费 FedWatch
- 完整美债曲线仍用 `yields`（美国财政部），不要用 FRED `DGS10` 顶替

### US Treasury（treasury_provider）
- 无 key。`gmd.py yields` 拉 `home.treasury.gov` 日度收益率曲线 CSV（1M–30Y）
- 字段：`m1`/`m2`/`m3`/`m6`/`y1`/`y2`/`y5`/`y10`/`y30` 等，另算 `t10y2y` = 10Y − 2Y
- `--year` 指定日历年；`--limit` 最近 N 个交易日，最新在前
- 这是财政部原厂，不是 FRED `DGS10`/`T10Y2Y`。`macro DGS10` 仍走 FRED，两条命令不要混用

## 路由与故障转移规则

- 每个功能按表内顺序尝试 provider，异常/空数据自动切换；全部失败则合并报错
- **指数/VIX/即期汇率/EIA 能源现货日收盘**在 auto 下只走 FRED
- **个股/ETF/商品现货** auto 顺序：Twelve Data → FMP → yfinance（Yahoo **不放首选**）。商品现货若有 FRED 则 FRED 最先
- **黄金/白银 COMEX 期货**只走新浪日K，不切换 Yahoo
- 期权链、机构 TOP10、`fedwatch`、Yahoo `consensus` 仍只有 yfinance
- 每次查询输出后，stderr 打印 `✔ 本次数据来源: <源名>`；JSON 的 `meta.source` 同步标注；csv/excel 有 stderr 提示
- `--source` 可强制锁定某源；该命令不支持的源会报错，不会改走别的源
- K 线（Twelve Data / FMP / yfinance / 新浪 / 上金所）输出均为**最新在前**；FRED 日收盘同样最新在前

## 输出格式

- json（默认）：`{"meta": {"query":..., "source":...}, "data": [row...]}`，stdout；来源在 stderr 与 meta 双标注
- csv：utf-8-sig（Excel 直接打开不乱码）；excel：需 pandas+openpyxl
- 数值统一转 float，无数据为 null；yfinance NaN 已转 null

## 已知限制

- auto 下 Yahoo/yfinance 放最后。个股先 Twelve Data / FMP；指数走 FRED。Yahoo 429 不应再挡主路径
- Stooq（2026-08 实测）被 JavaScript 验证墙拦截，未接入
- 国内商品期货（沪金/沪铜/螺纹）未封装——上金所黄金用 `commodity gold --kind sge`；其余可用通达信连接器（tdx-connector）
- 免费源无 SLA；批量/生产需求建议换付费源或本地缓存
