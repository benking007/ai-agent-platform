# ADR 0005：港股 ETF 与美股 ETF 列表来源

- 状态：提议（调研，2026-10-01）。没有采集代码，没有迁移，没有调度变更
- 范围：下一轮产品主数据可以读哪些列表。对照现有 `hk_etf_basic` / `us_basic` 路径
- 不做：连生产库、调用 Tushare、改 `core_instruments`、启用 `event_*`、按名称或代码段猜测类型

本文件记录 2026-10-01 的公开文档和公开文件抽样。行数会变，列名和令牌规则以当时文件为准。

## 当前写入路径

权威表仍是 `core_instruments`。股票、ETF、指数分任务写，任何路径都不 `DELETE`。

| 任务 | 命令 / 定义 | 调度 | 写什么 |
| --- | --- | --- | --- |
| A 股股票 | `crawl/crawl_a_stock_basic.py`，`BUILTIN_CRON_TASKS['a_stock_basic']` | 工作日 16:10，`enabled=1`，不带 `--backfill` | `a_stock_basic` → 沪深京股票。core-only 不降级 |
| A 股 ETF | `crawl/crawl_etf.py`，`cron_tasks.etf_daily`；定义 `event_etf` 仍是 `enabled=0` | 工作日 16:35 | `etf_basic` / `etf_daily`，再 `plan_a_etf_master` upsert 沪深京 ETF。缺席 ETF 不降级 |
| 港股股票 | `crawl/crawl_hk_basic.py`，`cron_tasks.hk_basic` | 每天 16:20，`enabled=1`，不带 `--backfill` | `hk_basic` → `market=HK` 股票。指数、`instrument_type=etf`、`asset_type=ETF/LOF` 不更新 |
| 港股 ETF / 指数 | `crawl/crawl_hk_etf_index.py --backfill`，`event_hk_etf_index` | seed 为工作日 16:45，`registered + enabled=0`，不在 `BUILTIN_CRON_TASKS` | `hk_etf_basic` / `hk_index_basic`。没有显式类型令牌时 ETF 可以是 0 行 |
| 美股主数据 | `crawl/crawl_us_basic.py --backfill`，`event_us_basic` | seed 为周二至周六 06:00，`enabled=0`，不在内置 cron | `us_basic` → `market=US`。venue 另附，见下 |

港股 ETF 的类型门闩在 `core.hk_product_master.explicit_product_kind`。只认 `classify` / `fund_type` / `etf_type` / `product_type` / `sec_type` / `market` 的整值 `ETF` / `ETN` / `ETP` / `HKETF`。`主板`、名称里的「ETF」「恒生」都忽略。合格代码是 5 位数字，符号 `02800.HK`。`exchange=HKEX` 来自这条港交所列表本身（`exchange_source=hk_basic_endpoint`），不是第二个 venue。对账要同时满足：拉全、见过显式类型、合格行 ≥ 30，并且只降级缺席的港股 ETF，不动股票。指数另外要求 `index_basic` 探测完整且 ≥ 8 行；`index_global` 文档种子只有 HSI / HKTECH / HKAH，过不了这道线，保持 `index + unclassified`。

美股粗类只看 `us_basic.classify`（`classify_us_upstream`）。文档枚举是 ADR / GDR / EQ / PF，样例还有 EQT。`ETF` 不在枚举里。`overlay_us_venues` 只给已经出现在 `us_basic` 里、且自身没有交易所的行补 venue，不凭日线插入新代码。纯数字代码不进权威集，已有的标 `quarantine`。OTC 可以入库，不升 `active`。缺 venue 保持 `unclassified`，不改成 NASDAQ。

PR #42 之后，venue 仍只把 `us_daily_adj` 的入参限制在 `NAS` / `NYS` / `OTC`。另外一趟只给 `trade_date`、不传 `exchange` 的分页读取输出列。`ARC` 收成已有规范码 `NYSEARCA`。AMEX / BATS / IEX 没有文档短码，只有输出列命中既有别名才写。认不出的短码进 `unmapped_exchanges`。这一趟没翻到短页时 `venue.status=incomplete`，已经分到的代码照写。它补的是交易所，不是 `instrument_type=etf`。

`us_adjfactor`（doc 402）的样例里也有 `ARC`，但复权计划已经写明：单日大约 2.6 万行，高于 1.5 万行上限，且没有可靠分页，所以按标的拉；`exchange` 只做校验，不落库。不要把这个接口再做成列表。

## Tushare 覆盖

下列积分和枚举来自公开文档，本轮没有用 token 复打。

| 接口 | 文档 | 身份字段 | 类型 | 交易所 | 列表状态 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| `hk_basic` | 191 | `ts_code`、中英文名、ISIN、货币、上市/退市日 | 无。`market` 是主板/创业板 | 端点本身是港交所列表 | 入参 `list_status` L/D/P，默认只有 L。至少 2000 积分，一次可取全部在交易列表 | 股票主数据。扩展列被拒时任务已退回文档列。不能当 ETF 列表 |
| `etf_basic` | 385 | `.SH` / `.SZ`、简称、跟踪指数、上市/退市日 | 接口本身就是境内 ETF；`etf_type` 是境内/QDII | 入参只有 SH / SZ | L/D/P。8000 积分，单次最多 5000（文档称当时总数未超过 2000） | 只服务 A 股 `etf_basic`。不扩展到港股或美股 |
| `fund_basic` | 19 | 基金代码、简称 | 投资类型 / 基金类型 | `market` 只有 E 场内 / O 场外，默认 E | D/I/L。2000 积分，单次最多 15000 | 境内公募。本任务不读 |
| `index_basic` | 94 | 指数代码、名称、发布商 | 指数 | 文档市场是 MSCI / CSI / SSE / SZSE / CICC / SW / OTH | 无上市状态 | 已有 HK/HKEX/HI 探测。整页 A 股记 `filter_ignored` |
| `index_global` | 211 | 行情代码 | 不是列表 | 无 | 无 | 只做三只文档种子，不调用行情 |
| `us_basic` | 252 | 裸代码、中英文名、上市/退市日 | ADR/GDR/EQ/PF，样例 EQT。无 ETF | 输出没有 `exchange` | 入参 `list_stauts` 是错拼，任务不用它过滤。120 积分试用，5000 积分正式。单次最多 6000，`offset`/`limit` 分页 | 美股身份底稿。分不出 ETF |
| `us_daily_adj` | 338 | 当日有行的 `ts_code` | 无 | 入参 NAS/NYS/OTC。输出列 `exchange`；样例把参数写成 `exhange`。单次最多 8000，可分页。120 积分试用 | 无 L/D/P | PR #42 已用来补 venue，含输出列里的 `ARC`。不是产品类型，也不插入 `us_basic` 没有的代码 |
| `us_adjfactor` | 402 | 当日有因子的代码 | 无 | 输出有 `exchange`，样例含 ARC。无交易所入参。单次最多 15000，文档没有分页 | 无 | 维持按标的补因子。不当列表 |

仓库里其余已接入源也不是这两份列表：

- Yahoo 行情只在单标的 meta 里解析 `quoteType` / `instrumentType`（`clients/yahoo_finance_client.py`、`clients/web_quote_yf.py`）。没有全市场筛选。
- Futu OpenD 是配置好的港股 watchlist 只读快照（`docs/futu-hk-realtime.md`）。不是证券主列表，也不能拿去再分发。
- 东财、iFund 走的是 A 股机构买卖和境内基金，不提供港股/美股 ETF 名册。

因此：Tushare 能维持 A 股 ETF 和港股/美股股票身份；港股 ETF 类型、美股 ETF 类型都还没有可用的 Tushare 列表。

## 公开文件抽样（2026-10-01）

没有写入数据库。文件只落在本机临时目录，不进仓库。

### 港交所 List of Securities

`https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx`

抽样时 `Last-Modified` 为 2026-09-30 14:06:04 GMT，表头写 “Updated as at 02/10/2026”（港股 10 月 1 日休市）。工作表 `ListOfSecurities`，第 3 行是表头，数据 17214 行。

表头：Stock Code、Name of Securities、Category、Sub-Category、Board Lot、ISIN、Expiry Date、Subject to Stamp Duty、Shortsell Eligible、CAS Eligible、VCM Eligible、Admitted to CCASS、Debt Securities Board Lot (Nominal)、Debt Securities Investor Type、POS Eligible、Spread Table、Trading Currency、RMB Counter。

| Category | 行数 | Sub-Category 中和 ETF 有关的 |
| --- | ---: | --- |
| Derivative Warrants | 6685 | — |
| Callable Bull/Bear Contracts | 5921 | — |
| Equity | 2820 | Equity Securities (Main Board) 2481、GEM 310，另有投资公司等 |
| Debt Securities | 1319 | — |
| Exchange Traded Products | 452 | Exchange Traded Funds 423、Leveraged and Inverse 29 |
| Real Estate Investment Trusts | 11 | — |

`02800` 的三列是 `TRACKER FUND` / `Exchange Traded Products` / `Exchange Traded Funds`，交易货币 HKD。`07200` 是 `FL2 CSOP HSI` / `Exchange Traded Products` / `Leveraged and Inverse`。

这份文件有代码、英文短名、ISIN、交易货币，以及整格类别。没有中文名，没有上市日，没有 L/D/P；它是当前挂牌快照，不是含退市史的主数据。货币抽样：HKD 15788、USD 912、RMB 449，其余为 EUR/JPY/AUD/SGD/GBP。

现有令牌匹配器不会收下 `Exchange Traded Funds` 这六个词，因为它不是整值 `ETF`。下一轮如果采用此文件，要做一张封闭的类别对照，而不是在名称里搜 ETF，也不是用《股份代号分配计划》的号码段。号码段把 ETF、杠杆及反向产品、临时柜台拆在不同区间，本身不是当日列表。

### Nasdaq Trader 符号目录

仓库尚未下载这两个文件（`PROJECTS/us-temperature-data-sources.md` 只提到过指数页面）。

- `https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt`
- `https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt`
- 字段说明：`https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs`

`nasdaqlisted.txt`：Symbol、Security Name、Market Category、Test Issue、Financial Status、Round Lot Size、ETF、NextShares。Market Category 的 Q / G / S 是纳斯达克全球精选、全球、资本市场，不是别的交易所。抽样 `ETF=Y` 1292，其中测试代码 0。

`otherlisted.txt`：ACT Symbol、Security Name、Exchange、CQS Symbol、ETF、Round Lot Size、Test Issue、NASDAQ Symbol。说明页允许的 Exchange 是 `A` NYSE MKT、`N` NYSE、`P` NYSE Arca、`Z` BATS、`V` IEX。`ETF` 是 Y/N，新 ETF 会被写成 Y。抽样：`ETF=Y` 4465（其中测试 2）、`ETF=N` 3194。交易所行数：N 2930、P 2749、Z 1655、A 312、V 3、F 9、M 1。

`F` 和 `M` 不在说明页的允许值里。`M` 的那一行是测试代码。`F` 里既有测试代码，也有 `ETF=Y` 的非测试代码（例如 `TXS`、`OILT`）。在说明页写出这两个短码之前，不把它们收成任何规范 venue，也不写成 NASDAQ。

两份文件末行是 `File Creation Time`，不能当成证券。目录是当前挂牌，没有退市日。OTC 不在这里；没出现不等于退到 OTC，也不把缺席代码改成 quarantine。

## 和主数据增量规则的差距

需要的行为是：新列表只插入或更新自己覆盖的家族；不删除；不把 core-only 股票降级；不发明 NASDAQ；OTC 不升 active；纯数字美股继续隔离；港股类型必须来自整格类别，不能来自名称。

| 需求 | 港股 ETF | 美股 ETF |
| --- | --- | --- |
| 代码和名称 | 港交所文件有 5 位代码和英文短名。中文名仍只能在 `hk_basic` 对得上时附带，对不上留空 | 两份目录都有代码和英文名。符号继续用 `<code>.US` |
| 类型 | `Sub-Category=Exchange Traded Funds` 这一整格可以对照成现有令牌 `ETF`。423 行高于对账门槛 30 | `ETF=Y` 是目录字段，不是名称。Tushare `classify` 仍分不出。venue 已经是 NYSEARCA 也不等于 ETF |
| 交易所 | 文件是港交所名单，合格 ETF 维持 `HKEX` | 说明页的 A/N/P/Z/V 分别对应已有的 AMEX / NYSE / NYSEARCA / BATS / IEX。纳斯达克文件的 Q/G/S 对应 NASDAQ，这是该文件的上市市场，不是 `exchange_for_market` 的旧默认。`F`/`M` 先不映射 |
| 上市状态 | 文件里的行可记 L，来源记这张表。没有 D/P 史。空文件或表头对不上时不写、不对账 | 同样只表示当前挂牌。测试代码（`Test Issue=Y`）不进权威集 |
| 缺席政策 | 只对 `instrument_type=etf` 且 `market=HK` 的行做缺席降级，沿用 ≥ 30 和「没拉全不对账」。`plan_hk_equity_master` 的更新条件已经排除 ETF，16:20 的股票任务不会把改完类型的行写回去 | 只对已经由这份目录写成 `etf` 的美股行做缺席处理。不降级 `us_basic` 里的股票，不把目录没有的代码改成 OTC 或 quarantine |
| 已在主表、类型是股票 | 同一 `02800.HK` 一旦有令牌，现有 ETF 计划会把该符号改成 `etf`。本轮没有查生产库，不知道盈富现在是缺席还是已经被 `hk_basic` 写成股票 | `overlay_us_venues` 不改 `classify`。目录 `ETF=Y` 与 `us_basic` 的 EQ/EQT 冲突时，类型应听目录，venue 若 `us_basic` 已有则不覆盖 |

港交所 Equity 2820 行和 `hk_basic` 的大约 2793 行是同一类股票名单，数值接近但不是同一份快照。ETF 任务不要把 Equity 类写进 `core_instruments`，否则会和 16:20 的股票任务抢同一批代码。窝轮、牛熊证、债券、REIT 也不进这张 ETF 镜像。REIT 的粗类在 ADR 0001 里是 `other`。

## 建议的下一刀

先做港股 ETF，不动美股。

1. 新的读取只下载上面的 xlsx。表头名称对不上、数据行异常少、或者合格 ETF 为 0：镜像和主表都不改。
2. 封闭对照只做一格：`Category=Exchange Traded Products` 且 `Sub-Category=Exchange Traded Funds` → 现有令牌 `ETF`。杠杆及反向（抽样 29 行）先记缺口，不入库。不要搜名称，不要用代号段。
3. 复用 `hk_etf_basic` 和 `plan_hk_master`。卫星列仍不折进主表。`source_api` 要能区分这份文件和 `hk_basic`，避免以后把「扩展列没返回令牌」和「港交所类别文件失败」混成一次对账。
4. 能按 5 位代码对上 `hk_basic` 时，用镜像里的中文名、上市日、L/D/P 补空，不反过来用 `hk_basic.market` 决定类型。对不上就用文件里的英文短名，状态 L，货币用 Trading Currency（RMB 记成已有货币码前先对一下 `currency_for_market` 的允许值）。
5. `event_hk_etf_index` 保持 `enabled=0`。实现并在非生产库跑通之前，不要把它放进 `BUILTIN_CRON_TASKS`。16:45 这个空档晚于 16:20，可以继续用，但命令要换成读 xlsx 的入口，而不是指望 `hk_basic` 长出 `classify`。
6. 不改 `crawl/crawl_etf.py`，不把港股行写入 `etf_basic`。

美股 ETF 作为后一刀，单独镜像（不要塞进 `etf_basic`，也不要混进 `us_basic.ingest_complete` 的分页完整性）：

- 读 `nasdaqlisted.txt` 与 `otherlisted.txt`。`ETF=Y` 且 `Test Issue=N` 才进入权威集。
- venue 只用说明页上的 A/N/P/Z/V，加上纳斯达克文件自身的 Q/G/S → NASDAQ。`F`/`M` 记原始短码，`governance_flag` 保持 `unclassified`。
- 不把 `ARC` 加进 `us_daily_adj` 的查询键。PR #42 的输出列继续负责「已经在 `us_basic` 里的代码」的 venue；目录负责类型，以及 `us_basic` 根本没有的 ETF 插入。
- 新的 `event_*` 同样 seed 为 `enabled=0`，不进内置 cron。时间可以靠近现有的周二至周六 06:00，但不要和 `crawl_us_basic.py --backfill` 合成一条命令。
- 对账只触及本任务写成 `etf` 的美股。门槛要按目录规模另定（抽样两份文件合计 `ETF=Y` 约 5700，远高于美股股票那道 1000），不能拿半截下载去降级。

## 先不做

- 打开 `event_hk_etf_index` 或 `event_us_basic`。
- 用 `us_adjfactor` 或 Yahoo `quoteType` 当全市场列表。单标的 `quoteType` 以后可以做抽查，不能当写入来源。
- 用 Futu 筛全市场。当前接入是 watchlist，也没有再分发授权。
- 把杠杆及反向产品、REIT、窝轮、牛熊证写进 `instrument_type=etf`。
- 为 `F` / `M` 新造交易所代码。
- 从 OTC 缺席推断退市，或把数字美股从 quarantine 放回来。

## 需要人决定的问题

1. 内部镜像可以保存港交所 xlsx 和 Nasdaq Trader 目录的代码与名称吗？两处都是公开下载，但是再分发条款要人看过，而不是由采集脚本默认放开。
2. 杠杆及反向 29 行是下一刀一起收成 `etf`，还是继续留空？
3. 若生产上 `02800.HK` 已经被 `hk_basic` 写成 `equity`，是否同意在类别文件对上之后改成 `etf`？现有 ETF 计划会这样做，股票计划随后不会改回去。
4. `us_basic.classify` 是 EQ/EQT，而目录是 `ETF=Y` 时，类型以目录为准。这个优先级是否接受？
5. `F` / `M` 等说明页还没写的短码，是继续 unclassified，还是等 Nasdaq 更新说明后再补别名？
6. 上线前是否仍要做一次只读的 `hk_basic` 扩展列探测（`classify` 等）？代码已经会在拒绝时退回文档列；若账户实际上永远没有这些列，探测可以停，避免和 xlsx 任务抢同一次对账。
