# -*- coding: utf-8 -*-
"""
人工智能机器人 + 自动化装备 + 工业母机 + 轻量化 龙头种子。

来源：用户提供的「人工智能机器人汇总」文本（含天风证券推荐 + 机器视觉/减速器/
伺服/控制器/应用机器人/激光/锂电/光伏设备/工业母机/低空碳纤维/PEEK/汽车轻量化）。

设计要点：
1. 4 个新一级大类：机器人 / 自动化设备 / 轻量化 / 工业母机（与 IND_AI / IND_SEMI 平级）
2. 天风证券明确点名的「三花智控、绿的谐波、鸣志电器、兆威机电、步科股份、汇川技术、
   禾川科技、汉宇集团」单独标注 reason，并直接给 tier 1
3. 用户在「机器人龙头」明示「埃斯顿、汇川技术、机器人(沈阳新松)」→ tier 1
4. 工业母机里作者标注「龙头 / 业绩爆发 / 困境反转」直接体现在 tier 与 reason
"""

DESCRIPTION = "机器人 + 自动化设备 + 轻量化 + 工业母机：覆盖 35 个三级细分"


# -------------------- 行业层级 --------------------

INDUSTRIES = [
    # ====== 一级大类（4 个，与 IND_AI / IND_SEMI 平级） ======
    {"code": "IND_ROBOT",        "name": "机器人",        "level": 1, "source": "manual",
     "description": "AI 机器人/人形机器人/机器视觉/减速器/伺服/控制器/应用机器人 全产业链"},
    {"code": "IND_AUTOEQUIP",    "name": "自动化设备",     "level": 1, "source": "manual",
     "description": "激光/锂电/光伏/半导体后道 等专用设备"},
    {"code": "IND_LIGHTWEIGHT",  "name": "轻量化材料",     "level": 1, "source": "manual",
     "description": "低空经济碳纤维 + 机器人 PEEK + 汽车一体压铸"},
    {"code": "IND_MACHINE_TOOL", "name": "工业母机",       "level": 1, "source": "manual",
     "description": "数控机床/五轴/锻压/数控系统 国产替代"},

    # ====== 机器人二级父类 ======
    {"code": "IND_ROBOT_VISION",  "name": "机器视觉",       "level": 2, "parent_code": "IND_ROBOT"},
    {"code": "IND_ROBOT_CORE",    "name": "机器人核心部件",  "level": 2, "parent_code": "IND_ROBOT",
     "description": "本体/减速器/齿轮箱/伺服/控制器"},
    {"code": "IND_ROBOT_APP",     "name": "机器人应用",     "level": 2, "parent_code": "IND_ROBOT",
     "description": "光伏/核电/电力/特种/物流配送 等应用场景"},

    # ====== 机器人三级细分 ======
    # 总龙头 / 天风推
    {"code": "IND_ROBOT_LEADER",  "name": "机器人总龙头",       "level": 3, "parent_code": "IND_ROBOT",
     "description": "用户明示 + 天风证券点名"},

    # 机器视觉子链
    {"code": "IND_RV_LIGHT",      "name": "机器视觉-光源/控制器", "level": 3, "parent_code": "IND_ROBOT_VISION"},
    {"code": "IND_RV_LENS",       "name": "机器视觉-镜头",       "level": 3, "parent_code": "IND_ROBOT_VISION"},
    {"code": "IND_RV_CAMERA",     "name": "机器视觉-工业相机",    "level": 3, "parent_code": "IND_ROBOT_VISION"},
    {"code": "IND_RV_SOFTWARE",   "name": "机器视觉-图像算法",    "level": 3, "parent_code": "IND_ROBOT_VISION"},
    {"code": "IND_RV_EQUIP",      "name": "机器视觉-设备",       "level": 3, "parent_code": "IND_ROBOT_VISION"},

    # 核心部件子链
    {"code": "IND_RC_BODY",       "name": "机器人本体",          "level": 3, "parent_code": "IND_ROBOT_CORE"},
    {"code": "IND_RC_RV",         "name": "RV 减速器",           "level": 3, "parent_code": "IND_ROBOT_CORE"},
    {"code": "IND_RC_HARMONIC",   "name": "谐波减速器",          "level": 3, "parent_code": "IND_ROBOT_CORE"},
    {"code": "IND_RC_PLANET",     "name": "行星减速器",          "level": 3, "parent_code": "IND_ROBOT_CORE"},
    {"code": "IND_RC_GEARBOX",    "name": "齿轮箱",             "level": 3, "parent_code": "IND_ROBOT_CORE"},
    {"code": "IND_RC_SERVO",      "name": "伺服电机",           "level": 3, "parent_code": "IND_ROBOT_CORE"},
    {"code": "IND_RC_CTRL",       "name": "机器人控制器",        "level": 3, "parent_code": "IND_ROBOT_CORE"},

    # 应用机器人子链
    {"code": "IND_RA_PV",         "name": "光伏机器人",          "level": 3, "parent_code": "IND_ROBOT_APP"},
    {"code": "IND_RA_NUCLEAR",    "name": "核电机器人",          "level": 3, "parent_code": "IND_ROBOT_APP"},
    {"code": "IND_RA_POWER",      "name": "电力机器人",          "level": 3, "parent_code": "IND_ROBOT_APP"},
    {"code": "IND_RA_SPECIAL",    "name": "特种机器人",          "level": 3, "parent_code": "IND_ROBOT_APP"},
    {"code": "IND_RA_LOGISTICS",  "name": "物流配送机器人",       "level": 3, "parent_code": "IND_ROBOT_APP"},

    # ====== 自动化设备 三级 ======
    {"code": "IND_AE_LASER", "name": "激光设备", "level": 2, "parent_code": "IND_AUTOEQUIP"},
    {"code": "IND_AE_BAT",   "name": "锂电设备", "level": 2, "parent_code": "IND_AUTOEQUIP"},
    {"code": "IND_AE_PV",    "name": "光伏设备", "level": 2, "parent_code": "IND_AUTOEQUIP"},

    # ====== 轻量化 三级 ======
    {"code": "IND_LW_CARBON",  "name": "低空经济-碳纤维",   "level": 2, "parent_code": "IND_LIGHTWEIGHT"},
    {"code": "IND_LW_PEEK",    "name": "机器人-PEEK 材料",  "level": 2, "parent_code": "IND_LIGHTWEIGHT"},
    {"code": "IND_LW_AUTO",    "name": "汽车轻量化",        "level": 2, "parent_code": "IND_LIGHTWEIGHT"},
    {"code": "IND_LW_AUTO_CAST","name": "汽车一体化压铸-材料", "level": 3, "parent_code": "IND_LW_AUTO"},
    {"code": "IND_LW_AUTO_EQ", "name": "汽车一体化压铸-设备",  "level": 3, "parent_code": "IND_LW_AUTO"},
    {"code": "IND_LW_AUTO_MFG","name": "汽车一体化压铸-制造",  "level": 3, "parent_code": "IND_LW_AUTO"},

    # ====== 工业母机 三级 ======
    {"code": "IND_MT_LEADER",   "name": "工业母机-高端龙头",  "level": 2, "parent_code": "IND_MACHINE_TOOL",
     "description": "高端五轴/数控系统/锻压等明确龙头"},
    {"code": "IND_MT_DISTRESS", "name": "工业母机-困境反转",  "level": 2, "parent_code": "IND_MACHINE_TOOL"},
]


# -------------------- 龙头清单 --------------------

def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


_RAW = [
    # ============ 总龙头：天风证券推荐 + 用户明示 ============
    ("IND_ROBOT_LEADER", "002050", "三花智控",   1, "天风证券推；人形机器人执行器", None),
    ("IND_ROBOT_LEADER", "688017", "绿的谐波",   1, "天风推；谐波减速器龙头", None),
    ("IND_ROBOT_LEADER", "603728", "鸣志电器",   1, "天风推；伺服电机", None),
    ("IND_ROBOT_LEADER", "003021", "兆威机电",   1, "天风推；微型传动", None),
    ("IND_ROBOT_LEADER", "688160", "步科股份",   1, "天风推；伺服+控制", None),
    ("IND_ROBOT_LEADER", "300124", "汇川技术",   1, "天风推 + 用户明示机器人龙头；工控龙头", None),
    ("IND_ROBOT_LEADER", "688320", "禾川科技",   1, "天风推；伺服系统", None),
    ("IND_ROBOT_LEADER", "300403", "汉宇集团",   1, "天风推；谐波减速器+排水电机", None),
    ("IND_ROBOT_LEADER", "002747", "埃斯顿",     1, "用户明示机器人龙头；国产工业机器人代表", None),
    ("IND_ROBOT_LEADER", "300024", "机器人",     1, "用户明示机器人龙头；沈阳新松", None),

    # ============ 机器视觉-光源/控制器 ============
    ("IND_RV_LIGHT", "688686", "奥普特",     1, "机器视觉光源龙头", None),
    ("IND_RV_LIGHT", "002008", "大族激光",   2, "激光+视觉", None),
    ("IND_RV_LIGHT", "002338", "奥普光电",   2, None, None),

    # ============ 机器视觉-镜头 ============
    ("IND_RV_LENS", "300691", "联合光电",   1, "工业镜头代表", None),
    ("IND_RV_LENS", "600071", "凤凰光学",   2, None, None),
    ("IND_RV_LENS", "300790", "宇瞳光学",   2, "安防镜头龙头", None),
    ("IND_RV_LENS", "688307", "中润光学",   2, None, None),
    ("IND_RV_LENS", "002036", "联创电子",   2, "玻塑混合镜头", None),

    # ============ 机器视觉-工业相机（国产替代） ============
    ("IND_RV_CAMERA", "688686", "奥普特",     1, "机器视觉龙头", None),
    ("IND_RV_CAMERA", "002415", "海康威视",   1, "海康机器人母公司", None),
    ("IND_RV_CAMERA", "002236", "大华股份",   1, "华睿科技母公司", None),
    ("IND_RV_CAMERA", "600288", "大恒科技",   2, None, None),

    # ============ 机器视觉-图像算法软件 ============
    ("IND_RV_SOFTWARE", "688400", "凌云光",     1, "机器视觉算法+设备龙头", None),
    ("IND_RV_SOFTWARE", "688699", "明微电子",   3, "误录占位（删除）", None) if False else (None,)*5,
    ("IND_RV_SOFTWARE", "688698", "深科达",     2, None, None),
    ("IND_RV_SOFTWARE", "688088", "虹软科技",   1, "视觉算法龙头", None),
    ("IND_RV_SOFTWARE", "688327", "云从科技",   2, "AI 视觉", None),

    # ============ 机器视觉-设备 ============
    ("IND_RV_EQUIP", "688003", "天准科技",   1, "工业视觉装备", None),
    ("IND_RV_EQUIP", "688400", "凌云光",     1, "机器视觉装备龙头", None),
    ("IND_RV_EQUIP", "300802", "矩子科技",   2, None, None),
    ("IND_RV_EQUIP", "300567", "精测电子",   2, "面板/半导体量检测", None),
    ("IND_RV_EQUIP", "603283", "赛腾股份",   2, "苹果链装备", None),
    ("IND_RV_EQUIP", "688322", "奥比中光",   2, "3D 视觉", None),
    ("IND_RV_EQUIP", "300400", "劲拓股份",   3, None, None),
    ("IND_RV_EQUIP", "603656", "泰禾智能",   3, None, None),
    ("IND_RV_EQUIP", "300836", "佰奥智能",   3, None, None),

    # ============ 机器人本体 ============
    ("IND_RC_BODY", "300607", "拓斯达",   1, "工业机器人本体", None),
    ("IND_RC_BODY", "002527", "新时达",   1, None, None),
    ("IND_RC_BODY", "688255", "凯尔达",   2, None, None),

    # ============ 行星减速器 ============
    ("IND_RC_PLANET", "002896", "中大力德",   1, "行星减速器龙头", None),
    ("IND_RC_PLANET", "003021", "兆威机电",   1, "天风推；微型行星减速", None),
    ("IND_RC_PLANET", "002031", "巨轮智能",   2, None, None),
    ("IND_RC_PLANET", "002527", "新时达",     2, None, None),

    # ============ 谐波减速器 ============
    ("IND_RC_HARMONIC", "300403", "汉宇集团",   1, "天风推；谐波减速器", None),
    ("IND_RC_HARMONIC", "688017", "绿的谐波",   1, "天风推；谐波减速器全国龙头", None),
    ("IND_RC_HARMONIC", "300503", "昊志机电",   2, None, None),

    # ============ RV 减速器 ============
    ("IND_RC_RV", "002896", "中大力德",   1, "RV 减速器代表", None),
    ("IND_RC_RV", "002472", "双环传动",   1, "RV 减速器+齿轮龙头", None),
    ("IND_RC_RV", "000837", "秦川机床",   2, None, None),
    ("IND_RC_RV", "605100", "丰立智能",   2, None, None),
    ("IND_RC_RV", "002031", "巨轮智能",   3, None, None),

    # ============ 齿轮箱 ============
    ("IND_RC_GEARBOX", "002472", "双环传动",   1, "齿轮箱龙头", None),
    ("IND_RC_GEARBOX", "300258", "精锻科技",   2, None, None),
    ("IND_RC_GEARBOX", "603767", "中马传动",   2, None, None),
    ("IND_RC_GEARBOX", "605100", "丰立智能",   2, None, None),
    ("IND_RC_GEARBOX", "003021", "兆威机电",   2, None, None),

    # ============ 伺服电机 ============
    ("IND_RC_SERVO", "688160", "步科股份",   1, "天风推；伺服系统", None),
    ("IND_RC_SERVO", "002892", "科力尔",     2, None, None),
    ("IND_RC_SERVO", "688698", "伟创电气",   2, None, None),
    ("IND_RC_SERVO", "603416", "信捷电气",   2, None, None),
    ("IND_RC_SERVO", "688320", "禾川科技",   1, "天风推", None),
    ("IND_RC_SERVO", "603728", "鸣志电器",   1, "天风推", None),
    ("IND_RC_SERVO", "003021", "兆威机电",   2, "天风推", None),

    # ============ 机器人控制器 ============
    ("IND_RC_CTRL", "002334", "英威腾",     1, "工控+伺服+控制器", None),
    ("IND_RC_CTRL", "002184", "海得控制",   2, None, None),
    ("IND_RC_CTRL", "002979", "雷赛智能",   1, "运动控制器代表", None),
    ("IND_RC_CTRL", "002747", "埃斯顿",     1, "国产机器人本体+控制器", None),
    ("IND_RC_CTRL", "300124", "汇川技术",   1, "工控龙头", None),

    # ============ 光伏机器人 ============
    ("IND_RA_PV", "301023", "江南奕帆",   1, "光伏机器人", None),

    # ============ 核电机器人 ============
    ("IND_RA_NUCLEAR", "688290", "景业智能",   1, "核工业机器人", None),

    # ============ 电力机器人 ============
    ("IND_RA_POWER", "603666", "亿嘉和",     1, "电力巡检机器人龙头", None),
    ("IND_RA_POWER", "300853", "申昊科技",   1, "电力巡检机器人", None),

    # ============ 特种机器人 ============
    ("IND_RA_SPECIAL", "002698", "博实股份",   1, "高温炉前/电石机器人", None),
    ("IND_RA_SPECIAL", "688084", "晶品特装",   1, "军用机器人", None),

    # ============ 物流配送机器人 ============
    ("IND_RA_LOGISTICS", "301311", "昆船智能",   1, "物流自动化龙头", None),
    ("IND_RA_LOGISTICS", "603066", "音飞储存",   2, None, None),
    ("IND_RA_LOGISTICS", "688360", "德马科技",   2, None, None),
    ("IND_RA_LOGISTICS", "688211", "中科微至",   2, None, None),
    ("IND_RA_LOGISTICS", "603901", "永创智能",   2, None, None),
    ("IND_RA_LOGISTICS", "300486", "东杰智能",   3, None, None),
    ("IND_RA_LOGISTICS", "688557", "兰剑智能",   2, None, None),

    # ============ 激光设备 ============
    ("IND_AE_LASER", "002008", "大族激光",   1, "激光设备绝对龙头", None),
    ("IND_AE_LASER", "300776", "帝尔激光",   1, "光伏激光设备龙头", None),
    ("IND_AE_LASER", "688559", "海目星",     1, "锂电+光伏激光新秀", None),
    ("IND_AE_LASER", "688518", "联赢激光",   2, "锂电激光焊接", None),
    ("IND_AE_LASER", "300747", "锐科激光",   1, "光纤激光器龙头", None),

    # ============ 锂电设备 ============
    ("IND_AE_BAT", "300450", "先导智能",   1, "锂电设备绝对龙头", None),
    ("IND_AE_BAT", "300457", "赢合科技",   1, "锂电设备龙头", None),
    ("IND_AE_BAT", "688559", "海目星",     2, None, None),
    ("IND_AE_BAT", "688006", "杭可科技",   1, "锂电后段设备", None),
    ("IND_AE_BAT", "300340", "科恒股份",   3, None, None),
    ("IND_AE_BAT", "688499", "利元亨",     2, None, None),

    # ============ 光伏设备 ============
    ("IND_AE_PV", "300751", "迈为股份",   1, "HJT 设备龙头", None),
    ("IND_AE_PV", "688556", "高测股份",   1, "光伏切片龙头", None),
    ("IND_AE_PV", "300776", "帝尔激光",   1, "光伏激光设备龙头", None),
    ("IND_AE_PV", "688559", "海目星",     2, "光伏激光新秀（SE）", None),
    ("IND_AE_PV", "688516", "奥特维",     1, "组件串焊机龙头", None),
    ("IND_AE_PV", "300316", "晶盛机电",   1, "晶体生长设备龙头", None),
    ("IND_AE_PV", "000821", "京山轻机",   1, "钙钛矿设备龙头", None),
    ("IND_AE_PV", "603396", "金辰股份",   1, "组件设备龙头", None),
    ("IND_AE_PV", "300724", "捷佳伟创",   1, "TOPCon 设备龙头", None),

    # ============ 低空经济-碳纤维 ============
    ("IND_LW_CARBON", "300699", "光威复材",   1, "碳纤维龙头", None),
    ("IND_LW_CARBON", "300777", "中简科技",   1, "高性能碳纤维", None),
    ("IND_LW_CARBON", "000420", "吉林化纤",   2, None, None),
    ("IND_LW_CARBON", "688295", "中复神鹰",   1, "民用碳纤维龙头", None),
    ("IND_LW_CARBON", "600688", "上海石化",   2, "大丝束碳纤维", None),
    ("IND_LW_CARBON", "836077", "吉林碳谷",   2, "北交所；碳纤维原丝", None),
    ("IND_LW_CARBON", "002297", "博云新材",   2, None, None),

    # ============ 机器人 PEEK 材料 ============
    ("IND_LW_PEEK", "301076", "新瀚新材",   1, "PEEK 单体", None),
    ("IND_LW_PEEK", "836247", "华密新材",   2, "北交所", None),
    ("IND_LW_PEEK", "002915", "中欣氟材",   2, None, None),
    ("IND_LW_PEEK", "688716", "中研股份",   1, "PEEK 树脂龙头", None),
    ("IND_LW_PEEK", "603398", "凯盛新材",   2, "氯化亚砜+PEEK 中间体", None),
    ("IND_LW_PEEK", "003017", "大洋生物",   3, None, None),
    ("IND_LW_PEEK", "002886", "沃特股份",   2, "PEEK 改性塑料", None),
    ("IND_LW_PEEK", "301000", "肇民科技",   3, None, None),
    ("IND_LW_PEEK", "002533", "金杯电工",   3, None, None),
    ("IND_LW_PEEK", "300538", "同益股份",   3, None, None),
    ("IND_LW_PEEK", "002562", "兄弟科技",   3, None, None),
    ("IND_LW_PEEK", "300221", "银禧科技",   3, None, None),
    ("IND_LW_PEEK", "301100", "风光股份",   3, None, None),

    # ============ 汽车一体化压铸-材料 ============
    ("IND_LW_AUTO_CAST", "600219", "南山铝业",   1, "铝材龙头", None),
    ("IND_LW_AUTO_CAST", "002182", "宝武镁业",   1, "镁合金龙头", None),
    ("IND_LW_AUTO_CAST", "300428", "立中集团",   1, "免热处理铝合金材料", None),
    ("IND_LW_AUTO_CAST", "301555", "惠柏新材",   2, None, None),
    ("IND_LW_AUTO_CAST", "002988", "豪美新材",   2, None, None),

    # ============ 汽车一体化压铸-设备 ============
    ("IND_LW_AUTO_EQ", "300415", "伊之密",     1, "压铸机国产代表", None),
    # 力劲科技 0558.HK 港股 → 跳过

    # ============ 汽车一体化压铸-制造 ============
    ("IND_LW_AUTO_MFG", "603348", "文灿股份",   1, "一体化压铸结构件龙头", None),
    ("IND_LW_AUTO_MFG", "601689", "拓普集团",   1, "汽车零部件平台型龙头", None),
    ("IND_LW_AUTO_MFG", "002101", "广东鸿图",   2, None, None),
    ("IND_LW_AUTO_MFG", "600933", "爱柯迪",     1, "压铸件龙头", None),
    ("IND_LW_AUTO_MFG", "603305", "旭升股份",   1, "特斯拉链", None),

    # ============ 工业母机-高端龙头 ============
    ("IND_MT_LEADER", "688305", "科德数控",   1, "高端五轴龙头；核心部件自制率 85-90%；复合增速 40%+", None),
    ("IND_MT_LEADER", "603011", "合锻智能",   1, "锻压机龙头；业绩进入爆发期", None),
    ("IND_MT_LEADER", "300161", "华中数控",   1, "数控系统龙头；占机床价值量 20%+", None),
    ("IND_MT_LEADER", "300607", "拓斯达",     1, "五轴机床前 3 名", None),
    ("IND_MT_LEADER", "601882", "海天精工",   1, "龙门机床龙头；优质民企", None),
    ("IND_MT_LEADER", "688558", "国盛智科",   2, None, None),
    ("IND_MT_LEADER", "688697", "纽威数控",   2, None, None),

    # ============ 工业母机-困境反转 ============
    ("IND_MT_DISTRESS", "002520", "日发精机",   2, "困境反转型", None),
    ("IND_MT_DISTRESS", "300833", "华辰装备",   2, "困境反转型", None),
    ("IND_MT_DISTRESS", "000410", "沈阳机床",   3, "困境反转型", None),
]


# 过滤掉占位的空记录
_RAW = [r for r in _RAW if r[0] is not None]


import json as _json

LEADERS = [
    {
        "industry_code": ind,
        "stock_code":    code,
        "stock_name":    name,
        "tier":          tier,
        "tag":           {1: "absolute", 2: "sub", 3: "candidate"}[tier],
        "source":        "manual",
        "reason":        reason,
        "score":         _score(tier),
        "start_date":    "2026-04-21",
        "extra":         extra,
    }
    for (ind, code, name, tier, reason, extra) in _RAW
]


# 跳过项备注（港股 / 重复）
SKIP_NOTES = {
    "hk_moved_to_pack": "力劲科技、商汤-W → seeds/hk_cross_theme.py（listing=HK）",
    "non_a_share_legacy": ["力劲科技 0558.HK", "商汤 00020.HK 已补录"],
    "duplicated_with_other_packs": [
        "联创电子 002036（已在 ai_themes/光器件 与 ai_devices/玻塑混合镜头）",
        "精测电子 300567（已在 chip_semiconductor 半导体设备）",
        "赛腾股份 603283（已在 ai_themes/HBM 设备）",
    ],
}
