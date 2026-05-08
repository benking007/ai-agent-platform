# -*- coding: utf-8 -*-
"""
光伏产业链龙头种子（硅料→辅材→硅片/电池/组件→逆变器/储能→设备→运营商/电站）。

来源：用户「光伏行业股票」清单。
- A 股/北交所：listing=CN
- 港股：协鑫科技 03800、新特能源 01799、信义光能 00968 → listing=HK
- 非上市：宁波台塑不入库；美股不入池

名称/代码勘误：
- 赛伍技术 → **603212**（非 688212 澳华内镜）
- TCL中环 → **002129**（原中环股份）
- 弘元绿能 → **603185**（原上机数控）
- 凯盛新能 → **600876**（洛阳玻璃并入中建材光伏玻璃平台）
- 明阳电气 → **301291**（原文「明阳智气」）
- 胶膜原料 PVDF「联创」→ **300343 联创股份**（非 002036 联创电子）
- 运营商「中利集团」曾 ST，**不入库**；其余按清单
"""

DESCRIPTION = "光伏全链：硅料/辅材/硅片电池组件/胶膜玻璃/逆变器储能/设备/运营商/户用工商安装"


INDUSTRIES = [
    {"code": "IND_PV", "name": "光伏", "level": 1, "source": "manual",
     "description": "光伏制造链 + 逆变器/储能 + 电站运营与安装"},

    {"code": "IND_PV_SILICON_METAL", "name": "工业硅", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_TCS", "name": "三氯氢硅", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_POLYSI", "name": "多晶硅", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_QUARTZ", "name": "石英砂", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_DIAMOND", "name": "金刚线", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_PASTE", "name": "银浆", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_BACKSHEET", "name": "背板", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_RIBBON", "name": "焊带", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_FRAME", "name": "边框", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_JBOX", "name": "接线盒", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_CUFOIL_EQ", "name": "铜箔设备", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_CUFOIL_MAT", "name": "铜箔材料", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_HOTFIELD", "name": "光伏热场", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_GLASS", "name": "光伏玻璃", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_ENCAP", "name": "光伏胶膜", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_ENCAP_RESIN", "name": "胶膜原料(EVA/POE/PVDF等)", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_WAFER", "name": "硅片", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_CELL", "name": "电池片", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_MODULE", "name": "组件", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_STORAGE", "name": "光储-储能电池", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_INVERTER", "name": "光伏逆变器", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_XFMR", "name": "储能变压器", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_EQUIP", "name": "光伏设备", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_OPERATOR", "name": "光伏运营商", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_GEN", "name": "光伏发电", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_RESI", "name": "户用安装商", "level": 2, "parent_code": "IND_PV"},
    {"code": "IND_PV_CNI", "name": "工商业安装商", "level": 2, "parent_code": "IND_PV"},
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
    # 工业硅
    _cn("IND_PV_SILICON_METAL", "603260", "合盛硅业", 1, "工业硅龙头"),
    _cn("IND_PV_SILICON_METAL", "600596", "新安股份", 2, None),
    _cn("IND_PV_SILICON_METAL", "300821", "东岳硅材", 2, None),
    # 三氯氢硅
    _cn("IND_PV_TCS", "605366", "宏柏新材", 1, None),
    _cn("IND_PV_TCS", "603938", "三孚股份", 1, None),
    _cn("IND_PV_TCS", "605399", "晨光新材", 2, None),
    # 多晶硅
    _cn("IND_PV_POLYSI", "600438", "通威股份", 1, "硅料+电池龙头"),
    _hk("IND_PV_POLYSI", "03800.HK", "协鑫科技", 1, "港股硅料龙头"),
    _cn("IND_PV_POLYSI", "600089", "特变电工", 1, "控股新特能源多晶硅"),
    _hk("IND_PV_POLYSI", "01799.HK", "新特能源", 1, "港股多晶硅；特变电工控股"),
    _cn("IND_PV_POLYSI", "688303", "大全能源", 1, "硅料第一梯队"),
    # 石英砂
    _cn("IND_PV_QUARTZ", "603688", "石英股份", 1, "石英坩埚/砂龙头"),
    _cn("IND_PV_QUARTZ", "001269", "欧晶科技", 2, None),
    # 金刚线
    _cn("IND_PV_DIAMOND", "300700", "岱勒新材", 2, None),
    _cn("IND_PV_DIAMOND", "300861", "美畅股份", 1, "金刚线龙头"),
    _cn("IND_PV_DIAMOND", "688556", "高测股份", 1, "切片+金刚线"),
    # 银浆
    _cn("IND_PV_PASTE", "300842", "帝科股份", 1, None),
    _cn("IND_PV_PASTE", "688503", "聚和材料", 1, None),
    _cn("IND_PV_PASTE", "002079", "苏州固锝", 2, None),
    # 背板（赛伍 603212）
    _cn("IND_PV_BACKSHEET", "603212", "赛伍技术", 1, "背板龙头"),
    _cn("IND_PV_BACKSHEET", "688560", "明冠新材", 2, None),
    _cn("IND_PV_BACKSHEET", "300393", "中来股份", 2, None),
    # 焊带
    _cn("IND_PV_RIBBON", "301266", "宇邦新材", 1, None),
    _cn("IND_PV_RIBBON", "688226", "威腾电气", 2, None),
    _cn("IND_PV_RIBBON", "839167", "同享科技", 2, "北交所"),
    # 边框
    _cn("IND_PV_FRAME", "003038", "鑫铂股份", 1, None),
    _cn("IND_PV_FRAME", "002610", "爱康科技", 2, None),
    # 接线盒
    _cn("IND_PV_JBOX", "301168", "通灵股份", 1, None),
    _cn("IND_PV_JBOX", "301278", "快可电子", 2, None),
    # 铜箔设备
    _cn("IND_PV_CUFOIL_EQ", "688700", "东威科技", 1, None),
    _cn("IND_PV_CUFOIL_EQ", "688392", "骄成超声", 2, None),
    # 铜箔材料
    _cn("IND_PV_CUFOIL_MAT", "002992", "宝明科技", 2, None),
    _cn("IND_PV_CUFOIL_MAT", "600237", "铜峰电子", 3, None),
    _cn("IND_PV_CUFOIL_MAT", "002426", "胜利精密", 3, None),
    _cn("IND_PV_CUFOIL_MAT", "601208", "东材科技", 2, None),
    # 热场
    _cn("IND_PV_HOTFIELD", "688598", "金博股份", 1, "碳基热场龙头"),
    _cn("IND_PV_HOTFIELD", "688033", "天宜上佳", 2, None),
    # 光伏玻璃
    _cn("IND_PV_GLASS", "601865", "福莱特", 1, "光伏玻璃龙头"),
    _cn("IND_PV_GLASS", "600876", "凯盛新能", 1, "原洛阳玻璃；中建材光伏玻璃"),
    _cn("IND_PV_GLASS", "601636", "旗滨集团", 2, "浮法/光伏玻璃"),
    _cn("IND_PV_GLASS", "002613", "北玻股份", 3, None),
    _hk("IND_PV_GLASS", "00968.HK", "信义光能", 1, "港股光伏玻璃龙头"),
    # 胶膜
    _cn("IND_PV_ENCAP", "603806", "福斯特", 1, "胶膜绝对龙头"),
    _cn("IND_PV_ENCAP", "688680", "海优新材", 1, "一线胶膜"),
    _cn("IND_PV_ENCAP", "603212", "赛伍技术", 2, "二线胶膜+背板"),
    _cn("IND_PV_ENCAP", "603051", "鹿山新材", 2, None),
    _cn("IND_PV_ENCAP", "603330", "上海天洋", 3, None),
    # 胶膜原料
    _cn("IND_PV_ENCAP_RESIN", "003022", "联泓新科", 1, "EVA 粒子"),
    _cn("IND_PV_ENCAP_RESIN", "000301", "东方盛虹", 1, "斯尔邦 EVA"),
    _cn("IND_PV_ENCAP_RESIN", "600309", "万华化学", 2, "POE 等"),
    _cn("IND_PV_ENCAP_RESIN", "002648", "卫星化学", 2, "POE 产业链"),
    _cn("IND_PV_ENCAP_RESIN", "000819", "岳阳兴长", 3, None),
    _cn("IND_PV_ENCAP_RESIN", "600063", "皖维高新", 3, "PVB 等"),
    _cn("IND_PV_ENCAP_RESIN", "002407", "多氟多", 2, "PVDF 产业链"),
    _cn("IND_PV_ENCAP_RESIN", "603379", "三美股份", 2, "PVDF 上游"),
    _cn("IND_PV_ENCAP_RESIN", "605020", "永和股份", 2, "氟化工"),
    _cn("IND_PV_ENCAP_RESIN", "600673", "东阳光", 2, "PVDF 等"),
    _cn("IND_PV_ENCAP_RESIN", "300343", "联创股份", 2, "PVDF；非联创电子"),
    # 硅片
    _cn("IND_PV_WAFER", "601012", "隆基绿能", 1, "硅片+组件龙头"),
    _cn("IND_PV_WAFER", "002129", "TCL中环", 1, "原中环股份"),
    _cn("IND_PV_WAFER", "600481", "双良节能", 2, "硅片+设备"),
    _cn("IND_PV_WAFER", "603185", "弘元绿能", 2, "原上机数控"),
    _cn("IND_PV_WAFER", "601908", "京运通", 2, None),
    # 电池片
    _cn("IND_PV_CELL", "600438", "通威股份", 1, "电池片龙头"),
    _cn("IND_PV_CELL", "600732", "爱旭股份", 1, None),
    _cn("IND_PV_CELL", "688223", "晶科能源", 1, None),
    _cn("IND_PV_CELL", "002865", "钧达股份", 2, None),
    _cn("IND_PV_CELL", "300118", "东方日升", 2, None),
    # 组件
    _cn("IND_PV_MODULE", "601012", "隆基绿能", 1, None),
    _cn("IND_PV_MODULE", "688223", "晶科能源", 1, None),
    _cn("IND_PV_MODULE", "002459", "晶澳科技", 1, None),
    _cn("IND_PV_MODULE", "688599", "天合光能", 1, None),
    _cn("IND_PV_MODULE", "688472", "阿特斯", 1, None),
    _cn("IND_PV_MODULE", "300118", "东方日升", 2, None),
    # 储能
    _cn("IND_PV_STORAGE", "300750", "宁德时代", 1, "储能电池龙头"),
    _cn("IND_PV_STORAGE", "002594", "比亚迪", 1, None),
    _cn("IND_PV_STORAGE", "300014", "亿纬锂能", 1, None),
    _cn("IND_PV_STORAGE", "300207", "欣旺达", 2, None),
    _cn("IND_PV_STORAGE", "002335", "科华数据", 2, None),
    _cn("IND_PV_STORAGE", "002074", "国轩高科", 2, None),
    _cn("IND_PV_STORAGE", "688339", "亿华通", 3, None),
    _cn("IND_PV_STORAGE", "601222", "林洋能源", 2, None),
    _cn("IND_PV_STORAGE", "688567", "孚能科技", 2, None),
    _cn("IND_PV_STORAGE", "002518", "科士达", 2, None),
    _cn("IND_PV_STORAGE", "002580", "圣阳股份", 3, None),
    _cn("IND_PV_STORAGE", "600478", "科力远", 3, None),
    _cn("IND_PV_STORAGE", "300116", "保力新", 3, None),
    _cn("IND_PV_STORAGE", "300376", "易事特", 3, None),
    _cn("IND_PV_STORAGE", "002733", "雄韬股份", 3, None),
    _cn("IND_PV_STORAGE", "300068", "南都电源", 2, None),
    # 逆变器
    _cn("IND_PV_INVERTER", "300274", "阳光电源", 1, "逆变器+储能龙头"),
    _cn("IND_PV_INVERTER", "300827", "上能电气", 2, None),
    _cn("IND_PV_INVERTER", "688390", "固德威", 1, None),
    _cn("IND_PV_INVERTER", "600089", "特变电工", 2, "逆变器+变压器"),
    _cn("IND_PV_INVERTER", "002518", "科士达", 2, None),
    _cn("IND_PV_INVERTER", "300763", "锦浪科技", 1, None),
    _cn("IND_PV_INVERTER", "688032", "禾迈股份", 1, "微型逆变器"),
    _cn("IND_PV_INVERTER", "605117", "德业股份", 1, "微逆+户储"),
    _cn("IND_PV_INVERTER", "688348", "昱能科技", 2, None),
    # 储能变压器（原文名单）
    _cn("IND_PV_XFMR", "688676", "金盘科技", 1, "干式变压器龙头"),
    _cn("IND_PV_XFMR", "301291", "明阳电气", 1, "原文明阳智气"),
    _cn("IND_PV_XFMR", "603861", "白云电器", 2, None),
    _cn("IND_PV_XFMR", "002350", "北京科锐", 2, None),
    _cn("IND_PV_XFMR", "002112", "三变科技", 2, None),
    _cn("IND_PV_XFMR", "600089", "特变电工", 1, None),
    _cn("IND_PV_XFMR", "603097", "江苏华辰", 2, None),
    _cn("IND_PV_XFMR", "301120", "新特电气", 2, None),
    _cn("IND_PV_XFMR", "002270", "华明装备", 2, None),
    # 光伏设备
    _cn("IND_PV_EQUIP", "300724", "捷佳伟创", 1, "TOPCon 设备龙头"),
    _cn("IND_PV_EQUIP", "300751", "迈为股份", 1, "HJT 设备龙头"),
    _cn("IND_PV_EQUIP", "688556", "高测股份", 1, "切片龙头"),
    _cn("IND_PV_EQUIP", "300776", "帝尔激光", 1, "光伏激光"),
    _cn("IND_PV_EQUIP", "688559", "海目星", 2, "光伏激光新秀"),
    _cn("IND_PV_EQUIP", "688516", "奥特维", 1, "串焊机龙头"),
    _cn("IND_PV_EQUIP", "300316", "晶盛机电", 1, "晶体生长龙头"),
    _cn("IND_PV_EQUIP", "000821", "京山轻机", 2, "钙钛矿/组件设备"),
    _cn("IND_PV_EQUIP", "603396", "金辰股份", 2, "组件设备"),
    # 运营商（不含中利集团 ST）
    _cn("IND_PV_OPERATOR", "600905", "三峡能源", 1, "新能源运营龙头"),
    _cn("IND_PV_OPERATOR", "002610", "爱康科技", 2, None),
    _cn("IND_PV_OPERATOR", "688223", "晶科能源", 2, "制造+电站"),
    _cn("IND_PV_OPERATOR", "000591", "太阳能", 1, "中节能太阳能"),
    _cn("IND_PV_OPERATOR", "688599", "天合光能", 2, None),
    _cn("IND_PV_OPERATOR", "600089", "特变电工", 1, None),
    _cn("IND_PV_OPERATOR", "601877", "正泰电器", 1, "户用光伏龙头"),
    _cn("IND_PV_OPERATOR", "600025", "华能水电", 1, None),
    _cn("IND_PV_OPERATOR", "601985", "中国核电", 1, None),
    _cn("IND_PV_OPERATOR", "601991", "大唐发电", 2, None),
    _cn("IND_PV_OPERATOR", "600011", "华能国际", 2, None),
    _cn("IND_PV_OPERATOR", "000027", "深圳能源", 2, None),
    _cn("IND_PV_OPERATOR", "000065", "北方国际", 3, None),
    _cn("IND_PV_OPERATOR", "000883", "湖北能源", 2, None),
    _cn("IND_PV_OPERATOR", "600522", "中天科技", 2, "新能源+海缆"),
    # 光伏发电
    _cn("IND_PV_GEN", "000591", "太阳能", 1, None),
    _cn("IND_PV_GEN", "603693", "江苏新能", 2, None),
    _cn("IND_PV_GEN", "600905", "三峡能源", 1, None),
    _cn("IND_PV_GEN", "000722", "湖南发展", 3, None),
    _cn("IND_PV_GEN", "300125", "聆达股份", 3, None),
    _cn("IND_PV_GEN", "600821", "金开新能", 2, None),
    _cn("IND_PV_GEN", "600032", "浙江新能", 2, None),
    _cn("IND_PV_GEN", "603105", "芯能科技", 2, None),
    _cn("IND_PV_GEN", "601778", "晶科科技", 1, "光伏电站运营"),
    # 户用/工商安装
    _cn("IND_PV_RESI", "601877", "正泰电器", 1, None),
    _cn("IND_PV_RESI", "300393", "中来股份", 2, None),
    _cn("IND_PV_CNI", "300982", "苏文电能", 2, None),
    _cn("IND_PV_CNI", "603105", "芯能科技", 2, None),
    _cn("IND_PV_CNI", "601222", "林洋能源", 2, None),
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
    "non_listed": ["宁波台塑（非上市）"],
    "st_excluded": ["中利集团(002309) 曾 ST，运营商条目不录入"],
    "hk": ["协鑫科技 03800、新特能源 01799、信义光能 00968 → listing=HK"],
    "code_fixes": ["赛伍技术 603212", "TCL中环 002129", "弘元绿能 603185", "凯盛新能 600876", "联创股份 300343 PVDF"],
}
