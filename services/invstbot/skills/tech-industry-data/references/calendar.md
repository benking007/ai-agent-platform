# 科技数据发布日历

时滞为典型值（以官网实际发布为准）。「周期」列与 `catalog` 的 `cycle` 字段一致，**以全球半导体销售额（WSTS）为参照**：先行 = 领先于芯片销售，同步 = 与销售同期，滞后 = 落后于销售。周期位置不是发布时点：韩国 MOTIE 速报发布最早，但测的是当月出口，属于同步；设备销售滞后于价格盈利，领先的是下一轮产能。

## 月度（A 层，景气判断主力）

| 典型发布时间 | 数据 | 周期 | 修订 | 命令 |
|--------------|------|------|------|------|
| 每月 1 日 | 韩国 MOTIE 进出口动向（上月） | 同步 | 速报，终值看关税厅 | `semi korea motie` |
| 次月中旬 | 韩国关税厅 HS 月度终值 | 同步 | 终值 | `semi korea exports --kind monthly --hs 8542` |
| 次月约 10 日 | 台积电月营收 | 同步 | 当年数未经审计，含汇率影响 | `semi tsmc` |
| 次月约 20 日 | 台湾外销订单 | 先行 | 少量修订 | `semi taiwan orders` |
| 次月约 15 日 | NBS 规模以上工业产量（1—2 月合并于 3 月发布） | 同步 | 基本不修订 | `nbs` |
| 次月中下旬 | MIIT 电子信息制造业、软件业运行情况 | 同步 | 累计到当月 | `cn electronics` / `cn software` |
| 次月约 20 日 | MIIT 通信业经济运行 | 同步 | 累计值 | `miit telecom` |
| 次月中下旬 | 中电联 CNECI 用电指数 | 同步 | 指数，不是电量 | `cn power` |
| 次月 | 信通院国内手机市场运行分析 | 同步 | 国内出货 | `cn phone` |
| 次月约 20 日 | 中国海关英文快讯 | 同步 | 美元，不含 HS 8486 | `cn customs` |
| 次月下旬 | SEAJ 日本制设备销售 | 滞后 | 3MMA 会随新月更新 | `semi seaj billings` |
| 约 T+5 周 | WSTS 月度销售 | 同步 | 会修订前期 | `semi wsts billings` |
| 约 T+5 周（月初） | SIA 月度新闻稿 | 同步 | 随 WSTS 修订 | `semi sia monthly` |
| 约 T+5~6 周 | IPC 北美 PCB B2B | 先行 | — | `ipc btb` |
| 次月中下旬 | FRED 美国工业生产 | 同步 | 会修订 | `semi fred` |
| 约 T+2 个月 | EIA 州级商业部门售电量 | 同步 | 会修订 | `ai power --source eia` |

## 季度

| 典型发布时间 | 数据 | 周期 | 命令 |
|--------------|------|------|------|
| 季后约 4 周 | 美股四云财报（10-Q/10-K）：资本开支 | 同步 | `ai capex --who us4` |
| 季后约 4 周 | 微软、甲骨文、谷歌剩余履约义务（10-Q/10-K） | 先行 | `ai rpo` |
| 季后约 4~6 周 | 英伟达、AMD、博通、美光、英特尔、应用材料、科磊财报（财年不同，期末日各异） | 同步 | `ai chip` |
| 每年 2 月、5 月、8 月、11 月下旬 | 英伟达业绩稿（含下一季指引） | 同步 | `ai nvda` |
| 季后约 4 周 | 谷歌、亚马逊、微软业绩稿（8-K）：云收入 | 同步 | `ai cloud --who us` |
| 季后约 6~10 周 | 腾讯业绩 | 同步 | `ai capex --who tencent` |
| 季后约 4~8 周 | 阿里业绩稿（财年截至 3 月） | 同步 | `ai capex --who alibaba` / `ai cloud --who alibaba` |
| 季后约 4~8 周 | 百度 6-K 业绩稿 | 同步 | `ai capex --who baidu` / `ai cloud --who baidu` |
| 季后约 3~4 周 | 三大运营商季度运营数据 | 滞后 | `cn operators` |
| 季后 1~2 周 | IDC 手机 / PC 初值 | 同步 | `idc smartphone` / `idc pc` |
| 季后 2~3 个月 | IDC 服务器 / AI 服务器 | 同步 | `idc server` / `idc aiserver` |
| 季后 2~6 周 | Counterpoint 手机 / 折叠屏 | 同步 | `counterpoint *` |
| 季后约 4~6 周 | Synergy 云市场 | 同步 | `synergy cloud` |
| 季后约 6~8 周 | Dell'Oro 电信设备 / 交换 | 同步 | `delloro *` |
| 季后约 2 个月 | TrendForce 代工/存储营收排名 | 滞后 | `semi share` |
| 季后约 2 个月 | SEMI 全球设备 billings | 滞后 | `semi semi billings` |
| 季后约 2 个月 | SEMI 硅片出货 | 同步 | `semi semi wafer` |
| 季后约 2 个月 | TSIA 台湾 IC 产值 | 同步 | `semi taiwan value` |
| 季后约 2 个月 | JPR PC 显卡出货 | 同步 | `ai gpu` |

## 年度 / 不定期

| 时间 | 数据 | 命令 |
|------|------|------|
| 约 6 月初 / 12 月初 | WSTS 春季 / 秋季展望（区域与产品类别表） | `semi wsts forecast`、`pdf wsts-forecast` |
| 7 月 / 12 月 | SEMI 年中 / 年末设备预测 | `semi semi forecast` |
| 1 月初值、4~5 月终值 | Gartner 半导体厂商营收排名 | `semi gartner` |
| 每年 2~3 月（MWC） | GSMA Mobile Economy | `gsma mobile` |
| 不定期 | TrendForce CoWoS / HBM / 液冷 / PCB 稿 | `ai cowos\|hbm\|cooling\|pcb` |
| 不定期 | LightCounting / Yole / Omdia 稿 | `lightcounting *` / `yole *` / `omdia *` |
| 不定期（发布会） | 国家数据局词元、智算规模 | `ai token` / `ai eflops` |
| 不定期 | IEA Energy and AI、LBNL 数据中心报告 | `ai power --source iea\|lbnl` |
