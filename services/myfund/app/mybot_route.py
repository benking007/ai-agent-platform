# -*- coding: utf-8 -*-
"""mybot 回合的标的解析：``RouteDecision`` 和代码形态识别。

每一轮都留在本地 agent；这里只从原话里抽 A / 港 / 美股代码，不做分流。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Destination = Literal["local"]
Market = Literal["a", "hk", "us", "index"]

# A / 港股显式代码；美股只认 us 前缀或独立大写 ticker（避免误伤中文）。
_A_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z])((?:sz|sh|bj)?\d{6}(?:\.(?:SH|SZ|BJ))?)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_HK_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z])((?:hk)?\d{5}(?:\.HK)?)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_US_PREFIX_RE = re.compile(r"(?<![0-9A-Za-z])us([A-Z]{1,5})(?![0-9A-Za-z])", re.I)
_US_TICKER_RE = re.compile(r"(?<![0-9A-Za-z\u4e00-\u9fff])([A-Z]{2,5})(?![0-9A-Za-z])")
_US_TICKER_STOP = frozenset(
    {
        "HTTP",
        "HTTPS",
        "JSON",
        "PE",
        "PB",
        "ROE",
        "ETF",
        "USD",
        "CNY",
        "HKD",
        "CEO",
        "IPO",
        "NAV",
        "AI",
    }
)

@dataclass(frozen=True)
class RouteDecision:
    destination: Destination
    intent: str
    reason: str
    symbols: tuple[str, ...] = ()
    market: Market | None = None


def extract_symbols(text: str) -> tuple[tuple[str, ...], Market | None]:
    raw = text or ""
    a_hits = [_norm_a(m.group(1)) for m in _A_CODE_RE.finditer(raw)]
    a_hits = [x for x in a_hits if x]
    if a_hits:
        return tuple(dict.fromkeys(a_hits)), "a"
    hk_hits = [_norm_hk(m.group(1)) for m in _HK_CODE_RE.finditer(raw)]
    hk_hits = [x for x in hk_hits if x]
    if hk_hits:
        return tuple(dict.fromkeys(hk_hits)), "hk"
    us_pref = [m.group(1).upper() for m in _US_PREFIX_RE.finditer(raw)]
    if us_pref:
        return tuple(dict.fromkeys(us_pref)), "us"
    us_hits = [
        m.group(1)
        for m in _US_TICKER_RE.finditer(raw)
        if m.group(1) not in _US_TICKER_STOP
    ]
    if us_hits:
        return tuple(dict.fromkeys(us_hits)), "us"
    return (), None


def local_decision(text: str) -> RouteDecision:
    symbols, market = extract_symbols(text)
    return RouteDecision("local", "chat", "local_agent", symbols, market)


def _norm_a(raw: str) -> str:
    digits = re.sub(r"(?i)[^0-9]", "", raw)
    return digits if len(digits) == 6 else ""


def _norm_hk(raw: str) -> str:
    digits = re.sub(r"(?i)[^0-9]", "", raw)
    if not digits:
        return ""
    return digits.zfill(5)
