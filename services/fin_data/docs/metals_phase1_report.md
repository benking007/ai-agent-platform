# 金银数据获取第一阶段实测报告

实测日：2026-09-11（北京时间）。范围仅获取探测、离线解析、计算样例和设计草案。
没有 commit/push、服务重启、生产写入、DDL、端点/因子修改；没有访问 services/myfund；没有安装依赖。
样例目录：`services/fin_data/docs/metals_phase1_samples/`。所有报价是此次实测返回值，不代表同步可成交价格。

## 1. Tushare 金银铜期货

初始化使用 `clients.tushare_client_pool.call`，凭据解析 `_read_env_token()` 优先
`services/fin_data/.env` 的 `TUSHARE_TOKEN`，然后环境变量；没有复制或输出凭据。
现有路由在 `routes/tushare_futopt_routes.py`，价差引用在 `composite_routes/gold_spread.py`。

| 调用 | 参数 | 结果 |
|---|---|---|
| fut_mapping | AG.SHF / CU.SHF / AU.SHF，20260901–20260910 | 各 8 行，可用；9/10 分别映射 AG2610/CU2610/AU2610.SHF |
| fut_daily | 同上 | 各 8 行，可用 |
| fut_holding | AG / AU，20260910，SHFE | 各 2 行，只是会员类别汇总 |
| fut_holding | AG2610 / AU2610，20260910，SHFE | 31 / 33 行，席位明细可用 |
| fut_wsr | AG / AU，20260901–20260910，SHFE | 32 / 8 行，可用 |

日线真实样例（close，成交量 vol 单位手；AU 元/克，AG 元/千克，CU 元/吨）：

| 日期 | 连续代码→实际主力 | close | vol |
|---|---|---:|---:|
| 20260910 | AG.SHF→AG2610.SHF | 16418 | 630856 |
| 20260909 | AG.SHF→AG2610.SHF | 16224 | 392013 |
| 20260910 | CU.SHF→CU2610.SHF | 112200 | 112125 |
| 20260910 | AU.SHF→AU2610.SHF | 957.18 | 274626 |
| 20260909 | AU.SHF→AU2610.SHF | 952.22 | 202896 |

持仓真实样例：按 `long_hld` 与 `short_hld` **分别排序**，不是上游行序排名。

| 排名 | AG2610 多头（手） | AG2610 空头（手） | AU2610 多头（手） | AU2610 空头（手） |
|---|---|---|---|---|
| 1 | 国泰君安 14848 | 国泰君安 17702 | 国泰君安 18842 | 国泰君安 8925 |
| 2 | 中信期货 12861 | 中信期货 14615 | 中信期货 12069 | 广发期货 2110 |
| 3 | 东证期货 10232 | 金瑞期货 6956 | 东证期货 7387 | 东证期货 1840 |
| 4 | 银河期货 7403 | 东证期货 6189 | 银河期货 7093 | 中信期货 1766 |
| 5 | 方正中期 6641 | 宏源期货 5584 | 平安期货 4947 | 华泰期货 1684 |

仓单真实样例：

| 日期 | 品种/仓库 | vol 千克 | vol_chg 千克 |
|---|---|---:|---:|
| 20260910 | AG 深圳威豹 | 232490 | 2906 |
| 20260910 | AG 中工美供应链 | 815027 | -1842 |
| 20260910 | AG 外运华东虹桥 | 212608 | -586 |
| 20260910 | AU 上期所指定交割金库 | 114843 | 0 |
| 20260909 | AU 上期所指定交割金库 | 114843 | -15 |

限制：本次没有无权限方向。主力代码实测为 `AG.SHF/CU.SHF/AU.SHF`；不能把带 L 的连续代码默认等同主力。
品种汇总、实际合约席位不能混加。席位 0 可能表示未进入相应榜单，不能据此判定会员实际零持仓。
仓单是注册仓单量，不等于交易所全部实物库存；`pre_vol` 本批为空。
官方单次上限 mapping/holding 2000、wsr 1000，后续回填要分日期窗口、防截断；本次均未到上限。
原始证据 `tushare.json` 保存全部调用参数、状态、行数、返回行。

官方文档：[mapping](https://tushare.pro/document/2?doc_id=189)、
[holding](https://tushare.pro/document/2?doc_id=139)、[wsr](https://tushare.pro/document/2?doc_id=140)。

## 2. 外部看板

来源：http://101.96.243.251/share/20260831054327-ab56e727dcee/
只请求一次，HTTP 200，383386 字节；页面标注更新时间 `2026-9-11 13:50:17`。
抓取时刻与 SHA256 在 `dashboard_fetch.json`。保存 HTML，全部调试/测试均离线。

实际页面包含内嵌 `window.CURVES` JSON 和 tooltip JavaScript（与“无 JS”背景略有变化），
没有执行脚本或探测隐藏接口。解析获得 4 条国内行情、4 条海外行情、4 条套利、两组各5行会员原文、
两张空库存表、两条研报、12 条历史曲线。

| 国内行情 | 主/次主力 | 价格 | 成交量（显示精度） | 十年分位 |
|---|---|---:|---:|---:|
| AU2610 | 主力 | 940.38 元/克 | 27.9万手 | 93.2% |
| AU2612 | 次主力 | 943.06 元/克 | 9.2万手 | 未单列 |
| AG2610 | 主力 | 15582 元/千克 | 50.5万手 | 94.2% |
| AG2702 | 次主力 | 15656 元/千克 | 19.5万手 | 未单列 |

海外：COMEX金 4385.67、伦敦金 4344.82、COMEX银 64.42、伦敦银 63.92（美元/盎司）；USD/CNY显示6.71。
套利：金 vs COMEX -7.44 / vs伦敦 +1.37 元/克；银 vs COMEX -418 / vs伦敦 -295 元/千克。
显示进口成本金947.82、银16000，按数值判断对应COMEX腿，而非同时适用于伦敦腿。

**原文可解析不代表经济字段正确**：

* 9/10 AU2610 国泰君安“多单91047 / 空单18842”；Tushare实际是成交量91047 / 多单18842 / 空单8925。
* 看板AU的第4会员“国信”配7093，而Tushare7093对应银河；存在跨榜单会员错配。AG同样有错位。
* 看板总量黄金“多759561 / 空323938”实际对应品种成交量 / 会员类别多仓。
* 金银库存均只有表头、0数据行，日期 `undefined`；解析为 `no_data + null`，不能写成0库存。
* 华泰两条标题均为《华泰期货贵金属日报20260911：美国PPI录的超预期数据 市场基本定价加息》；
  badge是“谨慎偏多”，正文策略黄金/白银均“中性”，输出 `view_conflict=true`。
* 看板将“内盘价−进口成本>0”解释为进口亏损，与公式方向相反；原文字段保留但不采纳方向标签。

字段分级：

* **当前结构稳定可解析**：合约/价格/展示成交量、主力或品种分位、海外价、套利数值、研报标题与正文、CURVES日期/值。
* **易变需容错**：CSS/表头变更、缺列、展示值四舍五入、无单报价时间、研报摘要/正文冲突、会员字段语义。
* **当前拿不到**：有效库存、可靠的看板空头前5及会员对应、次主力独立十年分位、未舍入成交量/汇率。

12条曲线中，国内10年序列各2600点；一年序列各260点；套利序列1200/1202点。
例如9/10国内金957.18、银16418，与Tushare一致；伦敦金4366.53、银64.384，与FXCM同日期值不同。
不能把这种差异直接解释成错误：报价源/收盘截点并不相同。

## 3. 银/金含税费进口成本

按用户指定看板场景参数计算，不将其扩展为通用税务结论。设 `S` 为美元/金衡盎司，`F` 为USD/CNY：

```
1 troy oz = 31.1034768 g
银外盘折算价(CNY/kg) = S * F * 1000 / 31.1034768
银进口成本 = 银外盘折算价 * 1.13 + 300
金外盘折算价(CNY/g) = S * F / 31.1034768
金进口成本 = 金外盘折算价 + 2
进口毛盈亏 = 内盘价 - 进口成本
盈亏率 = 进口毛盈亏 / 进口成本 * 100%
```

链路：`services/realtime_precious_metals.py` 从黄金价格网 `jin.js` 获取 hf_XAU/hf_XAG；
`gold_context._fetch_spot_pair` 调 realtime/precious-metals；`crawl_gold_pm.py` 写快照；
`backfill_gold_pm_metrics.py` 用Tushare `fx_daily` 的XAUUSD/XAGUSD `bid_close` 回填（本次未运行采集/回填）。
`gold_spread.py` 原有汇率为腾讯实时USDCNY优先、FXCM USDCNH fallback，且未包含本次银13%+300口径。

20260901–20260910 实测 `fx_daily`：XAGUSD.FXCM 10行、XAUUSD.FXCM 9行、
USDCNY.FXCM 0行、USDCNH.FXCM 9行。CNH未用于CNY样例。
只读查询 `cn_macro_monthly WHERE indicator='usdcny'` 得到腾讯晨间CNY序列，使用原始obs_date匹配。
Yahoo USDCNY=X history尝试返回YFRateLimitError，未采用。

银真实样例（国内Tushare AG.SHF close；外盘Tushare XAGUSD.FXCM bid_close；FX为库内腾讯USD/CNY）：

| 日期 | AG 元/千克 | XAG 美元/盎司 | USD/CNY | 含税费成本 元/千克 | 进口毛盈亏 元/千克 |
|---|---:|---:|---:|---:|---:|
| 2026-09-10 | 16418 | 63.346 | 6.7080 | 15737.67 | +680.33 |
| 2026-09-09 | 16224 | 63.408 | 6.7101 | 15757.62 | +466.38 |
| 2026-09-08 | 16125 | 67.085 | 6.7110 | 16656.19 | -531.19 |
| 2026-09-07 | 15990 | 65.570 | 6.7108 | 16286.34 | -296.34 |
| 2026-09-04 | 16250 | 66.023 | 6.7178 | 16413.57 | -163.57 |

黄金同源样例（元/克）：9/10成本933.8527、盈亏+23.3273；9/9 933.3009/+18.9191；
9/8 951.5435/+1.5765；9/7 941.7867/+8.9933；9/3 959.0048/-0.6248。
全部输入/ask成本敏感性也保存于 `import_spread.json`。

限制：这是**同名日期的异步报价演示**，不是收盘同步套利、更不能用于无前视回测。
FXCM是GMT日线，CNY是约08:46采样，国内是SHFE收盘；外盘购买实际应使用ask并补费用/融资/交割时差。
国内连续合约还需映射实际可交易月份。实际执行前须采同一时刻的全部腿。
现有快照9/9 xag63.550采于9/11 10:25:53；9/8 xag67.270采于9/10 11:14:17；
9/7 xag65.800采于9/9 12:14:16。快照主键优先GLD日期，可能把当天现价归到较早ETF日期，故本次不将其作日收盘。
实时只读接口样例9/11 13:55伦敦金4348.48、伦敦银64.05；腾讯13:56:43 USD/CNY6.7086，未混入历史。

## 4. 全球ETF与进出流量

现有来源/调度：`gold_market_extra.py` 的SPDR historical-archive XLSX→GLD历史/最新；
iShares产品页+legacy AJAX→SLV Tonnes in Trust；`crawl/crawl_gold_pm.py`→
`core/gold_pm_db.py` 的gold_etf_holdings_history与gold_pm_daily_snapshot。
代码默认工作日08:40采集、09:30巡检（未检查实时调度任务状态，未触发任务）。
`upsert_etf_holdings` 产品白名单只有GLD/SLV，GLD解析器写死US GLD Historical Archive sheet；扩展不能只改ticker。
`_fetch_slv()` 自带写库，故本次仅重用纯解析逻辑，没有调用它或gold-market-extra聚合端点。

TDSQL在显式 `START TRANSACTION READ ONLY` 中查询，结束rollback：
GLD5485行（2004-11-18—2026-09-10）；SLV15行（2026-08-20—2026-09-10）。

| 标的/范围 | 实测来源与状态 | 频率 | 实证历史深度/备注 |
|---|---|---|---|
| GLD | SPDR historical-archive?product=gld，可用 | 日 | 5485有效吨数行，2004-11-18—2026-09-10；含ounces/NAV/份额金量/交易价 |
| GLDM | 同接口product=gldm，可用 | 日 | 2063有效吨数行，2018-06-26—2026-09-10；需GLDM sheet |
| IAU | iShares产品239561 + BlackRock get-fund-document，可用 | 日 | 最新吨数1条；NAV/份额历史5443行，2005-01-21—2026-09-10；无同深度吨数 |
| SLV | iShares产品239855 + 同下载接口，可用 | 日 | 最新吨数1条；NAV/份额历史5132行，2006-04-21—2026-09-10；库内吨数仅15行 |
| SIVR | Aberdeen网页200无持仓；官方factsheet PDF200，部分可用 | 本次季度末事实表；官网称bar list日更 | 仅验证2026-06-30一条；未取得日历史/当前日bar list |
| PSLV | Sprott官方页web可读；本机httpx403，自动化受限 | 官网日快照 | web核对9/10一条；没有验证吨数历史，成立日期不是历史覆盖证明；closed-end trust |
| ZKB Gold/Swisscanto Gold | CH0139101593产品页200仅493字节空壳；尝试factsheet404 | 未实证 | 无可用数值、未验证历史；需发行人产品接口 |
| ZKB Silver/Swisscanto Silver | CH0183135976同样空壳、factsheet404 | 未实证 | 无可用数值、未验证历史；跨币种份额不能重复累加 |
| ETFS/WisdomTree Physical Silver PHAG/PHSP | 当前官方页本机403；未获自动化数据 | 未实证日序列 | ETC，需按ISIN/底层资产去重，不能和期货型Silver产品混淆 |
| WGC全球黄金ETF | 目录200；所链接Excel403 | 网站周/月、Excel月 | 官方称覆盖全球100多只实物黄金ETF；未下载成功，历史深度未验证；不覆盖银 |
| yfinance | GLD history实测YFRateLimitError | 设计用于证券行情 | 本机当前不可用；份额交易价格不等于吨数，也不能用成交量当基金进出 |

发行人真实样例：

| 日期 | 标的 | 吨数 | 辅助原始值 |
|---|---|---:|---|
| 2026-09-10 | GLD | 1050.28 | 较上一有效日-0.35吨 |
| 2026-09-10 | GLDM | 227.68 | 较上一有效日+1.22吨 |
| 2026-09-10 | IAU | 461.36 | 14833150.92 oz；789000000份；NAV/份82.064501美元 |
| 2026-09-10 | SLV | 15316.88 | 492449233.80 oz；545050000份；NAV/份59.360342美元 |
| 2026-06-30 | SIVR | 2089.913297（换算） | 官方67192272.778 oz；不是9月当前持仓 |

PSLV官方web样例9/10：207195299 oz（换算6444.494176吨）、608048775份、NAV/份21.69美元。
本机403证据与web核对结果分开保存在supplemental_evidence.json，不伪装为Python成功获取。

**SLV一致性问题**：本机库9/10为15339.36吨、日变化0；官网同日15316.88吨，差22.48吨。
纯解析实测：现有正则直接解析新版主页面为(None,None)，legacy AJAX则能返回15316.88/2026-09-10。
因此当前AJAX仍可取，但库内旧快照不能信任；导致旧值的具体原因未验证，本阶段未修复库/采集器。
新脚本对每个字段绑定其相邻as-of日期，避免取页面第一个日期。

流量定义与可算性：

```
physical_flow_proxy_usd = (tons_t - tons_previous) * 1e6/31.1034768 * metal_price_usd_oz_t
share_flow_proxy_usd = (shares_t - adjusted_shares_previous) * NAV_per_share_t
```

吨数变化包含费用卖金、结算、实物赎回等，属于实物需求估值代理，不等同官方净申购现金流。
份额历史要处理拆并股；PSLV封闭式结构、ETC及跨上市地需单独标记。缺前值/价格就null，不补0。

9/10实测代理：GLD -48620818.49美元、GLDM +169478281.60美元（XAU=4320.79）；
IAU +82064501.00美元（+100万份×82.064501）；SLV -47488273.60美元（-80万份×59.360342）。
这些也有异步报价/估值截点限制。
GLD/GLDM最近5有效日中，9/4的FXCM XAU缺行，只有4/5日可算吨数美元代理；该日保持null。
本次没有证明2004年以来全价格历史完整。SPDR档案有证券close/NAV，但不含可直接替代独立金价的LBMA历史价。
IAU/SLV的NAV+份额流量代理所需两列具备长期覆盖，完整回测还需拆股、修订、交易日连续性校验。
当前不能宣称“全球ETF每日资金进出已完整覆盖”。建议先接GLD/GLDM吨数、IAU/SLV份额，再补非美发行人和WGC月度校验。

来源：[SPDR GLDM](https://www.spdrgoldshares.com/usa/gldm/)、
[IAU](https://www.ishares.com/us/products/239561/iau-ishares-gold-trust-fund)、
[SLV](https://www.ishares.com/us/products/239855/ishares-silver-trust)、
[SIVR事实表](https://www.aberdeeninvestments.com/docs?editionId=7690ff0f-7aed-44f1-b573-3146cc0d5c1e)、
[PSLV](https://sprott.com/investment-strategies/exchange-listed-products/physical-bullion-funds/silver/)、
[Swisscanto](https://www.swisscanto.com/ch/en/private/swisscanto-funds/etfs/precious-metal-etfs.html)、
[WGC](https://www.gold.org/goldhub/data/gold-etfs-holdings-and-flows)。

## 脚本与复跑

全部在 `/root/workspace/ai-agent-platform/services/fin_data/scripts/`：

1. `probe_metals_tushare.py`：默认三金属日线/映射、金银品种汇总/实际主力席位/仓单；`--fx-only`只探测FX。
2. `parse_metals_dashboard.py`：默认必须指定离线HTML或显式URL；一次抓取、保存、解析，没有循环刷新。
3. `probe_metals_db.py`：复用现有生产配置；spot/etf两种SELECT审计，显式只读事务。
4. `calculate_metals_import_spread.py`：纯离线同日期计算，双边成本都留存。
5. `probe_global_metals_etf.py`：默认离线；`--fetch`仅下载缓存中缺少的文件；新日期应使用新缓存目录。
6. `test_metals_acquisition.py`：6个离线回归测试，使用冻结样例，不导入生产DB。

```bash
cd /root/workspace/ai-agent-platform/services/fin_data
.venv/bin/python scripts/probe_metals_tushare.py --start 20260901 --end 20260910 --output /tmp/metals/tushare.json
.venv/bin/python scripts/probe_metals_tushare.py --fx-only --start 20260901 --end 20260910 --output /tmp/metals/fx_probe.json
# 离线重放，不请求看板
.venv/bin/python scripts/parse_metals_dashboard.py --html docs/metals_phase1_samples/dashboard.html --output /tmp/metals/dashboard.json
# 如需新时点，一次请求（不要定时循环本命令）
# .venv/bin/python scripts/parse_metals_dashboard.py --url --save-html /tmp/metals/new_dashboard.html --output /tmp/metals/new_dashboard.json
# 仅DB审计需要现有生产EnvironmentFile，勿把凭据输出到终端
set -a
source /etc/fin-data-prod.env
set +a
.venv/bin/python scripts/probe_metals_db.py --scope spot --output /tmp/metals/db_spot.json
.venv/bin/python scripts/probe_metals_db.py --scope etf --output /tmp/metals/db_etf.json
.venv/bin/python scripts/calculate_metals_import_spread.py --input-dir /tmp/metals --output /tmp/metals/import_spread.json
.venv/bin/python scripts/probe_global_metals_etf.py --cache docs/metals_phase1_samples/etf_raw --fx docs/metals_phase1_samples/fx_probe.json --output /tmp/metals/global_etf.json
# 新采样：使用新目录；--yahoo可选、只探测GLD一次
# .venv/bin/python scripts/probe_global_metals_etf.py --fetch --cache /tmp/metals/new_etf_raw --output /tmp/metals/new_global_etf.json
.venv/bin/python scripts/test_metals_acquisition.py
```

现有依赖满足：httpx、BeautifulSoup、openpyxl、PyMuPDF、Tushare；yfinance仅可选探测。没有新增依赖。
验证：6个离线测试通过；新增Python文件Ruff check和format --check；运行脚本实际输出与保存样例核对。

## 表结构草案（不执行SQL）

所有表建议保留`source VARCHAR(64)`、`observed_at DATETIME(6)`、`quality_flags JSON`、
`raw_hash CHAR(64)`；行情交易日、来源as-of、采集时间分别记录。所有数字缺失为NULL。

| 候选表 | 主要字段与类型 | 关键约束/口径 |
|---|---|---|
| metal_futures_daily | trade_date DATE, ts_code VARCHAR(24), metal CHAR(2), open/high/low/close/settle DECIMAL(20,6), vol/oi BIGINT, price_unit VARCHAR(16) | PK(source,ts_code,trade_date)；未复权可成交价格 |
| metal_contract_mapping | trade_date DATE, continuous_code VARCHAR(24), contract_code VARCHAR(24), role VARCHAR(16) | PK(source,continuous_code,trade_date) |
| metal_member_position | trade_date DATE, contract_code VARCHAR(24), broker VARCHAR(128), vol/long_hld/short_hld/long_chg/short_chg BIGINT, long_rank/short_rank SMALLINT, aggregation_level VARCHAR(16) | 区分品种汇总/实际合约，单独排序，不混榜 |
| metal_warehouse_daily | trade_date DATE, metal CHAR(2), warehouse_id VARCHAR(64), warehouse_name VARCHAR(128), metric VARCHAR(32), quantity/change_qty DECIMAL(22,6), unit VARCHAR(16) | metric区分warehouse_receipts与physical_inventory，禁止重复加总 |
| metal_quote_snapshot | source_time DATETIME(6), metal CHAR(2), market VARCHAR(24), contract VARCHAR(24), role VARCHAR(16), last/bid/ask DECIMAL(20,6), volume DECIMAL(22,4), unit VARCHAR(16), percentile_10y DECIMAL(6,3), volume_is_rounded BOOLEAN | 每腿时间独立；次主力分位缺失NULL |
| metal_import_spread | valuation_date DATE, metal CHAR(2), benchmark VARCHAR(32), domestic_price/foreign_usd_oz/usdcny/cost/profit DECIMAL(22,8), vat_rate DECIMAL(6,4), fee DECIMAL(12,4), domestic_at/foreign_at/fx_at DATETIME(6), fx_pair VARCHAR(12), method VARCHAR(32) | 必须可追溯输入来源/单位/时间；CNY与CNH分开 |
| global_metal_etp | instrument_id BIGINT, fund_id VARCHAR(64), isin CHAR(12), ticker VARCHAR(24), exchange VARCHAR(24), structure VARCHAR(24), metal CHAR(2), share_class VARCHAR(64), aggregation_scope VARCHAR(24), currency CHAR(3) | fund级资产与份额级资产不可重复累计，多上市ticker映射同一fund |
| global_metal_etp_holdings | instrument_id BIGINT, as_of DATE, frequency VARCHAR(8), tons/ounces/shares DECIMAL(24,8), nav_usd DECIMAL(26,6), nav_per_share DECIMAL(20,8), metal_price_usd_oz DECIMAL(20,8), revision INT | PK(source,instrument_id,as_of,revision)；允许修订，原值保留 |
| global_metal_etp_flow | instrument_id BIGINT, as_of/previous_as_of DATE, method VARCHAR(32), delta_tons/delta_shares DECIMAL(24,8), flow_usd DECIMAL(26,6), split_factor DECIMAL(20,8), is_estimate BOOLEAN | 方法区分官方资金流/吨数估值/份额NAV代理；缺腿不出数 |
| metal_research | report_id VARCHAR(64), report_date DATE, provider VARCHAR(64), title TEXT, metal CHAR(2), badge_view VARCHAR(64), body_view VARCHAR(64), content TEXT, url TEXT, view_conflict BOOLEAN | 原文与解释分开；相同研报不重复累计 |
| metal_source_probe | run_id CHAR(36), source VARCHAR(64), api VARCHAR(64), params JSON, fetched_at DATETIME(6), status VARCHAR(32), http_status SMALLINT, row_count INT, first_date/last_date DATE, error TEXT, artifact_path TEXT, sha256 CHAR(64) | params不含凭据；记录无数据/无权限/网络错误/解析失败区别 |

下一阶段优先修正SLV日期/新鲜度和会员口径，再以发行人数据做全球覆盖；不应把此次看板错误字段落为规范数据。
