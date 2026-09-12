"""4xx 结构化错误契约：取值类业务错误 + Pydantic 校验错误。

只补信息，不改状态码、不删除旧字段。合法取值可枚举时提供 supported；
最相近候选无把握则 did_you_mean 留空，不得乱猜。校验错误保留原始
``detail`` 数组，只新增 error / message / fields / hint。
"""

from __future__ import annotations

import difflib
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

log = logging.getLogger("fin-data.error-contract")

# 高于默认 0.6，避免 gold_real_rate / volume_surge 这类「看起来像」的乱猜。
_CLOSE_CUTOFF = 0.72
_CLOSE_N = 2

_LOC_POSITION_WORDS = frozenset(
    {"query", "path", "header", "cookie", "body", "form", "file"}
)
_PYDANTIC_TYPE_TO_CODE = {
    "missing": "missing_param",
    "less_than_equal": "value_out_of_range",
    "greater_than_equal": "value_out_of_range",
    "less_than": "value_out_of_range",
    "greater_than": "value_out_of_range",
    "int_parsing": "invalid_format",
    "float_parsing": "invalid_format",
    "date_parsing": "invalid_format",
    "bool_parsing": "invalid_format",
    "literal_error": "bad_enum",
    "enum": "bad_enum",
    "too_long": "value_out_of_range",
    "too_short": "value_out_of_range",
    "string_too_long": "value_out_of_range",
    "string_too_short": "value_out_of_range",
}

__all__ = [
    "closest_supported",
    "install_validation_error_handler",
    "request_validation_error_handler",
    "validation_error_body",
    "value_error_body",
    "value_error_response",
]


def closest_supported(
    got: str | None,
    supported: Sequence[str] | None,
    *,
    n: int = _CLOSE_N,
    cutoff: float = _CLOSE_CUTOFF,
) -> list[str]:
    """返回最相近的 1-2 个合法值；无把握时返回空列表。"""
    if not got or not supported:
        return []
    wanted = got.strip()
    if not wanted:
        return []
    choices = [item for item in supported if isinstance(item, str) and item]
    if not choices:
        return []
    folded = {item.casefold(): item for item in choices}
    matches = difflib.get_close_matches(wanted, choices, n=n, cutoff=cutoff)
    if matches:
        return matches
    folded_matches = difflib.get_close_matches(
        wanted.casefold(), list(folded), n=n, cutoff=cutoff
    )
    return [folded[item] for item in folded_matches]


def value_error_body(
    error: str,
    message: str,
    *,
    supported: Sequence[str] | None = None,
    got: str | None = None,
    hint: str | None = None,
    did_you_mean: Sequence[str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构造取值类错误体：保留 extra 里的旧字段，只新增契约字段。"""
    body: dict[str, Any] = {"error": error}
    if extra:
        for key, value in extra.items():
            if key == "error":
                continue
            body[key] = value
    body.setdefault("message", message)
    if supported is not None:
        body["supported"] = list(supported)
    if did_you_mean is None:
        did_you_mean = closest_supported(got, supported)
    body["did_you_mean"] = list(did_you_mean)
    if hint:
        body["hint"] = hint
    log.info(
        "value_error error=%s got=%s did_you_mean=%s",
        error,
        got,
        body.get("did_you_mean"),
    )
    return body


def value_error_response(
    error: str,
    message: str,
    *,
    status_code: int = 400,
    supported: Sequence[str] | None = None,
    got: str | None = None,
    hint: str | None = None,
    did_you_mean: Sequence[str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=value_error_body(
            error,
            message,
            supported=supported,
            got=got,
            hint=hint,
            did_you_mean=did_you_mean,
            extra=extra,
        ),
    )


def _normalize_pydantic_type(raw: object) -> str:
    text = str(raw or "").strip()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return text


def _param_name_from_loc(loc: object) -> str:
    if not isinstance(loc, (list, tuple)):
        return ""
    for part in loc:
        if isinstance(part, int):
            continue
        text = str(part).strip()
        if not text or text.casefold() in _LOC_POSITION_WORDS:
            continue
        return text
    return ""


def _pydantic_fields(items: Sequence[Mapping[str, Any]]) -> list[str]:
    fields: list[str] = []
    seen: set[str] = set()
    for item in items:
        name = _param_name_from_loc(item.get("loc"))
        if name and name not in seen:
            seen.add(name)
            fields.append(name)
    return fields


def _pydantic_ctx(item: Mapping[str, Any]) -> Mapping[str, Any]:
    ctx = item.get("ctx")
    return ctx if isinstance(ctx, Mapping) else {}


def _hint_from_pydantic_item(field: str, item: Mapping[str, Any]) -> str:
    """人话下一步。数值只从 ctx 读，没有就不编造。"""
    ptype = _normalize_pydantic_type(item.get("type"))
    ctx = _pydantic_ctx(item)
    name = field.strip()
    if ptype == "missing":
        return f"{name} 为必填" if name else "该参数为必填"
    if ptype == "less_than_equal" and "le" in ctx:
        return f"{name} 上限 {ctx['le']}" if name else f"上限 {ctx['le']}"
    if ptype == "greater_than_equal" and "ge" in ctx:
        return f"{name} 下限 {ctx['ge']}" if name else f"下限 {ctx['ge']}"
    if ptype == "less_than" and "lt" in ctx:
        return f"{name} 须小于 {ctx['lt']}" if name else f"须小于 {ctx['lt']}"
    if ptype == "greater_than" and "gt" in ctx:
        return f"{name} 须大于 {ctx['gt']}" if name else f"须大于 {ctx['gt']}"
    if ptype == "int_parsing":
        return "值需为整数"
    if ptype == "float_parsing":
        return "值需为数字"
    if ptype == "date_parsing":
        return "值需为合法日期"
    if ptype == "bool_parsing":
        return "值需为布尔值"
    if ptype in {"literal_error", "enum"}:
        expected = ctx.get("expected")
        if expected not in (None, ""):
            return f"{name} 取值须为 {expected}" if name else f"取值须为 {expected}"
        return f"{name} 取值不在允许范围内" if name else "取值不在允许范围内"
    if ptype in {"too_long", "string_too_long"} and "max_length" in ctx:
        limit = ctx["max_length"]
        return f"{name} 长度上限 {limit}" if name else f"长度上限 {limit}"
    if ptype in {"too_short", "string_too_short"} and "min_length" in ctx:
        limit = ctx["min_length"]
        return f"{name} 长度下限 {limit}" if name else f"长度下限 {limit}"
    if name:
        return f"请修正参数 {name} 后重试"
    return "请按接口约束修正参数后重试"


def _message_from_pydantic_item(
    error_code: str, field: str, item: Mapping[str, Any]
) -> str:
    ctx = _pydantic_ctx(item)
    raw_msg = str(item.get("msg") or "").strip()
    name = field or "参数"
    if error_code == "missing_param":
        return f"缺参：{name} 为必填"
    if error_code == "value_out_of_range":
        if "le" in ctx:
            return f"取值越界：{name} 超过上限 {ctx['le']}"
        if "ge" in ctx:
            return f"取值越界：{name} 低于下限 {ctx['ge']}"
        if "lt" in ctx:
            return f"取值越界：{name} 须小于 {ctx['lt']}"
        if "gt" in ctx:
            return f"取值越界：{name} 须大于 {ctx['gt']}"
        if "max_length" in ctx:
            return f"取值越界：{name} 长度超过上限 {ctx['max_length']}"
        if "min_length" in ctx:
            return f"取值越界：{name} 长度低于下限 {ctx['min_length']}"
        extra = f"（{raw_msg}）" if raw_msg else ""
        return f"取值越界：{name} 超出允许范围{extra}"
    if error_code == "invalid_format":
        kind = {
            "int_parsing": "整数",
            "float_parsing": "数字",
            "date_parsing": "日期",
            "bool_parsing": "布尔值",
        }.get(_normalize_pydantic_type(item.get("type")), "合法格式")
        return f"格式非法：{name} 值需为{kind}"
    if error_code == "bad_enum":
        expected = ctx.get("expected")
        if expected not in (None, ""):
            return f"枚举非法：{name} 取值须为 {expected}"
        return f"枚举非法：{name} 取值不在允许范围内"
    if raw_msg:
        return f"业务规则：{name} {raw_msg}"
    return f"业务规则：{name} 不符合接口约束"


def validation_error_body(errors: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """把 Pydantic 校验数组映射为统一契约，原样保留 ``detail`` 数组。"""
    items = [item for item in errors if isinstance(item, Mapping)]
    detail = list(errors)
    if not items:
        return {
            "detail": detail,
            "error": "invalid_param",
            "message": "业务规则：参数 不符合接口约束",
            "fields": [],
            "hint": "请按接口约束修正参数后重试",
        }
    fields = _pydantic_fields(items)
    primary = items[0]
    error = _PYDANTIC_TYPE_TO_CODE.get(
        _normalize_pydantic_type(primary.get("type")), "invalid_param"
    )
    field = fields[0] if fields else ""
    return {
        "detail": detail,
        "error": error,
        "message": _message_from_pydantic_item(error, field, primary),
        "fields": fields,
        "hint": _hint_from_pydantic_item(field, primary),
    }


async def request_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """422 校验错误：新增 error/message/fields/hint，不改 detail 数组形状。"""
    errors = jsonable_encoder(exc.errors())
    body = validation_error_body(errors)
    log.info(
        "validation_error error=%s fields=%s path=%s",
        body.get("error"),
        body.get("fields"),
        request.url.path,
    )
    return JSONResponse(status_code=422, content=body)


def install_validation_error_handler(app: FastAPI) -> None:
    """按既有 ``app.add_exception_handler(...)`` 模式挂载校验错误契约。"""
    app.add_exception_handler(RequestValidationError, request_validation_error_handler)
