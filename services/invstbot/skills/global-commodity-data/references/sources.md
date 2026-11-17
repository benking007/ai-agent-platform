# 数据源核实（2026-09）

只封装官方 REST、官方 Bulk、固定/可从官网发现的 Excel。不换源凑数。

## 已封装

| 源 | 入口 | Key | 限制 | 命令 |
|----|------|-----|------|------|
| EIA Open Data v2 | https://api.eia.gov/v2/ | 必须 | ~9000/h；单次 ≤5000 行；232 条可查询路由见 `覆盖统计.xlsx`「EIA全库」 | `eia` / `prices --source eia` |
| USDA PSD Online | https://apps.fas.usda.gov/psdonline/downloads/psd_alldata_csv.zip | 无 | 整库 CSV 约 10MB；市场年度；国别码为 FIPS | `usda psd` |
| GIE AGSI / ALSI | https://agsi.gie.eu/api 、 https://alsi.gie.eu/api | 必须，头 `x-key` | 无 key 时 HTTP 200 + body error | `gie storage` / `gie lng` |
| USDA NASS QuickStats | https://quickstats.nass.usda.gov/api | 必须 | 单次 ≤5 万行；美国国内 | `usda nass` |
| FAOSTAT Bulk | https://bulks-faostat.fao.org/production/ | 无 | 整包 ZIP；旧 fenixservices 不用 | `faostat` |
| World Bank Pink Sheet | https://www.worldbank.org/en/research/commodity-markets | 无 | 无官方 REST；从官网页取当月 xlsx | `prices --source pinksheet` |
| IMF PCPS SDMX 3.0 | https://api.imf.org/external/sdmx/3.0/ | 无（匿名） | dataflow `IMF.RES/PCPS` | `prices --source imf` |
| JODI-Oil | `world_primary_csv.zip` | 无 | 更新到近月；ISO2 国家码 + KBBL | `jodi` |
| CFTC COT | 官网年度 zip（Socrata PRE 对脚本 403） | 无 | Legacy / Disagg / TFF / CIT；黄金/白银默认 Legacy | `cot` |
| BGS World Mineral Statistics | https://ogcapi.bgs.ac.uk/collections/world-mineral-statistics | 无 | 年度矿山产量，有发布滞后 | `bgs` / `gold production` |
| Baker Hughes North America Rig Count | https://rigcount.bakerhughes.com/na-rig-count | 无 | 直连列表页取当期 xlsx，读 NAM Weekly；不是 Cloudflare | `rigs` |
| IMF International Liquidity | https://api.imf.org/external/sdmx/3.0/ dataflow `IMF.STA/IL` | 无（匿名） | 指标 `RGV_REVS` 单位 `FTO` | `gold reserves` / `gold purchases` |
| LME 延迟库存 | https://www.lme.com/en/market-data/reports-and-data/warehouse-and-stocks-reports/stocks-summary | 无 | Chrome 新窗口打开列表页过验证，再下最新 `stocks-<month>-<year>.xlsx`；可 `--file` | `lme stocks` |
| OPEC MOMR Appendix | `https://www.opec.org/assets/assetdb/momr-appendix-{month}-{year}.xlsx` | 无 | 下载附录 xlsx 并读出各 sheet；`{month}` 为 january–december。分析月报只走这条 | `opec momr` |
| OPEC 新闻稿 | https://www.opec.org/press-releases.html | 无 | Chrome 打开新闻稿列表；单篇 `/pr-detail/`。不是月报 | `opec news` |

## 核对纠正（用户原稿）

| 原稿 | 实际 |
|------|------|
| EIA 无需认证或简单注册 | **API 必须 Key**；只有 Bulk ZIP 免 Key |
| Reuters commodities RSS | **2020 已停** |
| Pink Sheet 有官方 API | **只有 Excel** |
| Pink Sheet 月度表含澳/哥伦比亚/南非三个动力煤 | 2026-09 实测 `CMO-Historical-Data-Monthly.xlsx` 仅有 `Coal, Australian` 与 `Coal, South African **`；无 Colombian 列。IMF 有 `PCOALAU`/`PCOALSA`，无哥伦比亚煤 |
| EIA 有美国动力煤周度价格 API | v2 `coal/*` 价格/产量为**年/季**；周度接口是石油/天然气，不是 ICE API2 |
| FAOSTAT 用 fenixservices 无需认证 REST | Bulk 走 bulks-faostat；旧 REST 不稳定 |
| LME 官网每日库存可随便爬实时 | 免费仅延迟报告 |

## 已移除

| 源 | 原因 |
|----|------|
| UN Comtrade（`trade`） | API Key 需在 UN Comtrade 账号体系注册，登录仅支持 un.org / Google 账号或会被拦截的邮箱，国内无法稳定注册；无 Key 的 preview 端点每次仅 500 行，不可作正式数据 |
| USDA FAS ESR（`usda esr`） | OpenData API 全部端点持续返回 500，不可用 |
| USGS MCS（`usgs`） | ScienceBase 为 Cloudflare 交互式挑战，需人工点击，无法自动化 |
| OPEC MOMR PDF / publications.opec.org | 月报 PDF 与交互式站点仍为挑战页；附录 xlsx 走 `opec momr` |
| IEA MOS（`iea mos`） | 无免费文件/API 可自动取数 |
| JODI-Gas | 官网 zip 仅为 2018 快照 |
| GDELT DOC 2.0（`news`） | 全网新闻标题检索，限流不稳，已从本 skill 去掉 |

## 补充但未封装（官网自取）

- USDA WASDE PDF：https://www.usda.gov/oce/commodity/wasde （数字用 `usda psd`）

