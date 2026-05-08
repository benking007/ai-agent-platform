# -*- coding: utf-8 -*-
"""
新能源设备股梳理（激光 / 锂电设备 / 光伏设备 / 钙钛矿 / 电镀铜 / 4680 / 简版产业链）。

来源：用户「新能源设备股梳理」长文（含走势强弱观点、钙钛矿、HJT 电镀铜、特斯拉 4680、
欧洲禁售油车、简版整车锂电锂矿材料智能化汽配一体压铸）。

说明：
- 与 robotics_automation(IND_AE_*)、solar_pv(IND_PV_EQUIP)、ev_lithium_battery(IND_NEV_*)
  并存；本包用 IND_NEE_* 便于「设备专题」一键检索。
- 美股特斯拉不入池；港股蔚小理已在 ev_lithium_battery，简版整车仅列 A 股比亚迪。
- 用户「广东宏图」→ 002101 广东鸿图；「罗伯特科」→ 300757 罗博特科。
"""

DESCRIPTION = "新能源设备专题：激光/锂电光伏设备/钙钛矿/电镀铜/4680/简版产业链（含用户强弱观点备注）"


INDUSTRIES = [
    {"code": "IND_NEE", "name": "新能源设备", "level": 1, "source": "manual",
     "description": "激光+锂电设备+光伏设备+钙钛矿+电镀铜+4680+产业链简表"},

    {"code": "IND_NEE_LASER", "name": "激光设备(新能源)", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_LI_EQ", "name": "锂电设备(新能源)", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_PV_EQ", "name": "光伏设备(新能源)", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_PERO", "name": "钙钛矿概念", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_CU_G", "name": "电镀铜-图形化设备", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_CU_P", "name": "电镀铜-电镀设备", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_CU_M", "name": "电镀铜-栅线/掩膜材料", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_4680", "name": "4680电池产业链(关注池)", "level": 2, "parent_code": "IND_NEE"},
    {"code": "IND_NEE_SUM", "name": "新能源车产业链简表", "level": 2, "parent_code": "IND_NEE"},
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
    # 激光（用户：锐科、联赢走势较强）
    _cn("IND_NEE_LASER", "002008", "大族激光", 1, "激光平台龙头"),
    _cn("IND_NEE_LASER", "300776", "帝尔激光", 1, "光伏激光"),
    _cn("IND_NEE_LASER", "688559", "海目星", 1, "锂电+光伏激光"),
    _cn("IND_NEE_LASER", "688518", "联赢激光", 1, "用户：走势较强"),
    _cn("IND_NEE_LASER", "300747", "锐科激光", 1, "用户：走势较强"),
    # 锂电设备（用户：杭可、利元亨最强）
    _cn("IND_NEE_LI_EQ", "300450", "先导智能", 1, "锂电设备龙头"),
    _cn("IND_NEE_LI_EQ", "300457", "赢合科技", 1, None),
    _cn("IND_NEE_LI_EQ", "688559", "海目星", 1, "锂电+光伏"),
    _cn("IND_NEE_LI_EQ", "688006", "杭可科技", 1, "用户：走势最强之一"),
    _cn("IND_NEE_LI_EQ", "300340", "科恒股份", 2, None),
    _cn("IND_NEE_LI_EQ", "688499", "利元亨", 1, "用户：走势最强之一"),
    # 光伏设备
    _cn("IND_NEE_PV_EQ", "300751", "迈为股份", 1, "HJT 设备龙头"),
    _cn("IND_NEE_PV_EQ", "688556", "高测股份", 1, "切片龙头"),
    _cn("IND_NEE_PV_EQ", "300776", "帝尔激光", 1, "光伏激光龙头"),
    _cn("IND_NEE_PV_EQ", "688559", "海目星", 2, "光伏激光新秀 SE"),
    _cn("IND_NEE_PV_EQ", "688516", "奥特维", 1, "串焊机龙头"),
    _cn("IND_NEE_PV_EQ", "300316", "晶盛机电", 1, "晶体生长龙头"),
    _cn("IND_NEE_PV_EQ", "000821", "京山轻机", 1, "钙钛矿/组件设备；用户提及摸新高"),
    _cn("IND_NEE_PV_EQ", "603396", "金辰股份", 2, "组件设备"),
    _cn("IND_NEE_PV_EQ", "300724", "捷佳伟创", 1, "TOPCon 龙头；用户逆势大涨"),
    # 钙钛矿
    _cn("IND_NEE_PERO", "300585", "奥联电子", 1, "用户：钙钛矿最强+机器人概念"),
    _cn("IND_NEE_PERO", "000821", "京山轻机", 1, "用户：仅次于奥联"),
    _cn("IND_NEE_PERO", "600477", "杭萧钢构", 2, "用户：有所表现"),
    _cn("IND_NEE_PERO", "600586", "金晶科技", 2, "光伏玻璃"),
    _cn("IND_NEE_PERO", "002514", "宝馨科技", 2, "用户：补涨"),
    _cn("IND_NEE_PERO", "688025", "杰普特", 2, "激光设备"),
    _cn("IND_NEE_PERO", "300776", "帝尔激光", 2, None),
    _cn("IND_NEE_PERO", "601012", "隆基绿能", 2, "生产端"),
    _cn("IND_NEE_PERO", "688223", "晶科能源", 2, None),
    _cn("IND_NEE_PERO", "002459", "晶澳科技", 2, None),
    _cn("IND_NEE_PERO", "688599", "天合光能", 2, None),
    _cn("IND_NEE_PERO", "300118", "东方日升", 2, None),
    # 电镀铜-图形化
    _cn("IND_NEE_CU_G", "300751", "迈为股份", 1, "光刻路线"),
    _cn("IND_NEE_CU_G", "300331", "苏大维格", 2, "光刻路线"),
    _cn("IND_NEE_CU_G", "688630", "芯碁微装", 2, "激光路线"),
    _cn("IND_NEE_CU_G", "688003", "天准科技", 2, "激光路线"),
    _cn("IND_NEE_CU_G", "300776", "帝尔激光", 1, "激光开槽"),
    # 电镀铜-电镀
    _cn("IND_NEE_CU_P", "688700", "东威科技", 1, "电镀设备+纳电池"),
    _cn("IND_NEE_CU_P", "300757", "罗博特科", 1, "原文罗伯特科"),
    # 电镀铜-材料/合作
    _cn("IND_NEE_CU_M", "002529", "海源复材", 2, "与捷得宝合作铜栅线"),
    _cn("IND_NEE_CU_M", "300537", "广信材料", 2, "光伏感光胶/掩膜"),
    # 4680 关注池
    _cn("IND_NEE_4680", "300217", "东方电热", 1, "4680 产业链关注"),
    _cn("IND_NEE_4680", "688518", "联赢激光", 1, None),
    _cn("IND_NEE_4680", "688006", "杭可科技", 1, None),
    _cn("IND_NEE_4680", "688559", "海目星", 1, "用户持有；走势待跟上"),
    # 简版产业链（特斯拉不入；蔚小理港股已在 ev 包）
    _cn("IND_NEE_SUM", "002594", "比亚迪", 1, "整车+电池"),
    _cn("IND_NEE_SUM", "300750", "宁德时代", 1, "锂电池"),
    _cn("IND_NEE_SUM", "300014", "亿纬锂能", 1, None),
    _cn("IND_NEE_SUM", "002074", "国轩高科", 1, None),
    _cn("IND_NEE_SUM", "300450", "先导智能", 1, "锂电设备"),
    _cn("IND_NEE_SUM", "688006", "杭可科技", 1, None),
    _cn("IND_NEE_SUM", "688559", "海目星", 1, None),
    _cn("IND_NEE_SUM", "002460", "赣锋锂业", 1, "锂矿"),
    _cn("IND_NEE_SUM", "002466", "天齐锂业", 1, None),
    _cn("IND_NEE_SUM", "002738", "中矿资源", 1, None),
    _cn("IND_NEE_SUM", "002812", "恩捷股份", 1, "锂电材料隔膜"),
    _cn("IND_NEE_SUM", "300769", "德方纳米", 1, "铁锂"),
    _cn("IND_NEE_SUM", "002407", "多氟多", 1, None),
    _cn("IND_NEE_SUM", "002920", "德赛西威", 1, "智能化"),
    _cn("IND_NEE_SUM", "300496", "中科创达", 1, None),
    _cn("IND_NEE_SUM", "600741", "华域汽车", 1, "汽配"),
    _cn("IND_NEE_SUM", "600699", "均胜电子", 1, None),
    _cn("IND_NEE_SUM", "002906", "华阳集团", 1, None),
    _cn("IND_NEE_SUM", "300415", "伊之密", 1, "一体化压铸设备"),
    _cn("IND_NEE_SUM", "002101", "广东鸿图", 1, "原文广东宏图"),
    _cn("IND_NEE_SUM", "603348", "文灿股份", 1, "一体化压铸"),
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
    "us": ["特斯拉 TSLA 不入池；蔚小理见 ev_lithium_battery 港股"],
    "typos_fixed": ["广东宏图→广东鸿图 002101", "罗伯特科→罗博特科 300757"],
}
