# -*- coding: utf-8 -*-
"""只读产品主档：``core_instruments`` 列表与详情。

权威列来自主表。卫星表只按代码 LEFT JOIN（``etf_basic`` / ``hk_basic`` /
``us_basic`` / ``hk_etf_basic`` / ``hk_index_basic``），对得上就带上，对不上留空。
不用名称、前缀或「恒生」推断 ETF / 指数。

默认列表排除 ``governance_flag='quarantine'``，但不默认 ``active``：美股缺 venue
时多为 ``equity + unclassified``，只留 active 会把列表掏空。
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

MARKET_FILTERS: dict[str, tuple[str, ...]] = {
    "A": ("SH", "SZ", "BJ"),
    "CN": ("SH", "SZ", "BJ"),
    "ASHARE": ("SH", "SZ", "BJ"),
    "SH": ("SH",),
    "SZ": ("SZ",),
    "BJ": ("BJ",),
    "HK": ("HK",),
    "US": ("US",),
    "SI": ("SI",),
}
DETAIL_MARKETS = ("SH", "SZ", "BJ", "HK", "US", "SI")
INSTRUMENT_TYPES = ("equity", "etf", "index", "other")
GOVERNANCE_FLAGS = ("active", "unclassified", "quarantine")
LIST_STATUSES = ("L", "D", "P")
DEFAULT_LIMIT = 500
MAX_LIMIT = 5000

_CORE_FIELDS = (
    "code",
    "symbol",
    "market",
    "name",
    "name_en",
    "instrument_type",
    "governance_flag",
    "list_board",
    "list_status",
    "exchange",
    "asset_type",
    "currency",
    "list_date",
    "delist_date",
    "is_index",
)

# 卫星列。按代码在主表分页之后再查，避免 JOIN 相关子查询在 SQLite 里看不到外层列，
# 也避免一条主表行被两套代码形式乘成两行。匹配只用 ts_code / symbol / code。
_A_MARKETS = {"SH", "SZ", "BJ"}


class InstrumentQueryError(ValueError):
    """调用方过滤器不在允许的码表里。"""

    def __init__(self, message: str, supported: Sequence[str] | None = None):
        super().__init__(message)
        self.supported = list(supported or [])


def _pick(row: Any, key: str, index: int) -> Any:
    if isinstance(row, Mapping):
        if key in row:
            return row[key]
        lowered = {str(k).lower(): v for k, v in row.items()}
        if key.lower() in lowered:
            return lowered[key.lower()]
    try:
        return row[key]
    except Exception:
        return row[index]


def _relation_names(conn) -> set[str]:
    if type(conn).__name__ == "_MySQLConnectionWrapper":
        rows = conn.execute(
            "SELECT table_name AS table_name FROM information_schema.tables "
            "WHERE table_schema = DATABASE()"
        ).fetchall()
        return {str(_pick(row, "table_name", 0)).lower() for row in rows}
    rows = conn.execute(
        "SELECT name AS table_name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {str(_pick(row, "table_name", 0)).lower() for row in rows}


def _column_names(conn, table: str) -> set[str]:
    if type(conn).__name__ == "_MySQLConnectionWrapper":
        rows = conn.execute(
            "SELECT column_name AS column_name FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = %s",
            (table,),
        ).fetchall()
        return {str(_pick(row, "column_name", 0)).lower() for row in rows}
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(_pick(row, "name", 1)).lower() for row in rows}


def _json_value(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _row_mapping(row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return {str(key): _json_value(row[key]) for key in row.keys()}
    if hasattr(row, "keys"):
        return {str(key): _json_value(row[key]) for key in row.keys()}
    raise TypeError("instrument row is not a mapping")


def normalize_market_filter(market: Optional[str]) -> tuple[str, ...] | None:
    if market is None or not str(market).strip():
        return None
    key = str(market).strip().upper()
    if key not in MARKET_FILTERS:
        raise InstrumentQueryError(
            "market 不在码表内",
            supported=sorted(MARKET_FILTERS),
        )
    return MARKET_FILTERS[key]


def normalize_instrument_type(value: Optional[str]) -> str | None:
    if value is None or not str(value).strip():
        return None
    key = str(value).strip().lower()
    if key not in INSTRUMENT_TYPES:
        raise InstrumentQueryError(
            "instrument_type 不在码表内",
            supported=list(INSTRUMENT_TYPES),
        )
    return key


def normalize_governance_flag(value: Optional[str]) -> str | None:
    if value is None or not str(value).strip():
        return None
    key = str(value).strip().lower()
    if key not in GOVERNANCE_FLAGS:
        raise InstrumentQueryError(
            "governance_flag 不在码表内",
            supported=list(GOVERNANCE_FLAGS),
        )
    return key


def normalize_list_status(value: Optional[str]) -> str | None:
    if value is None or not str(value).strip():
        return None
    key = str(value).strip().upper()
    if key not in LIST_STATUSES:
        raise InstrumentQueryError(
            "list_status 仅支持 L/D/P",
            supported=list(LIST_STATUSES),
        )
    return key


def normalize_detail_market(market: str) -> str:
    key = (market or "").strip().upper()
    if key not in DETAIL_MARKETS:
        raise InstrumentQueryError(
            "详情路径的 market 需要具体市场",
            supported=list(DETAIL_MARKETS),
        )
    return key


def normalize_code(market: str, code: str) -> str:
    body = (code or "").strip().upper()
    if not body or any(ch.isspace() for ch in body) or "/" in body:
        raise InstrumentQueryError("code 不能为空")
    if market == "HK" and body.isdigit():
        return body.zfill(5)
    return body


def _like_contains(text: str) -> str:
    escaped = text.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


def _filters(
    *,
    market: Optional[str] = None,
    instrument_type: Optional[str] = None,
    governance_flag: Optional[str] = None,
    list_status: Optional[str] = None,
    include_quarantine: bool = False,
    active_only: bool = False,
    code: Optional[str] = None,
    symbol: Optional[str] = None,
    name: Optional[str] = None,
) -> tuple[str, list[Any]]:
    if active_only and include_quarantine:
        raise InstrumentQueryError("active_only 与 include_quarantine 不能同时打开")
    parsed_market = normalize_market_filter(market)
    parsed_type = normalize_instrument_type(instrument_type)
    parsed_flag = normalize_governance_flag(governance_flag)
    parsed_status = normalize_list_status(list_status)
    if active_only and parsed_flag and parsed_flag != "active":
        raise InstrumentQueryError("active_only 与 governance_flag 冲突")
    if active_only and parsed_flag is None:
        parsed_flag = "active"

    where: list[str] = []
    params: list[Any] = []
    if parsed_market:
        marks = ", ".join(["%s"] * len(parsed_market))
        where.append(f"ci.market IN ({marks})")
        params.extend(parsed_market)
    if parsed_type:
        where.append("ci.instrument_type = %s")
        params.append(parsed_type)
    if parsed_flag:
        where.append("ci.governance_flag = %s")
        params.append(parsed_flag)
    elif not include_quarantine:
        where.append("ci.governance_flag <> %s")
        params.append("quarantine")
    if parsed_status:
        where.append("ci.list_status = %s")
        params.append(parsed_status)
    if code is not None and str(code).strip():
        where.append("ci.code = %s")
        params.append(normalize_code(parsed_market[0] if parsed_market and len(parsed_market) == 1 else "", str(code).strip()))
    if symbol is not None and str(symbol).strip():
        where.append("ci.symbol = %s")
        params.append(str(symbol).strip().upper())
    if name is not None and str(name).strip():
        pattern = _like_contains(str(name).strip())
        where.append(
            "(ci.name LIKE %s ESCAPE '!' OR ci.name_en LIKE %s ESCAPE '!')"
        )
        params.extend((pattern, pattern))
    return (" AND ".join(where) if where else "1=1"), params


def _lookup_keys(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for raw in (row.get("symbol"), row.get("code")):
            key = str(raw or "").strip()
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def _load_satellite_rows(conn, table: str, columns: Sequence[str], keys: Sequence[str]) -> list[dict[str, Any]]:
    if not keys or table not in _relation_names(conn):
        return []
    available = _column_names(conn, table)
    selected = [column for column in columns if column in available]
    match_cols = [column for column in ("ts_code", "symbol") if column in available]
    if not selected or not match_cols:
        return []
    marks = ", ".join(["%s"] * len(keys))
    clauses = [f"{column} IN ({marks})" for column in match_cols]
    params: list[Any] = []
    for _column in match_cols:
        params.extend(keys)
    sql = f"SELECT {', '.join(selected)} FROM {table} WHERE {' OR '.join(clauses)}"
    return [_row_mapping(row) for row in conn.execute(sql, params).fetchall()]


def _prefer(rows: Sequence[Mapping[str, Any]], *candidates: str) -> Mapping[str, Any] | None:
    for candidate in candidates:
        if not candidate:
            continue
        for row in rows:
            if str(row.get("ts_code") or "") == candidate or str(row.get("symbol") or "") == candidate:
                return row
    return None


def _project(row: Mapping[str, Any] | None, fields: Sequence[str]) -> dict[str, Any] | None:
    if row is None:
        return None
    return {field: row.get(field) for field in fields}


def _attach_satellites(conn, rows: list[dict[str, Any]]) -> None:
    """按代码把卫星行挂到本页主表记录上。对不上则为 None。"""
    keys = _lookup_keys(rows)
    etf_rows = _load_satellite_rows(
        conn, "etf_basic", ("ts_code", "name", "track_index", "fund_type", "status"), keys
    )
    hk_rows = _load_satellite_rows(
        conn,
        "hk_basic",
        ("ts_code", "name", "enname", "list_status", "list_board", "market"),
        keys,
    )
    us_rows = _load_satellite_rows(
        conn,
        "us_basic",
        ("ts_code", "symbol", "name", "enname", "classify", "exchange", "list_status", "instrument_type"),
        keys,
    )
    hk_etf_rows = _load_satellite_rows(
        conn,
        "hk_etf_basic",
        ("ts_code", "symbol", "name", "enname", "classify", "exchange", "instrument_type"),
        keys,
    )
    hk_index_rows = _load_satellite_rows(
        conn,
        "hk_index_basic",
        ("symbol", "ts_code", "name", "publisher", "category", "exchange", "instrument_type"),
        keys,
    )
    for row in rows:
        symbol = str(row.get("symbol") or "")
        code = str(row.get("code") or "")
        market = str(row.get("market") or "")
        etf = None
        if market in _A_MARKETS:
            etf = _prefer(etf_rows, symbol)
        hk = _prefer(hk_rows, symbol, code) if market == "HK" else None
        us = _prefer(us_rows, symbol, code) if market == "US" else None
        hk_etf = _prefer(hk_etf_rows, symbol, code) if market == "HK" else None
        hk_index = _prefer(hk_index_rows, symbol, code) if market == "HK" else None
        row["satellite"] = {
            "etf_basic": _project(etf, ("fund_type", "track_index", "status", "name")),
            "hk_basic": _project(hk, ("enname", "list_board", "list_status", "market")),
            "us_basic": _project(us, ("classify", "exchange", "enname", "list_status", "instrument_type")),
            "hk_etf_basic": _project(hk_etf, ("classify", "exchange", "enname", "instrument_type")),
            "hk_index_basic": _project(hk_index, ("publisher", "category", "exchange", "ts_code", "instrument_type")),
        }


def _public_row(row: Mapping[str, Any]) -> dict[str, Any]:
    exchange = row.get("exchange")
    item = {field: row.get(field) for field in _CORE_FIELDS}
    item["exchange"] = exchange
    item["venue"] = exchange
    is_index = item.get("is_index")
    if is_index is not None:
        try:
            item["is_index"] = int(is_index)
        except (TypeError, ValueError):
            pass
    item["satellite"] = row.get("satellite") or {
        "etf_basic": None,
        "hk_basic": None,
        "us_basic": None,
        "hk_etf_basic": None,
        "hk_index_basic": None,
    }
    return item


def _core_page(conn, where: str, params: list[Any], *, limit: int, offset: int) -> list[dict[str, Any]]:
    fields = ", ".join(f"ci.{name} AS {name}" for name in _CORE_FIELDS)
    rows = conn.execute(
        f"SELECT {fields} FROM core_instruments ci WHERE {where} "
        "ORDER BY ci.market, ci.code, ci.id LIMIT %s OFFSET %s",
        [*params, limit, offset],
    ).fetchall()
    return [_row_mapping(row) for row in rows]


def list_instruments(
    conn,
    *,
    market: Optional[str] = None,
    instrument_type: Optional[str] = None,
    governance_flag: Optional[str] = None,
    list_status: Optional[str] = None,
    include_quarantine: bool = False,
    active_only: bool = False,
    code: Optional[str] = None,
    symbol: Optional[str] = None,
    name: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """分页列表。默认排除 quarantine，包含 unclassified 与非 L 的 list_status。"""
    if limit < 1 or limit > MAX_LIMIT:
        raise InstrumentQueryError(
            f"limit 需要在 1 到 {MAX_LIMIT} 之间",
            supported=[f"1..{MAX_LIMIT}"],
        )
    if offset < 0:
        raise InstrumentQueryError("offset 不能为负")
    where, params = _filters(
        market=market,
        instrument_type=instrument_type,
        governance_flag=governance_flag,
        list_status=list_status,
        include_quarantine=include_quarantine,
        active_only=active_only,
        code=code,
        symbol=symbol,
        name=name,
    )
    total_row = conn.execute(
        f"SELECT COUNT(*) AS total FROM core_instruments ci WHERE {where}",
        params,
    ).fetchone()
    total = int(_pick(total_row, "total", 0) or 0)
    rows = _core_page(conn, where, params, limit=limit, offset=offset)
    _attach_satellites(conn, rows)
    items = [_public_row(row) for row in rows]
    return {
        "source": "core_instruments",
        "items": items,
        "count": len(items),
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(items) < total,
    }


def get_instrument(conn, market: str, code: str) -> dict[str, Any] | None:
    """按主键取一行，包含 quarantine。找不到返回 None。"""
    parsed_market = normalize_detail_market(market)
    parsed_code = normalize_code(parsed_market, code)
    rows = _core_page(
        conn,
        "ci.market = %s AND ci.code = %s",
        [parsed_market, parsed_code],
        limit=1,
        offset=0,
    )
    if not rows:
        return None
    _attach_satellites(conn, rows)
    return _public_row(rows[0])
