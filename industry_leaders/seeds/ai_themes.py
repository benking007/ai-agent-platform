# -*- coding: utf-8 -*-
"""
AI 大主题龙头种子。

来源：用户提供的「AI 相关细分汇总」文本，覆盖：
  - AI 应用 12 个三级细分（游戏/传媒/影视/电商/教育/金融/绘画/办公/医疗/矿山/资讯/视频）
  - AI 算力 3 个三级（GPU 国产替代 / 华为 GPU / 算力租赁）
  - 光模块产业链 12 个三级（光模块/光芯片/光器件/光设备/石英晶振/陶瓷外壳/滤光片/
    高速光引擎/DAC/薄膜铌酸锂/散热/铜连接）
  - PCB 核心、液冷
  - AI 存储 11 个三级（连接器/模组/DRAM/NOR FLASH/EEPROM/HBM/HBM 封料/
    HBM-3D 封装/HBM 基板/HBM 设备/HBM 分销）

tier 判定规则：
  1 = 用户明示「龙头」/ 各小节首位 / 「华为金牌供应商」等强定调
  2 = 第 2-3 位的次龙头 / 板块代表
  3 = 枚举性质 / 主营外延 / 转型概念
"""

DESCRIPTION = "AI 大主题：应用 12 类 + 算力 + 光模块 + PCB + 液冷 + 存储 HBM"


# -------------------- 行业层级 --------------------

INDUSTRIES = [
    # 父
    {"code": "IND_AI", "name": "AI", "level": 1, "source": "manual",
     "description": "AI 大类，下设应用/算力/光模块/PCB/液冷/存储等细分"},

    # 二级父类
    {"code": "IND_AI_APP",     "name": "AI 应用",        "level": 2, "parent_code": "IND_AI",
     "description": "应用层 12 个细分，作者建议「游戏和传媒优先」；总龙头：昆仑万维、万兴科技"},
    {"code": "IND_AI_COMPUTE", "name": "AI 算力",        "level": 2, "parent_code": "IND_AI"},
    {"code": "IND_AI_OPTICAL", "name": "光模块产业链",     "level": 2, "parent_code": "IND_AI"},
    {"code": "IND_AI_PCB",     "name": "PCB 核心 (AI)",  "level": 2, "parent_code": "IND_AI"},
    {"code": "IND_AI_LIQCOOL", "name": "液冷",           "level": 2, "parent_code": "IND_AI"},
    {"code": "IND_AI_STORAGE", "name": "AI 存储",        "level": 2, "parent_code": "IND_AI",
     "description": "AI 算力驱动的存储产业链（含 HBM 全链路）"},

    # 三级 - AI 应用
    {"code": "IND_AI_GAME",    "name": "AI+游戏",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_MEDIA",   "name": "AI+传媒",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_FILM",    "name": "AI+影视",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_ECOM",    "name": "AI+电商",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_EDU",     "name": "AI+教育",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_FIN",     "name": "AI+金融",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_PAINT",   "name": "AI+绘画",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_OFFICE",  "name": "AI+办公",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_MEDICAL", "name": "AI+医疗",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_MINE",    "name": "AI+矿山",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_NEWS",    "name": "AI+资讯",   "level": 3, "parent_code": "IND_AI_APP"},
    {"code": "IND_AI_VIDEO",   "name": "AI+视频",   "level": 3, "parent_code": "IND_AI_APP"},

    # 三级 - 算力
    {"code": "IND_AI_GPU",        "name": "GPU 国产替代", "level": 3, "parent_code": "IND_AI_COMPUTE"},
    {"code": "IND_AI_HUAWEI_GPU", "name": "华为 GPU",    "level": 3, "parent_code": "IND_AI_COMPUTE"},
    {"code": "IND_AI_RENT",       "name": "算力租赁",     "level": 3, "parent_code": "IND_AI_COMPUTE"},

    # 三级 - 光模块产业链
    {"code": "IND_AI_OPTMOD",  "name": "光模块",         "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_OPTCHIP", "name": "光芯片",         "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_OPTDEV",  "name": "光器件",         "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_OPTEQUIP","name": "光设备",         "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_QUARTZ",  "name": "石英晶振",        "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_CERAMIC", "name": "陶瓷外壳",        "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_FILTER",  "name": "滤光片",         "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_OPTENG",  "name": "高速光引擎",      "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_DAC",     "name": "高速电缆 DAC",    "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_LIBNO3",  "name": "薄膜铌酸锂",      "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_HEAT",    "name": "光模块散热",      "level": 3, "parent_code": "IND_AI_OPTICAL"},
    {"code": "IND_AI_COPPER",  "name": "铜连接",         "level": 3, "parent_code": "IND_AI_OPTICAL"},

    # 三级 - AI 存储
    {"code": "IND_AI_MEMCONN", "name": "存储连接器",      "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_MEMMOD",  "name": "存储模组",        "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_DRAM",    "name": "DRAM",          "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_NORFL",   "name": "NOR FLASH",     "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_EEPROM",  "name": "EEPROM",        "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_HBM",     "name": "HBM 主线",       "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_HBM_PKG", "name": "HBM 封料",       "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_HBM_3D",  "name": "HBM 3D 封装",    "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_HBM_PCB", "name": "HBM 基板",       "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_HBM_EQUIP","name": "HBM 设备",      "level": 3, "parent_code": "IND_AI_STORAGE"},
    {"code": "IND_AI_HBM_DIST","name": "HBM 分销",       "level": 3, "parent_code": "IND_AI_STORAGE"},
]


# -------------------- 龙头清单 --------------------
# 字段顺序：industry_code, stock_code, stock_name, tier, reason, extra_dict(可选)

def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


_RAW = [
    # ============ AI 应用 ============
    # 1. AI+游戏
    ("IND_AI_GAME", "300418", "昆仑万维",  1, "AI 应用总龙头之一；AI+游戏龙头", None),
    ("IND_AI_GAME", "002558", "巨人网络",  1, "AI+游戏方向次龙头", None),
    ("IND_AI_GAME", "002354", "天娱数科",  2, None, None),
    ("IND_AI_GAME", "002517", "恺英网络",  2, None, None),
    ("IND_AI_GAME", "300002", "神州泰岳",  2, None, None),
    ("IND_AI_GAME", "002555", "三七互娱",  2, None, None),
    ("IND_AI_GAME", "002174", "游族网络",  3, None, None),
    ("IND_AI_GAME", "002624", "完美世界",  3, None, None),
    ("IND_AI_GAME", "300459", "汤姆猫",    3, None, None),
    ("IND_AI_GAME", "300494", "盛天网络",  3, None, None),

    # 2. AI+传媒
    ("IND_AI_MEDIA", "300058", "蓝色光标",  1, "AI+传媒龙头", None),
    ("IND_AI_MEDIA", "301171", "易点天下",  1, "AI 营销代表", None),
    ("IND_AI_MEDIA", "300781", "因赛集团",  2, None, None),
    ("IND_AI_MEDIA", "300242", "佳云科技",  2, None, None),
    ("IND_AI_MEDIA", "002400", "省广集团",  2, None, None),
    ("IND_AI_MEDIA", "600373", "中文传媒",  3, None, None),
    ("IND_AI_MEDIA", "300364", "中文在线",  3, None, None),
    ("IND_AI_MEDIA", "688201", "信安世纪",  3, None, None),

    # 3. AI+影视
    ("IND_AI_FILM", "300133", "华策影视",  1, "AI+影视龙头", None),
    ("IND_AI_FILM", "001330", "博纳影业",  2, None, None),
    ("IND_AI_FILM", "601595", "上海电影",  2, None, None),
    ("IND_AI_FILM", "300182", "捷成股份",  2, None, None),
    ("IND_AI_FILM", "600977", "中国电影",  3, None, None),
    ("IND_AI_FILM", "002739", "万达电影",  3, None, None),
    ("IND_AI_FILM", "300251", "光线传媒",  3, None, None),

    # 4. AI+电商
    ("IND_AI_ECOM", "300058", "蓝色光标",  1, "AI+电商方向", None),
    ("IND_AI_ECOM", "301171", "易点天下",  1, None, None),
    ("IND_AI_ECOM", "600556", "天下秀",    2, None, None),
    ("IND_AI_ECOM", "300773", "拉卡拉",    2, None, None),
    ("IND_AI_ECOM", "301110", "青木股份",  2, None, None),
    ("IND_AI_ECOM", "003010", "若羽臣",    3, None, None),
    ("IND_AI_ECOM", "002803", "吉宏股份",  3, None, None),
    ("IND_AI_ECOM", "300592", "华凯易佰",  3, None, None),
    ("IND_AI_ECOM", "002640", "跨境通",    3, None, None),

    # 5. AI+教育
    ("IND_AI_EDU", "002230", "科大讯飞",   1, "AI+教育绝对龙头", None),
    ("IND_AI_EDU", "002261", "拓维信息",   2, None, None),
    ("IND_AI_EDU", "600636", "国新文化",   2, None, None),
    ("IND_AI_EDU", "300192", "科德教育",   2, None, None),
    ("IND_AI_EDU", "600661", "昂立教育",   3, None, None),
    ("IND_AI_EDU", "000526", "学大教育",   3, None, None),
    ("IND_AI_EDU", "300559", "佳发教育",   3, None, None),
    ("IND_AI_EDU", "300235", "方直科技",   3, None, None),
    ("IND_AI_EDU", "300359", "全通教育",   3, None, None),
    ("IND_AI_EDU", "002599", "盛通股份",   3, None, None),

    # 6. AI+金融
    ("IND_AI_FIN", "600570", "恒生电子",   1, "AI+金融龙头", None),
    ("IND_AI_FIN", "300059", "东方财富",   1, None, None),
    ("IND_AI_FIN", "300033", "同花顺",     1, None, None),
    ("IND_AI_FIN", "300803", "指南针",     2, None, None),
    ("IND_AI_FIN", "688318", "财富趋势",   2, None, None),
    ("IND_AI_FIN", "300169", "天晟新材",   3, "概念外延", None),
    ("IND_AI_FIN", "603918", "金桥信息",   3, None, None),

    # 7. AI+绘画
    ("IND_AI_PAINT", "300624", "万兴科技",  1, "AI 应用总龙头之一；AI+绘画龙头", None),
    ("IND_AI_PAINT", "300036", "超图软件",  2, None, None),
    ("IND_AI_PAINT", "300364", "中文在线",  2, None, None),

    # 8. AI+办公
    ("IND_AI_OFFICE", "688111", "金山办公",  1, "AI+办公绝对龙头", None),
    ("IND_AI_OFFICE", "300628", "亿联网络",  2, None, None),
    ("IND_AI_OFFICE", "002362", "汉王科技",  2, None, None),
    ("IND_AI_OFFICE", "300624", "万兴科技",  1, "AI 应用总龙头", None),

    # 9. AI+医疗
    ("IND_AI_MEDICAL", "002777", "久远银海",  1, "AI+医疗龙头", None),
    ("IND_AI_MEDICAL", "300288", "朗玛信息",  2, None, None),
    ("IND_AI_MEDICAL", "688512", "山大地纬",  2, None, None),
    ("IND_AI_MEDICAL", "300451", "创业慧康",  2, None, None),
    ("IND_AI_MEDICAL", "300253", "卫宁健康",  2, None, None),
    ("IND_AI_MEDICAL", "300168", "万达信息",  3, None, None),
    ("IND_AI_MEDICAL", "603108", "润达医疗",  3, None, None),

    # 10. AI+矿山
    ("IND_AI_MINE", "300275", "梅安森",     1, "AI+矿山龙头", None),
    ("IND_AI_MINE", "688078", "龙软科技",   2, None, None),
    ("IND_AI_MINE", "300031", "宝通科技",   2, None, None),
    ("IND_AI_MINE", "000409", "云鼎科技",   3, None, None),
    ("IND_AI_MINE", "002583", "海能达",     3, None, None),

    # 11. AI+资讯
    ("IND_AI_NEWS", "301299", "卓创资讯",   1, "AI+资讯龙头", None),
    ("IND_AI_NEWS", "300226", "上海钢联",   2, None, None),
    ("IND_AI_NEWS", "300033", "同花顺",     2, None, None),
    ("IND_AI_NEWS", "300895", "铜牛信息",   3, None, None),

    # 12. AI+视频
    ("IND_AI_VIDEO", "603189", "网达软件",   1, "AI+视频龙头", None),
    ("IND_AI_VIDEO", "688039", "当虹科技",   2, None, None),
    ("IND_AI_VIDEO", "300079", "数码视讯",   3, None, None),

    # ============ AI 算力 ============
    # GPU 国产替代
    ("IND_AI_GPU", "688041", "海光信息",   1, "GPU 国产替代龙头", None),
    ("IND_AI_GPU", "688256", "寒武纪",     1, "AI 芯片代表", None),
    ("IND_AI_GPU", "688047", "龙芯中科",   2, None, None),
    ("IND_AI_GPU", "300474", "景嘉微",     2, "国产 GPU 老兵", None),

    # 华为 GPU
    ("IND_AI_HUAWEI_GPU", "000628", "高新发展",   1, "华为算力概念龙头", None),
    ("IND_AI_HUAWEI_GPU", "000034", "神州数码",   1, "华为伙伴", None),
    ("IND_AI_HUAWEI_GPU", "600100", "同方股份",   2, None, None),
    ("IND_AI_HUAWEI_GPU", "301236", "软通动力",   2, "华为生态", None),
    ("IND_AI_HUAWEI_GPU", "603496", "恒为科技",   2, None, None),
    ("IND_AI_HUAWEI_GPU", "600839", "四川长虹",   3, None, None),

    # 算力租赁
    ("IND_AI_RENT", "002771", "真视通",     1, "算力租赁龙头", None),
    ("IND_AI_RENT", "603220", "中贝通信",   1, None, None),
    ("IND_AI_RENT", "002229", "鸿博股份",   1, "算力租赁先锋", None),
    ("IND_AI_RENT", "603985", "恒润股份",   2, None, None),
    ("IND_AI_RENT", "002929", "润建股份",   2, None, None),
    ("IND_AI_RENT", "603629", "利通电子",   2, None, None),
    ("IND_AI_RENT", "600186", "莲花健康",   3, "原莲花味精，跨界算力", None),
    ("IND_AI_RENT", "002178", "延华智能",   3, None, None),
    ("IND_AI_RENT", "002757", "南兴股份",   3, None, None),
    ("IND_AI_RENT", "003007", "直真科技",   3, None, None),
    ("IND_AI_RENT", "300280", "紫天科技",   3, None, None),

    # ============ 光模块产业链 ============
    # 光模块（汇总位）
    ("IND_AI_OPTMOD", "300308", "中际旭创",   1, "光模块绝对龙头", None),
    ("IND_AI_OPTMOD", "000988", "华工科技",   1, "华为金牌供应商", None),
    ("IND_AI_OPTMOD", "002281", "光迅科技",   1, "光模块/光器件双龙头", None),
    ("IND_AI_OPTMOD", "300502", "新易盛",     1, "光模块第一梯队", None),
    ("IND_AI_OPTMOD", "603083", "剑桥科技",   2, None, None),
    ("IND_AI_OPTMOD", "300548", "博创科技",   2, None, None),
    ("IND_AI_OPTMOD", "688205", "德科立",     2, None, None),
    ("IND_AI_OPTMOD", "301205", "联特科技",   2, None, None),
    ("IND_AI_OPTMOD", "000070", "特发信息",   3, None, None),
    ("IND_AI_OPTMOD", "002902", "铭普光磁",   3, None, None),
    ("IND_AI_OPTMOD", "688609", "九联科技",   3, None, None),
    ("IND_AI_OPTMOD", "300570", "太辰光",     3, None, None),
    ("IND_AI_OPTMOD", "000936", "华西股份",   3, None, None),
    ("IND_AI_OPTMOD", "688662", "富信科技",   3, None, None),

    # 光芯片
    ("IND_AI_OPTCHIP", "688048", "长光华芯",   1, "光芯片龙头", None),
    ("IND_AI_OPTCHIP", "688498", "源杰科技",   1, None, None),
    ("IND_AI_OPTCHIP", "688313", "仕佳光子",   2, None, None),
    ("IND_AI_OPTCHIP", "600105", "永鼎股份",   3, None, None),

    # 光器件
    ("IND_AI_OPTDEV", "002281", "光迅科技",   1, "光器件龙头", None),
    ("IND_AI_OPTDEV", "300394", "天孚通信",   1, "高速光引擎+器件双龙头", None),
    ("IND_AI_OPTDEV", "300548", "博创科技",   2, None, None),
    ("IND_AI_OPTDEV", "300570", "太辰光",     2, None, None),
    ("IND_AI_OPTDEV", "300620", "光库科技",   2, None, None),

    # 光设备
    ("IND_AI_OPTEQUIP", "300757", "罗博特科",   1, "光模块设备龙头", None),

    # 石英晶振
    ("IND_AI_QUARTZ", "603738", "泰晶科技",   1, "石英晶振龙头", None),
    ("IND_AI_QUARTZ", "002199", "东晶电子",   2, None, None),
    ("IND_AI_QUARTZ", "300460", "惠伦晶体",   2, None, None),
    ("IND_AI_QUARTZ", "871981", "晶赛科技",   3, "北交所", None),

    # 陶瓷外壳
    ("IND_AI_CERAMIC", "003031", "中瓷电子",   1, "电子陶瓷外壳唯一标的", None),

    # 滤光片
    ("IND_AI_FILTER", "301183", "东田微",     1, "滤光片龙头", None),
    ("IND_AI_FILTER", "002273", "水晶光电",   1, "光学龙头", None),
    ("IND_AI_FILTER", "002962", "五方光电",   2, None, None),
    ("IND_AI_FILTER", "688195", "腾景科技",   2, None, None),

    # 高速光引擎
    ("IND_AI_OPTENG", "300394", "天孚通信",   1, "高速光引擎独家龙头", None),

    # 高速电缆 DAC
    ("IND_AI_DAC", "300913", "兆龙互连",   1, "DAC 高速电缆龙头", None),

    # 薄膜铌酸锂
    ("IND_AI_LIBNO3", "300620", "光库科技",   1, "薄膜铌酸锂稀缺标的", None),

    # 光模块散热
    ("IND_AI_HEAT", "688662", "富信科技",   1, "TEC 半导体制冷器件", None),
    ("IND_AI_HEAT", "600330", "天通股份",   2, None, None),

    # 铜连接
    ("IND_AI_COPPER", "002130", "沃尔核材",   1, "铜连接/线缆龙头", None),
    ("IND_AI_COPPER", "688629", "华丰科技",   1, None, None),
    ("IND_AI_COPPER", "688668", "鼎通科技",   1, None, None),
    ("IND_AI_COPPER", "605277", "新亚电子",   2, None, None),
    ("IND_AI_COPPER", "300913", "兆龙互连",   2, None, None),
    ("IND_AI_COPPER", "300252", "金信诺",     2, None, None),
    ("IND_AI_COPPER", "300548", "博创科技",   3, None, None),
    ("IND_AI_COPPER", "601137", "博威合金",   3, None, None),

    # ============ PCB 核心 ============
    ("IND_AI_PCB", "002463", "沪电股份",   1, "AI 服务器 PCB 绝对龙头", None),
    ("IND_AI_PCB", "300476", "胜宏科技",   1, "高多层 PCB 龙头", None),
    ("IND_AI_PCB", "002916", "深南电路",   1, "PCB+载板龙头", None),
    ("IND_AI_PCB", "688183", "生益电子",   2, None, None),
    ("IND_AI_PCB", "001389", "广合科技",   2, "次新", {"is_new": True}),

    # ============ 液冷 ============
    ("IND_AI_LIQCOOL", "002837", "英维克",     1, "液冷绝对龙头", None),
    ("IND_AI_LIQCOOL", "300499", "高澜股份",   1, "液冷代表", None),
    ("IND_AI_LIQCOOL", "002272", "川润股份",   2, None, None),
    ("IND_AI_LIQCOOL", "002418", "康盛股份",   2, None, None),
    ("IND_AI_LIQCOOL", "603912", "佳力图",     2, "数据中心精密空调", None),
    ("IND_AI_LIQCOOL", "002536", "飞龙股份",   2, None, None),
    ("IND_AI_LIQCOOL", "002335", "科华数据",   2, None, None),
    ("IND_AI_LIQCOOL", "000977", "浪潮信息",   2, "服务器+液冷", None),
    ("IND_AI_LIQCOOL", "000938", "紫光股份",   2, "服务器+液冷", None),
    ("IND_AI_LIQCOOL", "603019", "中科曙光",   2, "服务器+液冷", None),
    ("IND_AI_LIQCOOL", "300602", "飞荣达",     2, "导热散热", None),
    ("IND_AI_LIQCOOL", "301018", "申菱环境",   2, "数据中心环境", None),
    ("IND_AI_LIQCOOL", "002313", "日海智能",   3, None, None),
    ("IND_AI_LIQCOOL", "600506", "统一股份",   3, None, None),
    ("IND_AI_LIQCOOL", "301128", "强瑞技术",   3, None, None),
    ("IND_AI_LIQCOOL", "002281", "光迅科技",   3, "外延", None),
    ("IND_AI_LIQCOOL", "300017", "网宿科技",   3, None, None),
    ("IND_AI_LIQCOOL", "300322", "硕贝德",     3, None, None),
    ("IND_AI_LIQCOOL", "300709", "精研科技",   3, None, None),
    ("IND_AI_LIQCOOL", "300870", "欧陆通",     3, None, None),
    ("IND_AI_LIQCOOL", "300731", "科创新源",   3, None, None),
    ("IND_AI_LIQCOOL", "872808", "曙光数创",   3, "北交所", None),

    # ============ AI 存储 ============
    # 连接器
    ("IND_AI_MEMCONN", "300991", "创益通",     1, "存储连接器标的", None),
    ("IND_AI_MEMCONN", "002654", "万润科技",   3, "转型概念", None),

    # 模组
    ("IND_AI_MEMMOD", "301308", "江波龙",     1, "存储模组龙头", None),
    ("IND_AI_MEMMOD", "688525", "佰维存储",   1, None, None),
    ("IND_AI_MEMMOD", "001309", "德明利",     2, None, None),

    # DRAM
    ("IND_AI_DRAM", "603986", "兆易创新",   1, "DRAM 国产代表", None),
    ("IND_AI_DRAM", "300223", "北京君正",   1, "ISSI 车规 DRAM", None),
    ("IND_AI_DRAM", "688110", "东芯股份",   2, None, None),

    # NOR FLASH
    ("IND_AI_NORFL", "603986", "兆易创新",   1, "NOR Flash 龙头", None),
    ("IND_AI_NORFL", "688766", "普冉股份",   1, None, None),
    ("IND_AI_NORFL", "688416", "恒烁股份",   2, None, None),

    # EEPROM
    ("IND_AI_EEPROM", "688123", "聚辰股份",   1, "EEPROM 龙头", None),
    ("IND_AI_EEPROM", "688766", "普冉股份",   2, None, None),
    ("IND_AI_EEPROM", "688385", "复旦微电",   2, None, None),

    # HBM 主线
    ("IND_AI_HBM", "600667", "太极实业",   1, "HBM 封测代表", None),
    ("IND_AI_HBM", "300475", "香农芯创",   1, "HBM 分销+设计服务", None),
    ("IND_AI_HBM", "002409", "雅克科技",   1, "HBM 前驱体", None),
    ("IND_AI_HBM", "002559", "亚威股份",   2, None, None),
    # HBM 业务相关性
    ("IND_AI_HBM", "300302", "同有科技",   2, "业务相关", None),
    ("IND_AI_HBM", "300042", "朗科科技",   2, "业务相关", None),
    ("IND_AI_HBM", "688110", "东芯股份",   2, "业务相关", None),
    ("IND_AI_HBM", "688766", "普冉股份",   2, "业务相关", None),
    ("IND_AI_HBM", "688123", "聚辰股份",   2, "业务相关", None),
    ("IND_AI_HBM", "688416", "恒烁股份",   2, "业务相关", None),
    ("IND_AI_HBM", "300223", "北京君正",   2, "业务相关", None),
    ("IND_AI_HBM", "603986", "兆易创新",   2, "业务相关", None),

    # HBM 封料
    ("IND_AI_HBM_PKG", "688535", "华海诚科",   1, "HBM 环氧塑封料龙头", None),
    ("IND_AI_HBM_PKG", "300398", "飞凯材料",   2, None, None),
    ("IND_AI_HBM_PKG", "603002", "宏昌电子",   2, None, None),
    ("IND_AI_HBM_PKG", "688733", "壹石通",     2, None, None),
    ("IND_AI_HBM_PKG", "688300", "联瑞新材",   2, None, None),

    # HBM 3D 封装
    ("IND_AI_HBM_3D", "000021", "深科技",     1, "存储先进封装龙头", None),
    ("IND_AI_HBM_3D", "688535", "华海诚科",   2, None, None),
    ("IND_AI_HBM_3D", "300814", "中富电路",   2, None, None),

    # HBM 基板
    ("IND_AI_HBM_PCB", "300814", "中富电路",   1, "HBM 基板代表", None),
    ("IND_AI_HBM_PCB", "300903", "科翔股份",   2, None, None),
    ("IND_AI_HBM_PCB", "301132", "满坤科技",   2, None, None),

    # HBM 设备
    ("IND_AI_HBM_EQUIP", "603283", "赛腾股份",   1, "存储后道检测设备龙头", None),
    ("IND_AI_HBM_EQUIP", "002559", "亚威股份",   2, None, None),
    ("IND_AI_HBM_EQUIP", "300480", "光力科技",   2, "划片机+研磨机", None),
    ("IND_AI_HBM_EQUIP", "688037", "芯源微",     2, "涂胶/显影/去胶/清洗", None),
    ("IND_AI_HBM_EQUIP", "688630", "芯碁微装",   2, "LDI 有望应用先进封装", None),
    ("IND_AI_HBM_EQUIP", "300604", "长川科技",   2, "测试机/分选机", None),

    # HBM 分销
    ("IND_AI_HBM_DIST", "001287", "中电港",     1, "HBM 分销", None),
    ("IND_AI_HBM_DIST", "300475", "香农芯创",   1, "HBM 分销", None),
]


import json as _json

LEADERS = []
for ind, code, name, tier, reason, extra in _RAW:
    LEADERS.append({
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
    })
