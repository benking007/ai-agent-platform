"""OnePage 行业画像：申万 L1/L2 → 大类 → 周期 → 风格 → 动态权重。

一期做标签与权重；二期按大类切换五卡进分指标。未映射行业回落平衡型，
与现网 25/25/20/20/10 一致。规则放 ``profile_rules.json``，可用
``ONEPAGE_PROFILE_REVISION`` 触发缓存 SWR 重建。
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .calculator import SCORE_WEIGHTS, rating_for_score

RULES_PATH = Path(__file__).with_name("profile_rules.json")
UNMAPPED_CLASS = "未分类"
UNKNOWN_CYCLE = "unknown"
DEFAULT_STYLE = "平衡型"
DEFAULT_REVISION = "1"
STYLE_WEIGHTS = {
    "进攻型": {
        "business": 25.0,
        "company": 30.0,
        "finance": 15.0,
        "price": 15.0,
        "catalyst": 15.0,
    },
    "平衡型": dict(SCORE_WEIGHTS),
    "防御型": {
        "business": 15.0,
        "company": 15.0,
        "finance": 30.0,
        "price": 30.0,
        "catalyst": 10.0,
    },
}

_rules_cache: tuple[float, dict[str, Any]] | None = None


def _as_text(value: Any) -> str:
    return str(value or "").strip()


def load_profile_rules(*, force: bool = False) -> dict[str, Any]:
    """Load ``profile_rules.json``; missing/invalid file falls back to builtins."""
    global _rules_cache
    try:
        mtime = RULES_PATH.stat().st_mtime
    except OSError:
        mtime = -1.0
    if not force and _rules_cache is not None and _rules_cache[0] == mtime:
        return _rules_cache[1]
    payload: dict[str, Any] = {}
    if mtime >= 0:
        try:
            raw = json.loads(RULES_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                payload = raw
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
            payload = {}
    _rules_cache = (mtime, payload)
    return payload


def current_revision() -> str:
    env = os.getenv("ONEPAGE_PROFILE_REVISION")
    if env is not None and str(env).strip():
        return str(env).strip()
    rules = load_profile_rules()
    revision = rules.get("revision")
    return str(revision).strip() if revision not in (None, "") else DEFAULT_REVISION


def profile_revision_changed(cached_profile: Mapping[str, Any] | None) -> bool:
    """True only when a persisted profile revision disagrees with the current one.

    Old cache without ``profile`` does not force rebuild; use
    ``ONEPAGE_PROFILE_REVISION`` after a rules change to trigger SWR.
    """
    if not isinstance(cached_profile, Mapping):
        return False
    cached = cached_profile.get("revision")
    if cached in (None, ""):
        return False
    return str(cached) != current_revision()


def _token_map(rules: Mapping[str, Any], key: str) -> dict[str, str]:
    raw = rules.get(key)
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(token).strip(): str(label).strip()
        for token, label in raw.items()
        if str(token).strip() and str(label).strip()
    }


def _label_hits(label: str, token: str) -> bool:
    text = (label or "").strip()
    name = (token or "").strip()
    if not text or not name:
        return False
    return text == name or name in text


def classify_industry(industry: Mapping[str, Any] | None) -> str | None:
    """Map 申万 L1/L2 (then L3/label) to one of the six industry classes."""
    if not isinstance(industry, Mapping):
        return None
    rules = load_profile_rules()
    l1 = _as_text(industry.get("l1"))
    l2 = _as_text(industry.get("l2"))
    l3 = _as_text(industry.get("l3"))
    extra = _as_text(industry.get("label"))
    l2_fields = tuple(field for field in (l2, l3) if field)
    l1_fields = tuple(field for field in (l1,) if field)
    if not l1_fields and extra:
        l1_fields = (extra,)
    for token, klass in _token_map(rules, "l2_tokens").items():
        if any(_label_hits(field, token) for field in l2_fields):
            return klass
    for token, klass in _token_map(rules, "l1_tokens").items():
        if any(_label_hits(field, token) for field in l1_fields):
            return klass
    return None


def _cycle_for_class(industry_class: str | None) -> tuple[str, str]:
    if not industry_class or industry_class == UNMAPPED_CLASS:
        return UNKNOWN_CYCLE, "unknown"
    rules = load_profile_rules()
    defaults = rules.get("default_cycle_by_class")
    if isinstance(defaults, Mapping):
        cycle = _as_text(defaults.get(industry_class))
        if cycle:
            return cycle, "rules"
    return UNKNOWN_CYCLE, "unknown"


def _style_for(industry_class: str | None, cycle: str) -> tuple[str, str]:
    klass = industry_class or UNMAPPED_CLASS
    if klass == UNMAPPED_CLASS:
        return DEFAULT_STYLE, "未映射行业，沿用现网平衡型权重"
    rules = load_profile_rules()
    style_rules = rules.get("style_rules")
    cycle_key = cycle if cycle and cycle != UNKNOWN_CYCLE else ""
    if isinstance(style_rules, Mapping) and cycle_key:
        mapped = _as_text(style_rules.get(f"{cycle_key}|{klass}"))
        if mapped:
            return mapped, f"{cycle_key}{klass}匹配{mapped}"
    defaults = rules.get("class_default_style")
    if isinstance(defaults, Mapping):
        mapped = _as_text(defaults.get(klass))
        if mapped:
            reason = (
                f"{klass}周期未知，回落{mapped}"
                if cycle in (None, "", UNKNOWN_CYCLE)
                else f"{cycle}{klass}无专属规则，回落{mapped}"
            )
            return mapped, reason
    return DEFAULT_STYLE, f"{klass}无风格规则，回落平衡型"


def weights_for_style(style: str | None) -> dict[str, float]:
    rules = load_profile_rules()
    configured = rules.get("style_weights")
    name = style or DEFAULT_STYLE
    if isinstance(configured, Mapping) and isinstance(configured.get(name), Mapping):
        raw = configured[name]
        result = {}
        for key in SCORE_WEIGHTS:
            try:
                result[key] = float(raw.get(key, SCORE_WEIGHTS[key]))
            except (TypeError, ValueError):
                result[key] = float(SCORE_WEIGHTS[key])
        if sum(result.values()) > 0:
            return result
    return dict(STYLE_WEIGHTS.get(name) or SCORE_WEIGHTS)


def weights_for_profile(profile: Mapping[str, Any] | None) -> dict[str, float]:
    if not isinstance(profile, Mapping):
        return dict(SCORE_WEIGHTS)
    return weights_for_style(_as_text(profile.get("style")) or DEFAULT_STYLE)


def industry_class_of(profile: Mapping[str, Any] | None) -> str:
    """Return a mapped industry class, or ``未分类`` when absent/unmapped."""
    if not isinstance(profile, Mapping):
        return UNMAPPED_CLASS
    klass = _as_text(profile.get("industry_class"))
    return klass or UNMAPPED_CLASS


def is_mapped_class(profile: Mapping[str, Any] | None) -> bool:
    klass = industry_class_of(profile)
    return bool(klass) and klass != UNMAPPED_CLASS


def class_metric_rules(industry_class: str | None) -> dict[str, Any]:
    """Per-class metric/threshold block from ``profile_rules.json``."""
    klass = _as_text(industry_class)
    if not klass or klass == UNMAPPED_CLASS:
        return {}
    rules = load_profile_rules()
    raw = rules.get("class_metric_rules")
    if isinstance(raw, Mapping) and isinstance(raw.get(klass), Mapping):
        return dict(raw[klass])
    return {}


def unavailable_copy(kind: str, default: str = "暂不可用") -> str:
    rules = load_profile_rules()
    raw = rules.get("unavailable_copy")
    if isinstance(raw, Mapping):
        text = _as_text(raw.get(kind))
        if text:
            return text
    return default


def _core_metrics(style: str, industry_class: str | None = None) -> list[str]:
    rules = load_profile_rules()
    klass = _as_text(industry_class)
    if klass and klass != UNMAPPED_CLASS:
        class_raw = rules.get("class_core_metrics")
        if isinstance(class_raw, Mapping):
            items = class_raw.get(klass)
            if isinstance(items, list):
                return [str(item).strip() for item in items if str(item).strip()]
            if items not in (None, ""):
                return [str(items).strip()]
    raw = rules.get("core_metrics")
    if isinstance(raw, Mapping):
        items = raw.get(style) or raw.get(DEFAULT_STYLE)
        if isinstance(items, list):
            return [str(item).strip() for item in items if str(item).strip()]
        if items not in (None, ""):
            return [str(items).strip()]
    defaults = {
        "进攻型": ["营收/利润增速", "研发投入", "PEG", "催化剂"],
        "平衡型": ["ROE", "现金流", "估值分位", "竞争地位"],
        "防御型": ["现金流质量", "有息负债", "股息率", "安全边际"],
    }
    return list(defaults.get(style) or defaults[DEFAULT_STYLE])


def build_profile(industry: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the phase-1 profile object from an industry payload."""
    industry_class = classify_industry(industry) or UNMAPPED_CLASS
    cycle, cycle_source = _cycle_for_class(
        None if industry_class == UNMAPPED_CLASS else industry_class
    )
    style, style_reason = _style_for(
        None if industry_class == UNMAPPED_CLASS else industry_class,
        cycle,
    )
    return {
        "industry_class": industry_class,
        "cycle": cycle,
        "cycle_source": cycle_source,
        "style": style,
        "style_reason": style_reason,
        "core_metrics": _core_metrics(style, industry_class),
        "revision": current_revision(),
    }


def catalyst_keywords_for(industry_class: str | None) -> tuple[str, ...]:
    """Return industry-class catalyst keywords; unmapped/unknown → empty."""
    klass = _as_text(industry_class)
    if not klass or klass == UNMAPPED_CLASS:
        return ()
    rules = load_profile_rules()
    raw = rules.get("catalyst_keywords")
    if not isinstance(raw, Mapping):
        return ()
    items = raw.get(klass)
    if isinstance(items, list):
        return tuple(str(item).strip() for item in items if str(item).strip())
    if items not in (None, ""):
        return (str(items).strip(),)
    return ()


def catalyst_bonus_config() -> tuple[float, float]:
    """Return ``(per_tag, cap)`` for industry-catalyst score bonus."""
    rules = load_profile_rules()
    raw = rules.get("catalyst_bonus")
    per_tag, cap = 2.0, 6.0
    if isinstance(raw, Mapping):
        try:
            per_tag = float(raw.get("per_tag", per_tag))
        except (TypeError, ValueError):
            pass
        try:
            cap = float(raw.get("cap", cap))
        except (TypeError, ValueError):
            pass
    return per_tag, cap


def industry_catalyst_bonus(tag_count: int) -> float:
    """+per_tag per unique industry tag, capped; zero tags → 0 (never a penalty)."""
    if tag_count <= 0:
        return 0.0
    per_tag, cap = catalyst_bonus_config()
    return float(min(cap, per_tag * tag_count))


def _as_optional_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or abs(number) == float("inf"):
        return None
    return number


def _metric_value(cards: Mapping[str, Any] | None, key: str) -> float | None:
    if not isinstance(cards, Mapping):
        return None
    for card in cards.values():
        if not isinstance(card, Mapping):
            continue
        metrics = card.get("metrics")
        if not isinstance(metrics, list):
            continue
        for item in metrics:
            if isinstance(item, Mapping) and item.get("key") == key:
                return _as_optional_float(item.get("value"))
    return None


def _latest_row_value(rows: Any, *keys: str) -> float | None:
    if not isinstance(rows, list):
        return None
    ordered = sorted(
        (row for row in rows if isinstance(row, Mapping)),
        key=lambda row: str(row.get("end_date") or row.get("ann_date") or ""),
    )
    if not ordered:
        return None
    latest = ordered[-1]
    for key in keys:
        number = _as_optional_float(latest.get(key))
        if number is not None:
            return number
    return None


def _gross_qoq_improved(rows: Any) -> bool | None:
    """True when the latest two ``grossprofit_margin`` prints rose sequentially."""
    if not isinstance(rows, list):
        return None
    series: list[float] = []
    for row in sorted(
        (item for item in rows if isinstance(item, Mapping)),
        key=lambda item: str(item.get("end_date") or item.get("ann_date") or ""),
    ):
        number = _as_optional_float(row.get("grossprofit_margin"))
        if number is not None:
            series.append(number)
    if len(series) < 2:
        return None
    return series[-1] > series[-2]


def detect_reversal_signals(
    *,
    indicator_rows: Any = None,
    cashflow_rows: Any = None,
    cards: Mapping[str, Any] | None = None,
    tr_yoy: Any = None,
    n_cashflow_act: Any = None,
    gross_qoq_up: bool | None = None,
) -> dict[str, Any]:
    """Detect cycle-clearance reversal: tr_yoy>0 or CFO>0 or gross QoQ up.

    Any one signal exempts the 59-point clearance cap. Missing inputs are not
    treated as a signal (no invented 0).
    """
    yoy = _as_optional_float(tr_yoy)
    if yoy is None:
        yoy = _latest_row_value(indicator_rows, "tr_yoy")
    if yoy is None:
        yoy = _metric_value(cards, "tr_yoy")

    cfo = _as_optional_float(n_cashflow_act)
    if cfo is None:
        cfo = _latest_row_value(
            cashflow_rows, "n_cashflow_act", "im_net_cashflow_oper_act", "net_cashflow_oper_act",
        )
    if cfo is None:
        cfo = _metric_value(cards, "cfo_positive")

    qoq = gross_qoq_up
    if qoq is None:
        qoq = _gross_qoq_improved(indicator_rows)
    if qoq is None:
        trend = _metric_value(cards, "gross_trend")
        if trend is not None:
            qoq = trend > 0.0

    reasons: list[str] = []
    if yoy is not None and yoy > 0.0:
        reasons.append("tr_yoy")
    if cfo is not None and cfo > 0.0:
        reasons.append("n_cashflow_act")
    if qoq is True:
        reasons.append("gross_qoq")
    return {
        "tr_yoy": yoy,
        "n_cashflow_act": cfo,
        "gross_qoq_up": qoq,
        "exempt": bool(reasons),
        "reasons": reasons,
    }


def _rating_rank(label: str) -> int:
    order = {"优秀": 3, "良好": 2, "中性": 1, "警惕": 0}
    return order.get(label, 0)


def _cap_rating(current: str, maximum: str) -> str:
    if _rating_rank(current) > _rating_rank(maximum):
        return maximum
    return current


def _resolve_flags(override: Mapping[str, Any] | None = None) -> dict[str, bool]:
    rules = load_profile_rules()
    raw = rules.get("flags") if isinstance(rules.get("flags"), Mapping) else {}
    merged = {
        "cycle_clearance_cap": bool(raw.get("cycle_clearance_cap")),
        "defense_redline": bool(raw.get("defense_redline")),
    }
    if isinstance(override, Mapping):
        for key in merged:
            if key in override:
                merged[key] = bool(override[key])
    return merged


def _dimension_score(score: Mapping[str, Any], cards: Mapping[str, Any], key: str) -> float:
    breakdown = score.get("breakdown") if isinstance(score.get("breakdown"), Mapping) else {}
    raw = breakdown.get(key)
    if raw is None and isinstance(cards.get(key), Mapping):
        raw = cards[key].get("score")
    number = _as_optional_float(raw)
    return 100.0 if number is None else number


def apply_rating_guards(
    score: Mapping[str, Any],
    profile: Mapping[str, Any] | None = None,
    cards: Mapping[str, Any] | None = None,
    *,
    signals: Mapping[str, Any] | None = None,
    flags: Mapping[str, Any] | None = None,
    indicator_rows: Any = None,
    cashflow_rows: Any = None,
) -> dict[str, Any]:
    """Apply optional rating caps. Flags default off so live ratings stay put."""
    result = dict(score)
    rules = load_profile_rules()
    resolved = _resolve_flags(flags)
    profile = profile if isinstance(profile, Mapping) else {}
    cards = cards if isinstance(cards, Mapping) else {}
    rating = str(result.get("rating") or rating_for_score(result.get("total")))
    original_rating = rating
    original_total = _as_optional_float(result.get("total"))
    reversal = (
        dict(signals)
        if isinstance(signals, Mapping)
        else detect_reversal_signals(
            indicator_rows=indicator_rows,
            cashflow_rows=cashflow_rows,
            cards=cards,
        )
    )
    applied: list[str] = []

    if resolved.get("cycle_clearance_cap"):
        clearance = rules.get("clearance_cycles")
        cycles = (
            tuple(str(item) for item in clearance)
            if isinstance(clearance, list)
            else ("衰退期", "出清期")
        )
        try:
            score_cap = float(rules.get("clearance_score_cap", 59.0))
        except (TypeError, ValueError):
            score_cap = 59.0
        if profile.get("cycle") in cycles and not reversal.get("exempt"):
            if original_total is not None and original_total > score_cap:
                result["total"] = score_cap
            rating = _cap_rating(rating_for_score(result.get("total")), "中性")
            applied.append("cycle_clearance_cap")

    if resolved.get("defense_redline") and profile.get("style") == "防御型":
        finance_score = _dimension_score(result, cards, "finance")
        price_score = _dimension_score(result, cards, "price")
        if finance_score < 60.0 or price_score < 60.0:
            next_rating = _cap_rating(rating, "良好")
            if next_rating != rating:
                applied.append("defense_redline")
            rating = next_rating

    result["rating"] = rating
    if rating != original_rating or result.get("total") != original_total:
        result["rating_guard"] = {
            "from": original_rating,
            "to": rating,
            "total_from": original_total,
            "total_to": result.get("total"),
            "cycle_clearance_cap": bool(resolved.get("cycle_clearance_cap")),
            "defense_redline": bool(resolved.get("defense_redline")),
            "reversal_exempt": bool(reversal.get("exempt")),
            "applied": applied,
        }
    return result


def preview_rating_guard_impact(
    aggregates: Any,
    *,
    flags: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Offline rematerialize with flags; never writes cache or live ratings.

    ``aggregates`` is an iterable of persisted page payloads (the ``aggregate``
    object, or a cache entry that wraps one). Only rows whose rating or total
    would change are returned.
    """
    from .cards import context_from_aggregate, ensure_v2_aggregate

    enabled = flags if isinstance(flags, Mapping) else {
        "cycle_clearance_cap": True,
        "defense_redline": True,
    }
    rows: list[dict[str, Any]] = []
    for item in aggregates or []:
        if not isinstance(item, Mapping):
            continue
        raw = item.get("aggregate") if isinstance(item.get("aggregate"), Mapping) else item
        if not isinstance(raw, Mapping):
            continue
        current = ensure_v2_aggregate(raw)
        score = current.get("score") if isinstance(current.get("score"), Mapping) else {}
        profile = current.get("profile") if isinstance(current.get("profile"), Mapping) else {}
        cards = current.get("cards") if isinstance(current.get("cards"), Mapping) else {}
        context = context_from_aggregate(current)
        guarded = apply_rating_guards(
            score,
            profile,
            cards,
            flags=enabled,
            indicator_rows=context.get("indicator_rows"),
            cashflow_rows=context.get("cashflow_rows"),
        )
        if guarded.get("rating") == score.get("rating") and guarded.get("total") == score.get("total"):
            continue
        rows.append({
            "code": current.get("code"),
            "name": current.get("name"),
            "industry_class": profile.get("industry_class"),
            "cycle": profile.get("cycle"),
            "style": profile.get("style"),
            "rating_from": score.get("rating"),
            "rating_to": guarded.get("rating"),
            "total_from": score.get("total"),
            "total_to": guarded.get("total"),
            "applied": (guarded.get("rating_guard") or {}).get("applied") or [],
            "reversal_exempt": bool((guarded.get("rating_guard") or {}).get("reversal_exempt")),
        })
    return rows


def attach_profile(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Ensure ``payload`` has a profile computed from industry (in-memory)."""
    result = dict(payload)
    industry = result.get("industry") if isinstance(result.get("industry"), Mapping) else {}
    result["profile"] = build_profile(industry)
    return result


__all__ = [
    "DEFAULT_REVISION",
    "DEFAULT_STYLE",
    "RULES_PATH",
    "STYLE_WEIGHTS",
    "UNKNOWN_CYCLE",
    "UNMAPPED_CLASS",
    "apply_rating_guards",
    "attach_profile",
    "build_profile",
    "catalyst_bonus_config",
    "catalyst_keywords_for",
    "class_metric_rules",
    "classify_industry",
    "current_revision",
    "detect_reversal_signals",
    "industry_catalyst_bonus",
    "industry_class_of",
    "is_mapped_class",
    "load_profile_rules",
    "preview_rating_guard_impact",
    "profile_revision_changed",
    "unavailable_copy",
    "weights_for_profile",
    "weights_for_style",
]
