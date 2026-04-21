# -*- coding: utf-8 -*-
"""
港股生物医药 / 医疗服务 / 互联网医疗 等补录种子。

与 A 股 `biotech_pharma` 共用行业代码（IND_BM_*），通过 `listing=HK` + 5 位港股代码区分。
美股不入池。
"""

DESCRIPTION = "港股医药医疗：互联网医疗/创新药/医疗服务/医美/高耗等（listing=HK）"


INDUSTRIES: list[dict] = []  # 复用 biotech_pharma 已建行业，本包不重复建表


def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


# (industry_code, hk_code_or_symbol, name_cn, tier, reason)
# hk_code：5 位或 01801.HK 等，由 store.normalize_stock 规范化
_RAW_HK: list[tuple[str, str, str, int, str | None]] = [
    # 互联网医疗
    ("IND_BM_IT", "06618.HK", "京东健康", 1, "港股互联网医疗龙头"),
    ("IND_BM_IT", "00241.HK", "阿里健康", 1, None),
    ("IND_BM_IT", "01833.HK", "平安好医生", 2, None),

    # 创新药（港股）
    ("IND_BM_INNO", "01801.HK", "信达生物", 1, "港股创新药代表"),

    # 医疗服务
    ("IND_BM_SERVICE", "06078.HK", "海吉亚医疗", 1, "肿瘤医疗集团"),
    ("IND_BM_SERVICE", "01951.HK", "锦欣生殖", 2, None),

    # 医美（港股）
    ("IND_BM_BEAUTY", "02367.HK", "巨子生物", 1, "重组胶原蛋白"),
    ("IND_BM_BEAUTY", "02145.HK", "上美股份", 2, "韩束母公司"),

    # 高耗 / 器械（港股，用户原文耗材链）
    ("IND_BM_CV_STENT", "00853.HK", "微创医疗", 1, "冠脉支架/瓣膜等；港股主体"),
    ("IND_BM_CVPeriph", "01302.HK", "先健科技", 2, "外周介入"),
    ("IND_BM_CVPeriph", "06629.HK", "先瑞达医疗", 2, None),
    ("IND_BM_MIN_SURG", "09997.HK", "康基医疗", 1, "微创外科器械"),
    ("IND_BM_DENT_IMP", "06699.HK", "时代天使", 1, "正畸龙头"),
    ("IND_BM_NEURO_CONS", "09996.HK", "沛嘉医疗", 2, "神经介入"),
    ("IND_BM_NEURO_CONS", "06669.HK", "心玮医疗", 2, "神经介入"),
    ("IND_BM_DIALYSIS", "01066.HK", "威高股份", 1, "透析等耗材；港股主体"),

    # 心脏瓣膜（港股；与 A 股佰仁医疗 688198 并存）
    ("IND_BM_CV_VALVE", "02500.HK", "启明医疗-B", 1, "TAVR 心脏瓣膜龙头"),
    ("IND_BM_CV_VALVE", "02160.HK", "心通医疗-B", 1, "微创心通；TAVR/结构性心脏病"),
]

LEADERS = [
    {
        "industry_code": ind,
        "stock_code": sym,
        "stock_name": name,
        "listing": "HK",
        "tier": tier,
        "tag": {1: "absolute", 2: "sub", 3: "candidate"}[tier],
        "source": "manual",
        "reason": reason,
        "score": _score(tier),
        "start_date": "2026-04-21",
        "extra": None,
    }
    for (ind, sym, name, tier, reason) in _RAW_HK
]
