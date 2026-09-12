# -*- coding: utf-8 -*-
"""fin-data 调用前参数契约预检：catalog required + 至少其一规则。

供 fin_data_query 与直连上游工具共用。预检自身异常必须退化为不拦。
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .fin_data_catalog import endpoint_key_parameters
from .fin_data_openapi import endpoint_query_parameters, load_openapi_spec

PARAM_CONTRACT_ERROR = "fin_data_param_contract"

# 数据驱动「至少其一」规则：openapi 无法表达 required 的端点。后续加条目只改此表。
PARAM_CONTRACT_ANY_OF_RULES: dict[str, tuple[str, ...]] = {
    "/api/v1/tushare/rate/us-tycr": ("date", "start_date", "end_date"),
    "/api/v1/tushare/hk/ggt/top10": ("ts_code", "trade_date"),
    "/api/v1/realtime/quotes": ("symbols", "codes"),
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
        return "本端点用 ind（申万代码，如 801080.SI）或 keyword（行业关键词，如 半导体）"
    return None


def _validate_param_value(
    name: str, value: Any, info: Mapping[str, Any]
) -> str | None:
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
        return f"参数 {name} 长度 {len(text)} 超出上限 {max_length}"
    if min_length is not None and len(text) < min_length:
        return f"参数 {name} 长度 {len(text)} 低于下限 {min_length}"
    pattern = info.get("pattern")
    if pattern and isinstance(value, str):
        try:
            if not re.fullmatch(pattern, value):
                return f"参数 {name} 取值 {value!r} 不符合格式 {pattern}"
        except re.error:
            pass
    enum = info.get("enum")
    if enum is not None:
        allowed = {str(item) for item in enum}
        if str(value) not in allowed and value not in list(enum):
            return f"参数 {name} 取值 {value!r} 不在允许范围 {list(enum)} 内"
    return None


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


def _param_contract_error_inner(
    path: str, params: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """本地参数契约校验（三级），无声明时返回 None（放行）。

    一级：未知参数名（覆盖「传错参数名」类 badcase）。
    二级：取值越界 / 格式 / 枚举（maximum/minimum/pattern/maxLength/enum）。
    三级：openapi 表达不了的业务规则（至少一个 / 二选一）。
    最后兜底原有 required-only 校验。
    声明源优先复用 catalog key_parameters；bounds 等来自 fin-data openapi.json
    （TTL 缓存，失败回退 required-only，绝不阻断合法调用）。
    """
    present = _present_params(params)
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
        return None
    supported = openapi_names if openapi_names else catalog_names

    given = set(present)

    # 一级：未知参数名
    unknown = sorted(name for name in given if name not in supported)
    if unknown:
        labels = "/".join(sorted(supported))
        hints: list[str] = []
        for name in unknown:
            hint = _param_alias_hint(name, supported)
            if hint:
                hints.append(hint)
        hint = (
            " ".join(hints)
            if hints
            else "请对照支持的参数名修正，不要原样重试"
        )
        return _contract_payload(
            message=f"端点 {path} 不支持参数 {', '.join(unknown)}；支持的参数：{labels}",
            hint=f"{hint} 请修正参数，不要原样重试。",
            suggested=sorted(supported),
        )

    # 二级：取值越界 / 格式 / 枚举（仅 openapi 有这些约束）
    if openapi_params is not None:
        for name in sorted(given):
            info = openapi_params.get(name)
            if not info:
                continue
            value_error = _validate_param_value(name, present[name], info)
            if value_error:
                return _contract_payload(
                    message=value_error,
                    hint="请按边界修正参数取值，不要原样重试。",
                )

    # 三级：业务规则（至少一个 / 二选一）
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
                hint=hint,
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
    hint_prefix = " ".join(aliases)
    hint = (
        f"{hint_prefix} 请修正参数，不要原样重试。"
        if hint_prefix
        else "请修正参数，不要原样重试。"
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

    预检自身异常退化为不拦，避免把能跑的调用搞挂。
    """
    try:
        return _param_contract_error_inner(path, params)
    except Exception:  # noqa: BLE001 - 预检失败必须放行
        return None
