# 指标字段与口径说明

## 数据质量分层

| 层级 | 含义 | 本 SKILL 里的源 | 用法 |
|------|------|----------------|------|
| A | 官方连续序列 | NBS、工信部（电子/软件/通信）、中电联 CNECI、信通院手机月报、运营商季度 IR、海关英文快讯、WSTS 月度、SIA、MOTIE、韩国关税厅、台湾经济部、TSIA、SEAJ、SEMI 硅片、IPC、SEC XBRL（capex、RPO、半导体公司财报）、台积电月营收、EIA、FRED、Eurostat | 可算同比环比、画趋势 |
| B | 免费新闻稿快照 | IDC（含 `--site cn`）、Counterpoint、TrendForce、Synergy、Dell'Oro、LightCounting、Yole、Omdia、GSMA、JPR、SEMI 设备稿、WSTS 预测表、Silicon Analysts、CSET/ETO | 只引用稿件数字与期次；不同期稿件不拼序列，不自行算增速 |
| C | PDF / 手动另存 / 公司业绩稿 | IEA、LBNL、国家数据局、Gartner、英伟达与美国云厂商 8-K 业绩稿、阿里/百度/腾讯业绩稿、信通院白皮书 | 同 B，另注报告名与发布日期。手机月报不是这一层 |

## 指标角色

不同角色测的不是同一件事，不可互相替代。`catalog` 的 `role` 字段即此分类。

| 角色 | 测的是什么 | 代表命令 |
|------|-----------|----------|
| 量 | 产量、出货台数等实物量 | `nbs`、`idc server\|smartphone\|pc`、`panel *`、`ai gpu`、`ai token` |
| 金额 | 销售额、出口额、营收等名义金额，**含价格效应**，不能读成出货量 | `semi wsts billings`、`semi sia monthly`、`semi korea motie`、`semi tsmc`、`ai nvda`、`ai cloud`、`cn customs`、`idc aiserver` |
| 订单 | 尚未交付的需求 | `semi taiwan orders`、`ipc btb`、`ai rpo` |
| 库存 | 库存水平或库存天数 | `ai chip`（公司口径，库存天数自行计算） |
| 产能资本开支 | 扩产与投资 | `ai capex`、`semi seaj billings`、`semi semi billings`、`ai cowos`、`ai hbm`、`semi sa fabs` |
| 格局 | 谁占多少 | `semi share`、`semi gartner`、`counterpoint *`、`synergy cloud` |
| 价格 | 价格 | `semi sa hbm-pricing\|wafer-pricing`（第三方估算）；没有 DRAM/NAND 现货和合约价 |
| 基础设施 | 建设进度、用电 | `miit telecom`、`ai eflops`、`gsma 5g`、`ai cooling`、`ai power`、`cn power` |
| 预测 | 机构展望 | `semi wsts forecast`、`yole *`、`ai pcb` |

### 周期位置的定义

`catalog` 的 `cycle` 字段以**全球半导体销售额（WSTS）**为参照：先行 = 领先于芯片销售，同步 = 与销售同期，滞后 = 落后于销售。**不是发布时点**，发布早晚见 `calendar.md`。

- 先行：台湾外销订单、IPC B2B、云厂商积压订单（RPO）、CoWoS 与 HBM 产能规划。
- 同步：WSTS、SIA、韩国 MOTIE（发布最早，但测的是当月出口）、台积电月营收、云厂商资本开支、各类出货。
- 滞后：设备销售（SEAJ、SEMI）和设备厂财报，它们领先的是下一轮产能；厂商营收市占稿；GSMA 年度数据。
- 无周期位置（`—`）：预测稿、份额快照、产能估算。

### 最容易写错的同名指标

- **手机产量 ≠ 手机出货。** `nbs --item phone` 是中国境内规模以上工业**生产**（含出口），IDC/Counterpoint 是**全球市场出货**。
- **IDC ≠ Counterpoint。** 口径、样本、调整方法不同，只能并述方向，不拼接。
- **金额 ≠ 出货量。** 韩国出口、WSTS、台积电营收、海关金额都含价格；存储涨价会把它们整体抬高。
- **B2B 比率 ≠ 出货量。** IPC book-to-bill 是北美 PCB 滚动三个月的订单出货比，以军工、航空、医疗、工业为主，不是绝对产量，不代表全球和消费电子 PCB。
- **AI 口径**：`ai capex` 是财报现金 capex，不含融资租赁和管理层指引，同比含存储涨价，不是 AI 专用开支。美元不与人民币加总。阿里、腾讯、百度三家人民币也不加总（阿里财年截至 3 月）。`ai token` 与 `ai eflops` 不是同一指标。`idc aiserver` 金额 ≠ `idc server` 台数。EIA 售电量实测（商业部门含办公零售）、IEA 全球 TWh、LBNL 美国 TWh、中电联用电指数（2020=100）是四套，不相加。`ai gpu` 是 PC 显卡。`ai hbm` 供需稿 ≠ `semi share --segment hbm` 市占。
- **云收入**：美国三家是分部口径。微软云含 Microsoft 365 商业云，不等于 Azure；谷歌云、AWS 是各自分部。与国内云收入币种不同，不加总。
- **国内口径**：NBS 和工信部电子制造业是规上；软件业是重点软件企业。海关金额是美元，NBS 是实物量，不相除当单价。信通院是国内出货，不是产量。运营商三家单位不同，不加总。
- **WSTS ≠ SIA。** WSTS 月度实际，SIA 是 3MMA，不拼成一条序列。

## nbs 字段

| 字段 | 含义 | 注意 |
|------|------|------|
| `item` | `ic` / `phone` / `pc` / `tv` / `robot` / `service_robot` | `--item all` 含以上六项。光电子器件、光缆不在月度快报里 |
| `name` / `unit` | 产品名与单位 | 集成电路 亿块；手机 万部；微型计算机 万台；彩电 万台；工业机器人、服务机器人 套 |
| `period` | `YYYY-MM` | 1—2 月合并发表，`period=YYYY-02`，`coverage=jan_feb` |
| `value` | 当月产量 | 规模以上工业 |
| `yoy_pct` | 当月同比 | % |
| `ytd_value` / `ytd_yoy_pct` | 累计产量 / 累计同比 | |

## miit telecom 字段

| 字段 | 含义 | 单位 | 注意 |
|------|------|------|------|
| `mobile_users_100mn` | 移动电话用户总数 | 亿户 | 累计 |
| `5g_users_100mn` | 5G移动电话用户 | 亿户 | 累计，已开通5G |
| `broadband_users_100mn` | 固定宽带接入用户 | 亿户 | 累计 |
| `gigabit_users_100mn` | 1000Mbps 及以上固定宽带用户 | 亿户 | 累计。不是万户 |
| `5g_base_stations_10k` | 5G基站总数 | 万个 | 累计建成开通 |
| `telecom_revenue_100mn` | 电信业务收入 | 亿元 | 原文「万亿元」已乘 10000 |
| `telecom_revenue_yoy_pct` | 电信业务收入同比 | % | 下降为负 |
| `mobile_traffic_100mn_gb` | 移动互联网累计流量 | 亿 GB | |
| `mobile_traffic_yoy_pct` | 流量同比 | % | |
| `iot_users_100mn` | 移动物联网终端用户 | 亿户 | 稿件写「蜂窝」或「移动」都收。云计算、5G-A 原文没有就不补 |

## cn electronics 字段

工信部《电子信息制造业运行情况》，规上，累计到当月（`coverage=ytd_through_period`）。金额单位亿元。增加值只有同比。

| 字段 | 含义 |
|------|------|
| `value_added_yoy_pct` / `value_added_month_yoy_pct` | 增加值累计同比 / 当月同比 |
| `revenue_100mn` / `revenue_yoy_pct` | 营收（亿元）/ 累计同比 |
| `profit_100mn` / `profit_yoy_pct` | 利润（亿元）/ 累计同比。原文「1.1倍」记为 110 |
| `export_delivery_yoy_pct` | 出口交货值累计同比 |
| `fai_yoy_pct` | 固定资产投资累计同比 |

## cn software 字段

工信部《软件和信息技术服务业运行情况》，重点软件企业，累计到当月。收入、利润单位亿元，出口单位亿美元。

| 字段 | 含义 |
|------|------|
| `revenue_100mn` / `revenue_yoy_pct` | 软件业务收入 / 同比 |
| `profit_100mn` / `profit_yoy_pct` | 利润 / 同比 |
| `export_usd_100mn` / `export_yoy_pct` | 软件出口 / 同比 |
| `cloud_bigdata_100mn` | 云计算与大数据合计。原文只给同比和占比时，绝对额为空 |
| `cloud_bigdata_yoy_pct` / `cloud_bigdata_share_of_it_pct` | 合计同比 / 占信息技术服务收入比重 |
| `ic_design_yoy_pct` | 集成电路设计收入同比 |

## cn customs 字段

海关总署英文快讯里的重点商品表，与中文站是同一张表。金额原表是百万美元，`*_usd_100mn` 为亿美元（百万美元/100）。同比是累计同比。不含 HS 8486。

| 字段 | 含义 |
|------|------|
| `item` | `ic` 集成电路（数量单位亿个）/ `phone` 手机（万台）/ `adp` 自动数据处理设备（数量单位原表为「-」） |
| `flow` | `exports` / `imports` |
| `month_qty` / `month_value_usd_mn` | 当月数量 / 当月金额（百万美元） |
| `ytd_qty` / `ytd_value_usd_mn` | 累计数量 / 累计金额 |
| `ytd_yoy_qty_pct` / `ytd_yoy_value_pct` | 累计数量同比 / 累计金额同比 |

## cn power 字段

中电联 CNECI。「信息传输、软件和信息技术服务业」用电指数，`base=2020=100`。不是 TWh，含数据中心和 5G，不是数据中心专用电量。

| 字段 | 含义 |
|------|------|
| `it_power_index` | 当月指数 |
| `vs_2020_pct` | 比 2020 年基期 |
| `cagr_pct` | 年均增长 |
| `yoy_pct` | 同比 |

## cn phone 字段

信通院《国内手机市场运行分析报告》，国内出货，万部。累计句有的月份没有，对应字段为空。

| 字段 | 含义 |
|------|------|
| `shipments_10k` / `shipments_yoy_pct` | 当月出货 / 同比 |
| `5g_shipments_10k` / `5g_share_pct` | 5G 手机出货 / 占当月出货 |
| `domestic_brand_10k` / `domestic_brand_share_pct` | 国产品牌出货 / 占比 |
| `smartphone_10k` / `smartphone_share_pct` | 智能手机出货 / 占比 |
| `ytd_shipments_10k` / `ytd_yoy_pct` | 累计出货 / 累计同比 |

## cn operators 字段

长表：`vendor`、`period`、`field`、`value`。2025 年起没有月度运营数据，取季度 IR。三家不加总。

| 公司 | 期次 | 单位 |
|------|------|------|
| 中国移动 | `2026年第一季度` 这种表头 | 用户为亿户，营运收入为亿元 |
| 中国电信 | `2026Q2` | 百万户 |
| 中国联通 | `YYYY-MM`（季末月） | 百万 |

移动字段含移动客户、5G、宽带、物联网卡、营运收入。电信为用户类六项。联通为连接用户、5G、物联网、联通云客户。

## ai cloud 字段（美国：`--who us|aws|gcp|msft`）

来自 SEC 8-K 业绩稿（Exhibit 99.1），美元十亿元，分部口径。

| 字段 | 含义 | 注意 |
|------|------|------|
| `ticker` / `vendor` / `segment` | 公司与分部 | MSFT = Microsoft Cloud（含 Microsoft 365 商业云）；GOOGL = Google Cloud；AMZN = AWS |
| `revenue_usd_bn` / `yoy_pct` | 分部单季收入 / 同比 | 稿件原句 |
| `azure_yoy_pct` | Azure 同比 | 仅微软，只披露增速，不披露金额 |
| `commercial_rpo_usd_bn` | 微软商业剩余履约义务 | 仅微软，商业口径，比 `ai rpo` 的全公司口径小 |
| `calendar_q` / `period_end` / `filed` / `url` | 期次与原文 | 微软财年截至 6 月，按期末月归日历季 |

三家可并述，不要当成同一产品；正则抽不出的字段留空，按 SKILL.md「正则抽不出时读全文」读 `url`。

## ai cloud 字段（国内：`--who alibaba|baidu`）

人民币十亿元，不加总。

| 字段 | 含义 |
|------|------|
| `cloud_revenue_rmb_bn` | 阿里：AI Cloud and Compute Services，或旧称 Cloud Intelligence Group。百度：AI Cloud Infra，不是智能云全口径 |
| `cloud_yoy_pct` | 稿件给出的同比 |
| `calendar_q` | 阿里按 quarter ended 归日历季。百度按业绩稿季度 |

## idc 出货字段

| 字段 | 含义 | 单位 | 注意 |
|------|------|------|------|
| `market_mn` | 市场总出货量 | 百万台 | 季度，preliminary |
| `shipments_mn` | 各厂商出货量 | 百万台 | |
| `share_pct` | 市占率 | % | |
| `yoy_pct` | 同比增速 | % | 负值为下降 |
| `quarter` | 统计季度 | 如 `2026Q2` | |

- `smartphone`：全球智能手机出货量，不含功能机
- `pc`：含台式/笔记本/工作站；平板单独统计
- `server`：台数；AI 服务器占比在稿件文字中，不在字段里
- `aiserver`：优先抽 AI 基础设施/加速服务器**金额**（`market_usd_bn`、`gpu_server_usd_bn`）
- `--site cn`：中国稿。`market_usd_bn` 只取正文里的「亿美元」，同比只取该金额后 180 字内的百分数。「超过一倍」留空。不与全球稿拼接
- IDC 与 Omdia（Canalys）口径不同，不可拼接

## counterpoint 字段

与 idc 同字段结构，segment：
- `smartphone`：品牌市占更细（比 IDC 多拆子品牌）
- `foldable`：折叠屏手机总量 + 三星/华为/摩托等市占
- `xr`：AR/VR/MR 头显出货

## panel 字段（TrendForce）

| 字段 | 含义 | 单位 |
|------|------|------|
| `total_shipments_mn` | 面板出货总量 | 百万片/台 |
| `yoy_pct` | 同比 | % |
| `vendor` | 面板厂商 | BOE/CSOT/AUO/Innolux等 |
| `share_pct` | 厂商市占 | % |

segment：`tv` 大尺寸 TV 面板；`monitor` IT/显示器面板；`mobile` 小尺寸 OLED/LCD；`all` 全部。

## ipc btb 字段

| 字段 | 含义 | 单位 | 注意 |
|------|------|------|------|
| `book_to_bill` | B2B比率 | 倍 | >1 扩张，<1 收缩 |
| `shipments_usd_mn` | 当月出货额 | 百万美元 | |
| `bookings_usd_mn` | 当月订单额 | 百万美元 | |
| `yoy_pct` | 同比 | % | |

北美口径（美国+加拿大），不是全球。

## synergy cloud 字段

| 字段 | 含义 | 单位 | 注意 |
|------|------|------|------|
| `market_usd_bn` | 市场规模 | 十亿美元 | 季度 IaaS+PaaS+Hosted Private Cloud |
| `yoy_pct` | 同比 | % | |
| `vendor` | 云厂商 | AWS/Azure/Google/阿里等 | |
| `share_pct` | 市占 | % | |

## delloro 字段

| 字段 | 含义 | 单位 |
|------|------|------|
| `market_usd_bn` | 市场规模 | 十亿美元，季度 |
| `yoy_pct` | 同比 | % |
| `vendor` | 设备商 | Ericsson/Nokia/Huawei等 |
| `share_pct` | 市占 | % |

segment：`telecom` RAN+核心网+传输；`network` 企业以太网交换机+WLAN；`datacenter` 数据中心网络；`switch` 数据中心交换/800G/InfiniBand。

## ai capex 字段

| 字段 | 含义 | 注意 |
|------|------|------|
| `quarter_usd_bn` | 单季现金 capex | 由 XBRL 事实自行推出：80–105 天的事实直接取；累计事实（前三月、前六月、前九月、全年）减去同起点的上一段，Q4 = 全年 − 前九个月。同一区间多次申报取最新 |
| `basis` | 单季的推导方式 | 如「全年减九个月累计」 |
| `xbrl_tag` / `form` / `filed` | 标签、表单、申报日 | |
| `calendar_q` | 期间截止日回退 45 天所在的日历季 | MSFT/ORCL 财年不是自然年；与 SEC frame 的归季一致 |
| `capex_rmb_bn` | 腾讯、阿里、百度的人民币资本开支 | 不与美元加总，三家也不加总。阿里来自业绩 PDF 的 capital expenditures 句（百万元人民币÷1000）。百度来自 6-K 自由现金流调节表的 Baidu, Inc. 列（百万元÷1000），同比用同表上年同期列 |
| `yoy_pct` | 同比 | 阿里用稿件原句。百度由同表两列计算 |
| 北美四云合计 | MSFT+AMZN+GOOGL+META 单季相加 | 缺一家该季不输出 |

SEC 标签：AMZN 用 `PaymentsToAcquireProductiveAssets`，其余用 `PaymentsToAcquirePropertyPlantAndEquipment`。现金购买 PP&E，不含融资租赁新增，不含管理层指引，不含甲骨文和 CoreWeave；同比含存储和元器件涨价。`--who` 也可单取 MSFT / AMZN / GOOGL / META / ORCL。

## ai rpo 字段

微软、甲骨文、谷歌的剩余履约义务（已签约未确认收入），SEC XBRL 时点值，美元十亿元。先行指标，领先收入。

| 字段 | 含义 | 注意 |
|------|------|------|
| `rpo_usd_bn` | 期末剩余履约义务 | 全产品线，不只是 AI；微软是全公司口径 |
| `yoy_pct` | 与上年同期末相比 | |
| `ticker` / `vendor` / `calendar_q` / `period_end` / `form` / `filed` | 公司与期次 | |

## ai chip 字段

英伟达、AMD、博通、美光、英特尔、应用材料、科磊的单季财报，SEC XBRL。公司口径，不是行业。

| 字段 | 含义 | 注意 |
|------|------|------|
| `revenue_usd_bn` / `revenue_yoy_pct` | 单季营收 / 同比 | 单季推导方式同 `ai capex` |
| `gross_margin_pct` | 毛利率 | 营收与营业成本自行计算。美光毛利率是存储价格的财报印证，不是现货价 |
| `inventory_usd_bn` | 期末库存 | 时点值 |
| `inventory_days` | 库存天数 | 期末库存 / 当季营业成本 × 91.25，自行计算 |
| `calendar_q` / `period_end` | 期次 | 财年不同，按期间中点归季；以 `period_end` 为准 |

## ai nvda 字段

英伟达 SEC 8-K 业绩稿（Exhibit 99.1），美元十亿元，财年截至 1 月。

| 字段 | 含义 | 注意 |
|------|------|------|
| `revenue_usd_bn` / `revenue_qoq_pct` / `revenue_yoy_pct` | 总营收 / 环比 / 同比 | 稿件原句 |
| `datacenter_usd_bn` / `datacenter_yoy_pct` | 数据中心营收 / 同比 | 英伟达自己的分部口径，含计算和网络。2027 财年起分部披露调整，跨该节点比较以原文为准 |
| `next_q_revenue_guide_usd_bn` / `guide_range_pct` | 管理层对下一季总营收的指引 / 上下浮动 | 少数公开的前瞻数 |
| `calendar_q` / `period_end` / `filed` / `url` | 期次与原文 | |

## semi tsmc 字段

台积电投资人页的合并月营收。当年数未经审计，含汇率影响。

| 字段 | 含义 |
|------|------|
| `period` | `YYYY-MM` |
| `revenue_twd_mn` | 月营收，百万新台币 |
| `yoy_pct` | 同比，页面给出 |
| `mom_pct` | 环比，自行计算 |

## ai token / eflops 字段

| 字段 | 含义 | 单位 |
|------|------|------|
| `daily_token_trillion` | 日均词元调用 | 万亿次/日 |
| `annual_token_trillion` | 全年词元调用 | 万亿次/年 |
| `china_ai_compute_eflops` | 全国智算规模 | EFLOPS（万 PFLOPS×10） |
| `monitored_ai_compute_eflops` | 纳入监测的智算 | EFLOPS |

数字来自国家数据局官网转载的发布会/调查报告，不是月度 API。

## ai cooling / cowos / hbm / pcb

TrendForce presscenter 免费稿抽数。液冷是 **AI 芯片渗透率**。CoWoS 是晶圆月产能与供需缺口。HBM 是晶圆投入/位元供给占比，不是厂商市占。

## ai power

| `--source` | 口径 |
|------------|------|
| `iea` | 全球数据中心用电 TWh（IEA Energy and AI 官方 PDF） |
| `lbnl` | **美国**数据中心用电 TWh（LBNL-2001637 官方 PDF） |
| `eia` | 州级**商业部门**零售售电量实测，百万千瓦时（EIA API v2，需 `EIA_API_KEY`）。`--state VA,TX,US`，US 为全国合计 |

三套口径不可相加、不可拼接。`eia` 的商业部门含办公、零售和数据中心，不是数据中心专用电量；弗吉尼亚、得克萨斯是数据中心集中州，只能作为负荷变化的方向参照。字段：`state`、`sector`、`period`（`YYYY-MM`）、`sales_million_kwh`、`yoy_pct`（自行计算）。

## semi 主要字段

- `semi wsts billings`：四区月度销售额，百万美元，金额含价格，按开票地分区；`--series 3mma` 为三月移动平均。
- `semi wsts forecast`：预测稿 Forecast Summary 表。字段 `season`、`scope`（region|product|total）、`name`、`year`、`basis`（forecast|actual）、`usd_mn`、`yoy_pct`、`pdf`。产品含存储、逻辑、模拟、微处理器、分立、光电、传感器；`Integrated Circuits` 是模拟+微处理器+逻辑+存储的小计，不与各产品再相加。只有年度，没有月度实际。
- `semi sia monthly`：五区（含 China）3MMA。
- `semi korea motie`：半导体出口金额与同比（速报）；`korea exports --kind monthly --hs 8542` 为关税厅终值。
- `semi taiwan orders`：外销接单金额，接单不是出货；`taiwan value`：IC 产值（设计/制造/封测），亿新台币。
- `semi seaj billings`：日本制设备销售 3MMA，百万日元。
- `semi share`：TrendForce 季度营收市占快照。
