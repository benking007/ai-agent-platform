# -*- coding: utf-8 -*-
"""
前几批用户清单中曾跳过、现按 listing=HK 补入行业池的港股标的。

与对应 A 股种子共用行业代码（IND_*），通过 (stock_code, listing) 区分。
美股仍不入池。

批次来源：
- ai_devices: 整机小米集团 1810.HK
- robotics_automation: 商汤 0020.HK（机器视觉-图像算法）、力劲科技 0558.HK（汽车一体压铸-设备）
- chip_semiconductor: 华虹半导体 H 股、舜宇光学（原文列港股）
"""

DESCRIPTION = "跨主题港股补录：AI 终端整机/机器视觉/压铸设备/代工/车载光学（listing=HK）"


INDUSTRIES: list[dict] = []


def _score(tier: int) -> float:
    return {1: 100.0, 2: 70.0, 3: 40.0}.get(tier, 40.0)


# (industry_code, symbol, name_cn, tier, reason)
_RAW_HK: list[tuple[str, str, str, int, str | None]] = [
    # ai_devices：AI 手机/终端整机（与传音并列的港股整机龙头）
    ("IND_AID_OEM", "01810.HK", "小米集团-W", 1, "港股消费电子+AIoT；原 ai_devices 整机跳过项"),

    # robotics_automation：机器视觉-图像算法（原文与凌云光等并列）
    ("IND_RV_SOFTWARE", "00020.HK", "商汤-W", 2, "港股 AI 视觉；原 robotics 跳过项"),

    # robotics_automation：汽车一体化压铸-设备（原文力劲科技）
    ("IND_LW_AUTO_EQ", "00558.HK", "力劲科技", 1, "压铸机龙头；原 robotics 港股跳过项"),

    # chip_semiconductor：代工（H 股华虹与 A 股华虹公司并存）
    ("IND_FOUNDRY", "01347.HK", "华虹半导体", 1, "港股晶圆代工；与 688347 华虹公司同属华虹系"),

    # chip_semiconductor：电车之眼-CMOS（原文舜宇光学科技港股）
    ("IND_EV_CMOS", "02382.HK", "舜宇光学科技", 1, "车载光学龙头；原芯片清单港股跳过项"),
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
