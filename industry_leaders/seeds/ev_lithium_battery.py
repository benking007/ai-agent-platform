# -*- coding: utf-8 -*-
"""
新能源车 + 锂电池产业链龙头种子。

来源：用户「新能源车、锂电池产业链汇总」清单。
- 整车：特斯拉为美股不入池；比亚迪等 A 股；小鹏/理想/蔚来为港股 listing=HK
- 港股：09868 小鹏、02015 理想、09866 蔚来
- 猛狮科技曾退市风险，不入库
- 「湖北华润」磷酸铁锂原文疑为笔误，入 688275 万润新能并注明 reason

与 solar_pv 中 IND_PV_STORAGE 等有重叠标的（宁德、比亚迪等）属多行业身份，刻意保留。
"""

DESCRIPTION = "新能源车+锂电全链：整车/动力与储能电池/设备/智能化/锂钴镍/正极负极电解液隔膜/结构件/冷板/复合箔/箔材/回收"


INDUSTRIES = [
    {"code": "IND_NEV", "name": "新能源车产业链", "level": 1, "source": "manual",
     "description": "整车 + 动力电池 + 储能 + 锂电设备 + 智能化 + 上游锂钴镍 + 四大材料 + 结构件/冷板/箔材/回收"},

    {"code": "IND_NEV_OEM", "name": "整车品牌", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_PWR_BAT", "name": "动力电池", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_STOR_BAT", "name": "储能电池", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_LI_EQUIP", "name": "锂电设备", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_SMART", "name": "汽车智能化", "level": 2, "parent_code": "IND_NEV"},

    {"code": "IND_NEV_LI_MINE", "name": "锂矿", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_LI_SALT", "name": "盐湖提锂", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_LI_MICA", "name": "云母提锂", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_LI_OTHER", "name": "锂资源其他", "level": 2, "parent_code": "IND_NEV"},

    {"code": "IND_NEV_CO", "name": "上游钴", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_NI", "name": "上游镍", "level": 2, "parent_code": "IND_NEV"},

    {"code": "IND_NEV_CAT_NCM", "name": "正极-三元材料", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_CAT_PREC", "name": "正极-三元前驱体", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_CAT_LFP", "name": "正极-磷酸铁锂", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_CAT_PVDF", "name": "正极-PVDF", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_CAT_MN", "name": "正极-电解锰", "level": 2, "parent_code": "IND_NEV"},

    {"code": "IND_NEV_ANODE", "name": "负极材料", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_ELECTROLYTE", "name": "电解液", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_SEPARATOR", "name": "隔膜", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_STRUCT", "name": "锂电池结构件", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_COOLPLATE", "name": "水冷板", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_CCU", "name": "复合集流体", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_AL_FOIL", "name": "铝箔", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_CU_FOIL", "name": "铜箔", "level": 2, "parent_code": "IND_NEV"},
    {"code": "IND_NEV_RECYCLE", "name": "锂电池回收", "level": 2, "parent_code": "IND_NEV"},
]


def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


def _cn(ind: str, code: str, name: str, tier: int, reason: str | None = None) -> dict:
    return {
        "industry_code": ind, "stock_code": code, "stock_name": name,
        "listing": "CN", "tier": tier,
        "tag": {1: "absolute", 2: "sub", 3: "candidate"}[tier],
        "source": "manual", "reason": reason, "score": _score(tier),
        "start_date": "2026-04-21", "extra": None,
    }


def _hk(ind: str, sym: str, name: str, tier: int, reason: str | None = None) -> dict:
    return {
        "industry_code": ind, "stock_code": sym, "stock_name": name,
        "listing": "HK", "tier": tier,
        "tag": {1: "absolute", 2: "sub", 3: "candidate"}[tier],
        "source": "manual", "reason": reason, "score": _score(tier),
        "start_date": "2026-04-21", "extra": None,
    }


_RAW: list[dict] = [
    # 整车（美股特斯拉不入池）
    _cn("IND_NEV_OEM", "002594", "比亚迪", 1, "新能源整车+电池龙头"),
    _hk("IND_NEV_OEM", "09868.HK", "小鹏汽车-W", 1, "港股新势力"),
    _hk("IND_NEV_OEM", "02015.HK", "理想汽车-W", 1, None),
    _hk("IND_NEV_OEM", "09866.HK", "蔚来-SW", 1, None),
    _cn("IND_NEV_OEM", "000957", "中通客车", 2, "原文中通"),
    _cn("IND_NEV_OEM", "601633", "长城汽车", 1, None),
    # 动力电池
    _cn("IND_NEV_PWR_BAT", "300750", "宁德时代", 1, "动力电池全球龙头"),
    _cn("IND_NEV_PWR_BAT", "002594", "比亚迪", 1, None),
    _cn("IND_NEV_PWR_BAT", "300014", "亿纬锂能", 1, None),
    _cn("IND_NEV_PWR_BAT", "002074", "国轩高科", 1, None),
    _cn("IND_NEV_PWR_BAT", "300207", "欣旺达", 1, None),
    # 储能电池
    _cn("IND_NEV_STOR_BAT", "688063", "派能科技", 1, "户储电池龙头"),
    _cn("IND_NEV_STOR_BAT", "300438", "鹏辉能源", 1, None),
    _cn("IND_NEV_STOR_BAT", "300068", "南都电源", 2, None),
    _cn("IND_NEV_STOR_BAT", "002121", "科陆电子", 2, None),
    _cn("IND_NEV_STOR_BAT", "688819", "天能股份", 1, "铅锂并举；原文天能股份"),
    # 锂电设备
    _cn("IND_NEV_LI_EQUIP", "300450", "先导智能", 1, "锂电设备龙头"),
    _cn("IND_NEV_LI_EQUIP", "300457", "赢合科技", 1, None),
    _cn("IND_NEV_LI_EQUIP", "688006", "杭可科技", 1, None),
    _cn("IND_NEV_LI_EQUIP", "300340", "科恒股份", 2, None),
    _cn("IND_NEV_LI_EQUIP", "688499", "利元亨", 2, None),
    # 智能化
    _cn("IND_NEV_SMART", "002813", "路畅科技", 2, None),
    _cn("IND_NEV_SMART", "002906", "华阳集团", 1, "智能座舱"),
    _cn("IND_NEV_SMART", "002920", "德赛西威", 1, None),
    _cn("IND_NEV_SMART", "600699", "均胜电子", 1, None),
    _cn("IND_NEV_SMART", "300807", "天迈科技", 3, None),
    _cn("IND_NEV_SMART", "002405", "四维图新", 1, "高精地图"),
    _cn("IND_NEV_SMART", "300598", "诚迈科技", 2, None),
    _cn("IND_NEV_SMART", "300496", "中科创达", 1, "汽车软件"),
    _cn("IND_NEV_SMART", "600718", "东软集团", 2, None),
    # 锂矿
    _cn("IND_NEV_LI_MINE", "002460", "赣锋锂业", 1, "锂盐龙头"),
    _cn("IND_NEV_LI_MINE", "002466", "天齐锂业", 1, None),
    _cn("IND_NEV_LI_MINE", "002192", "融捷股份", 2, None),
    _cn("IND_NEV_LI_MINE", "002738", "中矿资源", 2, None),
    # 盐湖提锂
    _cn("IND_NEV_LI_SALT", "000792", "盐湖股份", 1, "盐湖提锂龙头"),
    _cn("IND_NEV_LI_SALT", "600499", "科达制造", 2, "参股蓝科锂业"),
    _cn("IND_NEV_LI_SALT", "600773", "西藏城投", 2, None),
    _cn("IND_NEV_LI_SALT", "000408", "藏格矿业", 1, None),
    # 云母提锂
    _cn("IND_NEV_LI_MICA", "002176", "江特电机", 1, "云母提锂"),
    _cn("IND_NEV_LI_MICA", "002756", "永兴材料", 1, None),
    _cn("IND_NEV_LI_MICA", "002667", "威领股份", 2, "原鞍重股份"),
    # 锂其他
    _cn("IND_NEV_LI_OTHER", "002497", "雅化集团", 2, None),
    _cn("IND_NEV_LI_OTHER", "002240", "盛新锂能", 1, None),
    _cn("IND_NEV_LI_OTHER", "000762", "西藏矿业", 2, None),
    _cn("IND_NEV_LI_OTHER", "600338", "西藏珠峰", 2, None),
    _cn("IND_NEV_LI_OTHER", "000546", "金圆股份", 3, None),
    # 钴
    _cn("IND_NEV_CO", "603799", "华友钴业", 1, "钴+三元一体化龙头"),
    _cn("IND_NEV_CO", "300618", "寒锐钴业", 1, None),
    _cn("IND_NEV_CO", "603993", "洛阳钼业", 1, "铜钴矿"),
    # 镍
    _cn("IND_NEV_NI", "300208", "青岛中程", 3, None),
    _cn("IND_NEV_NI", "002340", "格林美", 1, "前驱体+镍资源"),
    _cn("IND_NEV_NI", "603799", "华友钴业", 1, "镍+钴"),
    _cn("IND_NEV_NI", "600711", "盛屯矿业", 2, None),
    # 三元正极
    _cn("IND_NEV_CAT_NCM", "688005", "容百科技", 1, "高镍三元龙头"),
    _cn("IND_NEV_CAT_NCM", "300073", "当升科技", 1, None),
    _cn("IND_NEV_CAT_NCM", "603799", "华友钴业", 1, None),
    _cn("IND_NEV_CAT_NCM", "688779", "长远锂科", 2, None),
    _cn("IND_NEV_CAT_NCM", "688707", "振华新材", 2, None),
    _cn("IND_NEV_CAT_NCM", "688778", "厦钨新能", 2, None),
    _cn("IND_NEV_CAT_NCM", "835185", "贝特瑞", 1, "北交所；正极+负极"),
    _cn("IND_NEV_CAT_NCM", "600884", "杉杉股份", 1, None),
    # 三元前驱体
    _cn("IND_NEV_CAT_PREC", "300919", "中伟股份", 1, "前驱体龙头"),
    _cn("IND_NEV_CAT_PREC", "002340", "格林美", 1, None),
    _cn("IND_NEV_CAT_PREC", "603799", "华友钴业", 1, None),
    # 磷酸铁锂
    _cn("IND_NEV_CAT_LFP", "301358", "湖南裕能", 1, "铁锂正极龙头"),
    _cn("IND_NEV_CAT_LFP", "300769", "德方纳米", 1, None),
    _cn("IND_NEV_CAT_LFP", "002805", "丰元股份", 2, None),
    _cn("IND_NEV_CAT_LFP", "603906", "龙蟠科技", 2, None),
    _cn("IND_NEV_CAT_LFP", "688275", "万润新能", 2, "原文「湖北华润」疑笔误；湖北铁锂材料代表"),
    _cn("IND_NEV_CAT_LFP", "835185", "贝特瑞", 1, "铁锂+硅基"),
    # PVDF（正极辅材）
    _cn("IND_NEV_CAT_PVDF", "600673", "东阳光", 2, None),
    _cn("IND_NEV_CAT_PVDF", "600160", "巨化股份", 1, None),
    _cn("IND_NEV_CAT_PVDF", "300343", "联创股份", 2, None),
    # 电解锰
    _cn("IND_NEV_CAT_MN", "002125", "湘潭电化", 1, None),
    _cn("IND_NEV_CAT_MN", "600367", "红星发展", 2, None),
    # 负极
    _cn("IND_NEV_ANODE", "000009", "中国宝安", 1, "控股贝特瑞"),
    _cn("IND_NEV_ANODE", "603659", "璞泰来", 1, "人造石墨龙头"),
    _cn("IND_NEV_ANODE", "600884", "杉杉股份", 1, None),
    _cn("IND_NEV_ANODE", "300035", "中科电气", 2, None),
    # 电解液
    _cn("IND_NEV_ELECTROLYTE", "002709", "天赐材料", 1, "电解液龙头"),
    _cn("IND_NEV_ELECTROLYTE", "603026", "胜华新材", 1, "原石大胜华"),
    _cn("IND_NEV_ELECTROLYTE", "301238", "瑞泰新材", 2, None),
    _cn("IND_NEV_ELECTROLYTE", "002407", "多氟多", 1, "六氟磷酸锂"),
    _cn("IND_NEV_ELECTROLYTE", "002759", "天际股份", 2, None),
    _cn("IND_NEV_ELECTROLYTE", "002326", "永太科技", 2, None),
    _cn("IND_NEV_ELECTROLYTE", "300082", "奥克股份", 3, None),
    _cn("IND_NEV_ELECTROLYTE", "300037", "新宙邦", 1, None),
    _cn("IND_NEV_ELECTROLYTE", "002091", "江苏国泰", 2, None),
    # 隔膜
    _cn("IND_NEV_SEPARATOR", "002812", "恩捷股份", 1, "隔膜全球龙头"),
    _cn("IND_NEV_SEPARATOR", "300568", "星源材质", 1, None),
    _cn("IND_NEV_SEPARATOR", "002080", "中材科技", 1, None),
    _cn("IND_NEV_SEPARATOR", "002108", "沧州明珠", 2, None),
    # 结构件
    _cn("IND_NEV_STRUCT", "002850", "科达利", 1, "结构件龙头"),
    _cn("IND_NEV_STRUCT", "300953", "震裕科技", 2, None),
    _cn("IND_NEV_STRUCT", "300382", "斯莱克", 2, None),
    _cn("IND_NEV_STRUCT", "301210", "金杨股份", 2, None),
    # 水冷板
    _cn("IND_NEV_COOLPLATE", "002126", "银轮股份", 1, "热管理龙头"),
    _cn("IND_NEV_COOLPLATE", "300337", "银邦股份", 2, None),
    _cn("IND_NEV_COOLPLATE", "002454", "松芝股份", 2, None),
    _cn("IND_NEV_COOLPLATE", "002239", "奥特佳", 2, None),
    _cn("IND_NEV_COOLPLATE", "300731", "科创新源", 2, None),
    _cn("IND_NEV_COOLPLATE", "300602", "飞荣达", 2, None),
    # 复合集流体
    _cn("IND_NEV_CCU", "688700", "东威科技", 1, None),
    _cn("IND_NEV_CCU", "688392", "骄成超声", 2, None),
    _cn("IND_NEV_CCU", "603800", "洪田股份", 2, "603800；原道森股份，复合铜箔设备"),
    _cn("IND_NEV_CCU", "688359", "三孚新科", 3, None),
    _cn("IND_NEV_CCU", "002992", "宝明科技", 2, None),
    _cn("IND_NEV_CCU", "002426", "胜利精密", 3, None),
    # 铝箔
    _cn("IND_NEV_AL_FOIL", "603876", "鼎胜新材", 1, "电池铝箔龙头"),
    _cn("IND_NEV_AL_FOIL", "300057", "万顺新材", 2, None),
    _cn("IND_NEV_AL_FOIL", "000807", "云铝股份", 1, None),
    _cn("IND_NEV_AL_FOIL", "600219", "南山铝业", 1, None),
    _cn("IND_NEV_AL_FOIL", "600673", "东阳光", 2, None),
    _cn("IND_NEV_AL_FOIL", "600888", "新疆众和", 2, None),
    # 铜箔
    _cn("IND_NEV_CU_FOIL", "600110", "诺德股份", 1, "锂电铜箔"),
    _cn("IND_NEV_CU_FOIL", "688388", "嘉元科技", 1, None),
    _cn("IND_NEV_CU_FOIL", "301217", "铜冠铜箔", 2, None),
    _cn("IND_NEV_CU_FOIL", "301150", "中一科技", 2, None),
    # 回收
    _cn("IND_NEV_RECYCLE", "002009", "天奇股份", 1, "锂电回收龙头"),
    _cn("IND_NEV_RECYCLE", "000826", "启迪环境", 3, None),
    _cn("IND_NEV_RECYCLE", "603867", "新化股份", 2, None),
    _cn("IND_NEV_RECYCLE", "002347", "泰尔股份", 3, None),
    _cn("IND_NEV_RECYCLE", "000573", "粤宏远A", 3, None),
    _cn("IND_NEV_RECYCLE", "301049", "超越科技", 3, None),
]

_seen: set[tuple[str, str, str, str]] = set()
LEADERS: list[dict] = []
for row in _RAW:
    key = (row["industry_code"], row["stock_code"], row.get("listing", "CN"), row["start_date"])
    if key in _seen:
        continue
    _seen.add(key)
    LEADERS.append(row)

SKIP_NOTES = {
    "us_stock": ["特斯拉 TSLA 不入池"],
    "delisted_or_high_risk": ["猛狮科技曾退市/风险，不入库"],
    "name_corrections": ["鞍重股份→002667 威领股份", "道森股份→603800 洪田股份", "湖北华润→688275 万润新能（存疑标注）"],
}
