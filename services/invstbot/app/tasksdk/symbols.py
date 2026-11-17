# -*- coding: utf-8 -*-
"""标的代码在腾讯 / Tushare / ASPD / web-quote 之间的转换。"""

from __future__ import annotations

import re


def _digits(symbol: str) -> str:
    return "".join(ch for ch in symbol if ch.isdigit())


def bare_code(symbol: str) -> str:
    """去掉 sh/sz/bj/hk/us 前缀与 .SH/.SZ/.HK 后缀，保留主体。"""
    s = (symbol or "").strip()
    low = s.lower()
    if low.startswith(("sh", "sz", "bj", "hk")) or (
        low.startswith("us") and re.fullmatch(r"us[a-zA-Z0-9.\-]+", low)
    ):
        s = s[2:]
    if "." in s:
        s = s.split(".", 1)[0]
    return s.strip()


def a_share_digits(symbol: str) -> str:
    digits = _digits(bare_code(symbol))
    if len(digits) >= 6:
        return digits[-6:]
    return digits.zfill(6) if digits else ""


def tencent_symbol(symbol: str, market: str = "A") -> str:
    """realtime/quotes 用：sh600519 / sz000001 / hk00700 / usAAPL。"""
    s = (symbol or "").strip()
    low = s.lower()
    mkt = (market or "A").upper()
    if low.startswith(("sh", "sz", "bj", "hk")):
        return low
    if low.startswith("us") and re.fullmatch(r"us[a-zA-Z0-9.\-]+", low):
        return "us" + s[2:]
    if mkt == "HK":
        return f"hk{_digits(bare_code(s)).zfill(5)}"
    if mkt == "US":
        return f"us{bare_code(s)}"
    digits = a_share_digits(s)
    if digits.startswith(("5", "6", "9")):
        return f"sh{digits}"
    if digits.startswith(("4", "8")):
        return f"bj{digits}"
    return f"sz{digits}" if digits else s


def ts_code(symbol: str, market: str = "A") -> str:
    """Tushare ts_code：600519.SH / 00700.HK / AAPL / 000001.OF。"""
    s = (symbol or "").strip()
    mkt = (market or "A").upper()
    if mkt == "US":
        return bare_code(s).upper()
    if mkt == "HK":
        return f"{_digits(bare_code(s)).zfill(5)}.HK"
    if mkt == "FUND":
        body = bare_code(s)
        if body.upper().endswith(".OF"):
            return body.upper()
        return f"{_digits(body).zfill(6)}.OF"
    if "." in s and s.split(".", 1)[-1].upper() in {"SH", "SZ", "BJ", "OF"}:
        return s.upper()
    digits = a_share_digits(s)
    if digits.startswith(("5", "6", "9")):
        return f"{digits}.SH"
    if digits.startswith(("4", "8")):
        return f"{digits}.BJ"
    return f"{digits}.SZ" if digits else s


def web_symbol(symbol: str, market: str = "US") -> str:
    """/api/v1/web/quote 的 symbol。"""
    s = bare_code(symbol)
    if (market or "").upper() == "HK":
        return _digits(s).lstrip("0") or _digits(s)
    return s.upper() if (market or "").upper() == "US" else s
