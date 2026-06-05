"""ASPD routes 子模块共享的小工具。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi.responses import JSONResponse

log = logging.getLogger("fin-data.aspd")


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


def validate_code(code: str) -> str | None:
    """A 股代码 6 位数字校验。返回 strip 后的 code 或 None。"""
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return None
    return code


def bad_code_response() -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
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
            return 0.0 if s in ("-", "") else float(s)

        out.append({
            "time": parts[0],
            "main_net": _f(parts[1]),
            "small_net": _f(parts[2]),
            "mid_net": _f(parts[3]),
            "large_net": _f(parts[4]),
            "super_net": _f(parts[5]),
        })
    return out
