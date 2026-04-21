# -*- coding: utf-8 -*-
"""
AI 终端（AI 手机 / AI PC）龙头种子。

来源：用户提供的「AI 手机, AIPC 汇总」文本。
作者主张：AI 加持下手机/电脑/汽车等消费电子产品的更新换代，看好爆发超级行情。

设计要点：
1. 文本中 PCB 核心 / 液冷 / 存储 / HBM 全链路与 ai_themes.py 完全重复，
   本种子不重复入库（已加去重注释）。
2. 「NPC 概念股」实际为 NPU 端侧 AI 芯片，单独建 IND_AI_NPU（挂 IND_AI_COMPUTE 下）。
3. 港股/外资（苹果/三星/华为/小米）不入 A 股池。
4. 作者使用顺序判定 tier：每小节首位倾向 tier 1，并保留作者原话进 reason。
"""

DESCRIPTION = "AI 终端（AI 手机 / AI PC）：整机/代工/CPU/散热/结构/光学/电池/北斗 等 16 细分 + 端侧 NPU"


# -------------------- 行业层级 --------------------

INDUSTRIES = [
    # 二级父类（挂在 IND_AI 下）
    {"code": "IND_AI_DEVICE", "name": "AI 终端", "level": 2, "parent_code": "IND_AI",
     "description": "AI 手机/AI PC/AI 消费电子；增量细分：存储/散热/结构轻量化/能耗管理芯片/边缘计算/向量数据库等"},

    # 三级细分（挂 IND_AI_DEVICE 下）
    {"code": "IND_AID_OEM",       "name": "AI 终端整机",        "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_ODM",       "name": "AI 终端 ODM 代工",    "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_CPU",       "name": "AI 终端 CPU",        "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_HEAT",      "name": "AI 终端散热",         "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_EC",        "name": "EC 芯片",            "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_STRUCT",    "name": "AI 终端结构件",        "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_BACKLIGHT", "name": "背光模组",            "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_POWER",     "name": "AI 终端电源",         "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_CAM",       "name": "摄像模组",            "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_CIS",       "name": "AI 终端 CIS",        "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_LENS",      "name": "玻塑混合镜头",         "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_BAT",       "name": "AI 终端电池",         "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_HPCMOS",    "name": "高性能 CMOS 图像传感器", "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_BEIDOU",    "name": "北斗导航/天通通信",      "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_FOLD",      "name": "折叠屏铝制中框",         "level": 3, "parent_code": "IND_AI_DEVICE"},
    {"code": "IND_AID_MISC",      "name": "AI 终端综合配套",        "level": 3, "parent_code": "IND_AI_DEVICE"},

    # 端侧 NPU（挂在 IND_AI_COMPUTE 下，作为 GPU 国产替代/华为 GPU/算力租赁的兄弟节点）
    {"code": "IND_AI_NPU", "name": "端侧 NPU 算力", "level": 3, "parent_code": "IND_AI_COMPUTE",
     "description": "AI 手机/PC/IoT/安防/智驾的 NPU 芯片与 IP（NPU SoC + AI 模组）"},
]


# -------------------- 龙头清单 --------------------

def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


_RAW = [
    # ============ AI 终端整机（仅入 A 股 + 港股传音） ============
    # 苹果/三星/华为母公司不入 A 股池；小米集团 1810.HK 也跳过
    ("IND_AID_OEM", "688036", "传音控股", 1, "新兴市场手机龙头；AI 终端整机 A 股代表", None),
    # 备注：苹果/三星/华为/小米 见 reason 不入库

    # ============ ODM 代工 ============
    ("IND_AID_ODM", "603341", "龙旗科技",   1, "ODM 代工龙头", None),
    ("IND_AID_ODM", "603296", "华勤技术",   1, "ODM 代工龙头", None),
    ("IND_AID_ODM", "872190", "雷神科技",   2, "北交所；游戏本品牌", None),
    ("IND_AID_ODM", "001314", "亿道信息",   2, None, None),
    ("IND_AID_ODM", "300735", "光弘科技",   2, None, None),
    ("IND_AID_ODM", "601138", "工业富联",   1, "服务器+消费电子代工巨头", None),

    # ============ AI 终端 CPU（与 IND_AI_GPU 是不同视角，独立建） ============
    ("IND_AID_CPU", "688041", "海光信息",   1, "x86 国产 CPU 龙头", None),
    ("IND_AID_CPU", "688047", "龙芯中科",   1, "自主指令集 CPU", None),

    # ============ 终端散热 ============
    ("IND_AID_HEAT", "301489", "思泉新材",   1, "AI 终端散热代表", None),
    ("IND_AID_HEAT", "300684", "中石科技",   1, "石墨散热", None),
    ("IND_AID_HEAT", "300602", "飞荣达",     1, "导热散热龙头", None),

    # ============ EC 芯片 ============
    ("IND_AID_EC", "688595", "芯海科技",   1, "EC 芯片国产代表", None),

    # ============ 结构件 ============
    ("IND_AID_STRUCT", "603890", "春秋电子",   1, "笔电结构件龙头", None),
    ("IND_AID_STRUCT", "301387", "光大同创",   1, "AI PC 结构件", None),

    # ============ 背光模组 ============
    ("IND_AID_BACKLIGHT", "300088", "长信科技",   1, "背光模组+触控显示龙头", None),
    ("IND_AID_BACKLIGHT", "833994", "翰博高新",   2, "北交所；背光模组", None),
    ("IND_AID_BACKLIGHT", "300909", "汇创达",     2, None, None),

    # ============ 电源 ============
    ("IND_AID_POWER", "002993", "奥海科技",   1, "充电器/电源适配器龙头", None),

    # ============ 摄像模组 ============
    ("IND_AID_CAM", "002456", "欧菲光",     1, "摄像模组代表", None),

    # ============ 终端 CIS ============
    ("IND_AID_CIS", "603501", "韦尔股份",   1, "CIS 全球前三", None),

    # ============ 玻塑混合镜头 ============
    ("IND_AID_LENS", "002036", "联创电子",   1, "玻塑混合镜头+车载镜头", None),

    # ============ 终端电池 ============
    ("IND_AID_BAT", "300207", "欣旺达",     1, "消费电池 + 动力电池龙头", None),

    # ============ 高性能 CMOS ============
    ("IND_AID_HPCMOS", "688213", "思特威",   1, "高性能 CMOS 图像传感器龙头", None),

    # ============ 北斗 + 天通通信 ============
    ("IND_AID_BEIDOU", "300045", "华力创通",   1, "北斗导航+天通卫星通信芯片", None),

    # ============ 折叠屏铝中框 ============
    ("IND_AID_FOLD", "603327", "福蓉科技",   1, "折叠屏手机铝制中框", None),

    # ============ AI 终端综合配套（"更多"小节） ============
    ("IND_AID_MISC", "300782", "卓胜微",     1, "射频前端龙头", None),
    ("IND_AID_MISC", "002138", "顺络电子",   1, "电感龙头", None),
    ("IND_AID_MISC", "300679", "电连技术",   2, "射频连接器", None),
    ("IND_AID_MISC", "688601", "力芯微",     2, "电源管理", None),
    ("IND_AID_MISC", "600114", "东睦股份",   2, "MIM 粉末冶金", None),
    ("IND_AID_MISC", "688210", "统联精密",   2, "MIM 结构件", None),
    ("IND_AID_MISC", "688728", "格科微",     2, "CIS", None),
    ("IND_AID_MISC", "300811", "铂科新材",   2, "金属软磁粉芯", None),
    ("IND_AID_MISC", "002938", "鹏鼎控股",   1, "PCB/FPC 龙头（苹果链）", None),
    ("IND_AID_MISC", "688798", "艾为电子",   2, "音频/电源管理 IC（作者写艾为电）", None),
    ("IND_AID_MISC", "300766", "每日互动",   3, "数据服务", None),

    # ============ 端侧 NPU 算力（作者标题写「NPC 概念股」实际为 NPU） ============
    ("IND_AI_NPU", "002881", "美格智能",   1, "高算力模组龙头；1.4-48 TOPS NPU 模组", None),
    ("IND_AI_NPU", "300672", "国科微",     1, "前端 IPC 4T + NVR/DVR 9T NPU 算力", None),
    ("IND_AI_NPU", "688521", "芯原股份",   1, "NPU IP 全球领先；72 客户 128 款 AI 芯片，累计出货过亿", None),
    ("IND_AI_NPU", "300223", "北京君正",   2, "NPU 已用于 T40/T41/A1 芯片量产", None),
    ("IND_AI_NPU", "603893", "瑞芯微",     1, "新 SoC 大部分搭载自研 NPU", None),
    ("IND_AI_NPU", "688343", "云天励飞",   1, "DeepEdge10 自研 SoC 含 NNP400T NPU", None),
    ("IND_AI_NPU", "001339", "智微智能",   2, "AI 服务器+ AIBOX 边缘设备", None),
    ("IND_AI_NPU", "300458", "全志科技",   2, "终端 NPU+DSP 算力落地", None),
    ("IND_AI_NPU", "688262", "国芯科技",   2, "GPU/NPU 联合研发", None),
    ("IND_AI_NPU", "688620", "安凯微",     2, "SoC 集成 CPU/NPU/电源管理", None),
]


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


# -------------------- 跳过项（已入库，避免重复） --------------------
# 以下细分作者文本中复制了上次 AI 主题的内容，已在 ai_themes.py 入库，本种子跳过：
#   - PCB 核心      → IND_AI_PCB         (沪电/胜宏/深南/生益/广合)
#   - 液冷           → IND_AI_LIQCOOL     (英维克/高澜 等 22 只)
#   - 存储芯片全链路   → IND_AI_STORAGE 下 11 个细分
#   - HBM 全链路      → 同上
#
# 港股整机已迁至 hk_cross_theme（小米 01810.HK）；苹果/三星美股韩股仍不入池
SKIP_NOTES = {
    "duplicated_with_ai_themes": [
        "IND_AI_PCB",
        "IND_AI_LIQCOOL",
        "IND_AI_STORAGE 全链路（含 HBM 4 个子链 + HBM 分销）",
    ],
    "non_a_share": ["苹果 AAPL.O", "三星 005930.KS", "华为（未上市）"],
    "hk_moved_to_pack": "小米集团 → seeds/hk_cross_theme.py（IND_AID_OEM, listing=HK）",
}
