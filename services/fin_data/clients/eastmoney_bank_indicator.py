"""A-share bank regulatory metrics from Eastmoney F10 main indicators.

Tushare ``fina_indicator`` does not carry 净息差 / 不良率 / 拨备覆盖率 / CET1.
Eastmoney ``ZYZBAjaxNew`` publishes those disclosed figures for ``ORG_TYPE=银行``.
Values are copied as published percentages. Nothing is derived or filled in.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

SOURCE = "eastmoney/ZYZBAjaxNew"
_URL = (
    "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/"
    "ZYZBAjaxNew?type=0&code={em_code}"
)
_CACHE_TTL_S = float(os.getenv("BANK_INDICATOR_CACHE_TTL_S", "21600"))
_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

_FIELDS = {
    "nim": "NET_INTEREST_MARGIN",
    "npl_ratio": "NONPERLOAN",
    "provision_coverage": "BLDKBBL",
    "cet1": "HXYJBCZL",
}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or abs(number) == float("inf"):
        return None
    return number


def em_symbol(code: str) -> str:
    """Bare or suffixed A-share code → Eastmoney ``SH600036`` style symbol."""
    text = str(code or "").strip().upper()
    if text.startswith(("SH", "SZ", "BJ")) and text[2:8].isdigit():
        return text[:8]
    bare = text.split(".", 1)[0]
    if not bare.isdigit():
        return text
    suffix = text.split(".", 1)[1] if "." in text else ""
    if suffix == "SZ" or bare.startswith(("0", "3")):
        venue = "SZ"
    elif suffix == "BJ" or bare.startswith(("4", "8")):
        venue = "BJ"
    else:
        venue = "SH"
    return f"{venue}{bare}"


def parse_bank_indicator(payload: Any) -> list[dict[str, Any]]:
    """Return disclosed bank rows, newest first. Non-bank or null metrics are dropped."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    rows: list[dict[str, Any]] = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        item = {
            "ts_code": raw.get("SECUCODE") or None,
            "name": raw.get("SECURITY_NAME_ABBR") or None,
            "org_type": raw.get("ORG_TYPE") or None,
            "end_date": str(raw.get("REPORT_DATE") or "")[:10] or None,
            "ann_date": str(raw.get("NOTICE_DATE") or "")[:10] or None,
            "report_name": raw.get("REPORT_DATE_NAME") or None,
            "source": SOURCE,
        }
        for key, field in _FIELDS.items():
            item[key] = _num(raw.get(field))
        if any(item[key] is not None for key in _FIELDS):
            rows.append(item)
    return rows


def fetch_bank_indicator(code: str, *, opener=None, now=None) -> list[dict[str, Any]]:
    """Fetch and cache one bank's disclosed four-piece. Empty when the source has none."""
    symbol = em_symbol(code)
    clock = time.time if now is None else now
    cached = _cache.get(symbol)
    if cached and clock() - cached[0] < _CACHE_TTL_S:
        return list(cached[1])
    url = _URL.format(em_code=symbol)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": os.getenv(
                "EASTMONEY_USER_AGENT",
                "ai-agent-platform fin-data",
            ),
            "Referer": "https://emweb.securities.eastmoney.com/",
        },
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        raise
    rows = parse_bank_indicator(payload)
    _cache[symbol] = (clock(), rows)
    return list(rows)


def clear_cache() -> None:
    _cache.clear()
