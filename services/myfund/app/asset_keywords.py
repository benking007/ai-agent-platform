"""Maintainable keyword vocabulary for deterministic asset classification."""

from __future__ import annotations

import re

ASSET_KEYWORDS: dict[str, tuple[str, ...]] = {
    "gold": (
        "黄金",
        "金价",
        "金银",
        "贵金属",
        "铂金",
        "钯金",
        "白银",
        "银价",
        "伦敦金",
        "伦敦银",
        "现货金",
        "现货银",
        "积存金",
        "Au99",
        "COMEX",
    ),
    "bond": (
        "债券",
        "债市",
        "国债",
        "美债",
        "信用债",
        "利率债",
        "可转债",
        "转债",
        "固收",
        "收益率曲线",
        "国债收益率",
        "信用利差",
        "票息",
        "久期",
        "中债",
        "国开债",
        "债基",
    ),
    "macro": (
        "宏观",
        "经济周期",
        "经济增长",
        "GDP",
        "CPI",
        "PPI",
        "PMI",
        "社融",
        "货币政策",
        "财政政策",
        "美联储",
        "通胀",
        "通缩",
        "非农",
        "LPR",
        "Shibor",
        "M1",
        "M2",
        "利率决议",
    ),
}


def _compile_keywords(values: tuple[str, ...]) -> re.Pattern[str]:
    ordered = sorted(values, key=len, reverse=True)
    return re.compile("|".join(re.escape(value) for value in ordered), re.IGNORECASE)


ASSET_KEYWORD_PATTERNS: dict[str, re.Pattern[str]] = {
    asset_type: _compile_keywords(values)
    for asset_type, values in ASSET_KEYWORDS.items()
}
