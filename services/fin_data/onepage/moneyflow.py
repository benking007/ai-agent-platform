"""OnePage 个股资金流：东财 aspd 主源 + Tushare 降级。

主源 ``/api/v1/aspd/moneyflow/daily120`` 走东财 push2his，住宅 IP 常 503。
备用源 Tushare ``moneyflow``（日级，金额单位万元）映射为与 aspd 相同的
``main_net / super_net / large_net / mid_net / small_net``（单位元）。

约定：
- 5s 总超时；主源失败立刻切备用，不跟 aspd 内部 2/4/8s 重试耗完 20s
- 进程内短缓存 120s
- 全部失败返回空 records + ``available=False``，不编造 0
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import httpx

log = logging.getLogger("fin-data.onepage.moneyflow")

INTERNAL_BASE_URL = os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")
TIMEOUT_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_MONEYFLOW_TIMEOUT", "5"))
CACHE_TTL_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_MONEYFLOW_CACHE_TTL", "120"))
# Tushare moneyflow 金额是万元；aspd / 页面按元展示。
TUSHARE_YUAN_PER_WAN = 10_000.0

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()


def _empty(*, code: str, error: str | None = None, note: str | None = None) -> dict[str, Any]:
    return {
        "code": code,
        "unit": "元",
        "records": [],
        "available": False,
        "source": None,
        "error": error,
        "note": note or "资金流数据缺失",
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
    if "T" in text:
        return text[:10]
    if len(text) >= 10 and text[4] == "-":
        return text[:10]
    return text


def records_from_aspd(payload: Any) -> list[dict[str, Any]]:
    """Keep aspd records that already use 元."""
    if not isinstance(payload, Mapping):
        return []
    rows = payload.get("records") or payload.get("items") or payload.get("data") or []
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        main_net = _as_float(row.get("main_net") or row.get("mainNet"))
        if main_net is None:
            continue
        out.append(
            {
                "time": _normalise_date(row.get("time") or row.get("trade_date")) or str(row.get("time") or ""),
                "main_net": main_net,
                "small_net": _as_float(row.get("small_net")) or 0.0,
                "mid_net": _as_float(row.get("mid_net")) or 0.0,
                "large_net": _as_float(row.get("large_net")) or 0.0,
                "super_net": _as_float(row.get("super_net")) or 0.0,
            }
        )
    out.sort(key=lambda item: item.get("time") or "")
    return out


def records_from_tushare(rows: Any) -> list[dict[str, Any]]:
    """Map Tushare moneyflow (万元) to the aspd record shape (元).

    主力净流入 = 大单净 + 超大单净。小/中/大/超大单各自买卖差额×10000。
    """
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        small = ((_as_float(row.get("buy_sm_amount")) or 0.0) - (_as_float(row.get("sell_sm_amount")) or 0.0))
        mid = ((_as_float(row.get("buy_md_amount")) or 0.0) - (_as_float(row.get("sell_md_amount")) or 0.0))
        large = ((_as_float(row.get("buy_lg_amount")) or 0.0) - (_as_float(row.get("sell_lg_amount")) or 0.0))
        super_net = ((_as_float(row.get("buy_elg_amount")) or 0.0) - (_as_float(row.get("sell_elg_amount")) or 0.0))
        # 缺分档时回退净流入额（仍是万元）。
        if all(value == 0.0 for value in (small, mid, large, super_net)):
            net = _as_float(row.get("net_mf_amount") or row.get("net_amount"))
            if net is None:
                continue
            large = net
            super_net = 0.0
        out.append(
            {
                "time": _normalise_date(row.get("trade_date") or row.get("time")) or "",
                "main_net": (large + super_net) * TUSHARE_YUAN_PER_WAN,
                "small_net": small * TUSHARE_YUAN_PER_WAN,
                "mid_net": mid * TUSHARE_YUAN_PER_WAN,
                "large_net": large * TUSHARE_YUAN_PER_WAN,
                "super_net": super_net * TUSHARE_YUAN_PER_WAN,
            }
        )
    out.sort(key=lambda item: item.get("time") or "")
    return out


def _payload(code: str, records: list[dict[str, Any]], *, source: str) -> dict[str, Any]:
    return {
        "code": code,
        "unit": "元",
        "records": records,
        "available": bool(records),
        "source": source,
        "error": None,
        "note": None if records else "资金流数据缺失",
    }


def _tushare_rows(ts_code: str) -> list[dict[str, Any]]:
    from routes.tushare.routes_util import call, df_to_records

    end = datetime.now().date()
    start = end - timedelta(days=180)
    df = call(
        "moneyflow",
        ts_code=ts_code,
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
    )
    return df_to_records(df)


async def _fetch_aspd(code: str, timeout: float) -> tuple[list[dict[str, Any]], str | None]:
    try:
        async with httpx.AsyncClient(
            base_url=INTERNAL_BASE_URL,
            timeout=httpx.Timeout(timeout, connect=2.0),
        ) as client:
            response = await client.get("/api/v1/aspd/moneyflow/daily120", params={"code": code})
            if response.status_code >= 400:
                return [], f"HTTP {response.status_code}"
            return records_from_aspd(response.json()), None
    except Exception as exc:  # noqa: BLE001 - 主源失败必须降级
        return [], str(exc)[:200]


def peek_cache(code: str) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        hit = _CACHE.get(code)
        if hit is None or hit[0] <= time.monotonic():
            return None
        return dict(hit[1])


def _store_cache(code: str, payload: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _CACHE[code] = (time.monotonic() + CACHE_TTL_SECONDS, dict(payload))


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


async def fetch_moneyflow(
    code: str,
    *,
    ts_code: str | None = None,
    timeout: float | None = None,
    use_cache: bool = True,
    aspd_fetch=None,
    tushare_fetch=None,
) -> dict[str, Any]:
    """主源 aspd → 备用 Tushare moneyflow → 数据缺失。"""
    wait = TIMEOUT_SECONDS if timeout is None else timeout
    if use_cache:
        cached = peek_cache(code)
        if cached is not None:
            cached["cache"] = {"hit": True}
            return cached

    aspd_loader = aspd_fetch or (lambda: _fetch_aspd(code, wait))
    records, aspd_error = await aspd_loader()
    if records:
        payload = _payload(code, records, source="aspd/moneyflow/daily120")
        if use_cache:
            _store_cache(code, payload)
        payload["cache"] = {"hit": False}
        return payload

    ts_code = ts_code or (f"{code}.SH" if code.startswith("6") else f"{code}.SZ")
    tushare_loader = tushare_fetch or (lambda: _tushare_rows(ts_code))
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(tushare_loader), timeout=wait)
        records = records_from_tushare(rows)
    except Exception as exc:  # noqa: BLE001 - 备用源失败标缺失
        log.warning("onepage moneyflow tushare fallback failed code=%s error=%s", code, exc)
        payload = _empty(
            code=code,
            error=str(exc)[:200],
            note="资金流数据缺失（东财 503 且 Tushare 备用源失败）",
        )
        payload["aspd_error"] = aspd_error
        return payload

    if records:
        payload = _payload(code, records, source="tushare/moneyflow")
        payload["aspd_error"] = aspd_error
        if use_cache:
            _store_cache(code, payload)
        payload["cache"] = {"hit": False}
        return payload

    payload = _empty(
        code=code,
        error=aspd_error or "empty_response",
        note="资金流数据缺失",
    )
    payload["aspd_error"] = aspd_error
    return payload


__all__ = [
    "CACHE_TTL_SECONDS",
    "TIMEOUT_SECONDS",
    "clear_cache",
    "fetch_moneyflow",
    "peek_cache",
    "records_from_aspd",
    "records_from_tushare",
]
