# -*- coding: utf-8 -*-
"""统一标的代码归一，以及产品档案粗类型 / 交易所别名。

代码形态：<code>.<SUFFIX>，SUFFIX ∈ {SH, SZ, BJ, HK, US, SI}。
SI 是申万行业指数（801010.SI），不是非法代码。

支持输入：
- (code, market) 二元组，如 ("600000", "SH") / ("700", "HK") / ("AAPL", "US")
- Tushare ts_code，如 600000.SH / 00700.HK / AAPL / AAPL.US
- 裸 A 股数字代码（按首位推断市场）
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional, Sequence

VALID_SUFFIXES = ("SH", "SZ", "BJ", "HK", "US", "SI")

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
    """归一为 ``<code>.<SUFFIX>``，SUFFIX ∈ {SH, SZ, BJ, HK, US, SI}。

    - A 股：6/9→SH，0/2/3→SZ，8/4→BJ（可只传 code）
    - 港股：数字补零到 5 位 → ``00700.HK``
    - 美股：原样大写 → ``AAPL.US``
    - 申万指数：``801010.SI``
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
    """旧写入默认值。美股固定 NASDAQ，不是交易所权威值。

    新代码要先走 ``normalize_exchange``。只有上游没给 venue 时才回退到这里，
    避免本轮把存量美股交易所改写掉。
    """
    return MARKET_EXCHANGE.get((market or "").upper(), (market or "").upper())


# 产品档案粗类型。NULL 表示尚未分类，不能用 'other' 当列默认值：
# 读路径是 COALESCE(instrument_type, asset_type)，非空 'other' 会盖住已有细类。
INSTRUMENT_TYPES = ("equity", "etf", "index", "other")
GOVERNANCE_FLAGS = ("active", "unclassified", "quarantine")
KNOWN_MARKETS = ("SH", "SZ", "BJ", "HK", "US", "SI")

# 细类 asset_type（存量写法）→ 粗类型。REIT 不是 ETF，留在 other，细类仍放 asset_type。
FINE_TO_COARSE = {
    "EQUITY": "equity",
    "STOCK": "equity",
    "A_STOCK": "equity",
    "ASHARE": "equity",
    "ETF": "etf",
    "LOF": "etf",
    "REIT": "other",
    "SW_INDEX": "index",
    "INDEX": "index",
}

_EXCHANGE_ALIASES = {
    "SSE": "SSE",
    "SH": "SSE",
    "SHSE": "SSE",
    "XSHG": "SSE",
    "SZSE": "SZSE",
    "SZ": "SZSE",
    "XSHE": "SZSE",
    "BSE": "BSE",
    "BJ": "BSE",
    "BJSE": "BSE",
    "HKEX": "HKEX",
    "HK": "HKEX",
    "SEHK": "HKEX",
    "NYSE": "NYSE",
    "NASDAQ": "NASDAQ",
    "AMEX": "AMEX",
    "NYSEARCA": "NYSEARCA",
    "ARCA": "NYSEARCA",
    "ARC": "NYSEARCA",
    "BATS": "BATS",
    "IEX": "IEX",
}

# 市场唯一主交易所。美股不在表内：没有上游 venue 时返回 None，不猜 NASDAQ。
_MARKET_PRIMARY_EXCHANGE = {
    "SH": "SSE",
    "SZ": "SZSE",
    "BJ": "BSE",
    "HK": "HKEX",
}

_US_CODE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,12}$")
_LEGACY_TYPE_SENTINELS = frozenset({"QUARANTINE"})


def normalize_exchange(
    exchange: Optional[str], market: Optional[str] = None
) -> Optional[str]:
    """把交易所别名收成规范码。未知的显式值原样大写保留。

    美股缺 venue 时返回 None。``exchange_for_market('US')`` 的 NASDAQ
    只作为旧写入兜底，不从本函数冒出来。
    """
    raw = (exchange or "").strip().upper()
    if raw in _EXCHANGE_ALIASES:
        return _EXCHANGE_ALIASES[raw]
    if raw:
        return raw
    market_code = (market or "").strip().upper()
    market_code = EXCHANGE_TO_MARKET.get(market_code, market_code)
    return _MARKET_PRIMARY_EXCHANGE.get(market_code)


def canonical_instrument_type(value: Optional[str]) -> Optional[str]:
    """把粗类型或存量细类收成 equity/etf/index/other。无法识别则 None。"""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    upper = raw.upper()
    if upper in _LEGACY_TYPE_SENTINELS:
        return None
    if upper in FINE_TO_COARSE:
        return FINE_TO_COARSE[upper]
    lower = raw.lower()
    if lower in INSTRUMENT_TYPES:
        return lower
    return None


def instrument_in_expected_types(
    instrument_type: Optional[str],
    asset_type: Optional[str],
    expected: Optional[Sequence[str]],
) -> bool:
    """细类命中优先；粗类型按家族匹配。两边都空时不拒绝（旧行）。

    粗类型 ``index`` 能通过 ``SW_INDEX`` 范围，避免分类把 instrument_type
    写成 index 之后把申万写入挡掉。细类若指向另一家族则拒绝。
    """
    if not expected:
        return True
    expected_upper = {str(item).strip().upper() for item in expected if str(item).strip()}
    fine = (asset_type or "").strip().upper() or None
    coarse = canonical_instrument_type(instrument_type)
    fine_coarse = FINE_TO_COARSE.get(fine) if fine else None
    if fine and fine in expected_upper:
        return True
    if coarse is None and fine is None:
        return True
    if coarse is None:
        return False
    allowed_coarse: set[str] = set()
    for item in expected_upper:
        mapped = FINE_TO_COARSE.get(item) or canonical_instrument_type(item)
        if mapped:
            allowed_coarse.add(mapped)
    if coarse not in allowed_coarse:
        return False
    if fine_coarse and fine_coarse != coarse:
        return False
    return True


def _sql_alias(alias: str) -> str:
    text = alias.strip().rstrip(".")
    if not text:
        return ""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        raise ValueError(f"invalid SQL alias: {alias}")
    return f"{text}."


def equity_universe_sql(alias: str = "") -> str:
    """个股粗类。``instrument_type`` 优先；只有粗类为空才认细类 equity。

    与选股 ``COALESCE(instrument_type, asset_type)`` 一致：已经写成
    etf / index / other 的行，不会因为旧的 ``asset_type='EQUITY'`` 进入个股宇宙。
    粗类列里若仍写着 EQUITY/STOCK/A_STOCK/ASHARE，也按 equity 家族收下。
    """
    prefix = _sql_alias(alias)
    coarse = ", ".join(
        f"'{token}'"
        for token in ("equity", "stock", "a_stock", "ashare")
    )
    fine = ", ".join(
        f"'{name}'" for name, mapped in FINE_TO_COARSE.items() if mapped == "equity"
    )
    return (
        "("
        f"LOWER(TRIM(COALESCE({prefix}instrument_type, ''))) IN ({coarse}) "
        "OR ("
        f"({prefix}instrument_type IS NULL OR TRIM({prefix}instrument_type) = '') "
        f"AND UPPER(TRIM(COALESCE({prefix}asset_type, ''))) IN ({fine})"
        ")"
        ")"
    )


def not_quarantine_sql(alias: str = "") -> str:
    """排除隔离。治理标记为空视为 active，``unclassified`` 保留。

    历史哨兵 ``instrument_type='QUARANTINE'`` 一并排除。不删行。
    """
    prefix = _sql_alias(alias)
    return (
        "("
        f"LOWER(TRIM(COALESCE({prefix}governance_flag, 'active'))) <> 'quarantine' "
        f"AND UPPER(TRIM(COALESCE({prefix}instrument_type, ''))) <> 'QUARANTINE'"
        ")"
    )


def listed_equity_sql(alias: str = "", *, exclude_index: bool = True) -> str:
    """质量、日更缺口、涨跌家数共用的个股成员条件。

    粗类 equity（或粗类为空时的细类 equity），且非 quarantine。
    ``exclude_index`` 继续丢掉 ``is_index=1``。粗类已经是 index/etf 的行
    即使指数位仍是 0，也不会被算进个股。
    """
    parts = [equity_universe_sql(alias), not_quarantine_sql(alias)]
    if exclude_index:
        prefix = _sql_alias(alias)
        parts.append(f"COALESCE({prefix}is_index, 0) = 0")
    return " AND ".join(parts)


def a_share_listed_equity_sql(alias: str = "") -> str:
    """沪深京个股。``listed_equity_sql`` 再限制 ``market IN ('SH','SZ','BJ')``。

    红 K 统计用它把 ETF、基金、other、指数和隔离挡在宇宙外。
    港股个股不在这个范围内。
    """
    equity = listed_equity_sql(alias)
    prefix = _sql_alias(alias)
    return f"{prefix}market IN ('SH','SZ','BJ') AND {equity}"


def _structural_junk(market: str, symbol: str, code: str) -> bool:
    """只标结构损坏。港股未补零不算垃圾，美股重建前不在这里删。"""
    if market not in KNOWN_MARKETS:
        return True
    if not symbol or not code:
        return True
    if any(ch.isspace() for ch in symbol) or any(ch.isspace() for ch in code):
        return True
    if market == "US":
        if not symbol.endswith(".US"):
            return True
        if symbol != f"{code}.US":
            return True
        if not _US_CODE.match(code):
            return True
    return False


def classify_instrument(
    *,
    market: Optional[str],
    symbol: Optional[str] = None,
    code: Optional[str] = None,
    is_index: Any = None,
    asset_type: Optional[str] = None,
    instrument_type: Optional[str] = None,
    in_etf_basic: bool = False,
) -> dict[str, Optional[str]]:
    """给一行产品档案打粗类型和治理标记。不删除。

    优先级：申万/指数位 > ETF（etf_basic 或细类 ETF/LOF）> REIT=other >
    沪深京港股票 > 美股（other + unclassified）> 其余 other。
    结构损坏标 quarantine。美股在本函数里保持 other + unclassified。
    验收后的 equity/etf/index 由 ``core.us_product_master`` 写入；
    已写好的粗类不会被本函数覆盖。
    ``asset_type`` 只在调用方原值为空时建议填充，已有细类不覆盖。
    """
    market_code = (market or "").strip().upper()
    symbol_code = (symbol or "").strip().upper()
    raw_code = (code or "").strip().upper()
    fine = (asset_type or "").strip().upper()
    etf = bool(in_etf_basic) or fine in {"ETF", "LOF"}
    # is_index=1 优先于 etf_basic。今天这个位只出现在 SI，和 SQL 分类同一顺序。
    indexish = (
        market_code == "SI"
        or fine in {"SW_INDEX", "INDEX"}
        or bool(is_index)
    )
    suggested: Optional[str] = None
    if indexish:
        instrument = "index"
        if market_code == "SI" and not fine:
            suggested = "SW_INDEX"
        flag = "active"
    elif etf:
        instrument = "etf"
        if not fine:
            suggested = "ETF"
        flag = "unclassified" if market_code == "US" else "active"
    elif fine == "REIT":
        instrument = "other"
        flag = "unclassified" if market_code == "US" else "active"
    elif market_code in {"SH", "SZ", "BJ", "HK"}:
        instrument = "equity"
        if not fine:
            suggested = "EQUITY"
        flag = "active"
    elif market_code == "US":
        instrument = "other"
        flag = "unclassified"
    else:
        instrument = "other"
        flag = "unclassified"

    if _structural_junk(market_code, symbol_code, raw_code):
        flag = "quarantine"
        if market_code == "US" or market_code not in KNOWN_MARKETS:
            instrument = "other"
            suggested = None
    if (instrument_type or "").strip().upper() == "QUARANTINE":
        flag = "quarantine"
    return {
        "instrument_type": instrument,
        "governance_flag": flag,
        "asset_type": suggested,
    }


def needs_instrument_classification(instrument_type: Optional[str]) -> bool:
    """只重写空值和历史哨兵 QUARANTINE。已落地的粗类型保持不动。"""
    raw = (instrument_type or "").strip()
    if not raw:
        return True
    return raw.upper() in _LEGACY_TYPE_SENTINELS


def plan_instrument_updates(
    rows: Sequence[Mapping[str, Any]],
    etf_symbols: Optional[set[str]] = None,
) -> list[dict[str, Any]]:
    """纯函数：对未分类行给出 UPDATE 计划。不删行，不改交易所。"""
    symbols = {str(item).strip().upper() for item in (etf_symbols or set()) if str(item).strip()}
    updates: list[dict[str, Any]] = []
    for row in rows:
        changed: dict[str, Any] = {"id": row.get("id")}
        symbol = str(row.get("symbol") or "")
        if needs_instrument_classification(row.get("instrument_type")):
            classified = classify_instrument(
                market=row.get("market"),
                symbol=symbol,
                code=row.get("code"),
                is_index=row.get("is_index"),
                asset_type=row.get("asset_type"),
                instrument_type=row.get("instrument_type"),
                in_etf_basic=symbol.strip().upper() in symbols,
            )
            changed["instrument_type"] = classified["instrument_type"]
            changed["governance_flag"] = classified["governance_flag"]
            if not str(row.get("asset_type") or "").strip() and classified.get("asset_type"):
                changed["asset_type"] = classified["asset_type"]
        hint = str(row.get("list_board_hint") or "").strip()
        if hint and not str(row.get("list_board") or "").strip():
            changed["list_board"] = hint
        if len(changed) > 1:
            updates.append(changed)
    return updates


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
    assert normalize_symbol("801010.SI") == "801010.SI"
    assert market_of_ts_code("801010.SI") == "SI"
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
