---
name: global-commodity-data
description: 全球大宗商品基本面与官方价格。覆盖 EIA 周库存/周供需/STEO、GIE 欧洲气库存与 LNG、JODI 石油、USDA PSD/NASS、FAOSTAT Bulk、World Bank Pink Sheet、IMF PCPS、IMF 官方黄金储备与购金、CFTC COT（Legacy/Disagg/TFF/CIT）、BGS 矿产、Baker Hughes 北美钻机、LME 月度库存、OPEC MOMR 月报附录表、OPEC 官网新闻稿。触发词：原油库存、黄金储备、央行购金、EIA、WPSR、天然气库存、欧洲气库存、AGSI、PSD、大豆平衡表、FAO、Pink Sheet、COT、LME 库存、JODI、钻机、Baker Hughes、OPEC、欧佩克、OPEC+、OPEC月报、欧佩克月报、MOMR、月报附录、大宗商品基本面、global-commodity-data。
---

# 全球大宗商品基本面

只跑 `scripts/gcd.py`。官方 REST / 固定下载；遇 Cloudflare 验证按下面「Cloudflare 验证」一节，用本机 Chrome 新窗口（已用于 OPEC 与 LME）。不要并进 global-market-data。

实时期货/现货报价用 `global-market-data` 的 `gmd.py commodity` / `bars`。本 skill 做库存、供需、COT、官方月度价、钻机、矿产产量、OPEC 月报附录与新闻稿。

## OPEC：月报和新闻是两条命令

用户说「月报 / MOMR / Monthly Oil Market Report / 附录 / 供需表 / 月度石油市场报告」→ **只跑** `opec momr`。读返回 JSON 里每个 sheet 的 `grid`，按表分析。

用户说「新闻稿 / 声明 / 决议 / press release / 增产减产会议」→ 才跑 `opec news`。

禁止用 `opec news` 顶替月报。禁止打开或分析 `press-releases.html` 来当月报。Chrome 下载附录时可能闪一下官网，那是过验证，不是要读的内容。

系列别名见 `references/series.md`，发布日历见 `references/calendar.md`，源核实见 `references/sources.md`。

## 标注数据来源

向用户输出任何数字或结论时，必须写明**本次命令实际取到的源与期**（如 EIA WPSR、JODI、USDA PSD、IMF IL、World Bank Pink Sheet、CFTC Disagg COT、Baker Hughes NAM Weekly）。看返回 JSON 的源字段，不要写成「大宗商品数据」。`prices --source pinksheet|imf|eia` 按实际 `--source` 标注，不要互相顶替。

## 正则抽不出时读全文

凡是抓 HTML / PDF / Excel 再用正则或表头抽数的：抽取失败不等于没数。网页和文件格式常变。

1. 命令会把原文写到 `downloads/unparsed/`，JSON 的 `meta.handoff=true`，带 `file` 和 `text`。stderr 可能有 `[handoff]`。
2. **必须** Read `file`（或读 JSON 里的 `text`）通读全文，从正文/表格手工抽取用户要的数字。
3. 标注本次实际打开的源与期。全文里也没有就跳过该项。
4. 禁止用邻近数据顶替。不要因为命令没抽出结构化字段就停。

## 前置

- Python 3.10+，`pip install pandas openpyxl playwright`（playwright 仅用于过 Cloudflare，用本机已装的 Google Chrome，不要 `playwright install`）
- 在本 skill 根目录执行
- 仅 `eia`、`prices --source eia`、`usda nass`、`gie` 需 Key（均为免费邮箱注册），先 `config set` 或改 `config.txt`。申请步骤见 `references/api_key_guide.md`；其余命令无需 Key

## Cloudflare 验证：一律按 OPEC/LME 这套

直连返回 403、`Just a moment`、`Cf-Mitigated: challenge`，或页面要勾选「我不是机器人」时，**不要**换源、不要上 Jina/curl 绕过、不要用持久 `.chrome_profile`（会被标记）。按现成函数改该源，做法与 `opec momr` / `lme stocks` 相同：

1. Playwright 开本机 **Google Chrome 新窗口**（`channel="chrome"`，有界面，藏 `navigator.webdriver`）。
2. 先打开该站一个普通 HTML 页等静默验证结束（通常自己过，闪一下窗口不是要读的内容）。
3. 取 HTML 用 `chrome_html`；下 xlsx/csv 用 `chrome_download`（已知文件 URL）或 `chrome_list_download`（先从列表页抽出链接再下）。靠 `Content-Disposition` 触发下载，校验文件头（xlsx 为 `PK`）。
4. 读返回的表/`grid` 分析。禁止把预热页、新闻页当成数据本身。

新源或旧源再遇到同一问题，就按上面改对应 `providers/*.py`，不要另写一套。

**不要套到 Baker Hughes 上：** `rigs` 官网页直连取 NAM Weekly xlsx。以前空结果是列表解析，不是验证码。只有页面变成 `Just a moment` / `Cf-Mitigated` 才按上面改。

## 命令

```bash
python scripts/gcd.py catalog
python scripts/gcd.py catalog --what energy
python scripts/gcd.py sources
python scripts/gcd.py config show
python scripts/gcd.py config set eia_key <key>
python scripts/gcd.py config set usda_nass_key <key>
python scripts/gcd.py config set gie_key <key>

python scripts/gcd.py eia weekly-petroleum --product crude --limit 12
python scripts/gcd.py eia weekly-gas --limit 12
python scripts/gcd.py eia weekly-supply --item production --limit 12
python scripts/gcd.py eia refinery --padd all --limit 12
python scripts/gcd.py eia series --route petroleum/stoc/wstk --limit 8
python scripts/gcd.py eia series --route electricity/retail-sales --limit 8
python scripts/gcd.py eia steo --limit 18

python scripts/gcd.py gie storage --area eu --limit 30
python scripts/gcd.py gie lng --area es --from 2026-01-01

python scripts/gcd.py jodi --country SA --limit 24

python scripts/gcd.py rigs --limit 12
python scripts/gcd.py rigs --region us --fuel oil --limit 12
python scripts/gcd.py rigs --region us --basin Permian --limit 8
python scripts/gcd.py rigs --list basins

python scripts/gcd.py usda psd --commodity soybean --country Brazil
python scripts/gcd.py usda nass --commodity CORN --stat YIELD --year 2025

python scripts/gcd.py faostat --domain QCL --out downloads
python scripts/gcd.py bgs --commodity copper --country CN --limit 20
python scripts/gcd.py gold reserves --country CN --limit 12
python scripts/gcd.py gold purchases --country CN --limit 12
python scripts/gcd.py gold production --country CN --limit 10
python scripts/gcd.py lme stocks --out downloads
python scripts/gcd.py lme stocks --file LME-stocks.xlsx

python scripts/gcd.py prices --source pinksheet --commodity crude --limit 24
python scripts/gcd.py prices --source pinksheet --commodity coal --limit 24
python scripts/gcd.py prices --source pinksheet --commodity coal_sa --limit 24
python scripts/gcd.py prices --source imf --commodity POILWTI --limit 24
python scripts/gcd.py prices --source imf --commodity coal_au --limit 24
python scripts/gcd.py prices --source eia --commodity wti --limit 24
python scripts/gcd.py eia series --route coal/price-by-rank --frequency annual --limit 12
python scripts/gcd.py eia series --route coal/aggregate-production --frequency annual --limit 12

python scripts/gcd.py cot --market gold --limit 8
python scripts/gcd.py cot --market gold --report disagg
python scripts/gcd.py cot --market brent --report disagg
python scripts/gcd.py cot --market copper --report legacy
python scripts/gcd.py opec momr --out downloads
python scripts/gcd.py opec momr --month 2026-10 --out downloads
python scripts/gcd.py opec momr --file momr-appendix-october-2026.xlsx
python scripts/gcd.py opec news --limit 15
python scripts/gcd.py opec news --query 增产 --limit 8
python scripts/gcd.py opec news --url https://www.opec.org/pr-detail/619-12-october-2026.html
```

`--format json|csv|excel`。`csv/excel` 写文件时必须 `--out`。下载类命令（`lme stocks` / `opec momr` / `faostat --out`）在线抓取必须 `--out`；`lme stocks` / `opec momr` 也可用 `--file` 读本地 xlsx。

## 流程

1. 不知道有哪些源 → `catalog`；看 Key 是否配好 → `sources`。
2. 油市周度库存 → `eia weekly-petroleum`（周三 WPSR）。产量/投料/进出口/SPR/开工率 → `eia weekly-supply`。PADD 开工 → `eia refinery`。北美钻机 → `rigs`（周五 Baker Hughes）。国际月度供需 → `jodi`。展望 → `eia steo`。欧洲气库存 / LNG → `gie storage` / `gie lng`。OPEC 月报 → `opec momr --out downloads`，分析返回的附录表（`meta.sheets` + 各表 `grid`）。不要跑 `opec news`。LME 库存 → `lme stocks --out downloads`，Chrome 新窗口过验证后下最新月度 xlsx，读返回的 `grid`。EIA 还有煤、电、AEO、进口分国等 **v2 路由**（见 `references/eia_v2_routes.json`），没有做成专用命令；需要时用 `eia series --route ... --frequency ... --facet key=val` 现场查，不要编别名。
3. 农产品全球平衡表 → `usda psd`（市场年度）。美国种植/单产/进度 → `usda nass`。全球长序列 → `faostat`。
4. 金属矿山产量 → `bgs`（年频，目前到 2022）。黄金官方储备 / 央行购金 → `gold reserves` / `gold purchases`（IMF IL，匿名可通）。黄金矿山产量长序列 → `gold production`（BGS）。COMEX 黄金/白银期货日K 与上金所 Au99.99 → `global-market-data` 的 `gmd.py commodity`。
5. 官方月度价 → `prices`（Pink Sheet / IMF / EIA），不要拿来当盘中价。
6. 资金持仓 → `cot`。**黄金/白银默认 Legacy**（非商业多空）；原油等默认 Disagg。四族口径不可混用；不要把 Disagg 的 Managed Money 写成「非商业净多」。OPEC 新闻稿（不是月报）→ `opec news`。
7. 回复用返回数字，按「标注数据来源」写出源与期。不要整表贴进对话。

## 口径

- EIA 周库存是官方 WPSR，不是周二行业预览。专用命令只覆盖油/气周报、STEO、WTI/Brent 周现货。`eia weekly-gas` 是 Lower 48 工作库存（`R48` + `SWO`，BCF），该路由没有全美 `NUS`。其余 EIA Open Data v2（煤年/季、电力、AEO/IEO、核电停机、国际能源、进口分国等，约 232 条 leaf 路由）用 `eia series --route`，路由与频率查 `references/eia_v2_routes.json`，**现场再找，不要预先编一套别名**。`prices --source eia` 不包含亨利港。
- PSD 读 PSD Online 整库 CSV（无需 Key），不传 `--year` 取最新市场年度；`--country world` 为各国加总。PSD 是**市场年度**，不是日历年。大豆/玉米美豆年为 9 月起始。
- Pink Sheet / IMF PCPS 是名义美元**月均价**，不是交易所结算价或期货连续合约。不要并进 `gmd.py commodity` 当日 K。
- Pink Sheet 动力煤：当前月度表只有澳大利亚、南非两列（`coal`/`coal_au`、`coal_sa`）。**没有**哥伦比亚列，不要编第三列。IMF 对应 `PCOALAU` / `PCOALSA`，没有哥伦比亚煤码。
- EIA 美国煤走 `eia series --route coal/...`，频率是**年/季**（价格 `coal/price-by-rank` 为年）。不是 ICE API2 周度国际动力煤，也不是 `prices --source eia`（那条只做 WTI/Brent 周现货）。
- `lme stocks` 取 stocks-summary 页最新月度 Excel（当年按月的各金属收盘库存），返回各 sheet 的 `grid`。日度 T+2 明细、T+1 详细库存不在本 skill。Chrome 新窗口过验证，通常自己过。
- JODI 行带质量色标（1 蓝 / 2 黄 / 3 白），白为未核对。只做石油（ISO2 国家码 + KBBL），数据到近月。
- AGSI / ALSI 是欧洲 gas day（通常 D+1 更新）。无 key 时 HTTP 仍可能 200，body 带 `error`，必须当失败。
- CFTC Legacy / Disaggregated / TFF / CIT 持仓分类不同，不可混用；`--combined` 为期货+期权。黄金/白银不带 `--report` 时用 Legacy；`--report disagg` 才是管理基金/掉期，不要把 `m_money` 写成非商业净多。
- 黄金储备是 IMF 国际流动性（IL）官方报告存量，单位细盎司，同时换算吨。购金是月末存量差额，不是成交单；重估/重分类也会进差额。产量长序列走 BGS（年频、有滞后）。
- Baker Hughes `rigs` 是北美**在用旋转钻机台数**（NAM Weekly 分国别/油气/盆地加总），不是产量，也不是国际钻机月报。文件名每周变，从官网页取当期 xlsx。`--region na` 同时给美国、加拿大、北美合计。
- `opec momr` 是 OPEC 月报附录 Excel 的表，不是月报 PDF，也不是新闻稿。地址按 `momr-appendix-{january–december}-{year}.xlsx`，默认当月。返回各 sheet 的 `grid`（供需平衡、月度修订、OECD 库存与在途油、非 DoC 供应与 DoC NGL、全球钻机）。`opec news` 只用于官网新闻稿，不能拿来分析月报。
- BGS `aluminum` 映射 `aluminium, primary`。
- 缺 Key 直接报错，不换源、不静默跳过。

只覆盖 `catalog` 里的命令。实时期货/现货 tick 用 global-market-data。
