---
name: global-market-data
description: 美股/韩股/商品/宏观/新闻多数据源聚合 CLI。韩股（6位代码/KOSPI/KOSDAQ）走 Naver Finance（免 key）。指数/VIX/即期汇率/EIA 能源现货日收盘走 FRED；美股个股日K/分钟线 Twelve Data → FMP → yfinance（Yahoo 不放 auto 首选）；宏观 FRED / IMF / OECD / Eurostat；美债收益率走美国财政部官方 CSV。Finnhub：个股/大盘新闻、分析师推荐、IPO、估值指标、开盘状态。覆盖日K/分钟线、报价、技术指标、财务三表、Yahoo一致预期、ZQ期货隐含利率、美债曲线、商品期货/现货、SEC 文件、Form 4、13F、新闻、宏观。触发词：美股K线、美股行情、美股财务、韩股、韩国股票、KOSPI、KOSDAQ、三星电子、Naver、一致预期、FactSet、IBES、FedWatch、美债收益率、Treasury、原油期货、黄金现货、COMEX、IMF WEO、OECD、Eurostat、宏观数据、IPO、Finnhub、global-market-data。
---

# Global Market Data — 美股/韩股/商品/宏观/新闻 多源聚合

按功能自动路由数据源；`auto` 模式下当前命令支持的源失败会切换到下一个。`--source` 指定的源若该命令不支持，直接报错。宏观的 FRED / IMF / OECD / Eurostat **不要互相当备用**，用 `--source` 锁定。

## 运行环境

在本 skill 根目录执行。行情需要 `yfinance` + `pandas`：

```bash
python scripts/gmd.py <子命令> [参数]
pip install yfinance pandas
```

脚本直连外网（不走系统代理）。HTTP 请求失败时先看网络，不要改源凑数。

## 标注数据来源

向用户输出任何数字、表格或结论时，必须写明**本次实际取到的源**，以 JSON `meta.source` 和 stderr 的 `✔ 本次数据来源` 为准，不要凭命令名猜。`auto` 切到备选源时，按备选源标注。韩股（6 位代码如 `005930`、`.KS/.KQ` 后缀、`KOSPI`/`KOSDAQ` 指数）写 **Naver Finance**，不要写成 Yahoo 或 Twelve Data。指数/VIX/即期汇率/EIA 现货日收盘写 FRED 及序列名（如 SP500 / NASDAQ100）。宏观写 FRED / IMF WEO / OECD EO / Eurostat，不要写成「宏观」。`consensus` 写 Yahoo，`estimates` 写 FMP；不要写成 FactSet 或 IBES。`recommendations` 写 Finnhub，不要写成 FactSet。`fedwatch` 写 yfinance `ZQ=F`，不要写成 CME FedWatch。`yields` 写美国财政部，不要写成 FRED。`commodity` 写明 **期货还是现货** 以及 JSON `query.kind` / `query.venue`，不要把 FRED 现货写成期货，也不要用现货顶期货。`financials --source sec` 写 SEC companyfacts；韩股 financials 写 Naver，**必须区分 `is_consensus`**（`true`=市场预期，`false`=已公布实际值）。个股 `news` 写 Finnhub 或 yfinance 中实际那个；大盘新闻、`ipo`、`market-status` 只写 Finnhub。`overview` 按实际源写 FMP / Twelve Data / yfinance / Finnhub / Naver。`fund --source fmp` 写 FMP profile，不要写成晨星。

## API Key（config.txt）

### 美股 / 宏观（写入 config.txt）

| 配置项 | 命令名 | 用途 | 免费额度 |
|--------|--------|------|---------|
| `TWELVEDATA_API_KEY` | `twelve_data_key` | 指标/汇率/搜索；无 key 时用 demo，仅 AAPL | 800 credits/天 |
| `FMP_API_KEY` | `fmp_key` | estimates / executives / peers / earnings；分红/拆股/财务/部分商品备选 | 约 250 次/天 |
| `FRED_API_KEY` | `fred_key` | 指数/`macro`；`commodity --kind spot`（EIA 能源现货） | 无日上限 |
| `FINNHUB_API_KEY` | `finnhub_key` | 个股/大盘新闻、推荐趋势、IPO、开盘状态；`overview --source finnhub` | 60 次/分钟 |

### 韩股（Naver / OpenDART / KRX）

| 数据源 | 是否需 Key | 技能是否已接入 | 说明 |
|--------|-----------|---------------|------|
| **Naver Finance** | **否** | ✅ 已接入 | 日常韩股行情、估值、16 科目财报、`kr-list` 全走 Naver；须 Referer，建议 0.15–0.3 秒/请求 |
| **OpenDART** | 是（免费注册） | ❌ 未接入 | 韩国金融监督院法定披露原文 / XBRL；仅文档列出申请路径，需法定原文时自行申请 |
| **KRX Open API** | 是（免费注册） | ❌ 未接入 | 韩国交易所官方统计；`data.krx.co.kr` / `pykrx` 网页端已不可用，官方仅 openapi.krx.co.kr |

OpenDART 申请：https://opendart.fss.or.kr（免费注册 → 申请 `인증키`）。KRX 申请：http://openapi.krx.co.kr（注册 → 「API 인증키 신청」）。详细步骤见 `references/api_key_guide.md` 第 5 节。

申请步骤见 `references/api_key_guide.md`。不要把填好 key 的 `config.txt` 随技能分发。

**无 key 仍可用**：`bars`/`quote`/`financials`（含 SEC 关键科目）/`overview`/`filings`/`insider`/`holdings13f`/`news`（Yahoo）/`holders`/`fund`/`holdings`/`commodity`/`consensus`/`fedwatch`/`yields`/`kr-list`，以及 **韩股** `bars`/`quote`/`overview`/`financials`（Naver，**不需要任何 Key**），`macro --source imf|oecd|eurostat`。

**必须有对应 key**：`macro` 默认 FRED；`bars`/`quote` 命中指数、VIX、即期汇率、EIA 能源现货时也要 FRED key；`indicators`/`fx`/`start` 查非 AAPL（Twelve Data）；`estimates`/`executives`/`peers`/`earnings --calendar` 以及 FMP 备选通道（FMP）。FMP 免费档三表一次最多 5 期，不是 30 年。Finnhub：`news`（个股 auto 首选、大盘新闻）、`recommendations`、`ipo`、`market-status`；`overview` 的 auto 末档与 `--source finnhub`。

## 数据源路由

| 功能 | 首选 | 备选 | 说明 |
|------|------|------|------|
| 美股/日经指数、VIX、即期汇率、EIA 能源现货日收盘 | FRED | — | `bars`/`quote` 命中这些代码时 **只走 FRED**，不降级 Yahoo。仅日收盘，无 OHLC/成交量。标普/道指约 10 年。`gmd.py sources` 看序列表 |
| 韩股/韩指 日K/报价/估值/财报 | Naver Finance | — | 6 位代码（如 `005930`）、`.KS/.KQ`、`KOSPI`/`KOSDAQ` 指数；**免 key**。财报含 `is_consensus` 区分实际/预期；仅日K（1990 至今） |
| 美股/ETF 日K/分钟/报价 | Twelve Data | FMP（仅日线）→ yfinance | Yahoo **不放 auto 首选**。`close` 未复权；`adj_close` 复权。结果**最新在前** |
| 分红 | FMP | yfinance | |
| 拆股 | FMP | yfinance | |
| 期权 | yfinance | — | 免费档无其他链，仅此源 |
| 技术指标 | Twelve Data | — | `indicators AAPL --type list` 看全部 |
| 财务三表 | FMP（需 key；免费档 ≤5 期） | SEC companyfacts 关键科目 → yfinance | SEC 不是完整三表 |
| 盈利日历 | FMP `/earnings` 历史 | yfinance；`--calendar` 未来日历仅 FMP | |
| 一致预期 | FMP `estimates` 年度区间 | Yahoo `consensus` | Yahoo 不是 FactSet/IBES 终端；FMP 免费档仅年度 |
| 政策定价 | yfinance `fedwatch`（ZQ=F） | — | 隐含利率 = 100 − 期货价；不是 CME 付费 FedWatch。仅此源 |
| 美债收益率曲线 | 美国财政部 `yields` | — | 官方日度 CSV，1M–30Y + `t10y2y`。无 key。不要用 FRED `DGS10` 顶替 |
| 概况 | FMP | Twelve Data statistics（付费档）→ yfinance → Finnhub | Finnhub 为 profile2 + metric（含 PE/PB）。`auto` 前三个失败才切 Finnhub；`--source finnhub` 可直接锁定 |
| 分析师推荐趋势 | Finnhub | — | `recommendations`；月度 strongBuy~strongSell 计数，不是 FactSet |
| IPO 日历 | Finnhub | — | `ipo`，默认近 30 天至未来 30 天 |
| 开盘/休市 | Finnhub | — | `market-status`；`--holiday` 为休市日历 |
| 基金档案 | FMP `profile`（ETF） | yfinance | FMP 无费率/晨星 |
| 基金持仓 | DealCharts | — | 按名称搜，不是 ticker |
| 机构 TOP10 | yfinance | — | 免费档无其他源 |
| 13F | SEC（按机构 CIK） | — | 含 `13F-HR/A` |
| Form 4 | SEC | — | 含 `4/A` |
| SEC 文件列表 | SEC | — | 含原文 URL，不含全文（全文用 sec-edgar） |
| 新闻 | Finnhub（需 key） | 个股可降 yfinance | 不带 ticker 为大盘 `/news`；个股 `/company-news` 约 1 年。FMP 新闻免费档 402 |
| 美国宏观 | FRED | — | `core_cpi` → CPILFESL；`umich`/`pmi`/`claims` |
| IMF WEO | `--source imf` | — | `gdp`/`inflation`/`unrate`，`--country USA` |
| OECD EO | `--source oecd` | — | `gdp`/`unrate`，`--country USA` |
| 欧元区宏观 | `--source eurostat` | — | `gdp`/`hicp`/`unrate`，`--geo EA` |
| 汇率/起始日 | Twelve Data | — | |
| 商品 | 见 `--kind` | 同口径才切换 | `commodity --list`。默认：金银现货、能源/金属/农产品期货。**期货失败不会改拉现货**。黄金/白银期货只走新浪日K，不是 Yahoo `GC=F` |

`--source auto|yf|twelve|fmp|sec|fred|imf|oecd|eurostat|finnhub|treasury|sina|naver`。该命令没有的源会报错。韩股命令只认 `auto` 或 `naver`。

## 子命令速查

```bash
python scripts/gmd.py bars 005930 --start 2024-01-01 --limit 60
python scripts/gmd.py quote 005930
python scripts/gmd.py overview 005930
python scripts/gmd.py financials 005930 --period annual --limit 3
python scripts/gmd.py kr-list --market KOSPI --type stock --limit 20
python scripts/gmd.py bars KOSPI --start 2024-01-01 --limit 60
python scripts/gmd.py bars AAPL --start 2026-01-01 --limit 120
python scripts/gmd.py bars 标普500 --start 2016-01-01
python scripts/gmd.py quote 纳指
python scripts/gmd.py quote "^NDX"
python scripts/gmd.py commodity --list
python scripts/gmd.py commodity gold --kind spot --limit 8
python scripts/gmd.py commodity gold --kind futures --limit 8
python scripts/gmd.py commodity gold --kind sge --limit 8
python scripts/gmd.py commodity silver --kind spot --limit 8
python scripts/gmd.py macro DFII10 --limit 12
python scripts/gmd.py macro DGS10 --limit 12
python scripts/gmd.py macro DTWEXBGS --limit 12
python scripts/gmd.py macro T10YIE --limit 12
python scripts/gmd.py macro DEXCHUS --limit 8
python scripts/gmd.py commodity wti --kind futures --limit 8
python scripts/gmd.py commodity wti --kind spot --source fred --limit 8
python scripts/gmd.py commodity copper --kind futures --limit 8
python scripts/gmd.py indicators AAPL --type RSI --period 14 --limit 30
python scripts/gmd.py financials AAPL --statement income --period annual --limit 5
python scripts/gmd.py estimates NVDA --limit 5
python scripts/gmd.py consensus NVDA --kind estimate
python scripts/gmd.py consensus NVDA --kind revisions
python scripts/gmd.py fedwatch
python scripts/gmd.py yields --limit 5
python scripts/gmd.py dividends AAPL --limit 8
python scripts/gmd.py splits AAPL --source fmp
python scripts/gmd.py earnings AAPL --source fmp --limit 6
python scripts/gmd.py financials AAPL --source sec --limit 3
python scripts/gmd.py news --limit 8
python scripts/gmd.py news AAPL --source finnhub --limit 5
python scripts/gmd.py recommendations AAPL
python scripts/gmd.py ipo --limit 10
python scripts/gmd.py overview AAPL --source finnhub
python scripts/gmd.py market-status
python scripts/gmd.py market-status --holiday --limit 8
python scripts/gmd.py holdings "ishares semiconductor" --limit 20
python scripts/gmd.py filings AAPL --type 10-K --limit 5
python scripts/gmd.py macro GDP --limit 12
python scripts/gmd.py macro umich --limit 12
python scripts/gmd.py macro gdp --source imf --country USA --limit 10
python scripts/gmd.py macro gdp --source oecd --country DEU --limit 8
python scripts/gmd.py macro hicp --source eurostat --geo EA --limit 12
python scripts/gmd.py sources
```

伯克希尔 CIK 是 **1067983**，不要用 1061761。

通用参数：`--format json|csv|excel`、`--output`（csv/excel 必填）、`--source`。

## 使用流程

1. 韩股/韩指 → `bars`/`quote`/`overview`/`financials`/`kr-list`（Naver，6 位代码或 KOSPI/KOSDAQ）；指数/VIX/即期汇率/能源现货日收盘 → `bars`/`quote`（FRED）；美股/ETF 行情 → `bars`/`quote`（Twelve Data → FMP → yfinance）；黄金现货 `commodity gold --kind spot`，COMEX 黄金/白银期货 `commodity gold --kind futures`（新浪），上金所 `commodity gold --kind sge`；财务/概况 → `financials`/`overview`；宏观实际利率/盈亏平衡 `macro DFII10` / `T10YIE`；美债曲线 → `yields`；商品能源现货 `commodity --kind spot`（FRED）
2. 看 `gmd.py sources` 确认 key；缺 key 的命令不要硬跑
3. 输出看 stderr 的 `✔ 本次数据来源` 和 JSON `meta.source`，回复里同步写出该源
4. 额度与字段口径见 `references/data_sources.md`
5. 美国共同基金/ETF **行业规模、申赎、全球开放式基金**用独立 skill `美国共同基金统计`，不要用本 skill 的 `fund`/`holdings` 凑行业统计

## 常见问题

| 现象 | 处理 |
|------|------|
| `twelve_data: HTTP 401` | 非 AAPL 需要真实 key：`config set twelve_data_key <key>` |
| `FMP 需要免费 API key` | `config set fmp_key <key>` |
| `yfinance 未安装` | `pip install yfinance pandas` |
| Yahoo 429 / Too Many Requests | 个股应走 Twelve/FMP；指数走 FRED。黄金/白银期货不要走 Yahoo，用 `commodity gold --kind futures` |
| `FRED 需要免费 API key` | `config set fred_key <key>` |
| `Finnhub 需要免费 API key` | `config set finnhub_key <key>` |
| `--source xxx` 报不支持 | 该命令没有这个源，不要改用别的源凑结果 |
| `SEC 无 10-K` | 检查 ticker；`filings` 不带 `--type` 看全部 |
| 要机构 TOP10 / 期权链 / CME FedWatch | 免费档只有 yfinance。FMP 对应接口 402 |
| 要 FactSet/IBES 终端 | 没有。用 `consensus`（Yahoo）或 `estimates`（FMP） |
| 要 CME FedWatch 官方概率 | 没有付费 API。`fedwatch` 只给 ZQ=F 隐含利率 |
| 要完整美债曲线 / 10Y-2Y | `yields`（美国财政部）。FRED `DGS10`/`T10Y2Y` 是单序列，不要拿来顶替 |
| 要铜/铝/农产品日度现货 | 没有免费源。期货 `--kind futures`；月度官方价或 USDA 现货报告用 `global-commodity-data` |
| 要 COMEX 黄金期货 / 上金所 | `commodity gold --kind futures`（新浪日K）；`commodity gold --kind sge`（Au99.99 元/克）。不要 `bars GC=F` |
| 要 10 年 TIPS / 盈亏平衡通胀 | `macro DFII10`、`macro T10YIE`（FRED）。`yields` 是财政部名义曲线，补不了这两条 |
| 要 LME 铝镍锌、JKM、铁矿、动力煤日度行情 | 没有免费日度源。Westmetall / Kitco / Trading Economics / TradingView 不封装。月度官方价用 `global-commodity-data` 的 Pink Sheet / IMF；美国煤年/季用 EIA `coal/*` |
| 要 S&P Global PMI | 没有公开接口。美国 ISM 用 FRED `pmi`/`umich` |
| 要韩股法定财报原文 / KRX 官方行情 | Naver 够用日常研究；法定披露申请 OpenDART key（`opendart.fss.or.kr`），官方行情申请 KRX Open API key（`openapi.krx.co.kr`）。见 `references/data_sources.md` |
| 韩股财报把预期当实际 | 看 `financials` 输出的 `is_consensus`：`true` 必须标注「市场预期」 |
