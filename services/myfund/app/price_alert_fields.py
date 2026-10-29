# -*- coding: utf-8 -*-
"""监控指标目录：只认 tech_snapshot / metals_snapshot 的 outputs。

自然语言别名指向这些 path。path 不在脚本输出里的别名会被丢掉，
不能再手写一份会漂的字段白名单。meta（名称、时点、说明）不能当监控条件。
数值走 gt/gte/lt/lte/eq/ne/between/not_between；状态只走 eq/ne，值必须是 options。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .workflow.lowering import indicator_fields

_NUMBER_OPS = frozenset({"gt", "gte", "lt", "lte", "eq", "ne", "between", "not_between"})
_STATE_OPS = frozenset({"eq", "ne"})
_RANGE_OPS = frozenset({"between", "not_between"})
_SPOT_FIELDS = frozenset({"last", "xau_usd", "xag_usd"})
_OPTION_STOP = frozenset(
    {"正常", "未发生", "未就绪", "混合", "未突破", "轨内", "none", "normal"}
)
_REBIND = {
    "change_percent": {
        "XAUUSD": "xau_change_percent",
        "XAGUSD": "xag_change_percent",
    }
}
_TWINS = (
    ("gold_etf_entry_value", "gold_etf_entry_state"),
    ("gold_smart_money_value", "gold_smart_money_state"),
    ("gold_crowding_value", "gold_crowding_state"),
    ("gold_anchoring_value", "gold_anchoring_state"),
    ("gold_sge_premium_value", "gold_sge_premium_state"),
    ("gold_gsr_value", "gold_gsr_state"),
    ("gsr", "gold_gsr_state"),
    ("sge_premium_pct", "gold_sge_premium_state"),
)
_CONTEXT = {
    "macd_cross": ("macd",),
    "kdj_cross": ("kdj",),
    "ma5_cross_ma20": ("均线", "ma5", "ma20"),
    "gold_gsr_state": ("金银比", "gsr"),
    "gold_sge_premium_state": ("溢价", "沪伦"),
    "gold_crowding_state": ("拥挤", "折价"),
    "vol_state": ("量能", "成交", "放量", "缩量"),
}
_STEMS = (
    ("macd", ("macd",), "请指定 MACD 快线、信号线、柱，或金叉/死叉。任务没有创建。"),
    ("kdj", ("kdj",), "请指定 KDJ 的 K、D、J，或金叉/死叉。任务没有创建。"),
    (
        "布林",
        ("boll",),
        "请指定布林上轨、中轨、下轨、位置或突破。任务没有创建。",
    ),
    (
        "boll",
        ("boll",),
        "请指定布林上轨、中轨、下轨、位置或突破。任务没有创建。",
    ),
    (
        "均线",
        ("ma", "price_vs_ma"),
        "请说明均线条件：多头或空头、某条均线的价格，或是否站上 20 日均线。任务没有创建。",
    ),
)
_KNOWN_TOKENS = frozenset(
    {
        "xauusd",
        "xagusd",
        "xau",
        "xag",
        "macd",
        "kdj",
        "rsi",
        "boll",
        "ma",
        "gsr",
        "gld",
        "slv",
        "etf",
        "comex",
        "sge",
        "usd",
        "bot",
        "mybot",
        "feishu",
        "dingtalk",
        "wechat",
        "email",
        "telegram",
        "qq",
    }
)
_TOKEN_RE = re.compile(r"[a-z][a-z0-9_]{2,}")
# 口语别名。(短语, path, 状态值或 None)。path 必须出现在脚本 outputs 里。
_ALIASES: tuple[tuple[str, str, str | None], ...] = (
    ("5日均线", "ma5", None),
    ("5日线", "ma5", None),
    ("10日均线", "ma10", None),
    ("10日线", "ma10", None),
    ("20日均线", "ma20", None),
    ("20日线", "ma20", None),
    ("60日均线", "ma60", None),
    ("60日线", "ma60", None),
    ("成交量", "vol", None),
    ("日成交量", "vol", None),
    ("5日均量", "vol_ma5", None),
    ("五日均量", "vol_ma5", None),
    ("相对成交量", "vol_ratio_5d", None),
    ("换手", "turnover_rate", None),
    ("滚动市盈", "pe_ttm", None),
    ("市盈率", "pe", None),
    ("市净率", "pb", None),
    ("市净", "pb", None),
    ("总市值", "total_mv", None),
    ("昨收", "prev_close", None),
    ("最新价", "last", None),
    ("股价", "last", None),
    ("macd柱", "macd_hist", None),
    ("macd快线", "macd_dif", None),
    ("macd慢线", "macd_dea", None),
    ("macd信号线", "macd_dea", None),
    ("k值", "kdj_k", None),
    ("d值", "kdj_d", None),
    ("j值", "kdj_j", None),
    ("rsi", "rsi14", None),
    ("rsi14", "rsi14", None),
    ("14日rsi", "rsi14", None),
    ("十四日rsi", "rsi14", None),
    ("rsi6", "rsi6", None),
    ("6日rsi", "rsi6", None),
    ("六日rsi", "rsi6", None),
    ("相对强弱", "rsi14", None),
    ("均线多头排列", "ma_align", "golden"),
    ("均线多头", "ma_align", "golden"),
    ("多头排列", "ma_align", "golden"),
    ("均线空头排列", "ma_align", "bear"),
    ("均线空头", "ma_align", "bear"),
    ("空头排列", "ma_align", "bear"),
    ("均线交织", "ma_align", "mixed"),
    ("站上20日均线", "price_vs_ma20", "above"),
    ("站上二十日均线", "price_vs_ma20", "above"),
    ("高于20日均线", "price_vs_ma20", "above"),
    ("高于二十日均线", "price_vs_ma20", "above"),
    ("高于ma20", "price_vs_ma20", "above"),
    ("跌破20日均线", "price_vs_ma20", "below"),
    ("跌破二十日均线", "price_vs_ma20", "below"),
    ("低于20日均线", "price_vs_ma20", "below"),
    ("低于二十日均线", "price_vs_ma20", "below"),
    ("低于ma20", "price_vs_ma20", "below"),
    ("均线金叉", "ma5_cross_ma20", "golden"),
    ("均线的金叉", "ma5_cross_ma20", "golden"),
    ("均线死叉", "ma5_cross_ma20", "dead"),
    ("均线的死叉", "ma5_cross_ma20", "dead"),
    ("ma5上穿ma20", "ma5_cross_ma20", "golden"),
    ("ma5下穿ma20", "ma5_cross_ma20", "dead"),
    ("五日上穿二十日", "ma5_cross_ma20", "golden"),
    ("macd金叉", "macd_cross", "golden"),
    ("macd的金叉", "macd_cross", "golden"),
    ("macd死叉", "macd_cross", "dead"),
    ("macd的死叉", "macd_cross", "dead"),
    ("kdj金叉", "kdj_cross", "golden"),
    ("kdj的金叉", "kdj_cross", "golden"),
    ("kdj死叉", "kdj_cross", "dead"),
    ("kdj的死叉", "kdj_cross", "dead"),
    ("放量", "vol_state", "heavy"),
    ("缩量", "vol_state", "light"),
    ("突破布林上轨", "boll_break", "up"),
    ("向上突破布林", "boll_break", "up"),
    ("布林向上突破", "boll_break", "up"),
    ("跌破布林下轨", "boll_break", "down"),
    ("向下突破布林", "boll_break", "down"),
    ("布林向下突破", "boll_break", "down"),
    ("触及布林上轨", "boll_pos", "upper"),
    ("触及布林下轨", "boll_pos", "lower"),
    ("布林轨内", "boll_pos", "inside"),
    ("金银比分位", "gsr_percentile_250d", None),
    ("金银比250日分位", "gsr_percentile_250d", None),
    ("金价分位", "xau_percentile_250d", None),
    ("金价250日分位", "xau_percentile_250d", None),
    ("沪伦价差", "sge_premium_pct", None),
    ("沪伦溢价", "sge_premium_pct", None),
    ("comex价差", "au_comex_spread", None),
    ("gld持仓变化", "gld_change_tons", None),
    ("gld持仓", "gld_tons", None),
    ("slv持仓变化", "slv_change_tons", None),
    ("slv持仓", "slv_tons", None),
    ("聪明钱读数", "gold_smart_money_value", None),
    ("拥挤度读数", "gold_crowding_value", None),
    ("拥挤度", "gold_crowding_value", None),
    ("定价锚读数", "gold_anchoring_value", None),
    ("溢价率读数", "gold_sge_premium_value", None),
    ("溢价率", "gold_sge_premium_value", None),
    ("日频金银比", "gold_gsr_value", None),
    ("etf进场读数", "gold_etf_entry_value", None),
    ("黄金etf进场", "gold_etf_entry_state", "进场"),
    ("etf进场", "gold_etf_entry_state", "进场"),
    ("etf观望", "gold_etf_entry_state", "观望"),
    ("聪明钱承接强", "gold_smart_money_state", "承接强"),
    ("承接强", "gold_smart_money_state", "承接强"),
    ("承接偏弱", "gold_smart_money_state", "承接偏弱"),
    ("承接一般", "gold_smart_money_state", "承接一般"),
    ("无活跃下跌段", "gold_smart_money_state", "当前无活跃下跌段"),
    ("极端拥挤", "gold_crowding_state", "极端拥挤"),
    ("偏拥挤", "gold_crowding_state", "偏拥挤"),
    ("极端折价", "gold_crowding_state", "极端折价"),
    ("偏折价", "gold_crowding_state", "偏折价"),
    ("利率模式", "gold_anchoring_state", "利率模式"),
    ("央行模式", "gold_anchoring_state", "央行模式"),
    ("金银比偏高", "gold_gsr_state", "偏高"),
    ("金银比偏低", "gold_gsr_state", "偏低"),
    ("金银比正常", "gold_gsr_state", "正常"),
    ("溢价率偏高", "gold_sge_premium_state", "偏高"),
    ("溢价偏高", "gold_sge_premium_state", "偏高"),
    ("溢价率偏低", "gold_sge_premium_state", "偏低"),
    ("溢价偏低", "gold_sge_premium_state", "偏低"),
    ("金银比", "gsr", None),
    ("涨跌幅", "change_percent", None),
)


@dataclass(frozen=True)
class OptionSpec:
    value: str
    label: str
    label_en: str


@dataclass(frozen=True)
class FieldSpec:
    path: str
    kind: str
    value_type: str
    role: str
    label: str
    label_en: str
    unit: str
    options: tuple[OptionSpec, ...]

    @property
    def state(self) -> bool:
        return self.value_type != "number"


@dataclass(frozen=True)
class _Target:
    kind: str
    path: str
    option: str | None


@dataclass(frozen=True)
class IndicatorMatch:
    """从原话里认出的一个指标。message 非空表示要澄清，不能落回现价。"""

    field: FieldSpec | None = None
    option_value: str | None = None
    negated: bool = False
    message: str = ""


def normalize_mention(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def watchable_fields(kind: str) -> dict[str, FieldSpec]:
    """非 meta 的脚本输出，键是 path，顺序与 JSON 一致。"""
    selected = "metal" if kind == "metal" else "stock"
    return {
        field.path: field
        for field in _catalog().values()
        if field.kind == selected
    }


def dropped_aliases() -> tuple[str, ...]:
    _phrase_index()
    return tuple(_DROPPED)


@lru_cache(maxsize=1)
def indicator_latin_tokens() -> frozenset[str]:
    """指标目录里的拉丁词。对话认美股代码时要避开 MACD、RSI 这类词。"""
    tokens = {item.upper() for item in _KNOWN_TOKENS}
    for field in _catalog().values():
        tokens.add(field.path.upper())
        for part in re.split(r"[^A-Za-z]+", field.path):
            if len(part) >= 2:
                tokens.add(part.upper())
        for opt in field.options:
            value = opt.value
            if value.isascii() and value.isalpha() and len(value) >= 2:
                tokens.add(value.upper())
    for stem, _prefixes, _message in _STEMS:
        if stem.isascii() and stem.isalpha():
            tokens.add(stem.upper())
    return frozenset(tokens)


def catalog_hint() -> str:
    """给工具描述用的字段目录，直接来自脚本 outputs。"""
    chunks = []
    for kind, title in (("stock", "tech_snapshot"), ("metal", "metals_snapshot")):
        bits = []
        for field in watchable_fields(kind).values():
            if field.state and field.options:
                opts = "/".join(opt.value for opt in field.options)
                bits.append(f"{field.path} {field.label}[{opts}]")
            else:
                bits.append(f"{field.path} {field.label}")
        chunks.append(f"{title}：" + "、".join(bits))
    return "。".join(chunks)


def indicator_family_hint(text: str) -> str | None:
    """原话像不像在点指标。``metal`` / ``stock`` / None。"""
    normed = normalize_mention(text)
    if not normed:
        return None
    kinds: set[str] = set()
    for _start, _end, targets in _search(normed, None):
        for target in targets:
            kinds.add(target.kind)
    if kinds == {"metal"}:
        return "metal"
    if kinds:
        return "stock"
    for stem, _prefixes, _message in _STEMS:
        if stem in normed:
            return "stock"
    return None


def resolve_indicator(
    text: str,
    *,
    kind: str,
    symbol: str | None,
    has_comparison: bool,
    symbol_known: bool,
) -> IndicatorMatch | None:
    """认出一个指标。没有指标用语时返回 None，调用方再按现价处理。"""
    normed = normalize_mention(text)
    if not normed:
        return None
    hits = _consume(normed, _search(normed, kind), normed, kind, symbol)
    if isinstance(hits, IndicatorMatch):
        return hits
    if not hits:
        cross = _search_exact(normed, "stock" if kind == "metal" else "metal")
        if cross:
            if kind == "metal":
                return IndicatorMatch(message="这个指标只适用于股票。任务没有创建。")
            return IndicatorMatch(
                message="这个指标只适用于伦敦金或伦敦银。任务没有创建。"
            )
        stem_message = _stem_message(normed, ())
        if stem_message:
            return IndicatorMatch(message=stem_message)
        unknown = _unknown_token(normed, symbol_known=symbol_known)
        if unknown:
            return IndicatorMatch(
                message=f"认不出指标 {unknown}，不会按现价处理。任务没有创建。"
            )
        if symbol_known and "指标" in normed:
            return IndicatorMatch(
                message="没有认出具体指标，不会按现价处理。任务没有创建。"
            )
        return None
    reduced = _reduce_hits(hits, has_comparison=has_comparison)
    if isinstance(reduced, str):
        return IndicatorMatch(message=reduced)
    field, option, negated = reduced
    if field.state and option is None:
        inferred = _option_in_text(field, normed)
        if inferred is None:
            labels = "、".join(opt.label for opt in field.options) or "脚本给出的状态"
            return IndicatorMatch(
                message=f"{field.label}要指定等于其中一项：{labels}。任务没有创建。"
            )
        option = inferred
    return IndicatorMatch(field=field, option_value=option, negated=negated)


def bind_condition(
    *,
    symbol: str,
    field_name: str,
    op: str,
    value: Any,
    value2: Any,
) -> tuple[FieldSpec, str, int | float | str, int | float | None] | str:
    """校验 field/op/value 是否落在该产品的脚本输出上。失败返回澄清文案。"""
    kind = "metal" if symbol in {"XAUUSD", "XAGUSD"} else "stock"
    other = "stock" if kind == "metal" else "metal"
    raw_name = str(field_name or "").strip()
    field = _lookup(kind, raw_name)
    if field is None:
        foreign = _lookup(other, raw_name)
        if foreign is not None or _role(other, raw_name) not in {None, "meta"}:
            if kind == "metal" and raw_name.lower() == "last":
                return (
                    "伦敦金/银不用股票现价字段。现价请用 xau_usd 或 xag_usd。"
                    "任务没有创建。"
                )
            if kind == "metal":
                return "这个指标只适用于股票。任务没有创建。"
            return "这个指标只适用于伦敦金或伦敦银。任务没有创建。"
        role = _role(kind, raw_name) or _role(other, raw_name)
        if role == "meta":
            return f"{raw_name} 不能作为监控指标。任务没有创建。"
        return f"未知指标 {raw_name}，不会按现价处理。任务没有创建。"
    cleaned = str(op or "").strip().lower()
    allowed = _NUMBER_OPS if not field.state else _STATE_OPS
    if cleaned not in allowed:
        if field.state:
            return f"{field.label}是状态，只能等于或不等于。任务没有创建。"
        return f"不支持的比较条件 {op}。任务没有创建。"
    if field.state:
        coerced = coerce_option(field, value)
        if coerced is None:
            labels = "、".join(opt.label for opt in field.options) or "脚本给出的状态"
            shown = value if value not in (None, "") else "空"
            return (
                f"{field.label}没有「{shown}」这个状态，可选：{labels}。任务没有创建。"
            )
        return field, cleaned, coerced, None
    if not _is_number(value):
        return f"{field.label}是数值，请给出数字阈值。任务没有创建。"
    if cleaned in _RANGE_OPS:
        if not _is_number(value2):
            return "区间条件需要数字上下界。任务没有创建。"
        if value > value2:
            return "区间下界不能大于上界。任务没有创建。"
        return field, cleaned, value, value2
    return field, cleaned, value, None


def coerce_option(field: FieldSpec, raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    folded = text.lower()
    for opt in field.options:
        if text == opt.value or text == opt.label:
            return opt.value
        if folded == opt.value.lower() or folded == opt.label.lower():
            return opt.value
        if opt.label_en and folded == opt.label_en.lower():
            return opt.value
    if not field.options and text:
        return text
    return None


def subject_label(field: FieldSpec) -> str:
    if field.path in _SPOT_FIELDS:
        return "现价"
    if field.path in {"change_percent", "xau_change_percent", "xag_change_percent"}:
        return "涨跌幅"
    if field.path == "gsr":
        return "金银比"
    return field.label


def value_label(field: FieldSpec, value: Any) -> str:
    if field.state:
        for opt in field.options:
            if opt.value == value:
                return opt.label
        return str(value)
    return _num_text(value)


def display_unit(field: FieldSpec, fallback: str) -> str:
    if field.path in _SPOT_FIELDS:
        return fallback
    unit = field.unit or ""
    if not unit or field.state:
        return ""
    if unit.startswith("报价币种"):
        return fallback
    if unit.startswith("%"):
        return "%"
    if unit.startswith("倍"):
        return "倍"
    if unit.startswith("手"):
        return "手"
    if "万元" in unit:
        return "万元"
    return unit


def is_spot_field(path: str) -> bool:
    return path in _SPOT_FIELDS


def field_spec(kind: str, path: str) -> FieldSpec | None:
    return _lookup("metal" if kind == "metal" else "stock", path)


def _num_text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _is_number(value: Any) -> bool:
    return type(value) in (int, float) and value == value and abs(value) != float("inf")


_DROPPED: list[str] = []


@lru_cache(maxsize=1)
def _catalog() -> dict[str, FieldSpec]:
    found: dict[str, FieldSpec] = {}
    for kind, source in (("stock", "stock"), ("metal", "metal")):
        for path, item in indicator_fields(source).items():
            if not isinstance(item, dict) or item.get("role") == "meta":
                continue
            options = []
            for raw in item.get("options") or []:
                if not isinstance(raw, dict) or not str(raw.get("value") or "").strip():
                    continue
                options.append(
                    OptionSpec(
                        value=str(raw["value"]),
                        label=str(raw.get("label") or raw["value"]),
                        label_en=str(raw.get("labelEn") or ""),
                    )
                )
            found[f"{kind}:{path}"] = FieldSpec(
                path=str(path),
                kind=kind,
                value_type=str(item.get("type") or "string"),
                role=str(item.get("role") or ""),
                label=str(item.get("label") or path),
                label_en=str(item.get("labelEn") or ""),
                unit=str(item.get("unit") or ""),
                options=tuple(options),
            )
    return found


def _lookup(kind: str, path: str) -> FieldSpec | None:
    name = str(path or "").strip()
    if not name:
        return None
    catalog = _catalog()
    direct = catalog.get(f"{kind}:{name}")
    if direct is not None:
        return direct
    folded = name.lower()
    for field in catalog.values():
        if field.kind == kind and field.path.lower() == folded:
            return field
    return None


def _role(kind: str, path: str) -> str | None:
    name = str(path or "").strip().lower()
    if not name:
        return None
    for key, item in indicator_fields("metal" if kind == "metal" else "stock").items():
        if str(key).lower() == name and isinstance(item, dict):
            return str(item.get("role") or "")
    return None


@lru_cache(maxsize=1)
def _phrase_index() -> dict[str, tuple[_Target, ...]]:
    _DROPPED.clear()
    buckets: dict[str, list[_Target]] = {}

    def add(phrase: str, target: _Target) -> None:
        key = normalize_mention(phrase)
        if len(key) < 2:
            return
        bucket = buckets.setdefault(key, [])
        if target not in bucket:
            bucket.append(target)

    for field in _catalog().values():
        add(field.path, _Target(field.kind, field.path, None))
        add(field.label, _Target(field.kind, field.path, None))
        if field.label_en:
            add(field.label_en, _Target(field.kind, field.path, None))
        for opt in field.options:
            if normalize_mention(opt.label) in _OPTION_STOP:
                continue
            add(opt.label, _Target(field.kind, field.path, opt.value))
    for phrase, path, option in _ALIASES:
        field = _lookup("metal", path) or _lookup("stock", path)
        if field is None:
            _DROPPED.append(phrase)
            continue
        if option is not None and all(opt.value != option for opt in field.options):
            _DROPPED.append(phrase)
            continue
        add(phrase, _Target(field.kind, field.path, option))
    return {key: tuple(value) for key, value in buckets.items()}


def _search(
    text: str, kind: str | None
) -> list[tuple[int, int, tuple[_Target, ...]]]:
    found: list[tuple[int, int, tuple[_Target, ...]]] = []
    for phrase, targets in _phrase_index().items():
        usable = tuple(target for target in targets if _accept(target, kind))
        if not usable:
            continue
        start = 0
        while True:
            index = text.find(phrase, start)
            if index < 0:
                break
            found.append((index, index + len(phrase), usable))
            start = index + len(phrase)
    return _longest(found)


def _search_exact(
    text: str, kind: str
) -> list[tuple[int, int, tuple[_Target, ...]]]:
    found: list[tuple[int, int, tuple[_Target, ...]]] = []
    for phrase, targets in _phrase_index().items():
        usable = tuple(target for target in targets if target.kind == kind)
        if not usable:
            continue
        start = 0
        while True:
            index = text.find(phrase, start)
            if index < 0:
                break
            found.append((index, index + len(phrase), usable))
            start = index + len(phrase)
    return _longest(found)


def _accept(target: _Target, kind: str | None) -> bool:
    if kind is None:
        return True
    if target.kind == kind:
        return True
    return kind == "metal" and target.path in _REBIND


def _longest(
    found: list[tuple[int, int, tuple[_Target, ...]]],
) -> list[tuple[int, int, tuple[_Target, ...]]]:
    found.sort(key=lambda item: (-(item[1] - item[0]), item[0]))
    chosen: list[tuple[int, int, tuple[_Target, ...]]] = []
    occupied: list[tuple[int, int]] = []
    for start, end, targets in found:
        if any(start < right and end > left for left, right in occupied):
            continue
        chosen.append((start, end, targets))
        occupied.append((start, end))
    chosen.sort(key=lambda item: item[0])
    return chosen


def _consume(
    text: str,
    hits: list[tuple[int, int, tuple[_Target, ...]]],
    normed: str,
    kind: str,
    symbol: str | None,
) -> list[tuple[FieldSpec, str | None, bool]] | IndicatorMatch:
    picked: list[tuple[FieldSpec, str | None, bool]] = []
    for start, _end, targets in hits:
        narrowed = _narrow(normed, targets)
        specs: list[tuple[FieldSpec, str | None]] = []
        for target in narrowed:
            field = _materialize(target, kind, symbol)
            if field is None:
                continue
            specs.append((field, target.option))
        unique = {(field.path, option) for field, option in specs}
        if len(unique) > 1:
            names = "、".join(_target_name(target) for target in narrowed)
            return IndicatorMatch(
                message=f"这个条件对应多个指标（{names}），请说清楚是哪一个。任务没有创建。"
            )
        if not specs:
            continue
        field, option = specs[0]
        picked.append((field, option, _negated(text, start)))
    return picked


def _narrow(text: str, targets: tuple[_Target, ...]) -> tuple[_Target, ...]:
    if len(targets) <= 1:
        return targets
    matched = [
        target
        for target in targets
        if any(key in text for key in _CONTEXT.get(target.path, ()))
    ]
    if matched:
        return tuple(matched)
    return targets


def _materialize(target: _Target, kind: str, symbol: str | None) -> FieldSpec | None:
    path = target.path
    target_kind = target.kind
    if path in _REBIND and kind == "metal":
        path = _REBIND[path].get(symbol or "", "xau_change_percent")
        target_kind = "metal"
    if target_kind != kind:
        return None
    return _lookup(kind, path)


def _reduce_hits(
    hits: list[tuple[FieldSpec, str | None, bool]],
    *,
    has_comparison: bool,
) -> tuple[FieldSpec, str | None, bool] | str:
    drop: set[str] = set()
    paths = {field.path for field, _option, _neg in hits}
    for value_path, state_path in _TWINS:
        if value_path not in paths or state_path not in paths:
            continue
        state_has_option = any(
            field.path == state_path and option for field, option, _neg in hits
        )
        if has_comparison and not state_has_option:
            drop.add(state_path)
        elif state_has_option and not has_comparison:
            drop.add(value_path)
        elif has_comparison and state_has_option:
            drop.add(state_path)
    kept = [item for item in hits if item[0].path not in drop]
    if not kept:
        return "没有认出具体指标，不会按现价处理。任务没有创建。"
    by_path: dict[str, list[tuple[FieldSpec, str | None, bool]]] = {}
    for item in kept:
        by_path.setdefault(item[0].path, []).append(item)
    if len(by_path) != 1:
        names = "、".join(item[0].label for item in kept[:4])
        return f"一句话只支持一个指标（{names}）。任务没有创建。"
    group = next(iter(by_path.values()))
    options = {option for _field, option, _neg in group if option}
    if len(options) > 1:
        return "一句话里有多个状态，请只保留一个。任务没有创建。"
    field, _option, negated = group[0]
    option = next(iter(options)) if options else None
    if any(flag for _field, _option, flag in group):
        negated = True
    return field, option, negated


def _option_in_text(field: FieldSpec, text: str) -> str | None:
    found: list[str] = []
    for opt in field.options:
        label = normalize_mention(opt.label)
        if len(label) < 2 or label in _OPTION_STOP:
            continue
        if label in text:
            found.append(opt.value)
    unique = list(dict.fromkeys(found))
    if len(unique) == 1:
        return unique[0]
    return None


def _stem_message(text: str, paths: tuple[str, ...]) -> str:
    for stem, prefixes, message in _STEMS:
        if stem not in text:
            continue
        if any(path.startswith(prefix) for path in paths for prefix in prefixes):
            continue
        if paths:
            continue
        return message
    return ""


def _unknown_token(text: str, *, symbol_known: bool) -> str:
    if not symbol_known:
        return ""
    known = set(_KNOWN_TOKENS)
    for field in _catalog().values():
        known.add(field.path.lower())
        known.update(part for part in field.path.lower().split("_") if len(part) >= 3)
    for token in _TOKEN_RE.findall(text):
        if token not in known:
            return token
    return ""


def _target_name(target: _Target) -> str:
    field = _lookup(target.kind, target.path)
    if field is None:
        return target.path
    if target.option:
        for opt in field.options:
            if opt.value == target.option:
                return f"{field.label}·{opt.label}"
    return field.label


def _negated(text: str, start: int) -> bool:
    window = text[max(0, start - 3) : start]
    if window.endswith(("不等于", "不是", "并非")):
        return True
    if text[max(0, start - 1) : start] == "非" and not text.startswith(
        "非常", max(0, start - 1)
    ):
        return True
    return False
