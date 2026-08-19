# -*- coding: utf-8 -*-
"""统一标的代码归一：<code>.<SUFFIX>，SUFFIX ∈ {SH, SZ, BJ, HK, US}。

支持输入：
- (code, market) 二元组，如 ("600000", "SH") / ("700", "HK") / ("AAPL", "US")
- Tushare ts_code，如 600000.SH / 00700.HK / AAPL / AAPL.US
- 裸 A 股数字代码（按首位推断市场）
"""

from __future__ import annotations

from typing import Optional

VALID_SUFFIXES = ("SH", "SZ", "BJ", "HK", "US")

# Tushare trade_cal.exchange / 常见交易所代码 → 内部 market
EXCHANGE_TO_MARKET = {
    "SSE": "SH",
    "SH": "SH",
    "SZSE": "SZ",
    "SZ": "SZ",
    "BSE": "BJ",
    "BJSE": "BJ",
    "BJ": "BJ",
    "HKEX": "HK",
    "HK": "HK",
    "NASDAQ": "US",
    "NYSE": "US",
    "AMEX": "US",
    "US": "US",
}

MARKET_CURRENCY = {
    "SH": "CNY",
    "SZ": "CNY",
    "BJ": "CNY",
    "HK": "HKD",
    "US": "USD",
}

MARKET_EXCHANGE = {
    "SH": "SH",
    "SZ": "SZ",
    "BJ": "BJ",
    "HK": "HKEX",
    "US": "NASDAQ",
}


class SymbolError(ValueError):
    """无法归一的代码。"""


def _norm_suffix(raw: str) -> Optional[str]:
    if not raw:
        return None
    s = raw.strip().upper()
    if s in VALID_SUFFIXES:
        return s
    return EXCHANGE_TO_MARKET.get(s)


def infer_cn_market(code: str) -> Optional[str]:
    """按 A 股数字代码推断市场：6/9→SH，0/2/3→SZ，8/4→BJ。"""
    digits = "".join(ch for ch in str(code).strip() if ch.isdigit())
    if not digits:
        return None
    head = digits[0]
    if head in ("6", "9"):
        return "SH"
    if head in ("8", "4"):
        return "BJ"
    if head in ("0", "2", "3"):
        return "SZ"
    return None


def _pad_hk_code(code: str) -> str:
    digits = "".join(ch for ch in str(code).strip() if ch.isdigit())
    if not digits:
        raise SymbolError(f"港股代码不是数字: {code!r}")
    return digits.zfill(5)


def parse_symbol(code: str, market: Optional[str] = None) -> dict:
    """解析为 {code, market, symbol, suffix}。

    Parameters
    ----------
    code : 纯代码、ts_code 或已归一 symbol
    market : 可选市场/交易所（SH/SZ/BJ/HK/US 或 SSE/SZSE/HKEX 等）
    """
    if code is None:
        raise SymbolError("code 为空")
    raw = str(code).strip()
    if not raw:
        raise SymbolError("code 为空")

    suffix_from_code: Optional[str] = None
    body = raw
    if "." in raw:
        left, right = raw.rsplit(".", 1)
        maybe = _norm_suffix(right)
        if maybe:
            suffix_from_code = maybe
            body = left.strip()
        # 否则把整段当 body（极少见的带点美股，按无后缀处理）

    suffix_from_market = _norm_suffix(market) if market else None
    suffix = suffix_from_code or suffix_from_market

    if suffix is None:
        if body.isascii() and any(ch.isalpha() for ch in body) and not any(ch.isdigit() for ch in body):
            suffix = "US"
        else:
            suffix = infer_cn_market(body)

    if suffix not in VALID_SUFFIXES:
        raise SymbolError(f"无法推断市场: code={code!r} market={market!r}")

    if suffix == "HK":
        norm_code = _pad_hk_code(body)
    elif suffix == "US":
        norm_code = body.upper()
    else:
        digits = "".join(ch for ch in body if ch.isdigit())
        if not digits:
            raise SymbolError(f"A 股代码不是数字: {code!r}")
        norm_code = digits.zfill(6) if len(digits) <= 6 else digits

    symbol = f"{norm_code}.{suffix}"
    return {
        "code": norm_code,
        "market": suffix,
        "symbol": symbol,
        "suffix": suffix,
    }


def to_symbol(code: str, market: Optional[str] = None) -> str:
    """(code, market) 或 ts_code → 归一 symbol。"""
    return parse_symbol(code, market)["symbol"]


def normalize_symbol(code: str, market: Optional[str] = None) -> str:
    """归一为 ``<code>.<SUFFIX>``，SUFFIX ∈ {SH, SZ, BJ, HK, US}。

    - A 股：6/9→SH，0/2/3→SZ，8/4→BJ（可只传 code）
    - 港股：数字补零到 5 位 → ``00700.HK``
    - 美股：原样大写 → ``AAPL.US``
    - 兼容 Tushare ts_code：``600000.SH`` / ``00700.HK`` / ``AAPL`` / ``AAPL.US``
    """
    return to_symbol(code, market)


def market_of_ts_code(ts_code: str) -> str:
    """从 ts_code / 归一码取出市场后缀（SH/SZ/BJ/HK/US）。"""
    return parse_symbol(ts_code)["market"]


def parse_ts_code(ts_code: str, default_market: Optional[str] = None) -> dict:
    """解析 Tushare ts_code（600000.SH / 00700.HK / AAPL）。"""
    return parse_symbol(ts_code, default_market)


def currency_for_market(market: str) -> str:
    return MARKET_CURRENCY.get((market or "").upper(), "CNY")


def exchange_for_market(market: str) -> str:
    return MARKET_EXCHANGE.get((market or "").upper(), (market or "").upper())


if __name__ == "__main__":
    assert normalize_symbol("600000", "SH") == "600000.SH"
    assert normalize_symbol("600000") == "600000.SH"
    assert normalize_symbol("000001", "SZ") == "000001.SZ"
    assert normalize_symbol("000001") == "000001.SZ"
    assert normalize_symbol("300001") == "300001.SZ"
    assert normalize_symbol("830001") == "830001.BJ"
    assert normalize_symbol("430047") == "430047.BJ"
    assert normalize_symbol("600000.SH") == "600000.SH"
    assert normalize_symbol("000001.SZ") == "000001.SZ"
    assert normalize_symbol("700", "HK") == "00700.HK"
    assert normalize_symbol("00700.HK") == "00700.HK"
    assert normalize_symbol("AAPL") == "AAPL.US"
    assert normalize_symbol("AAPL", "US") == "AAPL.US"
    assert normalize_symbol("AAPL.US") == "AAPL.US"
    assert market_of_ts_code("600000.SH") == "SH"
    assert market_of_ts_code("000001.SZ") == "SZ"
    assert market_of_ts_code("00700.HK") == "HK"
    assert market_of_ts_code("AAPL") == "US"
    assert market_of_ts_code("AAPL.US") == "US"
    print("symbol_utils self-test: OK")
    print("  600000 / SH ->", normalize_symbol("600000", "SH"))
    print("  000001      ->", normalize_symbol("000001"))
    print("  830001      ->", normalize_symbol("830001"))
    print("  700 / HK    ->", normalize_symbol("700", "HK"))
    print("  AAPL        ->", normalize_symbol("AAPL"))
    print("  ts 00700.HK ->", market_of_ts_code("00700.HK"))
