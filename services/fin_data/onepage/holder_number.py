"""OnePage 股东户数：Tushare ``stk_holdernumber``。

优先走 ``GET /api/v1/tushare/fina/holdernumber``；本模块在 OnePage 进程内
直连 Tushare 客户端池，作为 HTTP 不可用时的兜底，不另开环回。

无权限 / 超时 / 空表时保持 ``available=False``，不编造户数。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Mapping
from typing import Any

log = logging.getLogger("fin-data.onepage.holder_number")

TIMEOUT_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_HOLDER_TIMEOUT", "5"))
CACHE_TTL_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_HOLDER_CACHE_TTL", "300"))

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()


def _empty(*, error: str | None = None, note: str | None = None) -> dict[str, Any]:
    return {
        "available": False,
        "value": None,
        "end_date": None,
        "ann_date": None,
        "status": "unavailable",
        "source": "tushare/stk_holdernumber",
        "error": error,
        "note": note or "股东户数数据缺失",
    }


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _normalise_date(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if len(text) >= 10 and text[4] == "-":
        return text[:10]
    return text


def latest_from_rows(rows: Any) -> dict[str, Any]:
    """Pick the newest ``stk_holdernumber`` row. Missing stays missing."""
    items = [row for row in (rows or []) if isinstance(row, Mapping)]
    if not items:
        return _empty(error="empty_response", note="Tushare stk_holdernumber 无记录")
    with_value = [
        row for row in items
        if _as_float(row.get("holder_num") or row.get("holder_number")) is not None
    ]
    if not with_value:
        return _empty(error="empty_field", note="Tushare stk_holdernumber 无 holder_num")
    latest = max(
        with_value,
        key=lambda row: str(row.get("end_date") or row.get("ann_date") or ""),
    )
    value = _as_float(latest.get("holder_num") or latest.get("holder_number"))
    return {
        "available": True,
        "value": value,
        "end_date": _normalise_date(latest.get("end_date")),
        "ann_date": _normalise_date(latest.get("ann_date")),
        "status": "loaded",
        "source": "tushare/stk_holdernumber",
        "error": None,
        "note": "tushare stk_holdernumber；报告期股东户数，非日频",
    }


def _tushare_rows(ts_code: str) -> list[dict[str, Any]]:
    from routes.tushare.routes_util import call, df_to_records

    df = call("stk_holdernumber", ts_code=ts_code, limit=16)
    return df_to_records(df)


def peek_cache(ts_code: str) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        hit = _CACHE.get(ts_code)
        if hit is None or hit[0] <= time.monotonic():
            return None
        return dict(hit[1])


def _store_cache(ts_code: str, payload: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _CACHE[ts_code] = (time.monotonic() + CACHE_TTL_SECONDS, dict(payload))


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


async def fetch_holder_number(
    ts_code: str,
    *,
    timeout: float | None = None,
    use_cache: bool = True,
    tushare_fetch=None,
) -> dict[str, Any]:
    """Latest shareholder-count snapshot. Failures stay ``available=False``."""
    wait = TIMEOUT_SECONDS if timeout is None else timeout
    if use_cache:
        cached = peek_cache(ts_code)
        if cached is not None:
            cached["cache"] = {"hit": True}
            return cached

    loader = tushare_fetch or (lambda: _tushare_rows(ts_code))
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(loader), timeout=wait)
        payload = latest_from_rows(rows)
    except Exception as exc:  # noqa: BLE001 - 页面侧必须降级
        log.warning("onepage holder_number failed ts_code=%s error=%s", ts_code, exc)
        payload = _empty(error=type(exc).__name__, note="股东户数数据缺失")

    if use_cache and payload.get("error") not in {"timeout", "TimeoutError"}:
        _store_cache(ts_code, payload)
    payload["cache"] = {"hit": False}
    return payload


__all__ = [
    "CACHE_TTL_SECONDS",
    "TIMEOUT_SECONDS",
    "clear_cache",
    "fetch_holder_number",
    "latest_from_rows",
    "peek_cache",
]
