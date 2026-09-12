"""取值类 4xx 的结构化错误契约。

只补信息，不改状态码、不删除旧字段。合法取值可枚举时提供 supported；
最相近候选无把握则 did_you_mean 留空，不得乱猜。
"""

from __future__ import annotations

import difflib
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi.responses import JSONResponse

log = logging.getLogger("fin-data.error-contract")

# 高于默认 0.6，避免 gold_real_rate / volume_surge 这类「看起来像」的乱猜。
_CLOSE_CUTOFF = 0.72
_CLOSE_N = 2

__all__ = [
    "closest_supported",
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
