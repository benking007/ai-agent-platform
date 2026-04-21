# -*- coding: utf-8 -*-
"""
汽车智能化标的汇总（鸿蒙智行 / 感知 / 座舱 / 决策 / 执行 / 综合）。

来源：用户「汽车智能化标的汇总」长文（含鸿蒙智行连板标的、感知层雷达与车载摄像头、
执行端、智能座舱、决策端、以及移为/启明/千方等；并提及 ETF 权重中德赛/中科创达较纯，
华域/拓普汽配、韦尔/立讯/闻泰消费电子延伸）。

与 ev_lithium_battery(IND_NEV_SMART) 等并存；本包用 IND_AIV_* 便于「智能化专题」检索。
"""

DESCRIPTION = "汽车智能化：鸿蒙智行/感知雷达与摄像头/执行/座舱/决策/综合+ETF权重备注"


INDUSTRIES = [
    {"code": "IND_AIV", "name": "汽车智能化", "level": 1, "source": "manual",
     "description": "无人驾驶/智能驾驶/车联网/鸿蒙智行；华为汽车扩散至智能化"},

    {"code": "IND_AIV_HARMONY", "name": "鸿蒙智行", "level": 2, "parent_code": "IND_AIV",
     "description": "华为鸿蒙智行概念；用户关注启明信息/凯众连板"},

    {"code": "IND_AIV_PERC_RDAR", "name": "感知层-雷达与光学", "level": 2, "parent_code": "IND_AIV",
     "description": "激光雷达、毫米波雷达、光学元件等"},

    {"code": "IND_AIV_CAM", "name": "感知层-车载摄像头", "level": 2, "parent_code": "IND_AIV"},

    {"code": "IND_AIV_ACT", "name": "执行端", "level": 2, "parent_code": "IND_AIV",
     "description": "制动、转向、照明、油门等"},

    {"code": "IND_AIV_COCKPIT", "name": "智能座舱", "level": 2, "parent_code": "IND_AIV"},

    {"code": "IND_AIV_DEC", "name": "决策端", "level": 2, "parent_code": "IND_AIV",
     "description": "高精地图、操作系统、车用芯片/软件"},

    {"code": "IND_AIV_MIX", "name": "智能化综合", "level": 2, "parent_code": "IND_AIV",
     "description": "通信安全、车路协同、整车合作智能化等"},

    {"code": "IND_AIV_ETF_NOTE", "name": "智能驾驶ETF权重参考", "level": 2, "parent_code": "IND_AIV",
     "description": "用户：德赛西威与中科创达较纯；华域/拓普汽配；韦尔/立讯/闻泰消费电子"},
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


_RAW: list[dict] = [
    # 鸿蒙智行
    _cn("IND_AIV_HARMONY", "002232", "启明信息", 1, "用户关注能否连板；鸿蒙智行"),
    _cn("IND_AIV_HARMONY", "603037", "凯众股份", 1, "用户关注能否连板"),
    _cn("IND_AIV_HARMONY", "301091", "深城交", 2, None),
    _cn("IND_AIV_HARMONY", "301221", "光庭信息", 2, None),
    _cn("IND_AIV_HARMONY", "300552", "万集科技", 1, None),
    _cn("IND_AIV_HARMONY", "002590", "万安科技", 2, None),
    _cn("IND_AIV_HARMONY", "300598", "诚迈科技", 2, "鸿蒙生态"),
    _cn("IND_AIV_HARMONY", "002869", "金溢科技", 2, "V2X/车路"),
    _cn("IND_AIV_HARMONY", "000851", "高鸿股份", 3, "若已摘帽请更新；用户列鸿蒙智行"),
    _cn("IND_AIV_HARMONY", "600699", "均胜电子", 1, "座舱+智驾"),
    _cn("IND_AIV_HARMONY", "002444", "巨星科技", 2, "工具+车载延伸"),
    # 感知-雷达光学
    _cn("IND_AIV_PERC_RDAR", "300552", "万集科技", 1, "激光雷达+V2X"),
    _cn("IND_AIV_PERC_RDAR", "002222", "福晶科技", 2, "光学元件"),
    _cn("IND_AIV_PERC_RDAR", "603297", "永新光学", 2, None),
    _cn("IND_AIV_PERC_RDAR", "002444", "巨星科技", 2, None),
    _cn("IND_AIV_PERC_RDAR", "002273", "水晶光电", 1, None),
    _cn("IND_AIV_PERC_RDAR", "688127", "蓝特光学", 2, None),
    # 车载摄像头
    _cn("IND_AIV_CAM", "002036", "联创电子", 1, "车载镜头"),
    _cn("IND_AIV_CAM", "002456", "欧菲光", 1, "车载摄像模组"),
    _cn("IND_AIV_CAM", "300691", "联合光电", 2, None),
    _cn("IND_AIV_CAM", "300790", "宇瞳光学", 2, None),
    _cn("IND_AIV_CAM", "301189", "奥尼电子", 3, None),
    _cn("IND_AIV_CAM", "603297", "永新光学", 2, None),
    _cn("IND_AIV_CAM", "603501", "韦尔股份", 1, "CIS 龙头"),
    _cn("IND_AIV_CAM", "605118", "力鼎光电", 2, None),
    _cn("IND_AIV_CAM", "605228", "神通科技", 3, None),
    _cn("IND_AIV_CAM", "688010", "福光股份", 3, None),
    _cn("IND_AIV_CAM", "688127", "蓝特光学", 2, None),
    _cn("IND_AIV_CAM", "688213", "思特威", 1, "车载 CIS"),
    _cn("IND_AIV_CAM", "688728", "格科微", 2, None),
    # 执行端
    _cn("IND_AIV_ACT", "002284", "亚太股份", 2, "制动"),
    _cn("IND_AIV_ACT", "002703", "浙江世宝", 2, "转向"),
    _cn("IND_AIV_ACT", "002590", "万安科技", 2, None),
    _cn("IND_AIV_ACT", "002055", "得润电子", 2, None),
    _cn("IND_AIV_ACT", "603596", "伯特利", 1, "线控制动龙头"),
    # 智能座舱
    _cn("IND_AIV_COCKPIT", "002813", "路畅科技", 2, None),
    _cn("IND_AIV_COCKPIT", "002906", "华阳集团", 1, None),
    _cn("IND_AIV_COCKPIT", "002920", "德赛西威", 1, "用户：ETF 较纯标的"),
    _cn("IND_AIV_COCKPIT", "600699", "均胜电子", 1, None),
    _cn("IND_AIV_COCKPIT", "300807", "天迈科技", 3, None),
    # 决策端
    _cn("IND_AIV_DEC", "002405", "四维图新", 1, "高精地图"),
    _cn("IND_AIV_DEC", "300598", "诚迈科技", 2, "操作系统"),
    _cn("IND_AIV_DEC", "300496", "中科创达", 1, "用户：ETF 较纯标的"),
    _cn("IND_AIV_DEC", "600718", "东软集团", 2, None),
    # 综合（雷达+车路+整车合作）
    _cn("IND_AIV_MIX", "300590", "移为通信", 2, "车载通信/芯片延伸"),
    _cn("IND_AIV_MIX", "002439", "启明星辰", 2, "车联网安全"),
    _cn("IND_AIV_MIX", "002373", "千方科技", 2, "车路协同"),
    _cn("IND_AIV_MIX", "002355", "兴民智通", 3, None),
    _cn("IND_AIV_MIX", "600418", "江淮汽车", 2, "华为合作整车"),
    _cn("IND_AIV_MIX", "600733", "北汽蓝谷", 2, "华为合作整车"),
    # ETF 权重参考（同一细分内标注属性）
    _cn("IND_AIV_ETF_NOTE", "002920", "德赛西威", 1, "智能驾驶 ETF：智能化纯度较高"),
    _cn("IND_AIV_ETF_NOTE", "300496", "中科创达", 1, "同上"),
    _cn("IND_AIV_ETF_NOTE", "600741", "华域汽车", 2, "ETF 权重：汽配"),
    _cn("IND_AIV_ETF_NOTE", "601689", "拓普集团", 2, "ETF 权重：汽配"),
    _cn("IND_AIV_ETF_NOTE", "603501", "韦尔股份", 2, "ETF 权重：消费电子/芯片"),
    _cn("IND_AIV_ETF_NOTE", "002475", "立讯精密", 2, "同上"),
    _cn("IND_AIV_ETF_NOTE", "600745", "闻泰科技", 2, "同上"),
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
    "overlap": "与 IND_NEV_SMART、new_energy_equipment 等可并存多身份",
}
