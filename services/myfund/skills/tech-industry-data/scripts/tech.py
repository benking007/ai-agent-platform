#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科技行业产业数据 CLI。只跑本脚本，不换源。
按产业链组织：L0 景气 / L1 半导体上游 / L2 元器件 / L3 整机 / L4 基础设施 / L5 软件与应用 / X 跨境贸易。每条标注国内或海外。
半导体数据由内置的 `semi` 子命令（semi_dispatch.py）提供。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from providers import common
from providers import miit_telecom as miit_tel_p
from providers import nbs_elec as nbs_p
from providers import panel as panel_p
from providers import idc_tech as idc_p
from providers import counterpoint as cp_p
from providers import synergy as syn_p
from providers import ipc_btb as ipc_p
from providers import delloro as delloro_p
from providers import yole as yole_p
from providers import gsma as gsma_p
from providers import lightcounting as lc_p
from providers import omdia_tech as omdia_p
from providers import pdf_md as pdf_p
from providers import csp_capex as csp_p
from providers import us_ai as us_ai_p
from providers import nda_ai as nda_p
from providers import tf_ai as tf_ai_p
from providers import aidc_power as aidc_p
from providers import gpu_jpr as jpr_p
from providers import miit_elec as miit_elec_p
from providers import miit_software as miit_soft_p
from providers import cn_power as power_p
from providers import china as customs_p
from providers import caict_phone as phone_p
from providers import cn_operators as op_p

common.ensure_utf8()

# ============================================================
# 研究框架
# ============================================================
LAYERS = {
    "L0": "景气总览：价量拆分、早期信号、订单与库存、同步确认；国内电子制造业与产量",
    "L1": "半导体上游与 AI 芯片：硅片、设备、代工/存储、台积电营收、英伟达与半导体公司财报、厂商格局",
    "L2": "元器件与先进封装：CoWoS、HBM、光模块、面板、PCB",
    "L3": "整机与终端：服务器、手机、PC；国内出货另列",
    "L4": "需求与基础设施：资本开支与积压订单、5G、智算、液冷、用电",
    "L5": "软件与应用：软件业收入、云收入、词元用量",
    "X": "跨境贸易与供应链：集成电路、手机、自动数据处理设备进出口",
    "TOOL": "PDF 转 Markdown 工具",
}

TIERS = {
    "A": "官方连续序列：可算同比环比、画趋势",
    "B": "免费新闻稿快照：只引用稿件数字与期次，不拼序列",
    "C": "PDF / 手动另存 / 公司业绩稿：只引用，注明报告名与发布日期",
}

ROLES = {
    "量": "产量、出货台数等实物量",
    "金额": "销售额、出口额、营收等名义金额，含价格效应，不能直接读成出货量",
    "订单": "尚未交付的需求（接单、订单出货比、积压合同）",
    "库存": "库存水平或库存天数",
    "产能资本开支": "扩产、设备与投资",
    "格局": "谁占多少",
    "价格": "价格（免费连续源很少）",
    "基础设施": "建设进度、用电",
    "预测": "机构展望",
}

CYCLE_NOTE = (
    "cycle 以全球半导体销售额（WSTS）为参照：先行=领先于芯片销售，同步=与销售同期，滞后=落后于销售。"
    "不是发布时点；发布早晚见 references/calendar.md。设备和资本开支滞后于价格盈利，领先的是下一轮产能。"
)


def _c(layer, cmd, source, role, cycle, freq, tier, note, region="global", key=""):
    row = {"layer": layer, "region": region, "cmd": cmd, "source": source, "role": role,
           "cycle": cycle, "freq": freq, "tier": tier, "note": note}
    if key:
        row["key"] = key
    return row


CATALOG = [
    # ---- L0 景气总览 ----
    _c("L0", "semi korea motie --limit 6", "韩国 MOTIE", "金额", "同步", "月", "A",
       "半导体出口通关速报，金额含价格；每月 1 日发布上月，是发布最早的硬数据；存储（三星、海力士）占大头"),
    _c("X", "semi korea exports --kind monthly --hs 8542 --limit 12", "韩国关税厅", "金额", "同步", "月", "A",
       "HS 8542 月度终值，跨境贸易口径，可对照 MOTIE 速报"),
    _c("L0", "semi taiwan orders --item electronics --limit 12", "台湾经济部", "订单", "先行", "月", "A",
       "外销接单，领先出货；近年资讯通信类被 AI 服务器主导，含海外生产订单；IC 行用 --item ic"),
    _c("L0", "ipc btb --limit 6", "IPC", "订单", "先行", "月", "A",
       "北美 PCB（军工、航空、医疗、工业为主）滚动三个月订单出货比，>1 扩张；不代表全球和消费电子 PCB"),
    _c("L0", "semi wsts billings --limit 12", "WSTS", "金额", "同步", "月", "A",
       "全球半导体销售额四区月度实际，含价格；--series 3mma 为三月移动平均；按开票地分区"),
    _c("L0", "semi sia monthly", "SIA", "金额", "同步", "月", "A",
       "五区含中国单列，3MMA；不与 WSTS 月度实际拼接"),
    _c("L0", "cn electronics --limit 6", "MIIT（工信部）", "金额", "同步", "月", "A",
       "规上电子信息制造业增加值、营收、利润、出口交货值、投资，累计到当月", region="cn"),
    _c("L0", "nbs --item all --limit 6", "NBS（国家统计局）", "量", "同步", "月", "A",
       "规上产量：集成电路/手机/微型计算机/彩电/工业机器人/服务机器人；1—2 月合并", region="cn"),
    _c("L0", "semi fred --series ipg3344s --limit 24", "FRED", "量", "同步", "月", "A",
       "美国半导体工业生产/产能利用率/PPI", key="FRED_API_KEY"),
    _c("L0", "semi eurostat ip --nace C26 --limit 24", "Eurostat STS", "量", "同步", "月", "A",
       "欧盟 NACE C26 工业生产指数"),
    _c("L0", "semi wsts forecast", "WSTS", "预测", "—", "半年", "B",
       "春季/秋季展望 PDF 的 Forecast Summary 表：四区加七个产品类别（存储、逻辑、模拟、微处理器、分立、光电、传感器），"
       "三个年度金额与同比；区分 AI 与非 AI 周期的唯一免费口径；PDF 全文用 pdf wsts-forecast"),
    # ---- L1 半导体上游 ----
    _c("L1", "semi tsmc --limit 12", "台积电投资人页", "金额", "同步", "月", "A",
       "台积电合并月营收，新台币，当年未经审计；每月约 10 日发布，含汇率影响；这是唯一收录的台湾公司月营收"),
    _c("L1", "semi semi wafer", "SEMI", "量", "同步", "季", "A", "硅片出货面积 MSI，不含太阳能；是 fab 投片量，不是扩产"),
    _c("L1", "semi seaj billings --limit 12", "SEAJ", "产能资本开支", "滞后", "月", "A",
       "日本制半导体设备销售 3MMA 百万日元；设备滞后于价格盈利、领先于产能，是下一轮扩产信号；仅日本产设备，中国需求占比高"),
    _c("L1", "semi semi billings", "SEMI", "产能资本开支", "滞后", "季", "B",
       "全球设备季度销售新闻稿，按地区；年中/年末预测用 semi semi forecast"),
    _c("L1", "semi taiwan value --limit 2", "TSIA/工研院", "金额", "同步", "季", "A",
       "台湾 IC 产值，设计/制造/封测分项"),
    _c("X", "cn customs --item all --flow all --limit 6", "海关总署英文快讯", "金额", "同步", "月", "A",
       "集成电路/手机/自动数据处理设备进出口，百万美元；集成电路进口含加工贸易，不是国内最终需求；不含 HS 8486",
       region="cn"),
    _c("X", "semi trade eurostat --hs 8542", "Eurostat Comext", "金额", "同步", "月", "A", "欧盟 CN 贸易"),
    _c("L1", "semi share --segment foundry", "TrendForce", "格局", "滞后", "季", "B",
       "代工/DRAM/NAND/HBM 厂商营收市占，--segment foundry|dram|nand|hbm"),
    _c("L1", "semi gartner save --url <url>", "Gartner", "格局", "滞后", "年", "C",
       "全球半导体厂商营收排名（英伟达、三星、英特尔等），不是晶圆代工排名；先 save 另存 HTML，再 ranking|forecast --file 解析"),
    _c("L1", "semi chain --input lithography --top 20", "CSET/ETO", "格局", "—", "快照", "B",
       "环节×厂商份额快照，不是时间序列"),
    _c("L1", "semi sa fabs", "Silicon Analysts", "产能资本开支", "—", "不定期", "B",
       "第三方产能估算；价格估算 semi sa hbm-pricing|wafer-pricing", key="SA_API_KEY（可选）"),
    _c("L1", "omdia ai_infra --limit 4", "Omdia", "金额", "滞后", "不定期", "B", "AI 加速器/基础设施市场免费稿"),
    _c("L1", "ai nvda --limit 4", "英伟达业绩稿（SEC 8-K）", "金额", "同步", "季", "C",
       "总营收、数据中心营收与同比，以及管理层对下一季总营收的指引（少数公开的前瞻数）；财年截至 1 月；2027 财年起分部披露调整"),
    _c("L1", "ai chip --who all --limit 8", "SEC EDGAR XBRL", "库存", "同步", "季", "A",
       "英伟达、AMD、博通、美光、英特尔、应用材料、科磊单季营收、毛利率、库存与库存天数（自行计算）；"
       "美光毛利率和库存是存储价格的财报印证，不是现货价；公司口径，不是行业"),
    # ---- L2 元器件与先进封装 ----
    _c("L2", "ai cowos --limit 4", "TrendForce", "产能资本开支", "先行", "不定期", "B",
       "CoWoS 月产能与供需缺口，机构规划数，不是台积电官方月报"),
    _c("L2", "ai hbm --limit 4", "TrendForce", "产能资本开支", "先行", "不定期", "B",
       "HBM 晶圆投入/位元供给；厂商市占用 semi share --segment hbm"),
    _c("L2", "lightcounting speed --limit 4", "LightCounting", "金额", "同步", "不定期", "B",
       "800G/1.6T 金额或占比；transceiver|datacenter|cpo|telecom 换 segment"),
    _c("L2", "yole optical --limit 4", "Yole", "预测", "—", "不定期", "B", "光模块/CPO/硅光市场与 CAGR"),
    _c("L2", "omdia optical --limit 4", "Omdia", "金额", "滞后", "不定期", "B", "光通信/光模块免费稿"),
    _c("L2", "panel trendforce --segment tv --limit 4", "TrendForce DisplayPanels", "量", "同步", "季", "B",
       "面板出货与厂商市占，--segment tv|monitor|mobile|all；没有价格和稼动率，不足以判断面板景气"),
    _c("L2", "panel omdia --segment tv --limit 3", "Omdia Display", "量", "同步", "季", "B", "TV/显示器出货"),
    _c("L2", "ai pcb --limit 4", "TrendForce", "预测", "—", "不定期", "B", "PCB/HDI 市场规模或 CAGR"),
    _c("L2", "yole power --limit 4", "Yole", "预测", "—", "不定期", "B", "SiC/GaN 功率半导体市场预测"),
    _c("L2", "yole packaging --limit 4", "Yole", "预测", "—", "不定期", "B", "先进封装市场规模；mems|compound 换 segment"),
    # ---- L3 整机与终端 ----
    _c("L3", "idc aiserver --limit 4", "IDC", "金额", "同步", "季", "B", "全球 AI 基础设施/加速服务器金额，不是台数"),
    _c("L3", "idc aiserver --site cn --limit 4", "IDC", "金额", "同步", "不定期", "B",
       "中国加速服务器免费稿，只引用当篇，不与全球稿拼接", region="cn"),
    _c("L3", "cn phone --limit 6", "中国信通院", "量", "同步", "月", "A",
       "国内手机出货、5G 占比、国产品牌占比，单位万部", region="cn"),
    _c("L3", "idc server --limit 4", "IDC", "量", "同步", "季", "B", "服务器台数与厂商市占"),
    _c("L3", "idc smartphone --limit 4", "IDC", "量", "同步", "季", "B", "全球智能手机出货初值，厂商进货口径，不是终端销量"),
    _c("L3", "idc pc --limit 4", "IDC", "量", "同步", "季", "B", "全球 PC 出货；tablet|wearable 换 segment"),
    _c("L3", "counterpoint smartphone --limit 4", "Counterpoint", "格局", "同步", "季", "B",
       "品牌拆分更细；foldable|xr|pc|wearable 换 segment"),
    _c("L3", "delloro telecom --limit 3", "Dell'Oro", "金额", "同步", "季", "B", "RAN/核心网/传输设备市场与市占"),
    _c("L3", "delloro switch --limit 3", "Dell'Oro", "金额", "同步", "季", "B", "数据中心交换/800G/InfiniBand"),
    _c("L3", "delloro network --limit 3", "Dell'Oro", "金额", "同步", "季", "B", "企业以太网交换机/WLAN；datacenter 换 segment"),
    _c("L3", "omdia telecom --limit 4", "Omdia", "金额", "滞后", "不定期", "B", "通信设备免费稿"),
    _c("L3", "ai gpu --limit 4", "Jon Peddie Research", "量", "同步", "季", "B", "PC 独立显卡出货与市占，不是训练卡"),
    # ---- L4 需求与基础设施 ----
    _c("L4", "ai capex --who us4 --limit 8", "SEC EDGAR XBRL", "产能资本开支", "同步", "季", "A",
       "四云现金 capex 单季，缺一家当季不出合计；现金购买 PP&E，不含融资租赁新增，不含指引，同比含存储涨价；不含甲骨文、CoreWeave"),
    _c("L4", "ai rpo --who all --limit 8", "SEC EDGAR XBRL", "订单", "先行", "季", "A",
       "微软、甲骨文、谷歌剩余履约义务（已签约未确认收入），领先收入；全产品线，不只是 AI"),
    _c("L4", "ai capex --who cn --limit 4", "阿里/腾讯/百度业绩稿", "产能资本开支", "同步", "季", "C",
       "人民币 capex，三家不加总；阿里财年截至 3 月；不含字节跳动", region="cn"),
    _c("L4", "ai eflops --limit 8", "国家数据局", "基础设施", "同步", "不定期", "C", "全国智算规模 EFLOPS", region="cn"),
    _c("L4", "miit telecom --limit 6", "MIIT（工信部）", "基础设施", "同步", "月", "A",
       "5G 用户/基站、流量、物联网终端、电信业务收入，均为存量；稿件没写的新兴业务不补；没有运营商资本开支", region="cn"),
    _c("L4", "cn operators --who all --limit 4", "运营商 IR", "基础设施", "滞后", "季", "A",
       "移动/电信/联通季度用户。2025 年起无月度披露，三家单位不同", region="cn"),
    _c("L4", "cn power --limit 6", "中电联 CNECI", "基础设施", "同步", "月", "A",
       "信息传输业用电指数，2020=100，不是 TWh", region="cn"),
    _c("L4", "gsma 5g --limit 4", "GSMA Intelligence", "基础设施", "滞后", "年", "B", "全球 5G 连接数；mobile|coverage 换 segment"),
    _c("L4", "ai cooling --limit 4", "TrendForce", "基础设施", "—", "不定期", "B", "AI 芯片液冷渗透率，不是瓶颈指标"),
    _c("L4", "ai power --source eia --state VA,TX,US", "EIA", "基础设施", "同步", "月", "A",
       "州级商业部门售电量实测与同比，弗吉尼亚、得克萨斯是数据中心集中州；商业部门含办公零售，不是数据中心专用",
       key="EIA_API_KEY"),
    _c("L4", "ai power --source iea", "IEA Energy and AI", "基础设施", "滞后", "年", "C", "全球数据中心用电 TWh，年度估算与情景预测"),
    _c("L4", "ai power --source lbnl", "LBNL-2001637", "基础设施", "滞后", "不定期", "C", "美国数据中心用电 TWh，估算，不与 IEA 相加"),
    # ---- L5 软件与应用 ----
    _c("L5", "cn software --limit 6", "MIIT（工信部）", "金额", "同步", "月", "A",
       "软件业务收入、利润、出口、云计算与大数据、集成电路设计；规上整体，含外包和嵌入式软件，与 AI 变现关联弱", region="cn"),
    _c("L5", "ai cloud --who us --limit 4", "谷歌/亚马逊/微软业绩稿（SEC 8-K）", "金额", "同步", "季", "C",
       "谷歌云、AWS、微软云（含 Microsoft 365 商业云）单季收入与同比；微软 Azure 只披露增速，另给商业 RPO；分部口径"),
    _c("L5", "ai cloud --who alibaba --limit 4", "阿里业绩稿", "金额", "同步", "季", "C",
       "AI Cloud / Cloud Intelligence 分部收入，人民币", region="cn"),
    _c("L5", "ai cloud --who baidu --limit 4", "百度 SEC 6-K", "金额", "同步", "季", "C",
       "AI Cloud Infra 收入，不是百度智能云全口径", region="cn"),
    _c("L5", "ai token --limit 8", "国家数据局", "量", "同步", "不定期", "C",
       "日均/全年词元调用，与 eflops 不是同一指标；只有国内口径", region="cn"),
    _c("L5", "synergy cloud --limit 3", "Synergy", "格局", "同步", "季", "B", "全球云基础设施市场与厂商市占"),
    # ---- 工具 ----
    _c("TOOL", "pdf wsts-forecast|sia|seaj-wwsems|taiwan-value", "MinerU", "—", "—", "—", "C",
       "下载官方 PDF 转 Markdown", key="MINERU_TOKEN（mineru-pdf-extractor/config.json）"),
    _c("TOOL", "pdf caict --url <白皮书PDF直链>", "CAICT + MinerU", "—", "—", "—", "C",
       "信通院目录页无列表 API，必须给直链", key="MINERU_TOKEN"),
]

# ============================================================
# GUIDE：关键词 → 起始命令
# ============================================================
GUIDE = [
    {"layer": "L0", "topic": "科技整体景气", "alias": "景气 周期 拐点 先行 骨架 见顶 见底",
     "cmd": "guide --workflow cycle", "why": "价量拆分→早期信号→订单→库存→同步→终端→产能。先分清增长来自价格还是数量。"},
    {"layer": "L0", "topic": "半导体产品拆分", "alias": "wsts 预测 产品 存储 逻辑 模拟 分立 传感器 ai 非ai",
     "cmd": "semi wsts forecast", "why": "WSTS 预测稿的区域与产品类别表，区分存储/逻辑（AI 主导）与模拟/分立/传感器。只有年度预测。"},
    {"layer": "L0", "topic": "全球半导体销售", "alias": "wsts sia 半导体销售 芯片销售额 半导体市场",
     "cmd": "semi wsts billings --limit 12", "why": "同步指标，金额含价格。中国单列用 semi sia monthly（3MMA）。"},
    {"layer": "L0", "topic": "韩国半导体出口", "alias": "韩国 motie 三星 海力士 存储出口",
     "cmd": "semi korea motie --limit 6", "why": "发布最早的硬数据，金额含价格，存储占大头。终值用 korea exports --kind monthly --hs 8542。"},
    {"layer": "L1", "topic": "台积电月营收", "alias": "台积电 tsmc 月营收 代工 月度营收",
     "cmd": "semi tsmc --limit 12", "why": "官网月营收，新台币，含汇率；每月约 10 日发布。其他台湾公司月营收未收录。"},
    {"layer": "L0", "topic": "电子行业库存", "alias": "库存 补库 去库 库存天数",
     "cmd": "ai chip --who all --limit 4", "why": "公司口径库存天数（英伟达、美光等）。"},
    {"layer": "L0", "topic": "台湾外销订单", "alias": "台湾 接单 外销订单",
     "cmd": "semi taiwan orders --item electronics --limit 12", "why": "接单领先出货，近年 AI 服务器占比高。IC 行用 --item ic。"},
    {"layer": "L0", "topic": "中国电子景气", "alias": "国内 工信部 电子信息制造业 增加值 营收",
     "cmd": "cn electronics --limit 6", "why": "规上电子制造业同步指标。产量用 nbs --item all。"},
    {"layer": "L0", "topic": "PCB订单", "alias": "pcb 印制电路板 b2b book-to-bill ipc",
     "cmd": "ipc btb --limit 6", "why": "北美 PCB 滚动三个月订单出货比，>1 扩张；不代表全球和消费电子。"},
    {"layer": "L1", "topic": "半导体设备", "alias": "设备 seaj wfe 光刻 资本开支 扩产 asml 应用材料 科磊",
     "cmd": "semi seaj billings --limit 12", "why": "设备滞后于价格盈利，领先于产能。全球美元季度用 semi semi billings；设备厂财报用 ai chip --who AMAT；龙头份额用 semi chain。"},
    {"layer": "L1", "topic": "硅片", "alias": "硅片 wafer 材料",
     "cmd": "semi semi wafer", "why": "制造最上游，面积口径，是投片量不是扩产。"},
    {"layer": "L1", "topic": "晶圆代工与存储市占", "alias": "代工 foundry 台积电 dram nand 存储市占",
     "cmd": "semi share --segment foundry", "why": "TrendForce 季度营收市占稿。台积电月度看 semi tsmc，台湾制造侧看 semi taiwan value。"},
    {"layer": "L1", "topic": "半导体厂商排名", "alias": "gartner top10 龙头 排名",
     "cmd": "semi gartner save --url <Gartner newsroom URL>", "why": "另存后 semi gartner ranking --file。排名对象是全球半导体厂商，不是代工。"},
    {"layer": "L1", "topic": "半导体公司财报", "alias": "美光 英伟达 amd 博通 英特尔 毛利率 库存 库存天数 存储价格",
     "cmd": "ai chip --who MU --limit 8", "why": "SEC 单季营收、毛利率、库存天数。美光毛利率是存储价格的财报印证，不是现货价。"},
    {"layer": "X", "topic": "芯片贸易", "alias": "贸易 进出口 海关 8542 8471 手机出口 服务器进口 镜像",
     "cmd": "cn customs --item all --flow all --limit 6", "why": "海关英文快讯，百万美元，进口含加工贸易。欧盟 semi trade eurostat，韩国 semi korea exports；用对方口径互相印证。"},
    {"layer": "L1", "topic": "AI芯片", "alias": "ai芯片 加速器 gpu asic 英伟达 数据中心收入 指引",
     "cmd": "ai nvda --limit 4", "why": "英伟达数据中心营收和下季度指引；加速器市场看 omdia ai_infra；供给瓶颈看 ai cowos / ai hbm。"},
    {"layer": "L2", "topic": "CoWoS与HBM", "alias": "cowos 先进封装产能 hbm 位元 晶圆投入",
     "cmd": "ai cowos --limit 4", "why": "AI 芯片供给规划。HBM 供需 ai hbm，市占 semi share --segment hbm。"},
    {"layer": "L2", "topic": "光模块", "alias": "光模块 光通信 cpo 硅光 800g 1.6t transceiver",
     "cmd": "guide --workflow optical", "why": "数通光互联由 AI 集群驱动。速率结构 lightcounting speed，长期预测 yole optical。"},
    {"layer": "L2", "topic": "面板", "alias": "面板 lcd oled 显示 tv面板 boe",
     "cmd": "panel trendforce --segment tv --limit 4", "why": "tv|monitor|mobile 分开跑。只有出货和格局，没有价格和稼动率。"},
    {"layer": "L2", "topic": "PCB市场规模", "alias": "hdi pcb市场 覆铜板",
     "cmd": "ai pcb --limit 4", "why": "TrendForce 稿。北美订单用 ipc btb，仅北美口径。"},
    {"layer": "L2", "topic": "功率半导体", "alias": "sic gan 功率 宽禁带",
     "cmd": "yole power --limit 4", "why": "Yole 市场预测稿。"},
    {"layer": "L2", "topic": "先进封装市场", "alias": "先进封装 chiplet fan-out 2.5d 3d",
     "cmd": "yole packaging --limit 4", "why": "市场规模预测；产能看 ai cowos。"},
    {"layer": "L3", "topic": "AI服务器", "alias": "ai服务器 服务器 gpu服务器",
     "cmd": "idc aiserver --limit 4", "why": "金额口径；台数用 idc server。"},
    {"layer": "L3", "topic": "智能手机", "alias": "手机 智能手机 出货 苹果 华为 小米 信通院",
     "cmd": "idc smartphone --limit 4", "why": "全球出货（厂商进货）。国内月度用 cn phone，不与 IDC 拼接。"},
    {"layer": "L3", "topic": "PC与平板", "alias": "pc 笔记本 平板 tablet",
     "cmd": "idc pc --limit 4", "why": "平板 idc tablet。"},
    {"layer": "L3", "topic": "折叠屏与XR", "alias": "折叠屏 foldable xr vr ar 头显",
     "cmd": "counterpoint foldable --limit 4", "why": "XR 用 counterpoint xr。"},
    {"layer": "L3", "topic": "电信设备", "alias": "通信设备 ran 基站设备 爱立信 诺基亚 华为",
     "cmd": "delloro telecom --limit 3", "why": "RAN/核心网/传输市场与市占。"},
    {"layer": "L3", "topic": "交换机", "alias": "交换机 infiniband 以太网 数据中心网络",
     "cmd": "delloro switch --limit 3", "why": "数据中心交换；企业网络 delloro network。"},
    {"layer": "L4", "topic": "AI算力链", "alias": "ai产业链 算力链 智算链 ai基建",
     "cmd": "guide --workflow ai", "why": "需求承诺→用量验证→芯片→瓶颈→整机→互联→能源约束→贸易印证。"},
    {"layer": "L4", "topic": "CSP资本开支", "alias": "capex 资本开支 云厂商 四云 腾讯 阿里 百度",
     "cmd": "ai capex --who us4 --limit 8", "why": "现金口径，不含融资租赁和指引，同比含存储涨价。国内人民币用 ai capex --who cn，不与美元加总。"},
    {"layer": "L4", "topic": "云厂商积压订单", "alias": "rpo 剩余履约义务 积压 backlog 在手订单 合同",
     "cmd": "ai rpo --who all --limit 8", "why": "已签约未确认收入，领先收入。微软商业口径另见 ai cloud --who msft。"},
    {"layer": "L5", "topic": "云收入", "alias": "云收入 aws azure 谷歌云 google cloud 微软云 阿里云 百度云",
     "cmd": "ai cloud --who us --limit 4", "why": "美国三家分部收入；国内 --who alibaba|baidu。分部口径不同，不加总。"},
    {"layer": "L5", "topic": "软件与云", "alias": "软件业 云计算 词元 saas",
     "cmd": "guide --workflow software", "why": "软件业是规上整体口径；本 SKILL 没有 SaaS 公司指标。"},
    {"layer": "L4", "topic": "词元与智算", "alias": "token 词元 智算 eflops",
     "cmd": "ai token --limit 8", "why": "用量在 L5；装机用 ai eflops，两者不是同一指标。"},
    {"layer": "L4", "topic": "5G", "alias": "5g 基站 用户 运营商 gsma",
     "cmd": "miit telecom --limit 6", "why": "中国工信部口径，均为存量，不是设备需求；全球 gsma 5g。"},
    {"layer": "L4", "topic": "液冷与用电", "alias": "液冷 冷板 浸没 pue 用电 电力 eia iea lbnl 中电联 数据中心用电",
     "cmd": "ai power --source eia --state VA,TX,US", "why": "美国州级实测用 eia；全球 --source iea，美国估算 --source lbnl；国内是用电指数 cn power。口径不相加。"},
    {"layer": "L3", "topic": "消费电子周期", "alias": "消费电子 终端 换机",
     "cmd": "guide --workflow consumer", "why": "终端出货→中国生产→面板→存储成本→订单→PCB。"},
    {"layer": "L4", "topic": "通信", "alias": "通信 电信 运营商 5g建设",
     "cmd": "guide --workflow telecom", "why": "电信运营与设备。数通光互联见 optical。"},
]

# ============================================================
# WORKFLOWS：可选参照。用户只查单项时不跑整条路径。
# ============================================================
WORKFLOWS = {
    "cycle": {
        "name": "半导体与科技周期",
        "rule": (
            "先分清价和量：金额类指标（韩国出口、WSTS、台积电营收）含价格，存储涨价会把它们整体抬高，不能直接读成出货量。"
            "AI 与非 AI 分开看：WSTS 预测稿的产品拆分可区分存储、逻辑与模拟、分立、传感器。"
            "先行与同步同向才算趋势确认；先行转向而同步未转，只标为潜在拐点，等下一期。"
            "设备和资本开支（SEAJ、SEMI）滞后于价格盈利，领先的是下一轮产能，不是当期景气先行。"
            "IPC 是北美 PCB 口径，只作弱参照。国内规上口径不与海外销售额拼接。"
        ),
        "steps": [
            {"stage": "价量", "question": "增长来自价格还是数量", "cmd": "semi wsts forecast；ai chip --who MU --limit 8", "cn": ""},
            {"stage": "早期", "question": "最早的硬数据方向", "cmd": "semi korea motie --limit 6；semi tsmc --limit 12", "cn": ""},
            {"stage": "订单", "question": "订单是否领先转向", "cmd": "semi taiwan orders --item electronics --limit 12；semi taiwan orders --item ic --limit 12；ipc btb --limit 6", "cn": ""},
            {"stage": "库存", "question": "公司库存", "cmd": "ai chip --who all --limit 4", "cn": ""},
            {"stage": "同步", "question": "全球销售是否确认", "cmd": "semi wsts billings --limit 12；semi sia monthly", "cn": ""},
            {"stage": "国内", "question": "中国生产侧", "cmd": "", "cn": "cn electronics --limit 6；nbs --item all --limit 6"},
            {"stage": "终端", "question": "终端是否跟上", "cmd": "idc smartphone；idc pc；idc server", "cn": "cn phone --limit 6"},
            {"stage": "产能", "question": "设备与扩产", "cmd": "semi seaj billings --limit 12；semi semi billings；ai chip --who AMAT", "cn": ""},
        ],
    },
    "ai": {
        "name": "AI 算力链",
        "rule": (
            "需求承诺→用量与收入验证→芯片出货→供给瓶颈→整机与互联→能源与散热约束→贸易印证。"
            "资本开支是现金口径，不含融资租赁，同比里含存储和元器件涨价，不等于算力增长；指引只在业绩电话会，本 SKILL 不收。"
            "用量和云收入是资本开支能否持续的验证，不是资本开支的下一个环节。"
            "美元与人民币不加总，用电口径不相加。"
        ),
        "steps": [
            {"stage": "承诺", "question": "CSP 承诺投多少、合同积压多少", "cmd": "ai capex --who us4 --limit 8；ai rpo --who all --limit 8", "cn": "ai capex --who cn --limit 4"},
            {"stage": "验证", "question": "用量和收入是否跟上", "cmd": "ai cloud --who us --limit 4；synergy cloud", "cn": "ai token；ai cloud --who alibaba；ai cloud --who baidu"},
            {"stage": "芯片", "question": "加速器出货与指引", "cmd": "ai nvda --limit 4；omdia ai_infra", "cn": ""},
            {"stage": "瓶颈", "question": "供给卡在哪", "cmd": "semi tsmc --limit 12；ai cowos；ai hbm；semi share --segment hbm；ai chip --who MU --limit 8", "cn": ""},
            {"stage": "整机", "question": "装了多少", "cmd": "idc aiserver；idc server", "cn": "ai eflops；idc aiserver --site cn"},
            {"stage": "互联", "question": "网络是否同步升级", "cmd": "guide --workflow optical", "cn": ""},
            {"stage": "约束", "question": "电和散热够不够", "cmd": "ai power --source eia --state VA,TX,US；ai power --source iea；ai cooling", "cn": "cn power --limit 6"},
            {"stage": "印证", "question": "贸易与订单有没有印证", "cmd": "semi taiwan orders --item ic --limit 12；semi korea motie --limit 6", "cn": "cn customs --item ic --flow imports --limit 6（进口流量，不是订单）"},
        ],
    },
    "consumer": {
        "name": "消费电子：终端与上游成本",
        "rule": (
            "NBS 产量（含出口）、信通院国内出货、IDC 全球出货是三套口径，只并述方向。"
            "IDC 是厂商出货（渠道进货），不是终端销量，渠道库存没有数据。"
            "存储涨价对手机、PC 是成本冲击，韩国存储出口上行不代表终端景气。"
            "北美 PCB 订单不覆盖消费电子。面板景气要看价格和稼动率，本 SKILL 只有出货与格局。"
        ),
        "steps": [
            {"stage": "终端", "question": "全球卖了多少", "cmd": "idc smartphone；idc pc；idc tablet；counterpoint smartphone|foldable|xr", "cn": ""},
            {"stage": "国内", "question": "国内出货", "cmd": "", "cn": "cn phone --limit 6"},
            {"stage": "生产", "question": "中国生产侧", "cmd": "", "cn": "nbs --item phone|pc|tv"},
            {"stage": "面板", "question": "面板出货与格局", "cmd": "panel trendforce --segment tv|monitor|mobile", "cn": ""},
            {"stage": "成本", "question": "存储涨价压力", "cmd": "ai chip --who MU --limit 8；semi korea motie --limit 6", "cn": ""},
            {"stage": "订单", "question": "电子接单", "cmd": "semi taiwan orders --item electronics --limit 12", "cn": ""},
            {"stage": "PCB", "question": "PCB 市场", "cmd": "ai pcb --limit 4", "cn": ""},
        ],
    },
    "telecom": {
        "name": "电信运营与设备",
        "rule": (
            "中国行业口径用工信部，运营商用户用公司 IR 季度数，全球用 GSMA。三套不混标。"
            "5G 用户和基站是存量，不是设备需求；设备需求取决于运营商资本开支，本 SKILL 没有，不能用用户数代替。"
            "数通光模块和交换机由 AI 需求驱动，见 optical 路径。"
        ),
        "steps": [
            {"stage": "建设", "question": "中国 5G 与流量", "cmd": "", "cn": "miit telecom；cn operators --who all --limit 4"},
            {"stage": "全球", "question": "全球 5G 连接", "cmd": "gsma 5g", "cn": ""},
            {"stage": "设备", "question": "电信设备市场", "cmd": "delloro telecom；omdia telecom", "cn": ""},
        ],
    },
    "optical": {
        "name": "数通光互联",
        "rule": (
            "800G/1.6T 光模块和数据中心交换机由 AI 集群规模驱动，对应 ai 路径里的资本开支和加速器出货，不跟运营商周期。"
            "LightCounting、Yole、Omdia、Dell'Oro 都是免费稿快照，不拼序列。没有光芯片（EML、CW 激光器）供给数据。"
        ),
        "steps": [
            {"stage": "光模块", "question": "速率结构与数据中心光模块", "cmd": "lightcounting speed；lightcounting datacenter；lightcounting cpo", "cn": ""},
            {"stage": "预测", "question": "长期市场预测", "cmd": "yole optical；omdia optical", "cn": ""},
            {"stage": "交换", "question": "数据中心交换机", "cmd": "delloro switch；delloro datacenter", "cn": ""},
            {"stage": "板级", "question": "PCB/HDI 市场", "cmd": "ai pcb", "cn": ""},
        ],
    },
    "software": {
        "name": "云与软件业",
        "rule": (
            "云收入是分部收入，不等于 capex，微软云也不等于 Azure（Azure 只披露增速）。"
            "工信部软件业是规上整体口径，含外包和嵌入式软件，与 AI 变现关联弱。本 SKILL 没有 SaaS 公司指标。"
            "词元是用量，领先收入；国内只有国家数据局的不定期口径，没有美国对应序列。"
        ),
        "steps": [
            {"stage": "用量", "question": "词元调用", "cmd": "", "cn": "ai token"},
            {"stage": "积压", "question": "合同积压", "cmd": "ai rpo --who all --limit 8", "cn": ""},
            {"stage": "收入", "question": "美国云收入", "cmd": "ai cloud --who us --limit 4", "cn": ""},
            {"stage": "全球", "question": "全球云市场", "cmd": "synergy cloud", "cn": ""},
            {"stage": "国内", "question": "国内云收入", "cmd": "", "cn": "ai cloud --who alibaba；ai cloud --who baidu"},
            {"stage": "行业", "question": "软件业收入和利润", "cmd": "", "cn": "cn software --limit 6"},
        ],
    },
    "trade": {
        "name": "跨境贸易",
        "rule": (
            "镜像统计：同一笔贸易用对方口径互相印证，如中国自韩国进口对韩国对华出口。"
            "中国海关集成电路进口含加工贸易，是电子制造的投入，不是国内最终需求，金额含存储涨价。"
            "海关金额是美元，NBS 产量是实物量，不相除当单价。快讯不含半导体设备 HS 8486。"
        ),
        "steps": [
            {"stage": "中国", "question": "集成电路、手机、计算机出口", "cmd": "", "cn": "cn customs --item all --flow exports --limit 6"},
            {"stage": "中国", "question": "集成电路进口", "cmd": "", "cn": "cn customs --item ic --flow imports --limit 6"},
            {"stage": "韩国", "question": "韩国芯片出口终值", "cmd": "semi korea exports --kind monthly --hs 8542 --limit 12", "cn": ""},
            {"stage": "欧盟", "question": "欧盟芯片贸易", "cmd": "semi trade eurostat --hs 8542", "cn": ""},
        ],
    },
}


# ============================================================
# SUBCOMMAND HANDLERS
# ============================================================

def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_guide(args):
    if args.workflow:
        wf = WORKFLOWS[args.workflow]
        _print({
            "workflow": args.workflow,
            "name": wf["name"],
            "note": "可选参照，不是必须执行的研究顺序。用户只查其中一项时，只跑对应命令。本目录不能覆盖全部产业链环节。",
            "rule": wf["rule"],
            "steps": [{"step": i + 1, **s} for i, s in enumerate(wf["steps"])],
        })
        return
    if args.layer and not (args.topic or "").strip():
        rows = [c for c in CATALOG if c["layer"] == args.layer]
        _print({
            "layer": args.layer,
            "name": LAYERS[args.layer],
            "cn": [c for c in rows if c.get("region") == "cn"],
            "global": [c for c in rows if c.get("region") != "cn"],
        })
        return
    rows = GUIDE
    if args.layer:
        rows = [g for g in rows if g["layer"] == args.layer]
    topic = (args.topic or "").lower().strip()
    if topic:
        rows = [g for g in rows if topic in g["topic"].lower() or topic in g["alias"].lower()]
        if not rows:
            raise SystemExit(f"--topic {args.topic!r} 无匹配。不带参数运行 guide 查看全部。")
    rows = sorted(rows, key=lambda g: g["layer"])
    out = {"rows": [{k: g[k] for k in ("layer", "topic", "cmd", "why")} for g in rows]}
    if not args.layer and not topic:
        out = {"layers": LAYERS,
               "workflows": {k: v["name"] for k, v in WORKFLOWS.items()},
               **out}
    _print(out)


def cmd_catalog(args):
    what = (args.what or "").lower()
    rows = CATALOG
    if what:
        rows = [c for c in rows
                if what in (c["layer"].lower(), c["tier"].lower(), c["cycle"], c["role"], c.get("region", ""))
                or what in c["cmd"].lower() or what in c["source"].lower()]
    _print({"tiers": TIERS, "roles": ROLES, "cycle_note": CYCLE_NOTE, "rows": rows})


def cmd_config(args):
    if args.action == "show":
        for env in common.KEY_ORDER:
            v = common.get_key(env) or ""
            shown = v[:4] + "****" if v else "(未设置)"
            print(f"{env} = {shown}    申请：{common.KEY_HELP.get(env, '')}")
    elif args.action == "set":
        if not args.name or not args.value:
            raise SystemExit("[错误] config set 需要 <name> <value>")
        cfg = common.load_config()
        env_name = common.KEY_ALIASES.get(args.name.lower(), args.name.upper())
        cfg[env_name] = args.value
        common.save_config(cfg)
        print(f"✓ 已保存 {env_name}")


def cmd_miit(args):
    rows, meta = miit_tel_p.monthly(limit=args.limit)
    common.write_records(rows, fmt=args.format, output=args.out,
                         source="MIIT通信业统计", meta=meta)


def cmd_nbs(args):
    item = args.item.lower()
    rows, meta = nbs_p.monthly(item=item, limit=args.limit)
    common.write_records(rows, fmt=args.format, output=args.out,
                         source=f"NBS-{item}", meta=meta)


def cmd_idc(args):
    segment = args.segment.lower()
    rows, meta = idc_p.shipments(segment=segment, limit=args.limit, site=args.site)
    common.write_records(rows, fmt=args.format, output=args.out,
                         source=f"IDC-{args.site}-{segment}", meta=meta)


def cmd_cn(args):
    sub = args.sub
    if sub == "electronics":
        rows, meta = miit_elec_p.monthly(limit=args.limit)
        source = "MIIT-Electronics"
    elif sub == "software":
        rows, meta = miit_soft_p.monthly(limit=args.limit)
        source = "MIIT-Software"
    elif sub == "power":
        rows, meta = power_p.monthly(limit=args.limit)
        source = "CEC-CNECI"
    elif sub == "customs":
        rows, meta = customs_p.trade(flow=args.flow, item=args.item, limit=args.limit)
        source = "GACC"
    elif sub == "phone":
        rows, meta = phone_p.monthly(limit=args.limit)
        source = "CAICT-Phone"
    elif sub == "operators":
        rows, meta = op_p.quarterly(who=args.who, limit=args.limit)
        source = "CN-Operators"
    else:
        raise SystemExit("[错误] cn 子命令为 electronics|software|power|customs|phone|operators")
    common.write_records(rows, fmt=args.format, output=args.out, source=source, meta=meta)


def cmd_counterpoint(args):
    segment = args.segment.lower()
    rows, meta = cp_p.press_releases(segment=segment, limit=args.limit)
    common.write_records(rows, fmt=args.format, output=args.out,
                         source=f"Counterpoint-{segment}", meta=meta)


def cmd_panel(args):
    source = args.source.lower()
    segment = args.segment.lower()
    if source in ("trendforce", "tf"):
        rows, meta = panel_p.trendforce(segment=segment, limit=args.limit)
    elif source in ("omdia", "canalys"):
        rows, meta = panel_p.omdia(segment=segment, limit=args.limit)
    else:
        raise SystemExit("[错误] panel 的来源为 trendforce | omdia")
    common.write_records(rows, fmt=args.format, output=args.out,
                         source=f"panel-{source}-{segment}", meta=meta)


def cmd_ipc(args):
    rows, meta = ipc_p.btb(limit=args.limit)
    common.write_records(rows, fmt=args.format, output=args.out,
                         source="IPC-PCB-B2B", meta=meta)


def cmd_synergy(args):
    segment = args.segment.lower()
    rows, meta = syn_p.quarterly(segment=segment, limit=args.limit)
    common.write_records(rows, fmt=args.format, output=args.out,
                         source=f"Synergy-{segment}", meta=meta)


def cmd_delloro(args):
    segment = args.segment.lower()
    rows, meta = delloro_p.quarterly(segment=segment, limit=args.limit)
    common.write_records(rows, fmt=args.format, output=args.out,
                         source=f"DellOro-{segment}", meta=meta)


def _save_or_fetch(args, mod, fetch, label):
    segment = args.segment.lower()
    if segment == "save":
        rows, meta = mod.save(url=args.url, out_path=args.out)
        common.write_records(rows, fmt="json", output=None, source=f"{label}-save", meta=meta)
        return
    rows, meta = fetch(segment=segment, limit=args.limit, file_path=args.file)
    common.write_records(rows, fmt=args.format, output=args.out, source=f"{label}-{segment}", meta=meta)


def cmd_yole(args):
    _save_or_fetch(args, yole_p, yole_p.press_releases, "Yole")


def cmd_gsma(args):
    _save_or_fetch(args, gsma_p, gsma_p.reports, "GSMA")


def cmd_lightcounting(args):
    _save_or_fetch(args, lc_p, lc_p.news, "LightCounting")


def cmd_omdia(args):
    _save_or_fetch(args, omdia_p, omdia_p.pr, "Omdia")


def cmd_pdf(args):
    """下载 PDF，用 mineru-pdf-extractor 转 Markdown。Markdown 即最终结果。"""
    rows, meta = pdf_p.extract(source=args.source, url=args.url,
                               file_path=args.file, out_path=args.out)
    rec = rows[0]
    print(f"本次数据来源: {rec.get('url') or rec.get('pdf')}", file=sys.stderr)
    print(f"PDF: {rec['pdf']}", file=sys.stderr)
    print(f"Markdown: {rec['markdown_file']}（{rec['chars']} 字）", file=sys.stderr)
    print(f"转换: {meta['converter']}", file=sys.stderr)
    sys.stdout.write(rec["markdown"])
    if not rec["markdown"].endswith("\n"):
        sys.stdout.write("\n")


AI_SUBS = ("capex", "cloud", "rpo", "chip", "nvda", "token", "eflops", "cooling", "power",
           "cowos", "hbm", "pcb", "gpu", "save")
US_CLOUD = ("us", "aws", "gcp", "msft")


def cmd_ai(args):
    sub = args.sub
    limit, fmt, out = args.limit, args.format, args.out
    if sub == "save":
        if not args.url:
            raise SystemExit("[错误] ai save 需要 --url")
        out_path = out or "downloads/ai_saved.html"
        info = common.save_html_chrome(args.url, out_path)
        common.write_records([info], fmt="json", output=None, source="ai-save",
                             meta={"url": args.url, "note": "Playwright 调本机 Chrome 另存 HTML"})
        return
    if sub == "capex":
        rows, meta = csp_p.capex(who=args.who or "us4", limit=limit)
        source = "CSP-capex"
    elif sub == "cloud":
        who = (args.who or "us").lower()
        if who in US_CLOUD:
            rows, meta = us_ai_p.cloud(who=who, limit=limit)
        else:
            rows, meta = csp_p.cloud(who=who, limit=limit)
        source = "CSP-cloud"
    elif sub == "rpo":
        rows, meta = us_ai_p.rpo(who=args.who or "all", limit=limit)
        source = "SEC-RPO"
    elif sub == "chip":
        rows, meta = us_ai_p.chip(who=args.who or "all", limit=limit)
        source = "SEC-chip"
    elif sub == "nvda":
        rows, meta = us_ai_p.nvda(limit=limit)
        source = "NVDA-earnings"
    elif sub in ("token", "eflops"):
        rows, meta = nda_p.reports(segment=sub, limit=limit)
        source = f"NDA-{sub}"
    elif sub in ("cooling", "cowos", "hbm", "pcb"):
        rows, meta = tf_ai_p.press(segment=sub, limit=limit)
        source = f"TF-{sub}"
    elif sub == "power":
        src = args.source.lower()
        if src == "iea":
            rows, meta = aidc_p.iea(file_path=args.file)
        elif src == "lbnl":
            rows, meta = aidc_p.lbnl()
        elif src == "eia":
            rows, meta = aidc_p.eia(states=args.state, limit=limit)
        else:
            raise SystemExit("[错误] ai power --source 为 iea | lbnl | eia")
        source = f"{src.upper()}-AIDC"
    else:
        rows, meta = jpr_p.news(limit=limit)
        source = "JPR-GPU"
    common.write_records(rows, fmt=fmt, output=out, source=source, meta=meta)


def cmd_semi(args):
    import semi_dispatch
    semi_dispatch.main(argv=args.rest)


# ============================================================
# CLI
# ============================================================

def _add_io(p, limit):
    p.add_argument("--limit", type=int, default=limit)
    p.add_argument("--format", default="json", choices=["json", "csv", "excel"])
    p.add_argument("--out", help="输出文件路径（csv/excel 必须）")


def _add_save_file(p):
    p.add_argument("--file", metavar="HTML_FILE", help="已另存的列表页 HTML（绕过 Cloudflare）")
    p.add_argument("--url", help="配合 save，指定要另存的 URL")


def build_parser():
    p = argparse.ArgumentParser(
        prog="tech",
        description="科技行业产业数据 CLI（L0–L4 产业链，L5 软件与应用，X 跨境贸易；catalog 用 region 区分国内/海外）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python scripts/tech.py guide
  python scripts/tech.py guide --workflow ai
  python scripts/tech.py guide --layer L2
  python scripts/tech.py catalog --what 先行
  python scripts/tech.py semi korea motie --limit 6
  python scripts/tech.py nbs --item all --limit 6
  python scripts/tech.py ai capex --who us4 --limit 8
  python scripts/tech.py ai chip --who MU --limit 8
  python scripts/tech.py semi tsmc --limit 12
""",
    )
    sub = p.add_subparsers(dest="cmd")

    g = sub.add_parser("guide", help="命令导航；--workflow 是可选参照，不是必经研究顺序")
    g.add_argument("--workflow", choices=tuple(WORKFLOWS), help="|".join(WORKFLOWS))
    g.add_argument("--layer", choices=tuple(k for k in LAYERS if k != "TOOL"), help="L0|L1|L2|L3|L4|L5|X")
    g.add_argument("--topic", help="关键词模糊匹配，如 面板 / 服务器")

    ct = sub.add_parser("catalog", help="全部命令及层级/角色/周期位置/质量层级")
    ct.add_argument("--what", help="按层(L0..L5|X)、地区(cn|global)、层级(A|B|C)、周期、角色或关键词过滤")

    cfg = sub.add_parser("config", help="查看/设置 API Key")
    cfg.add_argument("action", choices=["show", "set"])
    cfg.add_argument("name", nargs="?", help="Key 别名，如 fred_key")
    cfg.add_argument("value", nargs="?", help="Key 值")

    m = sub.add_parser("miit", help="工信部通信业月报")
    m.add_argument("sub", nargs="?", default="telecom", choices=["telecom"])
    _add_io(m, 6)

    nb = sub.add_parser("nbs", help="国家统计局产量 (ic|phone|pc|tv|robot|service_robot|all)")
    nb.add_argument("--item", default="ic", help="ic|phone|pc|tv|robot|service_robot|all")
    _add_io(nb, 12)

    cn = sub.add_parser("cn", help="国内数据 (electronics|software|power|customs|phone|operators)")
    cn.add_argument("sub", choices=["electronics", "software", "power", "customs", "phone", "operators"])
    cn.add_argument("--item", default="ic", help="customs: ic|phone|adp|all")
    cn.add_argument("--flow", default="all", help="customs: all|exports|imports")
    cn.add_argument("--who", default="all", help="operators: all|mobile|telecom|unicom")
    _add_io(cn, 6)

    i = sub.add_parser("idc", help="IDC 免费稿。--site cn 为中国市场稿")
    i.add_argument("segment", nargs="?", default="smartphone")
    i.add_argument("--site", default="global", choices=["global", "cn"])
    _add_io(i, 4)

    cp = sub.add_parser("counterpoint", help="Counterpoint 免费稿 (smartphone|foldable|xr|pc|wearable)")
    cp.add_argument("segment", nargs="?", default="smartphone")
    _add_io(cp, 4)

    pn = sub.add_parser("panel", help="面板出货 (trendforce|omdia)")
    pn.add_argument("source", nargs="?", default="trendforce", help="trendforce | omdia")
    pn.add_argument("--segment", default="all", help="tv|monitor|mobile|all")
    _add_io(pn, 4)

    ip = sub.add_parser("ipc", help="IPC 北美 PCB Book-to-Bill")
    ip.add_argument("sub", nargs="?", default="btb", choices=["btb"])
    _add_io(ip, 6)

    sy = sub.add_parser("synergy", help="Synergy 云计算/数据中心 (cloud|datacenter|network)")
    sy.add_argument("segment", nargs="?", default="cloud")
    _add_io(sy, 3)

    dl = sub.add_parser("delloro", help="Dell'Oro 通信设备/网络 (telecom|network|datacenter|switch)")
    dl.add_argument("segment", nargs="?", default="telecom")
    _add_io(dl, 3)

    yl = sub.add_parser("yole", help="Yole 免费稿 (save|optical|power|packaging|mems|compound|all)")
    yl.add_argument("segment", nargs="?", default="optical")
    _add_io(yl, 4)
    _add_save_file(yl)

    gs = sub.add_parser("gsma", help="GSMA Intelligence (save|5g|mobile|coverage|all)")
    gs.add_argument("segment", nargs="?", default="5g")
    _add_io(gs, 4)
    _add_save_file(gs)

    lcc = sub.add_parser("lightcounting", help="LightCounting (save|transceiver|datacenter|cpo|telecom|speed|all)")
    lcc.add_argument("segment", nargs="?", default="transceiver")
    _add_io(lcc, 4)
    _add_save_file(lcc)

    om = sub.add_parser("omdia", help="Omdia 免费稿 (save|optical|ai_infra|telecom|cloud|smartphone|all)")
    om.add_argument("segment", nargs="?", default="optical")
    _add_io(om, 4)
    _add_save_file(om)

    ai = sub.add_parser("ai", help="AI 链独有数据 (" + "|".join(AI_SUBS) + ")")
    ai.add_argument("sub", nargs="?", default="capex", choices=AI_SUBS)
    ai.add_argument("--who", default=None,
                    help="capex: us4(默认)|all|tencent|alibaba|baidu|cn|MSFT|AMZN|GOOGL|META|ORCL；"
                         "cloud: us(默认)|aws|gcp|msft|alibaba|baidu|cn；"
                         "rpo: all(默认)|MSFT|ORCL|GOOGL；chip: all(默认)|NVDA|AMD|AVGO|MU|INTC|AMAT|KLAC")
    ai.add_argument("--source", default="iea", help="power: iea|lbnl|eia")
    ai.add_argument("--state", default="VA,TX,US", help="power --source eia 的州代码，逗号分隔，US 为全国")
    ai.add_argument("--url", help="ai save 要另存的页面")
    ai.add_argument("--file", help="power --source iea 的本地 PDF")
    _add_io(ai, 8)

    sm = sub.add_parser(
        "semi",
        help="内置半导体数据（WSTS/SIA/SEMI/SEAJ/韩台日/贸易/市占/Gartner）",
        description=(
            "常用（放在 semi 后面）：\n"
            "  wsts billings --limit 12 | wsts forecast | sia monthly | tsmc --limit 12\n"
            "  korea motie --limit 6 | taiwan orders --item electronics\n"
            "  seaj billings --limit 12 | semi wafer | semi billings | taiwan value\n"
            "  share --segment foundry|dram|nand|hbm | gartner save|ranking|forecast\n"
            "  trade eurostat | fred\n"
            "  中国进出口改用：python scripts/tech.py cn customs\n"
            "完整清单：python scripts/tech.py catalog --what semi"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sm.add_argument("rest", nargs=argparse.REMAINDER, help="传给 semi_dispatch 的全部参数")

    pd = sub.add_parser("pdf", help="下载 PDF，MinerU 转 Markdown（最终结果）")
    pd.add_argument("source", nargs="?", default=None,
                    help="wsts-forecast | sia | seaj-wwsems | taiwan-value | caict")
    pd.add_argument("--url", help="PDF 直链（caict 必须给；也可单独用）")
    pd.add_argument("--file", metavar="PDF", help="已下载的本地 PDF")
    pd.add_argument("--out", help="Markdown 输出路径，默认 downloads/<文件名>.md")

    return p


HANDLERS = {
    "guide":         cmd_guide,
    "catalog":       cmd_catalog,
    "config":        cmd_config,
    "miit":          cmd_miit,
    "nbs":           cmd_nbs,
    "cn":            cmd_cn,
    "idc":           cmd_idc,
    "counterpoint":  cmd_counterpoint,
    "panel":         cmd_panel,
    "ipc":           cmd_ipc,
    "synergy":       cmd_synergy,
    "delloro":       cmd_delloro,
    "yole":          cmd_yole,
    "gsma":          cmd_gsma,
    "lightcounting": cmd_lightcounting,
    "omdia":         cmd_omdia,
    "ai":            cmd_ai,
    "semi":          cmd_semi,
    "pdf":           cmd_pdf,
}


def main():
    parser = build_parser()
    args = parser.parse_args()
    if not args.cmd:
        parser.print_help()
        return 0
    try:
        HANDLERS[args.cmd](args)
        return 0
    except (RuntimeError, SystemExit) as e:
        print(f"\n[错误] {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
