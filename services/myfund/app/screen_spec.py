"""Typed, deterministic compiler for the ScreenSpecV1 screening contract.

The compiler is deliberately execution-agnostic.  TaskDraft ``universe`` and
``conditions`` remain the durable source of truth; callers may build this
projection for validation or observation, but must not persist it as a second
task definition.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from .automation import TaskUniverse

ScreenKind = Literal["screen_only", "screen_then_analyze", "screen_then_aggregate"]
ScreenLogic = Literal["AND", "OR"]
PredicateOp = Literal[
    "gt",
    "gte",
    "lt",
    "lte",
    "eq",
    "ne",
    "between",
    "crosses_above",
    "crosses_below",
]
PredicateWindow = Literal[
    "realtime",
    "1d",
    "5d",
    "10d",
    "14d",
    "20d",
    "21d",
    "30d",
    "60d",
    "120d",
    "250d",
    "latest_quarter",
    "ttm",
    "3y",
    "5y",
]
PredicateUnit = Literal[
    "boolean",
    "count",
    "percent",
    "percentage_point",
    "percentile",
    "ratio",
    "score",
    "yuan",
    "wan_yuan",
]
SortDirection = Literal["asc", "desc"]
PositiveStrictInt = Annotated[StrictInt, Field(ge=1)]

MAX_SCREEN_PREDICATES = 32
MAX_SCREEN_LIMIT = 5_000
MAX_SCREEN_OUTPUT_LABELS = 16
MAX_SCREEN_OUTPUT_LABEL_LENGTH = 64
CN_TRADING_TZ = ZoneInfo("Asia/Shanghai")


def china_trading_as_of(now: datetime | None = None) -> date:
    """Return the current China trading calendar date (Asia/Shanghai).

    Naive timestamps are interpreted as Shanghai local time. Aware timestamps
    are converted to Shanghai before taking the date, so 16:30 UTC on the
    previous civil day still maps to the next Shanghai trading date after
    midnight.
    """

    current = datetime.now(CN_TRADING_TZ) if now is None else now
    if current.tzinfo is None:
        current = current.replace(tzinfo=CN_TRADING_TZ)
    else:
        current = current.astimezone(CN_TRADING_TZ)
    return current.date()


@dataclass(frozen=True)
class PredicateFieldRegistration:
    """Registry-owned capabilities for one predicate field.

    ``source`` never comes from user input.  The eventual executor can resolve
    a validated field_id through this table without trusting a free-text source.
    """

    source: Literal[
        "kline_local", "financial", "factor_library", "moneyflow", "realtime_conditions"
    ]
    ops: frozenset[str]
    windows: frozenset[str]
    units: frozenset[str]


_CMP = frozenset({"gt", "gte", "lt", "lte", "eq", "ne", "between"})
_CROSS_CMP = frozenset({*_CMP, "crosses_above", "crosses_below"})

# This is the only authority for field -> source routing and field-specific
# op/window/unit capabilities.  Keep aliases and presets outside this table.
PREDICATE_FIELD_REGISTRY: dict[str, PredicateFieldRegistration] = {
    # 以 as_of 为准，取不含当日的前 5 个交易日区间振幅：
    # (区间最高 - 区间最低) / 区间前一日收盘 * 100，用于表达平台整理（低振幅）。
    "amplitude_5d": PredicateFieldRegistration(
        "kline_local", _CMP, frozenset({"5d"}), frozenset({"percent"})
    ),
    "close": PredicateFieldRegistration(
        "kline_local", _CROSS_CMP, frozenset({"1d"}), frozenset({"yuan"})
    ),
    "close_vs_ema": PredicateFieldRegistration(
        "factor_library",
        _CROSS_CMP,
        frozenset({"21d"}),
        frozenset({"ratio"}),
    ),
    "close_vs_high": PredicateFieldRegistration(
        "kline_local", _CROSS_CMP, frozenset({"20d"}), frozenset({"ratio"})
    ),
    "close_vs_ma": PredicateFieldRegistration(
        "factor_library",
        _CROSS_CMP,
        frozenset({"20d", "60d", "120d", "250d"}),
        frozenset({"ratio"}),
    ),
    "consecutive_up_days": PredicateFieldRegistration(
        "kline_local",
        _CMP,
        frozenset({"5d", "10d", "20d", "30d"}),
        frozenset({"count"}),
    ),
    "drawdown": PredicateFieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"20d", "60d", "120d", "250d", "3y", "5y"}),
        frozenset({"percent", "ratio"}),
    ),
    "free_cash_flow": PredicateFieldRegistration(
        "financial", _CMP, frozenset({"ttm"}), frozenset({"yuan", "wan_yuan"})
    ),
    "is_multi_ma_bullish": PredicateFieldRegistration(
        "factor_library",
        frozenset({"eq", "ne"}),
        frozenset({"60d", "120d", "250d"}),
        frozenset({"boolean"}),
    ),
    "ma5_vs_ma60": PredicateFieldRegistration(
        "factor_library", _CMP, frozenset({"60d"}), frozenset({"percent"})
    ),
    "ma_slope": PredicateFieldRegistration(
        "factor_library", _CMP, frozenset({"60d"}), frozenset({"percent"})
    ),
    "main_net_inflow": PredicateFieldRegistration(
        "moneyflow",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d"}),
        frozenset({"yuan", "wan_yuan"}),
    ),
    "main_net_inflow_pct": PredicateFieldRegistration(
        "moneyflow",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d"}),
        frozenset({"percent"}),
    ),
    "netprofit_growth_yoy": PredicateFieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter", "ttm"}),
        frozenset({"percent"}),
    ),
    "pe_percentile": PredicateFieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"3y", "5y"}),
        frozenset({"percentile"}),
    ),
    "pe_ttm": PredicateFieldRegistration(
        "financial", _CMP, frozenset({"ttm"}), frozenset({"ratio"})
    ),
    "price_change_pct": PredicateFieldRegistration(
        "kline_local",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d", "30d", "60d"}),
        frozenset({"percent"}),
    ),
    "profit_growth_acceleration": PredicateFieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter"}),
        frozenset({"percentage_point"}),
    ),
    "realtime_price_change_pct": PredicateFieldRegistration(
        "realtime_conditions",
        _CMP,
        frozenset({"realtime"}),
        frozenset({"percent"}),
    ),
    "realtime_volume_ratio": PredicateFieldRegistration(
        "realtime_conditions",
        _CMP,
        frozenset({"realtime"}),
        frozenset({"ratio"}),
    ),
    "revenue_growth_acceleration": PredicateFieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter"}),
        frozenset({"percentage_point"}),
    ),
    "revenue_growth_yoy": PredicateFieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter", "ttm"}),
        frozenset({"percent"}),
    ),
    "roe": PredicateFieldRegistration(
        "financial",
        _CMP,
        frozenset({"latest_quarter", "ttm"}),
        frozenset({"percent"}),
    ),
    "rsi": PredicateFieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"14d"}),
        frozenset({"score"}),
    ),
    "turnover_rate": PredicateFieldRegistration(
        "factor_library",
        _CMP,
        frozenset({"1d", "5d", "10d", "20d"}),
        frozenset({"percent"}),
    ),
    "volume_ratio": PredicateFieldRegistration(
        "kline_local",
        _CMP,
        frozenset({"5d", "10d", "20d", "30d", "60d"}),
        frozenset({"ratio"}),
    ),
}


def predicate_source(field_id: str) -> str:
    """Resolve a validated field's data source from the registry."""

    registration = PREDICATE_FIELD_REGISTRY.get(str(field_id or "").strip())
    if registration is None:
        raise ValueError(f"未注册 field_id: {field_id}")
    return registration.source


class ScreenPredicateV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_id: str = Field(min_length=1, max_length=64)
    op: PredicateOp
    window: PredicateWindow
    unit: PredicateUnit
    value: Any
    missing: Literal["drop", "flag"] = "drop"

    @field_validator("field_id")
    @classmethod
    def normalize_field_id(cls, value: str) -> str:
        return str(value).strip().lower()

    @model_validator(mode="after")
    def validate_registered_capability(self):
        registration = PREDICATE_FIELD_REGISTRY.get(self.field_id)
        if registration is None:
            raise ValueError(f"未注册 field_id: {self.field_id}")
        if self.op not in registration.ops:
            raise ValueError(f"field_id={self.field_id} 不支持 op={self.op}")
        if self.window not in registration.windows:
            raise ValueError(f"field_id={self.field_id} 不支持 window={self.window}")
        if self.unit not in registration.units:
            raise ValueError(f"field_id={self.field_id} 不支持 unit={self.unit}")
        if self.op == "between":
            if (
                not isinstance(self.value, Sequence)
                or isinstance(self.value, (str, bytes, bytearray))
                or len(self.value) != 2
            ):
                raise ValueError("op=between 时 value 必须是两个边界值")
        elif self.value is None:
            raise ValueError("value 不能为空")
        return self


class ScreenSortV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_id: str = Field(min_length=1, max_length=64)
    direction: SortDirection = "desc"

    @field_validator("field_id")
    @classmethod
    def validate_sort_field(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in PREDICATE_FIELD_REGISTRY:
            raise ValueError(f"排序 field_id 未注册: {normalized}")
        return normalized


_TEMPLATE_PREDICATE_KEYS = frozenset(
    {"field_id", "op", "window", "unit", "value", "missing"}
)


def normalize_screen_output_labels(value: Any) -> list[str]:
    """Normalize explicitly declared report labels without guessing from prompts."""

    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("labels 必须是字符串列表")
    if len(value) > MAX_SCREEN_OUTPUT_LABELS:
        raise ValueError(f"labels 最多 {MAX_SCREEN_OUTPUT_LABELS} 项")
    labels: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise ValueError("labels 每一项必须是字符串")
        label = raw.strip()
        if not label:
            raise ValueError("labels 不接受空字符串")
        if len(label) > MAX_SCREEN_OUTPUT_LABEL_LENGTH:
            raise ValueError(f"labels 每一项最长 {MAX_SCREEN_OUTPUT_LABEL_LENGTH} 字符")
        if label not in labels:
            labels.append(label)
    return labels


def project_template_screen_fields(
    source: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Validate and normalize structured template screening declarations.

    Historical card configs also use ``conditions`` for presentation-only
    ``{key, label}`` options and legacy preset objects.  Those values are not a
    structured declaration and deliberately return an empty projection here;
    the existing compiler adapter continues to validate and preserve them.
    """

    if not isinstance(source, Mapping):
        return {}
    has_universe = "universe" in source
    has_sort = "sort" in source
    has_labels = "labels" in source
    conditions = source.get("conditions")
    looks_like_predicates = isinstance(conditions, list) and any(
        isinstance(item, Mapping) and bool(set(item) & _TEMPLATE_PREDICATE_KEYS)
        for item in conditions
    )
    if (
        not has_universe
        and not looks_like_predicates
        and not has_sort
        and not has_labels
    ):
        return {}

    projected: dict[str, Any] = {}
    if has_universe:
        projected["universe"] = TaskUniverse.model_validate(
            source.get("universe")
        ).model_dump(mode="json", exclude_none=True)
    if looks_like_predicates:
        if len(conditions) > MAX_SCREEN_PREDICATES:
            raise ValueError(f"conditions 最多 {MAX_SCREEN_PREDICATES} 项")
        projected["conditions"] = [
            ScreenPredicateV1.model_validate(item).model_dump(mode="json")
            for item in conditions
        ]
    if has_sort:
        projected["sort"] = ScreenSortV1.model_validate(source.get("sort")).model_dump(
            mode="json"
        )
    if has_labels:
        projected["labels"] = normalize_screen_output_labels(source.get("labels"))
    return projected


class ScreenSpecV1(BaseModel):
    """Validated stage-one screening projection."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    stage: Literal["screen"] = "screen"
    kind: ScreenKind
    universe: TaskUniverse
    as_of: date
    logic: ScreenLogic
    predicates: list[ScreenPredicateV1] = Field(
        min_length=1, max_length=MAX_SCREEN_PREDICATES
    )
    sort: ScreenSortV1
    limit: PositiveStrictInt = Field(le=MAX_SCREEN_LIMIT)
    scope: Literal["A"] = "A"

    @model_validator(mode="after")
    def enforce_a_share_universe(self):
        asset_type = str(self.universe.asset_type or "").strip().lower()
        if asset_type and asset_type not in {"stock", "a", "a_stock", "ashare"}:
            raise ValueError("ScreenSpecV1 当前仅支持 A 股 stock universe")
        filters = self.universe.filters
        raw_market = filters.get("market") if isinstance(filters, Mapping) else None
        market = str(raw_market or "A").strip().upper()
        if market not in {"A", "CN", "ASHARE", "A_SHARE"}:
            raise ValueError("ScreenSpecV1 scope=A 不接受港股、美股或其他市场 universe")
        return self


class ScreenSpecCompileError(ValueError):
    """Fail-closed compiler error with machine-readable audit details."""

    def __init__(
        self,
        unsupported_clauses: Sequence[Any],
        parsed_predicates: Sequence[Mapping[str, Any]],
    ) -> None:
        self.unsupported_clauses = list(unsupported_clauses)
        self.parsed_predicates = [dict(item) for item in parsed_predicates]
        detail = {
            "error": "screen_spec_compile_rejected",
            "unsupported_clauses": self.unsupported_clauses,
            "parsed_predicates": self.parsed_predicates,
        }
        super().__init__(json.dumps(detail, ensure_ascii=False, default=str))


def _predicate(
    field_id: str,
    op: str,
    window: str,
    unit: str,
    value: Any,
    *,
    missing: str = "drop",
) -> dict[str, Any]:
    return {
        "field_id": field_id,
        "op": op,
        "window": window,
        "unit": unit,
        "value": value,
        "missing": missing,
    }


# Legacy preset names are aliases only.  Every expanded predicate is still
# validated against PREDICATE_FIELD_REGISTRY before a ScreenSpec is returned.
LEGACY_PRESET_REGISTRY: dict[str, tuple[dict[str, Any], ...]] = {
    "ema21": (_predicate("close_vs_ema", "crosses_below", "21d", "ratio", 1),),
    "rsi30": (_predicate("rsi", "lt", "14d", "score", 30),),
    "vol2x": (_predicate("volume_ratio", "gte", "20d", "ratio", 2),),
    "net_inflow": (_predicate("main_net_inflow", "gt", "1d", "yuan", 0),),
    "breakout_20d": (_predicate("close_vs_high", "crosses_above", "20d", "ratio", 1),),
    "multi_ma_bullish": (
        _predicate("is_multi_ma_bullish", "eq", "60d", "boolean", True),
    ),
    "growth_accelerator": (
        _predicate(
            "profit_growth_acceleration",
            "gt",
            "latest_quarter",
            "percentage_point",
            0,
        ),
    ),
    "hist_valuation_cheap": (
        _predicate("pe_percentile", "lte", "5y", "percentile", 0.3),
    ),
    "cash_cow_real": (_predicate("free_cash_flow", "gt", "ttm", "yuan", 0),),
    "ma_quarter_break": (
        _predicate("close_vs_ma", "crosses_above", "60d", "ratio", 1),
    ),
    "weekly_turn_corner": (_predicate("price_change_pct", "gt", "5d", "percent", 0),),
    "ten_day_slash": (_predicate("price_change_pct", "lte", "10d", "percent", -10),),
    "big_money_flow": (_predicate("main_net_inflow", "gt", "1d", "wan_yuan", 0),),
    "sudden_heavy_volume": (_predicate("volume_ratio", "gte", "20d", "ratio", 2),),
    "continuous_climbing": (
        _predicate("consecutive_up_days", "gte", "10d", "count", 3),
    ),
}

_FIELD_ALIASES = {
    "field": "field_id",
    "operator": "op",
    "threshold": "value",
}
_OP_ALIASES = {
    ">": "gt",
    ">=": "gte",
    "<": "lt",
    "<=": "lte",
    "==": "eq",
    "!=": "ne",
    "above": "gt",
    "below": "lt",
}


def _preset_predicates(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        names = [value]
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        names = list(value)
    else:
        raise TypeError("preset 必须是字符串或列表")
    predicates: list[dict[str, Any]] = []
    for raw_name in names:
        name = str(raw_name or "").strip().lower()
        registered = LEGACY_PRESET_REGISTRY.get(name)
        if registered is None:
            raise ValueError(f"未支持 preset: {name or raw_name}")
        predicates.extend(dict(item) for item in registered)
    return predicates


def _normalize_predicate_mapping(raw: Mapping[str, Any]) -> dict[str, Any]:
    item = dict(raw)
    if "source" in item:
        raise ValueError("predicate source 不接受输入，必须由 field_id 注册表决定")
    if "key" in item and "field_id" not in item and "field" not in item:
        key = str(item.get("key") or "").strip().lower()
        if key == "custom":
            raise ValueError("custom UI 占位项不是谓词")
        expanded = _preset_predicates(key)
        if len(expanded) != 1:
            raise ValueError(
                f"list 条目 preset={key} 展开为多个谓词，请使用 preset 形态"
            )
        return expanded[0]
    for old_name, new_name in _FIELD_ALIASES.items():
        if old_name in item and new_name not in item:
            item[new_name] = item.pop(old_name)
    if "period" in item and "window" not in item:
        period = item.pop("period")
        item["window"] = f"{period}d" if isinstance(period, int) else period
    op = str(item.get("op") or "").strip().lower()
    item["op"] = _OP_ALIASES.get(op, op)
    allowed = {"field_id", "op", "window", "unit", "value", "missing"}
    extras = set(item) - allowed
    if extras:
        raise ValueError(f"predicate 含未支持字段: {sorted(extras)}")
    return ScreenPredicateV1.model_validate(item).model_dump(mode="json")


_CUSTOM_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, str, str, str, Any]], ...] = (
    (
        re.compile(
            r"^(?:rsi(?:14)?|相对强弱指标)\s*(?:<|低于|小于)\s*(\d+(?:\.\d+)?)$",
            re.IGNORECASE,
        ),
        ("rsi", "lt", "14d", "score", None),
    ),
    (
        re.compile(
            r"^(?:换手率)\s*(?:>|高于|大于|超过)\s*(\d+(?:\.\d+)?)\s*%?$",
            re.IGNORECASE,
        ),
        ("turnover_rate", "gt", "1d", "percent", None),
    ),
    (
        re.compile(
            r"^(?:单日)?涨幅\s*(?:>|高于|大于|超过)\s*(\d+(?:\.\d+)?)\s*%?$",
            re.IGNORECASE,
        ),
        ("price_change_pct", "gt", "1d", "percent", None),
    ),
    (
        re.compile(
            r"^(?:单日)?跌幅\s*(?:>|高于|大于|超过)\s*(\d+(?:\.\d+)?)\s*%?$",
            re.IGNORECASE,
        ),
        ("price_change_pct", "lt", "1d", "percent", None),
    ),
    (
        re.compile(
            r"^主力净流入\s*(?:>|高于|大于|超过)\s*(\d+(?:\.\d+)?)\s*(万元|元)$",
            re.IGNORECASE,
        ),
        ("main_net_inflow", "gt", "1d", "", None),
    ),
    (
        re.compile(
            r"^成交量(?:超过|高于|大于|>)\s*20日均量\s*(\d+(?:\.\d+)?)\s*倍$",
            re.IGNORECASE,
        ),
        ("volume_ratio", "gte", "20d", "ratio", None),
    ),
)


def _custom_predicates(value: Any) -> list[dict[str, Any]]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return []
    if isinstance(value, Mapping):
        return [_normalize_predicate_mapping(value)]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_compile_clause(item) for item in value]
    text = " ".join(str(value).strip().split())
    preset = LEGACY_PRESET_REGISTRY.get(text.lower())
    if preset is not None:
        return [dict(item) for item in preset]
    if re.fullmatch(r"跌破\s*ema\s*21", text, re.IGNORECASE):
        return [dict(LEGACY_PRESET_REGISTRY["ema21"][0])]
    if re.fullmatch(r"(?:突破|创)\s*20日(?:新)?高", text, re.IGNORECASE):
        return [dict(LEGACY_PRESET_REGISTRY["breakout_20d"][0])]
    for pattern, template in _CUSTOM_PATTERNS:
        match = pattern.fullmatch(text)
        if match is None:
            continue
        field_id, op, window, unit, fixed_value = template
        parsed_value = float(match.group(1)) if fixed_value is None else fixed_value
        if text.startswith(("跌幅", "单日跌幅")):
            parsed_value = -abs(parsed_value)
        if field_id == "main_net_inflow":
            unit = "wan_yuan" if match.group(2) == "万元" else "yuan"
        return [_predicate(field_id, op, window, unit, parsed_value)]
    raise ValueError(f"未支持 custom 条件: {text}")


def _compile_clause(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        expanded = _preset_predicates(raw)
        if len(expanded) != 1:
            raise ValueError(f"list 字符串 preset={raw} 展开为多个谓词")
        return ScreenPredicateV1.model_validate(expanded[0]).model_dump(mode="json")
    if not isinstance(raw, Mapping):
        raise TypeError("条件子句必须是 preset 字符串或对象")
    return _normalize_predicate_mapping(raw)


def _legacy_predicates(conditions: Any) -> tuple[str, list[dict[str, Any]]]:
    logic = "AND"
    parsed: list[dict[str, Any]] = []
    unsupported: list[Any] = []

    if isinstance(conditions, Sequence) and not isinstance(
        conditions, (str, bytes, bytearray)
    ):
        clauses = list(conditions)
        for clause in clauses:
            # The persisted W3 template list contains one presentation-only
            # ``custom`` option.  It represents an empty custom input, not a
            # predicate, and is therefore a supported no-op.
            if (
                isinstance(clause, Mapping)
                and str(clause.get("key") or "").strip().lower() == "custom"
                and set(clause).issubset({"key", "label", "labelKey"})
            ):
                continue
            try:
                parsed.append(_compile_clause(clause))
            except (TypeError, ValueError) as exc:
                unsupported.append({"clause": clause, "reason": str(exc)})
    elif isinstance(conditions, Mapping):
        raw = dict(conditions)
        allowed_shape = {"logic", "preset", "custom", "action"}
        if not set(raw).issubset(allowed_shape):
            unsupported.append(
                {
                    "clause": raw,
                    "reason": f"conditions 含未支持字段: {sorted(set(raw) - allowed_shape)}",
                }
            )
        raw_logic = str(raw.get("logic") or "AND").strip().upper()
        if raw_logic not in {"AND", "OR"}:
            unsupported.append(
                {
                    "clause": {"logic": raw.get("logic")},
                    "reason": "logic 必须是 AND 或 OR",
                }
            )
        else:
            logic = raw_logic
        if "preset" in raw:
            try:
                for item in _preset_predicates(raw.get("preset")):
                    parsed.append(
                        ScreenPredicateV1.model_validate(item).model_dump(mode="json")
                    )
            except (TypeError, ValueError) as exc:
                unsupported.append(
                    {"clause": {"preset": raw.get("preset")}, "reason": str(exc)}
                )
        if "custom" in raw:
            try:
                parsed.extend(
                    ScreenPredicateV1.model_validate(item).model_dump(mode="json")
                    for item in _custom_predicates(raw.get("custom"))
                )
            except (TypeError, ValueError) as exc:
                unsupported.append(
                    {"clause": {"custom": raw.get("custom")}, "reason": str(exc)}
                )
        if "action" in raw and raw.get("action") not in (None, "", "brief", "notify"):
            unsupported.append(
                {
                    "clause": {"action": raw.get("action")},
                    "reason": "action 必须是 brief 或 notify；action 不进入 ScreenSpec 谓词",
                }
            )
    else:
        unsupported.append(
            {"clause": conditions, "reason": "conditions 必须是 list 或 legacy 对象"}
        )

    if not parsed and not unsupported:
        unsupported.append(
            {"clause": conditions, "reason": "conditions 未产生任何谓词"}
        )
    if unsupported:
        raise ScreenSpecCompileError(unsupported, parsed)
    return logic, parsed


def compile_screen_spec(
    universe: TaskUniverse | Mapping[str, Any],
    conditions: Mapping[str, Any] | Sequence[Any],
    *,
    kind: ScreenKind = "screen_only",
    as_of: date | str | None = None,
    sort: ScreenSortV1 | Mapping[str, Any] | None = None,
    limit: int = 100,
    scope: Literal["A"] = "A",
    now: datetime | None = None,
) -> ScreenSpecV1:
    """Compile every supported legacy ``conditions`` shape, fail-closed.

    No mutation is performed on either input and the result is not persisted.
    ``as_of`` defaults to the current China trading date (Asia/Shanghai),
    including the midnight boundary: 00:00–00:59 still belongs to that
    Shanghai calendar day. Execution-time trade calendar normalization
    remains the responsibility of the future C2 endpoint.
    """

    source_universe = (
        universe.model_dump(mode="json")
        if isinstance(universe, TaskUniverse)
        else dict(universe)
        if isinstance(universe, Mapping)
        else universe
    )
    logic, predicates = _legacy_predicates(conditions)
    resolved_sort: ScreenSortV1 | Mapping[str, Any] = sort or {
        "field_id": predicates[0]["field_id"],
        "direction": "desc",
    }
    return ScreenSpecV1.model_validate(
        {
            "schema_version": 1,
            "stage": "screen",
            "kind": kind,
            "universe": source_universe,
            "as_of": as_of or china_trading_as_of(now),
            "logic": logic,
            "predicates": predicates,
            "sort": resolved_sort,
            "limit": limit,
            "scope": scope,
        }
    )


def validate_screen_spec(value: ScreenSpecV1 | Mapping[str, Any]) -> ScreenSpecV1:
    """Validate an already-compiled ScreenSpecV1 without executing it."""

    if isinstance(value, ScreenSpecV1):
        return value
    return ScreenSpecV1.model_validate(value)


__all__ = [
    "CN_TRADING_TZ",
    "LEGACY_PRESET_REGISTRY",
    "MAX_SCREEN_LIMIT",
    "MAX_SCREEN_OUTPUT_LABELS",
    "MAX_SCREEN_PREDICATES",
    "PREDICATE_FIELD_REGISTRY",
    "china_trading_as_of",
    "PredicateFieldRegistration",
    "ScreenPredicateV1",
    "ScreenSortV1",
    "ScreenSpecCompileError",
    "ScreenSpecV1",
    "compile_screen_spec",
    "normalize_screen_output_labels",
    "predicate_source",
    "project_template_screen_fields",
    "validate_screen_spec",
]
