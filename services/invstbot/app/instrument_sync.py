"""把 fin-data ``/api/v1/instruments`` 行映射进 myfund 的 stock|hk|us|fund。

``security_catalog.type`` / ``security_master.asset_type`` 仍落在旧 CHECK 允许的四类里。
粗类 ``instrument_type`` 和 ``governance_flag`` 另存可空列（列还没加上时同步会跳过这两列）。

映射（不看名称，不用「恒生」或代码前缀猜 ETF / 指数）：

- 沪深京 ``instrument_type=etf`` → ``fund``，并记下 ``instrument_type=etf``
- 沪深京的 equity / index / other / 空类型 → ``stock``，粗类原样留下（指数不会变成无痕迹的股票）
- 港股全部 → ``hk``。ETF / 指数仍是 type=hk，粗类写在 ``instrument_type``
- 美股 → ``us``。没有 venue 时 catalog.exchange 留空，不补 NASDAQ / OTC
- ``governance_flag=quarantine`` 丢弃。列表 API 默认也不返回这些行

旧 ``/api/v1/findata/*/basic`` 只在主表 API 第一次请求就失败时整段降级
（网络错误，或 HTTP 401 / 403 / 404 / 408 / 429 / 5xx）。主表返回 200 且为空
不算失败，不能再去灌 Tushare basic，避免两套语义叠在一起。
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

INSTRUMENTS_PATH = "/api/v1/instruments"
PAGE_LIMIT = 2000
SOURCE = "core_instruments"
_A_MARKETS = {"SH", "SZ", "BJ"}
_CN_STOCK_EXCHANGE = {"SH": "XSHG", "SZ": "XSHE", "BJ": "BJ"}
_US_EXCHANGE = {
    "NAS": "NASDAQ",
    "NASDAQ": "NASDAQ",
    "NYS": "NYSE",
    "NYSE": "NYSE",
    "ASE": "AMEX",
    "AMEX": "AMEX",
    "ARK": "ARK",
    "OTC": "OTC",
    "ARCA": "NYSEARCA",
    "NYSEARCA": "NYSEARCA",
    "BATS": "BATS",
    "IEX": "IEX",
}


class MasterUnavailable(Exception):
    """主表 API 在拿到任何一页之前就失败，调用方可以整段改走 Tushare basic。"""


def unavailable_status(status_code: int) -> bool:
    return status_code in {401, 403, 404, 408, 429} or status_code >= 500


def master_queries(kinds: Optional[set[str]]) -> list[dict[str, str]]:
    """按要同步的家族拆请求。``None`` 表示一次拉默认列表（已排除 quarantine）。"""
    if kinds is None:
        return [{}]
    queries: list[dict[str, str]] = []
    want_stock = "stock" in kinds
    want_fund = "fund" in kinds
    if want_stock and want_fund:
        queries.append({"market": "A"})
    elif want_fund:
        queries.append({"market": "A", "instrument_type": "etf"})
    elif want_stock:
        queries.append({"market": "A"})
    if "hk" in kinds:
        queries.append({"market": "HK"})
    if "us" in kinds:
        queries.append({"market": "US"})
    return queries


def _text(row: Mapping[str, Any], key: str) -> str:
    return str(row.get(key) or "").strip()


def family_of(row: Mapping[str, Any]) -> str | None:
    if str(row.get("governance_flag") or "").strip().lower() == "quarantine":
        return None
    market = _text(row, "market").upper()
    coarse = _text(row, "instrument_type").lower()
    if market in _A_MARKETS:
        return "fund" if coarse == "etf" else "stock"
    if market == "HK":
        return "hk"
    if market == "US":
        return "us"
    return None


def master_tuple(row: Mapping[str, Any], now: float) -> tuple | None:
    """security_master 一行。最后两列是 instrument_type / governance_flag，列缺失时由写入层丢掉。"""
    if not isinstance(row, Mapping):
        return None
    family = family_of(row)
    if family is None:
        return None
    market = _text(row, "market").upper()
    code = _text(row, "code").upper()
    symbol = _text(row, "symbol").upper()
    if not code or any(ch.isspace() for ch in code):
        return None
    coarse = _text(row, "instrument_type").lower() or None
    flag = _text(row, "governance_flag").lower() or None
    if family in {"stock", "fund"}:
        if not code.isdigit():
            return None
        stored_symbol = code
        ts_code = symbol if symbol.endswith(f".{market}") else f"{code}.{market}"
        master_market = "A"
    elif family == "hk":
        if code.isdigit():
            code = code.zfill(5)
            stored_symbol = code
            ts_code = f"{code}.HK"
        elif code.isascii():
            stored_symbol = code
            ts_code = symbol if symbol.endswith(".HK") else f"{code}.HK"
        else:
            return None
        master_market = "HK"
    else:
        if code.endswith(".US"):
            code = code[:-3]
        if not code or not code.isascii():
            return None
        stored_symbol = code
        ts_code = code
        master_market = "US"
    name = _text(row, "name") or stored_symbol
    name_en = row.get("name_en")
    return (
        stored_symbol,
        ts_code,
        name[:64],
        str(name_en)[:128] if name_en else None,
        master_market,
        family,
        SOURCE,
        now,
        coarse,
        flag,
    )


def catalog_row(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """security_catalog 一行。exchange 沿用目录里原有的市场写法，美股无 venue 时为空。"""
    record = master_tuple(row, 0)
    if record is None:
        return None
    stored_symbol, ts_code, name, name_en, _market, family, _source, _now, coarse, flag = record
    if family in {"stock", "fund"}:
        suffix = ts_code.rsplit(".", 1)[-1]
        if family == "fund":
            exchange = suffix if suffix in {"SH", "SZ", "BJ"} else "SH"
        else:
            exchange = _CN_STOCK_EXCHANGE.get(suffix, "XSHE")
        catalog_market = "CN"
    elif family == "hk":
        exchange = "HKEX"
        catalog_market = "HK"
    else:
        raw = _text(row, "exchange").upper()
        exchange = _US_EXCHANGE.get(raw, raw)
        catalog_market = "US"
    return {
        "code": stored_symbol,
        "name": name,
        "name_en": name_en,
        "type": family,
        "market": catalog_market,
        "exchange": exchange,
        "kw": f"{stored_symbol.lower()}{name.lower()}",
        "instrument_type": coarse,
        "governance_flag": flag,
    }
