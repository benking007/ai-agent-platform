# -*- coding: utf-8 -*-
"""fin-data 调用前参数契约预检：能兼容就兼容。

未知 / 多传参数放行，由调用方追加友好提示。只拦截冲突式传参：
缺必填、「至少其一」未满足、取值越界或格式非法。
预检自身异常必须退化为不拦。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, MutableMapping
from typing import Any

from .fin_data_catalog import endpoint_key_parameters
from .fin_data_openapi import endpoint_query_parameters, load_openapi_spec

PARAM_CONTRACT_ERROR = "fin_data_param_contract"

# 数据驱动「至少其一」规则：openapi 无法表达 required 的端点。后续加条目只改此表。
PARAM_CONTRACT_ANY_OF_RULES: dict[str, tuple[str, ...]] = {
    "/api/v1/tushare/rate/us-tycr": ("date", "start_date", "end_date"),
    "/api/v1/tushare/hk/ggt/top10": ("ts_code", "trade_date"),
    "/api/v1/realtime/quotes": ("symbols", "codes"),
    "/api/v1/tushare/factor/value": ("ts_code", "factor_name"),
}

# 既有业务规则（保持 fin_data_query 原行为）。any_of 与上表合并，one_of 单独保留。
_PARAM_CONTRACT_ONE_OF_RULES: dict[str, tuple[str, ...]] = {
    "/api/v1/composite/industry-valuation": ("ind", "keyword"),
}
_PARAM_CONTRACT_LEGACY_ANY_OF: dict[str, tuple[str, ...]] = {
    "/api/v1/tushare/stock/daily-basic": (
        "ts_code",
        "trade_date",
        "start_date",
        "end_date",
    ),
}

_DATE_LIKE = frozenset({"date", "start_date", "end_date", "trade_date"})
_DATE_YMD = re.compile(r"^\d{8}$")

# 与 fin-data `app/param_compat.py` 同语义分类：只归一明显等价形式。
_ENUM_PARAM_NAMES = frozenset(
    {
        "direction",
        "exchange",
        "factor",
        "factors",
        "level",
        "market",
        "market_type",
        "period",
        "preset",
        "source",
        "sources",
        "strategy",
        "strategies",
        "type",
        "types",
    }
)
_CODE_PARAM_NAMES = frozenset(
    {
        "code",
        "codes",
        "hk_code",
        "info_code",
        "infocode",
        "symbol",
        "symbols",
        "ts_code",
        "tscode",
    }
)
_DATE_PARAM_NAMES = frozenset(
    {
        "date",
        "end_date",
        "start_date",
        "trade_date",
    }
)
_CODE_SUFFIX_RE = re.compile(
    r"^(?P<body>.+)(?P<dot>\.)(?P<sfx>SH|SZ|BJ|HK)$",
    re.IGNORECASE,
)
_DATE_EQ_RE = re.compile(r"^(\d{4})[-/](\d{2})[-/](\d{2})$")
_COMPACT_RE = re.compile(r"[^a-z0-9]")
_MULTI_US_RE = re.compile(r"_+")


def _compact_name(name: str) -> str:
    return _COMPACT_RE.sub("", name.lower())


def classify_param(name: str) -> str:
    """按参数名语义分类：enum / code / date / other。"""
    key = name.lower()
    compact = _compact_name(name)
    if key in _DATE_PARAM_NAMES or compact in _DATE_PARAM_NAMES:
        return "date"
    if key in _CODE_PARAM_NAMES or compact in _CODE_PARAM_NAMES:
        return "code"
    if key in _ENUM_PARAM_NAMES or compact in _ENUM_PARAM_NAMES:
        return "enum"
    return "other"


def normalize_enum_value(value: str) -> str:
    """名称型枚举：去空白、全角→半角、连字符/空格→下划线、小写。"""
    text = unicodedata.normalize("NFKC", value.strip())
    text = text.replace("-", "_").replace(" ", "_")
    text = _MULTI_US_RE.sub("_", text)
    return text.lower()


def normalize_code_value(value: str) -> str:
    """代码类：不得整体小写；仅把 .sh/.sz/.bj/.hk 后缀统一为大写。"""
    if "," not in value:
        return _normalize_one_code(value)
    return ",".join(_normalize_one_code(part) for part in value.split(","))


def _normalize_one_code(raw: str) -> str:
    text = raw.strip()
    if not text:
        return raw if raw == "" else text
    match = _CODE_SUFFIX_RE.match(text)
    if match:
        return f"{match.group('body')}.{match.group('sfx').upper()}"
    return text


def normalize_date_value(value: str) -> str:
    """只归一明显等价日期：去空白后 YYYY-MM-DD / YYYY/MM/DD → YYYYMMDD。"""
    stripped = value.strip()
    match = _DATE_EQ_RE.fullmatch(stripped)
    if match:
        return f"{match.group(1)}{match.group(2)}{match.group(3)}"
    return value


def normalize_param_value(name: str, value: Any) -> Any:
    if not isinstance(value, str):
        return value
    kind = classify_param(name)
    if kind == "enum":
        return normalize_enum_value(value)
    if kind == "code":
        return normalize_code_value(value)
    if kind == "date":
        return normalize_date_value(value)
    return value


def apply_param_compat(
    params: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """同语义归一，并回写到可变 mapping。异常由调用方 fail-open。"""
    if not isinstance(params, Mapping):
        return {}
    rewritten = {
        str(key): normalize_param_value(str(key), value)
        for key, value in params.items()
    }
    if isinstance(params, MutableMapping):
        for key, value in rewritten.items():
            params[key] = value
    return rewritten


def _present_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(params, Mapping):
        return {}
    return {
        str(key): value
        for key, value in params.items()
        if value is not None and value != ""
    }


def _business_rules_for(path: str) -> dict[str, Any]:
    rule: dict[str, Any] = {}
    any_of = PARAM_CONTRACT_ANY_OF_RULES.get(path) or _PARAM_CONTRACT_LEGACY_ANY_OF.get(
        path
    )
    if any_of:
        rule["any_of"] = list(any_of)
    one_of = _PARAM_CONTRACT_ONE_OF_RULES.get(path)
    if one_of:
        rule["one_of"] = list(one_of)
    return rule


def _param_alias_hint(given_name: str, supported: set[str]) -> str | None:
    """常见错误参数名 → 指向该端点实际支持参数的可执行提示。"""
    if given_name in {"symbol", "symbols"} and "ts_code" in supported:
        return (
            "该端点（tushare 系）用 ts_code，带市场后缀"
            "（如 600150.SH / 000001.SZ / 00700.HK）"
        )
    if given_name == "ts_code" and "code" in supported:
        return "本端点用 code（纯裸码，如 600519 / 300750）"
    if given_name == "code" and "codes" in supported:
        return "本端点用 codes（复数，逗号分隔）"
    if given_name in {"symbol", "code", "codes"} and "symbols" in supported:
        return "本端点用 symbols（复数，如 sh000001,sz000426）"
    if given_name in {"industry", "industry_name"} and (
        "ind" in supported or "keyword" in supported
    ):
        return (
            "本端点用 ind（申万代码，如 801080.SI）或 keyword（行业关键词，如 半导体）"
        )
    return None


def _alias_hints_for_unknown(given: set[str], supported: set[str]) -> list[str]:
    hints: list[str] = []
    for name in sorted(given):
        if name in supported:
            continue
        hint = _param_alias_hint(name, supported)
        if hint:
            hints.append(hint)
    return hints


def _validate_param_value(name: str, value: Any, info: Mapping[str, Any]) -> str | None:
    """按 openapi 约束校验单个参数取值；越界/格式非法时返回可执行错误文案。"""
    maximum = info.get("maximum")
    minimum = info.get("minimum")
    if maximum is not None or minimum is not None:
        try:
            num = float(str(value))
        except (TypeError, ValueError):
            num = None
        if num is not None:
            if maximum is not None and num > maximum:
                return f"参数 {name}={value} 超出上限 {maximum}（请改到 ≤ {maximum}）"
            if minimum is not None and num < minimum:
                return f"参数 {name}={value} 低于下限 {minimum}（请改到 ≥ {minimum}）"
    max_length = info.get("maxLength")
    min_length = info.get("minLength")
    text = str(value)
    if max_length is not None and len(text) > max_length:
        return f"参数 {name} 长度 {len(text)} 超出上限 {max_length}（请缩短后再查）"
    if min_length is not None and len(text) < min_length:
        return f"参数 {name} 长度 {len(text)} 低于下限 {min_length}（请补全后再查）"
    pattern = info.get("pattern")
    if pattern and isinstance(value, str):
        try:
            if not re.fullmatch(pattern, value):
                if name in _DATE_LIKE:
                    return (
                        f"参数 {name} 取值 {value!r} 不符合日期格式。"
                        "请改成 YYYYMMDD（如 20260911）"
                    )
                return (
                    f"参数 {name} 取值 {value!r} 不符合格式 {pattern}，"
                    "请按该格式改写后再查"
                )
        except re.error:
            pass
    enum = info.get("enum")
    if enum is not None:
        allowed = {str(item) for item in enum}
        if str(value) not in allowed and value not in list(enum):
            return (
                f"参数 {name} 取值 {value!r} 不在允许范围 {list(enum)} 内，"
                "请改成其中之一"
            )
    return None


def _validate_date_like(name: str, value: Any) -> str | None:
    """日期类参数统一要求 YYYYMMDD，并给出下一步改法。"""
    if name not in _DATE_LIKE:
        return None
    text = str(value).strip()
    if _DATE_YMD.fullmatch(text):
        return None
    return f"参数 {name} 取值 {text!r} 不是合法日期。请改成 YYYYMMDD（如 20260911）"


def _business_rule_error(rule: Mapping[str, Any], given: set[str]) -> str | None:
    """校验「至少一个 / 二选一」类业务规则，返回违规文案。"""
    any_of = rule.get("any_of")
    if any_of:
        present = [name for name in any_of if name in given]
        if not present:
            return f"至少提供 {' / '.join(any_of)} 之一"
    one_of = rule.get("one_of")
    if one_of:
        present = [name for name in one_of if name in given]
        if len(present) != 1:
            return f"必须且只能提供 {' / '.join(one_of)} 之一"
    return None


def _any_of_hint(any_of: list[str]) -> str:
    joined = " / ".join(any_of)
    if set(any_of) == {"symbols", "codes"}:
        return (
            f"至少传 {joined} 之一（如 symbols=sh600519 或 codes=600519）。"
            "请修正参数，不要原样重试。"
        )
    if any(name in _DATE_LIKE for name in any_of):
        return (
            f"至少传 {joined} 之一（日期格式 YYYYMMDD，如 20260911）。"
            "请修正参数，不要原样重试。"
        )
    return f"至少传 {joined} 之一。请修正参数，不要原样重试。"


def _join_hint(*parts: str) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip())


def _contract_payload(
    *,
    message: str,
    hint: str,
    missing: list[str] | None = None,
    suggested: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "error": PARAM_CONTRACT_ERROR,
        "status": 400,
        "message": message,
        "hint": hint,
    }
    if missing:
        payload["missing"] = missing
    if suggested:
        payload["suggested"] = suggested
    return payload


def _supported_and_declared(
    path: str,
) -> tuple[set[str], dict[str, dict[str, Any]] | None, list[dict[str, Any]] | None]:
    """返回 (supported_names, openapi_params|None, catalog_declared|None)。"""
    declared = endpoint_key_parameters(path)
    spec = load_openapi_spec()
    openapi_params = endpoint_query_parameters(path, spec)
    catalog_names = {
        str(item.get("name"))
        for item in (declared or [])
        if isinstance(item, Mapping) and item.get("name")
    }
    openapi_names = set(openapi_params) if openapi_params is not None else set()
    if not catalog_names and not openapi_names:
        return set(), openapi_params, declared
    supported = openapi_names if openapi_names else catalog_names
    return supported, openapi_params, declared


def ignored_params(path: str, params: Mapping[str, Any] | None = None) -> list[str]:
    """多传 / 未知参数名列表（按字母序）。无声明或预检异常时返回空列表。"""
    try:
        present = _present_params(params)
        supported, _, _ = _supported_and_declared(path)
        if not supported:
            return []
        return sorted(name for name in present if name not in supported)
    except Exception:  # noqa: BLE001 - 提示失败不得影响调用
        return []


def ignored_params_note(
    path: str, params: Mapping[str, Any] | None = None
) -> str | None:
    """给模型看的忽略提示；没有多余参数时返回 None。"""
    try:
        ignored = ignored_params(path, params)
        if not ignored:
            return None
        supported, _, _ = _supported_and_declared(path)
        if not supported:
            return None
        names = ", ".join(ignored)
        labels = "/".join(sorted(supported))
        return f"注: 参数 {names} 不被该数据接口支持，已忽略；支持的参数: {labels}"
    except Exception:  # noqa: BLE001 - 提示失败不得影响调用
        return None


def _param_contract_error_inner(
    path: str, params: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """本地参数契约校验。无冲突返回 None（放行，含多传未知参数）。

    多传 / 未知参数名不再拦截，由 ignored_params / ignored_params_note 暴露。
    仍拦截：取值越界 / 格式 / 枚举、至少其一 / 二选一、catalog required。
    声明源优先复用 catalog key_parameters；bounds 等来自 fin-data openapi.json
    （TTL 缓存，失败回退 required-only，绝不阻断合法调用）。
    预检前先做同语义归一（并回写可变 params），再按归一后的值校验。
    """
    present = _present_params(apply_param_compat(params))
    supported, openapi_params, declared = _supported_and_declared(path)
    if not supported:
        return None

    given = set(present)

    # 取值越界 / 格式 / 枚举（仅校验该接口声明过的参数）
    if openapi_params is not None:
        for name in sorted(given):
            if name not in supported:
                continue
            info = openapi_params.get(name)
            if info:
                value_error = _validate_param_value(name, present[name], info)
                if value_error:
                    return _contract_payload(
                        message=value_error,
                        hint="请按提示改参数取值后再查，不要原样重试。",
                    )
            date_error = _validate_date_like(name, present[name])
            if date_error:
                return _contract_payload(
                    message=date_error,
                    hint="请把日期改成 YYYYMMDD（如 20260911），不要原样重试。",
                )
    else:
        for name in sorted(given):
            if name not in supported:
                continue
            date_error = _validate_date_like(name, present[name])
            if date_error:
                return _contract_payload(
                    message=date_error,
                    hint="请把日期改成 YYYYMMDD（如 20260911），不要原样重试。",
                )

    alias_hints = _alias_hints_for_unknown(given, supported)

    # 业务规则（至少一个 / 二选一）
    rule = _business_rules_for(path)
    if rule:
        rule_error = _business_rule_error(rule, given)
        if rule_error:
            any_of = [str(item) for item in (rule.get("any_of") or [])]
            one_of = [str(item) for item in (rule.get("one_of") or [])]
            hint = (
                _any_of_hint(any_of)
                if any_of
                else "请按提示补齐或去重参数，不要原样重试。"
            )
            return _contract_payload(
                message=f"端点 {path} {rule_error}",
                hint=_join_hint(*alias_hints, hint),
                missing=any_of or one_of,
                suggested=any_of or one_of,
            )

    # 兜底：required-only（既有行为）
    if not declared:
        return None
    missing = [
        str(item.get("name"))
        for item in declared
        if isinstance(item, Mapping)
        and item.get("required") is True
        and item.get("name")
        and str(item.get("name")) not in given
    ]
    if not missing:
        return None
    labels = []
    for item in declared:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        labels.append(f"{name}(必填)" if item.get("required") is True else name)
    missing_text = "、".join(missing)
    declared_text = "/".join(labels)
    aliases: list[str] = []
    missing_set = set(missing)
    if "ts_code" in missing_set and ("symbol" in given or "code" in given):
        aliases.append(
            "该端点（tushare 系）用 ts_code，带市场后缀"
            "（如 600150.SH / 002155.SZ / 00700.HK / 001302.OF）"
        )
    if "symbols" in missing_set and ("symbol" in given or "codes" in given):
        aliases.append("本端点用 symbols（复数，如 sh000001,sz000426）")
    if "code" in missing_set and "ts_code" in given:
        aliases.append("本端点用 code（纯裸码，如 600519）")
    if "trade_date" in missing_set:
        aliases.append("trade_date 为交易日，格式 YYYYMMDD（如 20260911）")
    aliases.extend(hint for hint in alias_hints if hint not in aliases)
    hint = (
        _join_hint(*aliases, "请补齐必填参数后再查，不要原样重试。")
        if aliases
        else "请补齐必填参数后再查，不要原样重试。"
    )
    return _contract_payload(
        message=f"端点 {path} 缺少必填参数 {missing_text}；端点参数：{declared_text}",
        hint=hint,
        missing=missing,
        suggested=missing,
    )


def param_contract_error(
    path: str, params: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """预检 path + params。拦截时返回原因（含 missing/suggested），否则 None。

    仅多传未知参数时返回 None（放行）；调用方可再用 ignored_params 取被忽略名单。
    预检自身异常退化为不拦，避免把能跑的调用搞挂。
    """
    try:
        return _param_contract_error_inner(path, params)
    except Exception:  # noqa: BLE001 - 预检失败必须放行
        return None
