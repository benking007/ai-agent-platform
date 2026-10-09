"""ASPD routes 子模块共享的小工具。"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

from fastapi.responses import JSONResponse

from app.error_contract import value_error_response

log = logging.getLogger("fin-data.aspd")

ASPD_CODE_PARAMS = ("code", "symbol")
ASPD_CODE_HINT = (
    "传 6 位 A 股代码，参数名 code 或 symbol；格式 000001 / sh000001 / 000001.SZ"
)
ASPD_CODES_PARAMS = ("codes", "symbols", "ts_code")
ASPD_CODES_HINT = (
    "codes / symbols / ts_code 三选一，逗号分隔 1-50 只；"
    "格式 000001 / sh000001 / 000001.SZ"
)


_DATA_NOT_FOUND_MARKERS = ("该股不存在", "请求分类无内容", "tencent quote returned empty")
_INFRA_FAILURE_MARKERS = ("TCP failed", "fallback failed", "HTTP ")


def is_data_not_found_error(detail: str) -> bool:
    """空行情/该股不存在是数据缺失，不是上游不可用。

    TCP/HTTP 失败后再落到空行情时，原文里会带 fallback failed，仍算基础设施失败。
    """
    text = str(detail or "")
    if any(marker in text for marker in _INFRA_FAILURE_MARKERS):
        return False
    return any(marker in text for marker in _DATA_NOT_FOUND_MARKERS)


def data_not_found_or_unavailable(detail: str, *, source: str) -> JSONResponse:
    """该股不存在 / 腾讯空行情 → 404 data_not_found；其余上游故障保持 503。"""
    if is_data_not_found_error(detail):
        return value_error_response(
            "data_not_found",
            detail,
            status_code=404,
            extra={"source": source, "fail_code": "data_not_found"},
        )
    return service_unavailable(detail, source=source)


def service_unavailable(detail: str, *, source: str, url: str | None = None) -> JSONResponse:
    """503 with structured error。用于上游失败（东财/同花顺/cninfo/通达信），
    让 caller 能区分 "我们坏了" vs "上游坏了"。"""
    body: dict[str, Any] = {
        "error": "upstream_unavailable",
        "source": source,
        "detail": detail,
    }
    if url is not None:
        body["upstream_url"] = url
    return JSONResponse(status_code=503, content=body)


def normalize_code(code: str | None) -> str | None:
    """把常见 A 股代码写法归一成 6 位裸码。"""
    if not isinstance(code, str):
        return None
    code = (code or "").strip()
    if not code:
        return None

    lower = code.lower()
    if lower.startswith(("gssz", "gssh", "gsbj")):
        digits = re.sub(r"\D", "", code)
        return digits[-6:] if len(digits) >= 6 else None

    m = re.fullmatch(r"[01]\.(\d{6})", code)
    if m:
        return m.group(1)

    m = re.fullmatch(r"(\d{6})\.(sh|sz|bj)", lower)
    if m:
        return m.group(1)

    if lower.startswith(("sh", "sz", "bj")):
        code = code[2:]

    if not (code.isdigit() and len(code) == 6):
        return None
    return code


def validate_code(code: str | None) -> str | None:
    """A 股代码校验。返回归一后的 6 位 code 或 None。"""
    return normalize_code(code)


def first_valid_code(*values: str | None) -> str | None:
    """从多个候选参数中取第一个合法 A 股代码。"""
    for value in values:
        code = normalize_code(value)
        if code:
            return code
    return None


def split_codes(raw: str | None) -> tuple[list[str], list[str]]:
    """解析逗号分隔代码列表，返回 (valid_codes, invalid_inputs)。"""
    if not isinstance(raw, str):
        return [], []
    parts = [p.strip() for p in (raw or "").split(",") if p.strip()]
    codes: list[str] = []
    bad: list[str] = []
    for part in parts:
        code = normalize_code(part)
        if code:
            codes.append(code)
        else:
            bad.append(part)
    return codes, bad


def bad_code_response(
    detail: str = "code 必须是 6 位数字",
    *,
    params: Sequence[str] = ASPD_CODE_PARAMS,
) -> JSONResponse:
    hint = (
        ASPD_CODE_HINT
        if tuple(params) == ASPD_CODE_PARAMS
        else f"{' / '.join(params)} 中传入 6 位 A 股代码；格式 000001 / sh000001 / 000001.SZ"
    )
    return value_error_response(
        "bad_code",
        detail,
        supported=list(params),
        hint=hint,
        extra={"detail": detail},
    )


def bad_codes_response(
    detail: str = "codes 为空",
    *,
    error: str = "bad_codes",
    params: Sequence[str] = ASPD_CODES_PARAMS,
) -> JSONResponse:
    return value_error_response(
        error,
        detail,
        supported=list(params),
        hint=ASPD_CODES_HINT,
        extra={"detail": detail},
    )


def secid_for(code: str) -> str:
    """code → 东财 secid。6 开头是沪市(1.)，其它（0/3）是深市(0.)。"""
    return f"1.{code}" if code.startswith("6") else f"0.{code}"


def parse_fflow_klines(klines: list[str]) -> list[dict[str, Any]]:
    """push2/push2his fflow 共享格式：CSV 行，前 6 列固定。"""
    out: list[dict[str, Any]] = []
    for line in klines or []:
        parts = line.split(",")
        if len(parts) < 6:
            continue

        def _f(s: str) -> float:
            try:
                return 0.0 if s in ("-", "") else float(s)
            except (TypeError, ValueError):
                return 0.0

        out.append({
            "time": parts[0],
            "main_net": _f(parts[1]),
            "small_net": _f(parts[2]),
            "mid_net": _f(parts[3]),
            "large_net": _f(parts[4]),
            "super_net": _f(parts[5]),
        })
    return out
