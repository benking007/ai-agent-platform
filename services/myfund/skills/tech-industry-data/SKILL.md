---
name: tech-industry-data
description: 科技行业产业数据取数工具，按产业链组织（景气总览 / 半导体上游 / 元器件与先进封装 / 整机终端 / 需求与基础设施 / 软件与应用 / 跨境贸易），每层区分国内与海外。用户点名某一项时只查该项，不套固定研究逻辑。数据不完整，不能覆盖全部产业链环节。也可用于科技景气、AI 算力链、消费电子、通信、光互联、软件业与芯片进出口的取数。触发词：科技景气、半导体销售、WSTS、SIA、韩国半导体出口、台湾外销订单、台积电月营收、英伟达、美光、库存天数、SEAJ、晶圆代工市占、HBM、CoWoS、AI服务器、CSP资本开支、积压订单、RPO、云收入、词元、智算、液冷、数据中心用电、EIA、光模块、800G、1.6T、交换机、手机出货、PC出货、折叠屏、面板、PCB、Book-to-Bill、云计算市占、通信设备、5G、IDC、Counterpoint、TrendForce、LightCounting、Dell'Oro、Synergy、工信部、电子信息制造业、软件业、海关集成电路、信通院手机、中电联用电指数。
---

# 科技行业产业数据

只跑 `scripts/tech.py`，在本 skill 根目录执行。半导体数据内置在 `semi` 子命令里，无外部 SKILL 依赖。

**这是取数工具。** 用户点名某一项、某一条命令或某一组指标时，只跑对应命令，交回数字、单位、口径、来源和期次。用户自己有分析逻辑时，不套用下面的分层或工作流，不补跑相邻环节，不替用户下行业结论。

**覆盖不完整。** 本 SKILL 收录的科技行业数据不完整，不能覆盖全部产业链环节。目录里有的只是当前能稳定取到的公开序列。一次查询的结果只说明所取的那几项，不能当成该行业的全貌。用户做多环节或行业判断时，回答里带上这句覆盖提示；用户只查一项时，不展开未收录清单。

- 查有哪些命令：`catalog`（可 `--what L5` / `--what cn` / `--what global` / `--what 先行` / `--what A` / 关键词过滤）。输出同时带角色和周期位置的定义。
- 查某一项落在哪：`guide --layer L0..L5|X`（国内与海外分栏）；`guide --topic 面板`
- 可选参照（用户明确要研究路径时才用）：`guide --workflow cycle|ai|consumer|telecom|optical|software|trade`
- 字段口径 `references/series.md`，发布日历 `references/calendar.md`，源核实 `references/sources.md`，Key 配置 `references/api-keys.md`

## 数据怎么摆（目录，不是研究顺序）

分层只用来检索命令。它不规定分析必须从哪一层走到哪一层。

### 主轴：产业链分层（国内 / 海外）

`catalog` 的 `region` 为 `cn` 或 `global`。芯片进出口在 X，不放在 L1。

| 层 | 海外 | 国内 |
|----|------|------|
| L0 景气总览 | `semi korea motie`、`semi taiwan orders`、`ipc btb`、`semi wsts billings`、`semi wsts forecast`、`semi sia monthly`、`semi fred`、`semi eurostat` | `cn electronics`、`nbs --item all`（含工业机器人、服务机器人） |
| L1 半导体上游与 AI 芯片 | `semi tsmc`、`ai nvda`、`ai chip`、`semi semi wafer`、`semi seaj billings`、`semi semi billings`、`semi taiwan value`、`semi share`、`semi gartner`、`omdia ai_infra` | 设备进口不在免费快讯里，见 X。中芯/华虹产能利用率不收 |
| L2 元器件与先进封装 | `ai cowos`、`ai hbm`、`lightcounting *`、`panel trendforce`、`ai pcb`、`yole *` | 无 |
| L3 整机与终端 | `idc aiserver\|server\|smartphone\|pc`、`counterpoint *`、`delloro *`、`ai gpu` | `cn phone`、`idc aiserver --site cn`（只引用当篇中国稿） |
| L4 需求与基础设施 | `ai capex --who us4`、`ai rpo`、`gsma 5g`、`ai cooling`、`ai power --source eia\|iea\|lbnl` | `ai capex --who cn`、`miit telecom`、`cn operators`、`cn power`、`ai eflops` |
| L5 软件与应用 | `ai cloud --who us`、`synergy cloud` | `cn software`、`ai cloud --who alibaba\|baidu`、`ai token` |
| X 跨境贸易 | `semi korea exports`、`semi trade eurostat` | `cn customs`（集成电路、手机、自动数据处理设备；不含 HS 8486） |

### 三个标签（`catalog` 每条都带）

- **指标角色**：量（产量、出货等实物量）、金额（销售额、出口额、营收，含价格效应，不能读成出货量）、订单、库存、产能资本开支、格局（市占）、价格、基础设施、预测。**价格和库存的免费连续源很少**：公司口径库存天数用 `ai chip`（SEC 财报，美光毛利率是存储价格的财报印证），价格只有 `semi sa hbm-pricing`（第三方估算）。没有 DRAM/NAND 现货和合约价，不要用别的数据推。
- **周期位置**：以全球半导体销售额（WSTS）为参照。先行 = 领先于芯片销售，同步 = 与销售同期，滞后 = 落后于销售。**不是发布时点**，发布早晚见 `references/calendar.md`。设备（SEAJ、SEMI、应用材料）和资本开支滞后于价格盈利，领先的是下一轮产能；韩国 MOTIE 速报是同步指标，只是发布最早；云资本开支是同步；积压订单（RPO）和台湾接单是先行。
- **质量层级**：
  - **A 官方连续序列**（NBS、MIIT、WSTS、SIA、MOTIE、台湾经济部、SEAJ、IPC、SEC XBRL、FRED、EIA、台积电月营收等）：可以算同比环比、画趋势。
  - **B 免费新闻稿快照**（IDC、Counterpoint、TrendForce、Synergy、Dell'Oro、LightCounting、Yole、Omdia、GSMA、JPR、WSTS 预测表）：只引用稿件给出的数字和期次。不同期次稿件不拼成序列，不自行算增速。
  - **C PDF / 手动另存 / 公司业绩稿**（IEA、LBNL、国家数据局、Gartner、英伟达与美国云厂商 8-K 业绩稿、阿里/百度/腾讯业绩稿、信通院白皮书）：同 B，另外注明报告名与发布日期。信通院手机月报是 A，不是白皮书。

## 可选参照：工作流

用户没有要求研究路径时，不要跑这些步骤。用户只要其中某一步的数据时，只取那一步。

下面七条是可选参照，供用户询问「怎么串起来看」时使用。顺序是一种看法，不是必须遵守的研究逻辑。`guide --workflow <id>` 输出同样的步骤和规则。国内对照列为空表示这一步没有国内序列。

### 1. 半导体与科技周期（`cycle`）

| 步 | 问题 | 海外 | 国内对照 |
|----|------|------|----------|
| 1 价量 | 增长来自价格还是数量 | `semi wsts forecast`、`ai chip --who MU --limit 8` | — |
| 2 早期 | 最早的硬数据方向 | `semi korea motie --limit 6`、`semi tsmc --limit 12` | — |
| 3 订单 | 订单是否领先转向 | `semi taiwan orders --item electronics\|ic`、`ipc btb --limit 6` | — |
| 4 库存 | 公司库存 | `ai chip --who all --limit 4` | — |
| 5 同步 | 全球销售是否确认 | `semi wsts billings --limit 12`、`semi sia monthly` | — |
| 6 国内 | 中国生产侧 | — | `cn electronics --limit 6`、`nbs --item all --limit 6` |
| 7 终端 | 终端是否跟上 | `idc smartphone`、`idc pc`、`idc server` | `cn phone --limit 6` |
| 8 产能 | 设备与扩产 | `semi seaj billings`、`semi semi billings`、`ai chip --who AMAT` | — |

判断规则：
- **先分清价和量。** 金额类指标（韩国出口、WSTS、台积电营收、海关金额）含价格，存储涨价会把它们整体抬高。AI 与非 AI 分开看：WSTS 预测稿的产品拆分区分存储、逻辑与模拟、分立、传感器。
- 先行与同步同向：趋势确认。先行已转向、同步未转：标为潜在拐点，等下一期同步数据确认。
- 设备和资本开支（SEAJ、SEMI）是滞后指标，领先的是下一轮产能，不是当期景气的先行信号。
- IPC 只代表北美 PCB，是弱参照，不能写成全球订单。工信部和 NBS 是规上口径，不与海外销售额拼接。

### 2. AI 算力链（`ai`）

因果顺序：承诺 → 验证 → 芯片 → 瓶颈 → 整机 → 互联 → 约束 → 印证。

| 步 | 问题 | 海外 | 国内对照 |
|----|------|------|----------|
| 1 承诺 | CSP 承诺投多少、合同积压多少 | `ai capex --who us4`、`ai rpo --who all` | `ai capex --who cn` |
| 2 验证 | 用量和收入是否跟上 | `ai cloud --who us`、`synergy cloud` | `ai token`、`ai cloud --who alibaba\|baidu` |
| 3 芯片 | 加速器出货与指引 | `ai nvda`、`omdia ai_infra` | — |
| 4 瓶颈 | 供给卡在哪 | `semi tsmc`、`ai cowos`、`ai hbm`、`semi share --segment hbm`、`ai chip --who MU` | — |
| 5 整机 | 装了多少 | `idc aiserver`、`idc server` | `ai eflops`、`idc aiserver --site cn` |
| 6 互联 | 网络是否同步升级 | `guide --workflow optical` | — |
| 7 约束 | 电和散热够不够 | `ai power --source eia`、`ai power --source iea`、`ai cooling` | `cn power --limit 6` |
| 8 印证 | 贸易与订单有没有印证 | `semi taiwan orders --item ic`、`semi korea motie` | `cn customs --item ic --flow imports`（进口流量，不是订单） |

口径警示：
- `ai capex` 是财报现金 capex，不含融资租赁和管理层指引，同比里含存储和元器件涨价，不等于算力增长，也不是 AI 专用开支。四云美元合计缺一家当季就不出，不含甲骨文和 CoreWeave。指引只在业绩电话会，本 SKILL 不收。
- 云收入和词元用量是资本开支能否持续的**验证**，不是资本开支的下一个环节。
- 美国三家云收入是分部口径：微软云含 Microsoft 365 商业云，不等于 Azure（Azure 只披露增速）。
- `ai rpo` 是全产品线，不只是 AI。
- 阿里、腾讯、百度是人民币，不与美元加总，三家之间也不加总。阿里财年截至 3 月，百度和腾讯是日历年。百度云只取业绩稿里的 AI Cloud Infra，腾讯云收入稿件没单列就不取。
- `ai power --source eia` 是商业部门售电量实测（含办公零售），`iea` / `lbnl` 是 TWh 估算，`cn power` 是中电联指数（2020=100），四者不相加。
- `idc --site cn` 只引用当篇中国稿，不与全球稿拼接。「超过一倍」不是百分数，同比字段留空。
- `ai token` 与 `ai eflops` 不是同一指标。`idc aiserver` 是金额，`idc server` 是台数。`ai gpu` 是 PC 显卡。

### 3. 消费电子周期（`consumer`）

| 步 | 问题 | 海外 | 国内对照 |
|----|------|------|----------|
| 1 终端 | 全球卖了多少 | `idc smartphone`、`idc pc`、`idc tablet`、`counterpoint smartphone\|foldable\|xr` | — |
| 2 国内 | 国内出货 | — | `cn phone --limit 6` |
| 3 生产 | 中国生产侧 | — | `nbs --item phone\|pc\|tv` |
| 4 面板 | 面板出货与格局 | `panel trendforce --segment tv\|monitor\|mobile` | — |
| 5 成本 | 存储涨价压力 | `ai chip --who MU`、`semi korea motie` | — |
| 6 订单 | 电子接单 | `semi taiwan orders --item electronics` | — |
| 7 PCB | PCB 市场 | `ai pcb` | — |

口径警示：NBS 产量（含出口）、信通院国内出货、IDC 全球出货是三套口径，只并述方向。IDC 是厂商进货口径，不是终端销量，渠道库存没有数据。存储涨价对手机、PC 是成本冲击，韩国存储出口上行不代表终端景气。面板景气要看价格和稼动率，本 SKILL 只有出货与格局。北美 PCB 订单不覆盖消费电子。

### 4. 电信运营与设备（`telecom`）

| 步 | 问题 | 海外 | 国内对照 |
|----|------|------|----------|
| 1 建设 | 中国 5G 与流量 | — | `miit telecom`、`cn operators --who all --limit 4` |
| 2 全球 | 全球 5G 连接 | `gsma 5g` | — |
| 3 设备 | 电信设备市场 | `delloro telecom`、`omdia telecom` | — |

口径警示：工信部是行业累计口径。运营商 2025 年起不再披露月度用户，`cn operators` 是季度 IR，三家单位不同，不加总。5G 用户和基站是存量，不是设备需求；设备需求取决于运营商资本开支，本 SKILL 没有，不能用用户数代替。

### 5. 数通光互联（`optical`）

| 步 | 问题 | 海外 |
|----|------|------|
| 1 光模块 | 速率结构与数据中心光模块 | `lightcounting speed\|datacenter\|cpo` |
| 2 预测 | 长期市场预测 | `yole optical`、`omdia optical` |
| 3 交换 | 数据中心交换机 | `delloro switch`、`delloro datacenter` |
| 4 板级 | PCB/HDI 市场 | `ai pcb` |

口径警示：800G/1.6T 光模块和数据中心交换机由 AI 集群规模驱动，对应 AI 路径里的资本开支和加速器出货，不跟运营商周期。都是免费稿快照，不拼序列；没有光芯片（EML、CW 激光器）供给数据。

### 6. 云与软件业（`software`）

| 步 | 问题 | 海外 | 国内对照 |
|----|------|------|----------|
| 1 用量 | 词元调用 | — | `ai token` |
| 2 积压 | 合同积压 | `ai rpo --who all` | — |
| 3 收入 | 美国云收入 | `ai cloud --who us` | — |
| 4 全球 | 全球云市场 | `synergy cloud` | — |
| 5 国内 | 国内云收入 | — | `ai cloud --who alibaba\|baidu` |
| 6 行业 | 软件业收入和利润 | — | `cn software --limit 6` |

口径警示：云收入是分部收入，不等于 capex。工信部软件业是规上整体口径，含外包和嵌入式软件，与 AI 变现关联弱；云计算与大数据是合计数。本 SKILL 没有 SaaS 公司指标。

### 7. 跨境贸易（`trade`）

| 步 | 问题 | 海外 | 国内对照 |
|----|------|------|----------|
| 1 中国 | 集成电路、手机、计算机出口 | — | `cn customs --item all --flow exports --limit 6` |
| 2 中国 | 集成电路进口 | — | `cn customs --item ic --flow imports --limit 6` |
| 3 韩国 | 韩国芯片出口终值 | `semi korea exports --kind monthly --hs 8542 --limit 12` | — |
| 4 欧盟 | 芯片贸易 | `semi trade eurostat --hs 8542` | — |

口径警示：镜像统计，同一笔贸易用对方口径互相印证。中国集成电路进口含加工贸易，是电子制造的投入，不是国内最终需求。海关金额是美元，NBS 产量是实物量，不相除当单价。英文快讯不含半导体设备 HS 8486。

## 标注数据来源

输出任何数字时，必须写明**本次命令实际取到的源与期**（如 IDC press-release 2026Q2、TrendForce 2026-08-17 稿、NBS 2026年7月）。不同源口径不同，不可混标、不可拼接。

**只报拿到的数。** 成稿只写本次命令成功取到的指标。无匹配稿、另存后仍是挑战页、缺数合不出来，再跳过该项。用户没点名的缺口不去查。用户只查一项时，不另附未收录清单。回答已经在做多环节行业判断时，说明本 SKILL 数据不完整、不能覆盖全部环节。禁止用邻近数据冒充。

## Cloudflare 拦截

直连 Dell'Oro、Omdia、Gartner、Yole、GSMA、LightCounting、Synergy 时，可能返回挑战页（正文含 `Just a moment`）或 HTTP 403。遇到这种情况，先用本机 Google Chrome 另存 HTML 再解析，不要用浏览器标识自己去打开这些网址，也不要在这一步就跳过。不要执行 `playwright install chromium`。命令在本 skill 根目录运行。

- 有 `save` 的命令（`omdia`、`yole`、`gsma`、`lightcounting`、`semi gartner`）：先 `python scripts/tech.py <命令> save --url <列表页> --out downloads/<名>.html`，再 `python scripts/tech.py <命令> <主题> --file downloads/<名>.html`。Omdia 列表页是 `https://omdia.tech.informa.com/pr`。
- Dell'Oro 没有 `save`，也没有 `--file`。另存用 `python scripts/tech.py ai save --url https://www.delloro.com/news/ --out downloads/delloro_news.html`，然后 Read 这个 HTML 取数。
- 另存文件的标题或正文仍是挑战页，才跳过该项。不要改用其他来源顶替。

## 正则抽不出时读全文

凡是抓 HTML / PDF / 新闻稿再用正则抽数的：正则字段只是初稿，抽不到不等于没数。下面任一情况，先读全文再决定报哪个数，不要停在正则字段上。

1. `meta.handoff=true`，或 stderr 有 `[handoff]`：Read `file`，或读 JSON 里的 `text`。
2. 行已经返回，但用户要的数字字段为空：读该行的 `text`。没有 `text` 时，读该行 `url` 指向的原文。Cloudflare 站点的正文应已在 `text` 或 `file` 里。
3. 字段有数，但同一行给了原句（LightCounting 的 `market_sentence` 即是）：原句说的不是这个字段，就以 `text` 全文为准。`$X billion` 可以是收购价、公司营收，不能直接当成市场规模。

全文里也没有，才跳过该项。标注本次实际打开的源与期。禁止用邻近数据顶替。

公司业绩稿（`ai nvda`、`ai cloud --who us`）靠正则抽 8-K 标题句，公司改写措辞后字段会空，空字段按第 2 条读 `url` 原文。

## PDF 源：MinerU 转 Markdown

源文件是可下载 PDF 的，不要用正则/pymupdf 抽数当终稿：下载到 `downloads/`，调用本机 `mineru-pdf-extractor` skill，**最终结果是 Markdown**（stdout + `downloads/<文件>.md`）。唯一例外是 `semi wsts forecast`：它用 pymupdf 解析预测稿的 Forecast Summary 表，结构固定，输出结构化行。

```bash
python scripts/tech.py pdf wsts-forecast
python scripts/tech.py pdf sia
python scripts/tech.py pdf seaj-wwsems
python scripts/tech.py pdf taiwan-value
python scripts/tech.py pdf caict --url <信通院白皮书PDF直链>
python scripts/tech.py pdf --url <任意公开PDF直链>
python scripts/tech.py pdf --file downloads/xxx.pdf --out downloads/xxx.md
```

MinerU Token 只写在 mineru skill 的 `config.json`，本 skill 不另存。

## 前置

- Python 3.10+，`pip install -r requirements.txt`。`xlrd` 必需（SEAJ 历史文件是 `.xls`）。
- Cloudflare 按上文「Cloudflare 拦截」处理，用本机已安装的 Google Chrome。
- 需 Key 的命令（`semi fred`、`ai power --source eia`、`semi sa *`）先 `config set`，见 `references/api-keys.md`。`semi sa *` 可不配：匿名 GET 20 次/天、仅当前快照；免费 Key 100 次/天、历史约 3 点/30 天。本 skill 只走 GET，一次命令 1 次请求。
- SEC 命令（`ai capex`、`ai rpo`、`ai chip`、`ai nvda`、`ai cloud --who us`）无需 Key，请求带 User-Agent，间隔 0.4 秒，取多家时耗时数十秒。
- 输出 `--format json|csv|excel`，csv/excel 必须加 `--out <路径>`。
