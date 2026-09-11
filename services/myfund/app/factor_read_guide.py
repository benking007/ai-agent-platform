"""Category-level readiness + read_guide for factor_insight (stock factors).

Gold / silver factors (source=gold|silver) are served by fin-data and skipped here.
Unknown categories fall back to the generic template so every non-market factor
gets a read_guide.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

READINESS_ACTIVE = "active"
READINESS_DORMANT = "dormant"
READINESS_UNAVAILABLE = "unavailable"
READ_GUIDE_KEYS = ("rule", "reading", "caveat")
FIELD_MAX_CHARS = 60
GOLD_SOURCE = "gold"
SILVER_SOURCE = "silver"
MARKET_SOURCES = frozenset({GOLD_SOURCE, SILVER_SOURCE})

# Catalog category → template class (8 classes + generic fallback).
CATEGORY_CLASS: dict[str, str] = {
    "价值": "估值",
    "成长": "成长",
    "质量": "质量",
    "动量": "动量",
    "技术": "动量",
    "风险": "风险",
    "流动性": "资金",
    "资金": "资金",
    "两融": "资金",
    "筹码": "资金",
    "热度": "资金",
    "事件": "事件",
    "股东": "结构",
    "预期": "结构",
    "规模": "结构",
}

# Static rule / caveat. reading is generated from the current observation.
TEMPLATES: dict[str, dict[str, str]] = {
    "估值": {
        "rule": "市场分位越高通常越便宜；≤20偏贵，≥80偏便宜（EP/BP方向）。",
        "caveat": "亏损或口径失效勿硬读；跨行业不可比，勿当买卖依据。",
    },
    "成长": {
        "rule": "值为正且高=增长强，负=收缩；有分位则高分位为高增长档。",
        "caveat": "财报滞后；须核验基数与一次性损益，单季同比不作全年趋势。",
    },
    "质量": {
        "rule": "市场分位越高盈利质量越好；≤20偏弱，≥80偏强。",
        "caveat": "跨行业不可比；高杠杆撑起的质量含金量低，须拆开看。",
    },
    "动量": {
        "rule": "高=近期强势/偏热，低=弱势/偏冷；注意追高与指标钝化风险。",
        "caveat": "动量滞后拐点；单看易追涨杀跌，须配趋势与基本面。",
    },
    "风险": {
        "rule": "分位或值越高风险越大；≤20低波动，≥80高风险档。",
        "caveat": "只讲风险不讲方向；高波动可能大涨也可能大跌。",
    },
    "资金": {
        "rule": "按资金/活跃方向解读：正流入或高分位偏热，负流出或低分位偏冷。",
        "caveat": "单日噪音大；零值或未上榜不等于无关注，须看连续几日。",
    },
    "事件": {
        "rule": "按事件方向解读；无事件或值为0视为静默，不作方向判断。",
        "caveat": "公告窗口有滞后；预告/增减持动机复杂，勿把单条事件当定论。",
    },
    "结构": {
        "rule": "股东/预期/规模为结构标签；有分位按高低档描述，勿单独定价。",
        "caveat": "户数与预期有滞后；规模因子值越小代表总市值越大。",
    },
    "通用": {
        "rule": "有分位按高低档判读，无分位按当期值正负作中性描述。",
        "caveat": "单因子不能单独作为买卖依据。",
    },
}

_BAND_LABELS: dict[str, dict[str, str]] = {
    "估值": {"low": "偏贵档", "mid": "中性档", "high": "偏便宜档"},
    "成长": {"low": "偏弱/收缩档", "mid": "温和档", "high": "高增长档"},
    "质量": {"low": "质量偏弱档", "mid": "质量中性档", "high": "质量偏强档"},
    "动量": {"low": "弱势档", "mid": "中性档", "high": "强势档"},
    "风险": {"low": "低风险档", "mid": "中等风险档", "high": "高风险档"},
    "资金": {"low": "清淡/流出档", "mid": "中性档", "high": "活跃/流入档"},
    "事件": {"low": "偏忧档", "mid": "中性档", "high": "偏喜档"},
    "结构": {"low": "偏低档", "mid": "中性档", "high": "偏高档"},
    "通用": {"low": "偏低档", "mid": "中性档", "high": "偏高档"},
}

_HARD_UNAVAILABLE_MARKERS = (
    "event_factor_market_unsupported",
    "local_factor_market_unsupported",
    "local_factor_pct_unsupported",
    "local_factor_not_served",
    "LOCAL_FACTOR_UNSUPPORTED",
    "LOCAL_FALLBACK_FAILED",
)


def _clip(text: str, limit: int = FIELD_MAX_CHARS) -> str:
    compact = "".join(str(text or "").splitlines()).strip()
    return compact[:limit]


def resolve_template_class(category: str) -> str:
    return CATEGORY_CLASS.get(str(category or "").strip(), "通用")


def is_gold_source(item: Mapping[str, Any] | None) -> bool:
    """True for market-level gold/silver factors served by fin-data."""
    return str((item or {}).get("source") or "").casefold() in MARKET_SOURCES


def is_event_factor(item: Mapping[str, Any] | None) -> bool:
    source = (item or {})
    if str(source.get("source") or "").casefold() == "event":
        return True
    if str(source.get("category") or "").strip() == "事件":
        return True
    return str(source.get("factor_type") or "").casefold() == "event"


def _hard_unavailable(
    flags: list[Any] | None, local_error: Any, result_source: str = ""
) -> bool:
    parts = [str(flag) for flag in (flags or [])]
    if local_error:
        parts.append(str(local_error))
    if result_source:
        parts.append(result_source)
    blob = " ".join(parts)
    return any(marker in blob for marker in _HARD_UNAVAILABLE_MARKERS)


def infer_readiness(
    item: Mapping[str, Any],
    *,
    current: float | None,
    flags: list[Any] | None = None,
    local_error: Any = None,
    result_source: str = "",
) -> str:
    """active=有当期值；dormant=事件型静默；unavailable=未就绪/取数失败。"""

    event_like = is_event_factor(item)
    if current is not None:
        if event_like and abs(current) < 1e-12:
            return READINESS_DORMANT
        return READINESS_ACTIVE
    if event_like and not _hard_unavailable(flags, local_error, result_source):
        return READINESS_DORMANT
    return READINESS_UNAVAILABLE


def _pct_points(percentile: float | None) -> int | None:
    if percentile is None:
        return None
    raw = float(percentile)
    points = raw * 100.0 if raw <= 1.0 else raw
    return int(round(points))


def _band(points: int) -> str:
    if points <= 20:
        return "low"
    if points >= 80:
        return "high"
    return "mid"


def _format_value(value: float) -> str:
    text = f"{value:.6g}"
    return text if len(text) <= 12 else f"{value:.4g}"


def build_reading(
    template_class: str,
    *,
    current: float | None,
    percentile: float | None,
    readiness: str,
) -> str:
    if readiness == READINESS_UNAVAILABLE:
        return "当期值缺失或取数失败，无法形成判读。"
    if readiness == READINESS_DORMANT:
        return "当期无事件，静默，不作方向判断。"
    points = _pct_points(percentile)
    if points is not None:
        label = _BAND_LABELS.get(template_class, _BAND_LABELS["通用"])[_band(points)]
        return f"分位 {points} → {label}。"
    if current is None:
        return "当期值缺失，无法形成判读。"
    shown = _format_value(current)
    if template_class == "事件":
        return f"当期有事件，值={shown}，按事件方向解读。"
    if current > 0:
        return f"当期值为正（{shown}），按方向偏多/偏强，仅作中性描述。"
    if current < 0:
        return f"当期值为负（{shown}），按方向偏空/偏弱，仅作中性描述。"
    return "当期值接近零，方向不明确。"


def build_read_guide(
    item: Mapping[str, Any],
    *,
    current: float | None,
    percentile: float | None,
    readiness: str,
) -> dict[str, str]:
    template_class = resolve_template_class(str(item.get("category") or ""))
    static = TEMPLATES[template_class]
    return {
        "rule": _clip(static["rule"]),
        "reading": _clip(
            build_reading(
                template_class,
                current=current,
                percentile=percentile,
                readiness=readiness,
            )
        ),
        "caveat": _clip(static["caveat"]),
    }


def attach_factor_read_guide(
    result: dict[str, Any],
    item: Mapping[str, Any],
    *,
    current: float | None,
    percentile: float | None,
) -> dict[str, Any]:
    """Mutate a factor_insight row. Gold/silver sources are skipped (fin-data)."""

    if is_gold_source(item):
        return result
    readiness = infer_readiness(
        item,
        current=current,
        flags=result.get("flags") or [],
        local_error=result.get("local_error"),
        result_source=str(result.get("source") or ""),
    )
    result["readiness"] = readiness
    result["read_guide"] = build_read_guide(
        item,
        current=current,
        percentile=percentile,
        readiness=readiness,
    )
    return result


__all__ = [
    "CATEGORY_CLASS",
    "FIELD_MAX_CHARS",
    "READINESS_ACTIVE",
    "READINESS_DORMANT",
    "READINESS_UNAVAILABLE",
    "READ_GUIDE_KEYS",
    "TEMPLATES",
    "attach_factor_read_guide",
    "build_read_guide",
    "build_reading",
    "infer_readiness",
    "is_event_factor",
    "is_gold_source",
    "resolve_template_class",
]
