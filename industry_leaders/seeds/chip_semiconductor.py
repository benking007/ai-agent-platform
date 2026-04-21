# -*- coding: utf-8 -*-
"""
芯片 / 半导体细分龙头种子。

来源：用户提供的「芯片半导体细分汇总」文本（含先进封装/IGBT/EDA/设备/材料/
模拟/MCU/IC 设计/代工/存储/IC 载板/HDI + 新能源车芯片 9 个细分）。

tier 判定规则：
  1 = 作者明确标注「绝对龙头 / 最强 / 龙头 / 秒板 / 多连板」
  2 = 正面定调（涨停 / 板块代表 / 景气方向）
  3 = 枚举性质 / 纯炒作 / 主营外延

源数据原文整段保留在 reason 字段截断版，便于后续复盘。
"""

DESCRIPTION = "芯片半导体 12 个主细分 + 新能源车芯片 9 个细分（来源：球友汇总）"


# ---------------- 行业层级 ----------------

INDUSTRIES = [
    # 父行业
    {"code": "IND_SEMI", "name": "半导体", "level": 1, "source": "manual",
     "description": "芯片半导体大类，下设先进封装/IGBT/EDA/设备/材料/模拟/MCU/IC设计/代工/存储/载板/HDI 等细分"},

    # 一级细分（level=2，parent=IND_SEMI）
    {"code": "IND_CHIPLET",     "name": "先进封装/Chiplet", "level": 2, "parent_code": "IND_SEMI",
     "description": "TSV/微凸点/RDL，封装四傻+大港股份+芯原股份"},
    {"code": "IND_IGBT",        "name": "IGBT",              "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_EDA",         "name": "EDA",               "level": 2, "parent_code": "IND_SEMI",
     "description": "国产替代逻辑，华大九天为代表"},
    {"code": "IND_SEMI_EQUIP",  "name": "半导体设备",         "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_SEMI_MAT",    "name": "半导体材料",         "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_ANALOG_IC",   "name": "模拟芯片",           "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_MCU",         "name": "MCU",               "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_IC_DESIGN",   "name": "IC 设计",           "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_FOUNDRY",     "name": "芯片代工",           "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_MEMORY",      "name": "存储芯片",           "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_IC_SUBSTRATE","name": "IC 载板",           "level": 2, "parent_code": "IND_SEMI"},
    {"code": "IND_HDI",         "name": "HDI 板",            "level": 2, "parent_code": "IND_SEMI"},

    # 新能源车芯片专题（虚拟二级父类）
    {"code": "IND_SEMI_EV",     "name": "新能源车芯片",        "level": 2, "parent_code": "IND_SEMI",
     "description": "新能源汽车芯片产业链 9 个细分（电车之心/脑/能/耳/眼/忆等）"},

    # 三级细分（level=3，parent=IND_SEMI_EV）
    {"code": "IND_EV_IGBT",   "name": "电车之心-IGBT",            "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_MOSFET", "name": "电车之心-MOSFET",          "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_FPGA",   "name": "电车之脑-CPU/FPGA/ASIC",   "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_SIC",    "name": "电车之心-第三代半导体",      "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_MCU",    "name": "电车之核-MCU",             "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_PMIC",   "name": "电车之能-电源管理",          "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_RF",     "name": "电车之耳-V2X射频模拟",       "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_CMOS",   "name": "电车之眼-CMOS摄像头",        "level": 3, "parent_code": "IND_SEMI_EV"},
    {"code": "IND_EV_MEMORY", "name": "电车之忆-DRAM/NAND/NOR",    "level": 3, "parent_code": "IND_SEMI_EV"},
]


# ---------------- 龙头股清单 ----------------
# 字段：industry_code / stock_code(6位) / stock_name / tier / reason
# 评分按 tier 给：1→100, 2→70, 3→40

def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


_RAW = [
    # ---- 1. 先进封装 / Chiplet ----
    ("IND_CHIPLET", "002077", "大港股份",   1, "多连板，最有成妖潜力；储备 TSV/micro-bumping/RDL"),
    ("IND_CHIPLET", "688521", "芯原股份-U", 1, "Chiplet 全球首批商用潜力；IP芯片化+芯片平台化；早盘秒板"),
    ("IND_CHIPLET", "688286", "敏芯股份",   3, "纯炒作，20cm涨停后回落"),
    ("IND_CHIPLET", "603005", "晶方科技",   2, "封装四傻；CIS 封装"),
    ("IND_CHIPLET", "002156", "通富微电",   2, "封装四傻"),
    ("IND_CHIPLET", "002185", "华天科技",   2, "封装四傻"),
    ("IND_CHIPLET", "600584", "长电科技",   2, "封装四傻；国内封测龙头"),

    # ---- 2. IGBT ----
    ("IND_IGBT", "603290", "斯达半导",   1, "IGBT 龙头；细分三连板"),
    ("IND_IGBT", "688187", "时代电气",   1, "IGBT 三连板"),
    ("IND_IGBT", "605111", "新洁能",     1, "用户明示：新洁能是龙头；细分三连板"),
    ("IND_IGBT", "600460", "士兰微",     2, "IDM，IGBT 量产"),
    ("IND_IGBT", "688711", "宏微科技",   2, ""),
    ("IND_IGBT", "688396", "华润微",     2, ""),
    ("IND_IGBT", "300373", "扬杰科技",   2, ""),
    ("IND_IGBT", "300046", "台基股份",   3, ""),
    ("IND_IGBT", "600360", "华微电子",   3, ""),
    ("IND_IGBT", "688261", "东微半导",   3, ""),

    # ---- 3. EDA ----
    ("IND_EDA", "301269", "华大九天",   1, "EDA 板块龙头；次新涨幅大"),
    ("IND_EDA", "688206", "概伦电子",   2, "国产 EDA 二线"),
    ("IND_EDA", "002049", "紫光国微",   2, ""),
    ("IND_EDA", "688083", "中望软件",   2, "工业软件 EDA"),
    ("IND_EDA", "688107", "安路科技",   3, ""),
    ("IND_EDA", "300046", "台基股份",   3, ""),
    ("IND_EDA", "300935", "盈建科",     3, ""),

    # ---- 4. 半导体设备 ----
    ("IND_SEMI_EQUIP", "002371", "北方华创",   1, "国产半导体设备绝对龙头"),
    ("IND_SEMI_EQUIP", "688012", "中微公司",   1, "刻蚀设备龙头"),
    ("IND_SEMI_EQUIP", "300604", "长川科技",   2, "测试设备"),
    ("IND_SEMI_EQUIP", "300567", "精测电子",   2, "量检测"),
    ("IND_SEMI_EQUIP", "603690", "至纯科技",   2, "湿法清洗"),
    ("IND_SEMI_EQUIP", "688037", "芯源微",     2, "涂胶显影"),
    ("IND_SEMI_EQUIP", "688200", "华峰测控",   2, "测试机"),
    ("IND_SEMI_EQUIP", "688630", "芯碁微装",   3, "直写光刻"),
    ("IND_SEMI_EQUIP", "600641", "万业企业",   3, "离子注入"),
    ("IND_SEMI_EQUIP", "603283", "赛腾股份",   3, ""),
    ("IND_SEMI_EQUIP", "688001", "华兴源创",   3, ""),

    # ---- 5. 半导体材料 ----
    ("IND_SEMI_MAT", "688126", "沪硅产业",   1, "大硅片龙头"),
    ("IND_SEMI_MAT", "688019", "安集科技",   1, "CMP 抛光液龙头"),
    ("IND_SEMI_MAT", "688268", "华特气体",   2, "电子特气"),
    ("IND_SEMI_MAT", "300346", "南大光电",   2, "光刻胶/前驱体"),
    ("IND_SEMI_MAT", "002409", "雅克科技",   2, "电子特气/前驱体"),
    ("IND_SEMI_MAT", "300054", "鼎龙股份",   2, "CMP 抛光垫"),
    ("IND_SEMI_MAT", "300236", "上海新阳",   2, "电镀液/光刻胶"),
    ("IND_SEMI_MAT", "003026", "中晶科技",   3, "硅材料"),
    ("IND_SEMI_MAT", "300576", "容大感光",   3, "光刻胶"),
    ("IND_SEMI_MAT", "688138", "清溢光电",   3, "掩膜版"),
    ("IND_SEMI_MAT", "300398", "飞凯材料",   3, ""),
    ("IND_SEMI_MAT", "603931", "格林达",     3, "湿电子化学品"),

    # ---- 6. 模拟芯片 ----
    ("IND_ANALOG_IC", "688536", "思瑞浦",     1, "高性能模拟"),
    ("IND_ANALOG_IC", "300661", "圣邦股份",   1, "国产模拟芯片龙头"),
    ("IND_ANALOG_IC", "603501", "韦尔股份",   1, "CIS 龙头"),
    ("IND_ANALOG_IC", "300782", "卓胜微",     1, "射频前端龙头"),
    ("IND_ANALOG_IC", "688368", "晶丰明源",   2, "LED 驱动"),
    ("IND_ANALOG_IC", "300327", "中颖电子",   2, ""),
    ("IND_ANALOG_IC", "688508", "芯朋微",     2, "电源管理"),
    ("IND_ANALOG_IC", "688699", "明微电子",   3, ""),
    ("IND_ANALOG_IC", "300671", "富满微",     3, "原富满电子"),
    ("IND_ANALOG_IC", "688601", "力芯微",     3, ""),
    ("IND_ANALOG_IC", "688595", "芯海科技",   3, ""),

    # ---- 7. MCU ----
    ("IND_MCU", "603986", "兆易创新",   1, "MCU + NOR Flash 双龙头"),
    ("IND_MCU", "603160", "汇顶科技",   1, "指纹+触控 MCU"),
    ("IND_MCU", "603501", "韦尔股份",   2, ""),
    ("IND_MCU", "600745", "闻泰科技",   2, "安世半导体"),
    ("IND_MCU", "300223", "北京君正",   2, "存储+MCU"),
    ("IND_MCU", "002138", "顺络电子",   3, "电感+MCU 配套"),
    ("IND_MCU", "688595", "芯海科技",   3, ""),
    ("IND_MCU", "300077", "国民技术",   3, ""),

    # ---- 8. IC 设计 ----
    ("IND_IC_DESIGN", "603501", "韦尔股份",   1, "IC 设计龙头"),
    ("IND_IC_DESIGN", "688521", "芯原股份",   1, "IP+Chiplet 设计服务"),
    ("IND_IC_DESIGN", "688368", "晶丰明源",   2, ""),
    ("IND_IC_DESIGN", "688536", "思瑞浦",     2, ""),
    ("IND_IC_DESIGN", "688123", "聚辰股份",   2, "EEPROM"),
    ("IND_IC_DESIGN", "300327", "中颖电子",   2, ""),
    ("IND_IC_DESIGN", "688508", "芯朋微",     3, ""),

    # ---- 9. 芯片代工 ----
    ("IND_FOUNDRY", "688981", "中芯国际",   1, "国内代工绝对龙头 (A+H)"),
    ("IND_FOUNDRY", "688347", "华虹公司",   1, "华虹半导体 A 股；特色工艺代工龙头"),
    ("IND_FOUNDRY", "600703", "三安光电",   1, "第三代化合物半导体代工"),

    # ---- 10. 存储 ----
    ("IND_MEMORY", "603986", "兆易创新",   1, "NOR Flash 龙头"),
    ("IND_MEMORY", "688008", "澜起科技",   1, "DDR 内存接口龙头"),
    ("IND_MEMORY", "300223", "北京君正",   2, "DRAM/SRAM"),

    # ---- 11. IC 载板 ----
    ("IND_IC_SUBSTRATE", "002916", "深南电路",   1, "PCB+载板龙头"),
    ("IND_IC_SUBSTRATE", "002436", "兴森科技",   2, ""),
    ("IND_IC_SUBSTRATE", "002815", "崇达技术",   2, ""),

    # ---- 12. HDI ----
    ("IND_HDI", "002384", "东山精密",   1, "HDI 龙头"),
    ("IND_HDI", "300476", "胜宏科技",   2, ""),
    ("IND_HDI", "603936", "博敏电子",   3, ""),
    ("IND_HDI", "002579", "中京电子",   3, ""),

    # ---- 13. 电车 IGBT ----
    ("IND_EV_IGBT", "603290", "斯达半导",   1, "电车 IGBT 绝对龙头"),
    ("IND_EV_IGBT", "688187", "时代电气",   1, "中车系车规 IGBT"),
    ("IND_EV_IGBT", "600745", "闻泰科技",   2, ""),
    ("IND_EV_IGBT", "600460", "士兰微",     2, ""),
    ("IND_EV_IGBT", "688347", "华虹公司",   2, "8寸 IGBT 代工"),
    ("IND_EV_IGBT", "605111", "新洁能",     2, ""),
    ("IND_EV_IGBT", "688396", "华润微",     2, ""),
    ("IND_EV_IGBT", "300373", "扬杰科技",   3, ""),

    # ---- 14. 电车 MOSFET ----
    ("IND_EV_MOSFET", "600745", "闻泰科技",   1, "安世 MOSFET"),
    ("IND_EV_MOSFET", "688396", "华润微",     1, "MOSFET IDM"),
    ("IND_EV_MOSFET", "605358", "立昂微",     2, ""),
    ("IND_EV_MOSFET", "605111", "新洁能",     2, ""),
    ("IND_EV_MOSFET", "300373", "扬杰科技",   2, ""),
    ("IND_EV_MOSFET", "300623", "捷捷微电",   2, ""),
    ("IND_EV_MOSFET", "600460", "士兰微",     2, ""),

    # ---- 15. 电车 FPGA / CPU / ASIC ----
    ("IND_EV_FPGA", "002049", "紫光国微",   1, "FPGA + 安全芯片"),
    ("IND_EV_FPGA", "688385", "复旦微电",   1, "FPGA"),
    ("IND_EV_FPGA", "688107", "安路科技",   2, "FPGA"),
    ("IND_EV_FPGA", "688521", "芯原股份",   2, "ASIC 设计服务"),

    # ---- 16. 电车第三代半导体 ----
    ("IND_EV_SIC", "600703", "三安光电",   1, "SiC/GaN 龙头"),
    ("IND_EV_SIC", "600745", "闻泰科技",   2, ""),
    ("IND_EV_SIC", "600071", "凤凰光学",   3, ""),

    # ---- 17. 电车 MCU ----
    ("IND_EV_MCU", "603986", "兆易创新",   1, "车规 MCU"),
    ("IND_EV_MCU", "300327", "中颖电子",   2, "BMS MCU"),
    ("IND_EV_MCU", "300077", "国民技术",   3, ""),
    ("IND_EV_MCU", "688595", "芯海科技",   3, ""),

    # ---- 18. 电车电源管理 ----
    ("IND_EV_PMIC", "688508", "芯朋微",     1, "电源管理"),
    ("IND_EV_PMIC", "300661", "圣邦股份",   1, ""),
    ("IND_EV_PMIC", "688536", "思瑞浦",     1, ""),
    ("IND_EV_PMIC", "600460", "士兰微",     2, ""),
    ("IND_EV_PMIC", "688368", "晶丰明源",   2, ""),
    ("IND_EV_PMIC", "688699", "明微电子",   3, ""),

    # ---- 19. 电车 V2X 射频模拟 ----
    ("IND_EV_RF", "300782", "卓胜微",     1, "射频前端龙头"),
    ("IND_EV_RF", "688536", "思瑞浦",     2, ""),
    ("IND_EV_RF", "300661", "圣邦股份",   2, ""),
    ("IND_EV_RF", "301099", "雅创电子",   3, ""),

    # ---- 20. 电车 CMOS 摄像头 ----
    ("IND_EV_CMOS", "603501", "韦尔股份",   1, "CIS 全球前三"),
    ("IND_EV_CMOS", "688728", "格科微",     1, "CIS"),
    ("IND_EV_CMOS", "603005", "晶方科技",   2, "CIS 封装"),
    ("IND_EV_CMOS", "002036", "联创电子",   2, "车载镜头"),
    ("IND_EV_CMOS", "002456", "欧菲光",     3, ""),

    # ---- 21. 电车存储 ----
    ("IND_EV_MEMORY", "603986", "兆易创新",   1, ""),
    ("IND_EV_MEMORY", "300223", "北京君正",   2, "ISSI 车规"),
    ("IND_EV_MEMORY", "688123", "聚辰股份",   2, ""),
    ("IND_EV_MEMORY", "688766", "普冉股份",   2, "NOR Flash"),
]


LEADERS = [
    {
        "industry_code": ind,
        "stock_code":    code,
        "stock_name":    name,
        "tier":          tier,
        "tag":           {1: "absolute", 2: "sub", 3: "candidate"}[tier],
        "source":        "manual",
        "reason":        reason or None,
        "score":         _score(tier),
        "start_date":    "2026-04-21",
    }
    for (ind, code, name, tier, reason) in _RAW
]
