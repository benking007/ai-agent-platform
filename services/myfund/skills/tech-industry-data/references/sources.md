# 数据源核实（2026-10）

只封装官方网站、免费新闻稿、协会/政府公开数据。不换源凑数。分层含义见 `series.md`。

## A 官方连续序列

| 源 | 入口 | Key | 限制 | 命令 |
|----|------|-----|------|------|
| NBS 规模以上工业产量 | https://www.stats.gov.cn/sj/zxfb/ | 无 | 新闻稿 HTML 表格；1—2 月合并。含工业机器人、服务机器人 | `nbs --item ic\|phone\|pc\|tv\|robot\|service_robot\|all` |
| MIIT 电子信息制造业运行情况 | https://www.miit.gov.cn/jgsj/yxj/ | 无 | 栏目页是前端壳，列表走 jpaas 接口。规上，累计到当月 | `cn electronics` |
| MIIT 软件业运行情况 | https://www.miit.gov.cn/jgsj/yxj/ | 无 | 同上。重点软件企业 | `cn software` |
| MIIT 通信业统计月报 | https://www.miit.gov.cn/gxsj/tjfx/txy/ | 无 | 用户、基站、流量、物联网为累计值 | `miit telecom` |
| 中电联 CNECI | https://www.chinapower.org.cn/search?keyword=CNECI | 无 | 信息传输业用电指数，2020=100，不是 TWh | `cn power` |
| 信通院手机月报 | https://gma.caict.ac.cn/plat/news | 无 | 官网 caict.ac.cn 脚本访问被拦，用同一机构的 gma 列表 | `cn phone` |
| 运营商季度 IR | chinamobileltd.com / chinatelecom-h.com / chinaunicom.com.hk | 无 | 2025 年起无月度运营数据。三家单位不同 | `cn operators` |
| WSTS Blue Book 历史 | wsts.org | 无 | 四区月度实际 | `semi wsts billings` |
| SIA 月度新闻稿 | semiconductors.org | 无 | 五区 3MMA | `semi sia monthly` |
| 韩国 MOTIE 进出口动向 | motie.go.kr | 无 | 速报，终值看关税厅 | `semi korea motie` |
| 韩国关税厅贸易统计 | https://tradedata.go.kr/cts/index_eng.do | 无 | 英文站 By H.S. Code。两位编码会展开该章下全部四位品目。金额为千美元 | `semi korea exports` |
| 台湾经济部外销订单 | data.gov.tw | 无 | 本机 Chrome 打开对应数据集页，再下载该页品检 CSV。电子产品 16362，资讯通信 16361，总额 6845。经济部原站 `service.moea.gov.tw` 为 Cloudflare 硬拦截。开放数据没有积体电路分项 | `semi taiwan orders` |
| TSIA/工研院 IC 产值 | tsia.org.tw | 无 | 季度 | `semi taiwan value` |
| SEAJ | seaj.or.jp | 无 | 历史文件 `.xls`，需 xlrd | `semi seaj billings` |
| SEMI 硅片 | semi.org | 无 | 季度 MSI | `semi semi wafer` |
| IPC 北美 PCB | https://www.ipc.org/ipc-releases-north-america-pcb-statistics-report | 无 | 北美口径 | `ipc btb` |
| SEC EDGAR companyconcept | https://data.sec.gov/api/xbrl/companyconcept/ | 无 | 须带 UA，限速 0.4 秒/次；10-Q 为累计，脚本用累计事实相减拆单季（Q4 = 全年 − 前九个月）。共用模块 `providers/sec.py` | `ai capex`、`ai rpo`、`ai chip` |
| 台积电月营收 | https://investor.tsmc.com/english/monthly-revenue/ | 无 | 投资人页 HTML，新台币，当年未经审计，含汇率影响；只收台积电一家 | `semi tsmc` |
| EIA 零售售电量 | https://api.eia.gov/v2/electricity/retail-sales/data/ | `EIA_API_KEY`（免费） | 商业部门，州级，月度；含办公零售，不是数据中心专用 | `ai power --source eia` |
| 中国海关英文快讯 | http://english.customs.gov.cn/Statistics/Statistics | 无 | 中文站脚本访问被拦。同一张重点商品表：集成电路、手机、自动数据处理设备。不含 HS 8486 | `cn customs` |
| FRED / Eurostat | 各官网 API | FRED 见 api-keys.md；Eurostat 无 | — | `semi fred` / `semi eurostat ip` / `semi trade eurostat` |

## B 免费新闻稿快照

| 源 | 入口 | 限制 | 命令 |
|----|------|------|------|
| IDC | WP REST `/wp-json/wp/v2/press-release` | 不含 Tracker 付费库。`--site cn` 只引用中国稿 | `idc *` |
| Counterpoint | WP REST `/wp-json/wp/v2/posts` | 不含 Market Monitor | `counterpoint *` |
| TrendForce | https://www.trendforce.com/presscenter/news | 不含付费 Research | `panel trendforce`、`ai cooling\|cowos\|hbm\|pcb`、`semi share` |
| Omdia | https://omdia.tech.informa.com/pr | 可能 Cloudflare；Canalys 已并入 | `panel omdia`、`omdia *` |
| Synergy Research | https://www.srgresearch.com/articles | 可能 Cloudflare | `synergy *` |
| Dell'Oro | https://www.delloro.com/news/ | 可能 Cloudflare | `delloro *` |
| LightCounting | https://www.lightcounting.com/ 首页的 Research Notes（/research-note/） | 可能 Cloudflare。/news/ 已下线 | `lightcounting *` |
| Yole | https://www.yolegroup.com/press-releases/ | 可能 Cloudflare | `yole *` |
| GSMA Intelligence | gsma.com newsroom | 可能 Cloudflare | `gsma *` |
| Jon Peddie Research | https://www.jonpeddie.com/news/ | PC 显卡，不是训练卡 | `ai gpu` |
| SEMI 设备稿 | semi.org 新闻稿 | 季度/年度预测稿 | `semi semi billings\|forecast` |
| WSTS 预测稿 | wsts.org 春季/秋季 Forecast PDF | 取 Forecast Summary 表（pymupdf 解析），只有年度，没有月度实际 | `semi wsts forecast` |
| Silicon Analysts | siliconanalysts.com | 第三方估算。匿名 GET 20 次/天仅快照；免费 Key GET 100 次/天、历史约 3 点/30 天；Pro 10000 次/小时。本 skill 只走 GET | `semi sa *` |
| CSET/ETO | eto.tech | 结构快照 | `semi chain` |

## C PDF / 手动另存

| 源 | 入口 | 限制 | 命令 |
|----|------|------|------|
| 国家数据局媒体声音 | https://www.nda.gov.cn/sjj/swdt/mtsy/ | 无 JSON API；解析转载稿 | `ai token` / `ai eflops` |
| IEA Energy and AI | https://iea.blob.core.windows.net/assets/ed0483fd-aab4-4cf9-b25a-5aa362b56a2f/EnergyandAI.pdf | Excel 要登录，不取 | `ai power --source iea` |
| LBNL-2001637 | https://escholarship.org/content/qt32d6m0d1/qt32d6m0d1.pdf | 美国口径 | `ai power --source lbnl` |
| 英伟达业绩稿 | SEC EDGAR 8-K Item 2.02 的 Exhibit 99.1 | 经 submissions API 找到最近 8-K，再抽取标题句。公司改写措辞会缺字段，缺的留空，按 `url` 读原文 | `ai nvda` |
| 谷歌 / 亚马逊 / 微软业绩稿 | SEC EDGAR 8-K Item 2.02 的 Exhibit 99.1 | 同上。微软 Azure 只披露增速；分部口径 | `ai cloud --who us\|aws\|gcp\|msft` |
| 腾讯 IR 业绩 PDF | https://www.tencent.com/en-us/investors.html | 机器人墙，本机 Chrome 下载。云收入只在稿件单列 cloud 时给出，金融科技及企业服务不代替云 | `ai capex --who tencent` |
| 阿里业绩稿 | https://www.alibabagroup.com/en-US/ir-financial-reports-quarterly-results | 页面内嵌 Results.pdf。演示稿没有资本开支句就跳过 | `ai capex --who alibaba`、`ai cloud --who alibaba` |
| 百度 6-K | https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001329099&type=6-K | ir.baidu.com 脚本访问被拦。取 EX-99 业绩稿，不用年报 XBRL 当单季 | `ai capex --who baidu`、`ai cloud --who baidu` |
| Gartner newsroom | gartner.com/en/newsroom | Cloudflare，先 save | `semi gartner *` |
| 信通院白皮书 | caict.ac.cn | 目录页 WAF，必须给 PDF 直链 | `pdf caict --url` |
| WSTS/SIA/SEAJ/TSIA PDF | 各官网 | MinerU 转 Markdown | `pdf *` |
