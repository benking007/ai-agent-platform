"""Unified mirror/canonical/shadow read routing for localized Tushare data.

``FIN_DATA_READ_SOURCE`` accepts three values:

* ``mirror``: return the legacy mirror query only (rollback mode).
* ``canonical``: return the canonical projection when one is available.
* ``shadow`` (default): return mirror rows while querying canonical in parallel,
  comparing the response window, and persisting one aggregate audit record.

The canonical projections deliberately expose the legacy Tushare-shaped column
names.  Financial indicators compare only fields which the current canonical
schema can represent.  ``fund_nav`` remains unsupported until ``fund_nav_daily``
is wired.
"""

from __future__ import annotations

import json
import logging
import math
import os
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from time import monotonic
from typing import Any, Literal

from core.db_connection import get_connection

from ._schema import SW_SECTOR_DAILY_COLS, TABLE_COLS, TABLE_DATE_COL

log = logging.getLogger("fin-data.read-source")

ReadSource = Literal["mirror", "canonical", "shadow"]
VALID_READ_SOURCES = frozenset({"mirror", "canonical", "shadow"})
DEFAULT_READ_SOURCE: ReadSource = "shadow"
AUDIT_TABLE = "shadow_read_audit"
_SHADOW_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="shadow-read")
_INVALID_VALUES_LOGGED: set[str] = set()


@dataclass(frozen=True)
class CanonicalSpec:
    table: str
    alias: str
    columns: tuple[tuple[str, str], ...]
    comparable: tuple[str, ...]
    market: str


@dataclass
class ShadowProbe:
    source: str
    path: str
    ts_code: str | None
    start_date: str | None
    end_date: str | None
    started: float
    future: Future[list[dict[str, Any]]] | None
    unsupported_reason: str | None = None
    limit: int | None = None


_DAILY_COLUMNS = (
    ("ts_code", "{symbol}"),
    ("trade_date", "c.trade_date"),
    ("open", "c.open"),
    ("high", "c.high"),
    ("low", "c.low"),
    ("close", "c.close"),
    ("pre_close", "c.pre_close"),
    ("change", "c.change"),
    ("pct_chg", "c.pct_chg"),
    ("vol", "c.vol"),
    ("amount", "c.amount"),
)

_DAILY_COMPARABLE = tuple(name for name, _expr in _DAILY_COLUMNS[2:])

_DAILY_BASIC_COLUMNS = (
    ("ts_code", "ci.symbol"),
    ("trade_date", "c.trade_date"),
    ("close", "c.close"),
    ("turnover_rate", "c.turnover_rate"),
    ("turnover_rate_f", "c.turnover_rate_f"),
    ("volume_ratio", "c.volume_ratio"),
    ("pe", "c.pe"),
    ("pe_ttm", "c.pe_ttm"),
    ("pb", "c.pb"),
    ("ps", "c.ps"),
    ("ps_ttm", "c.ps_ttm"),
    ("dv_ratio", "c.dv_ratio"),
    ("dv_ttm", "c.dv_ttm"),
    ("total_share", "c.total_share"),
    ("float_share", "c.float_share"),
    ("free_share", "c.free_share"),
    ("total_mv", "c.total_mv"),
    ("circ_mv", "c.circ_mv"),
)

_A_FINA_COLUMNS = (
    ("ts_code", "ci.symbol"),
    ("end_date", "c.end_date"),
    ("ann_date", "c.ann_date"),
    ("eps", "c.basic_eps"),
    ("dt_eps", "c.dt_eps"),
    ("basic_eps_yoy", "NULL"),
    ("bps", "c.bps"),
    ("ocfps", "c.ocfps"),
    ("cfps", "c.cfps"),
    ("gross_margin", "NULL"),
    ("grossprofit_margin", "c.grossprofit_margin"),
    ("netprofit_margin", "c.netprofit_margin"),
    ("roe", "c.roe"),
    ("roe_dt", "c.roe_dt"),
    ("roe_waa", "c.roe_waa"),
    ("roe_yearly", "NULL"),
    ("roe_yoy", "NULL"),
    ("roa", "c.roa"),
    ("roa_yearly", "NULL"),
    ("ar_turn", "c.ar_turnover"),
    ("assets_turn", "c.assets_turn"),
    ("debt_to_assets", "c.debt_to_assets"),
    ("current_ratio", "c.current_ratio"),
    ("quick_ratio", "c.quick_ratio"),
    ("op_yoy", "c.op_yoy"),
    ("or_yoy", "c.or_yoy"),
    ("tr_yoy", "NULL"),
    ("netprofit_yoy", "c.netprofit_yoy"),
    ("dt_netprofit_yoy", "NULL"),
    ("assets_yoy", "NULL"),
    ("eqt_yoy", "c.equity_yoy"),
)

_A_FINA_COMPARABLE = (
    "ann_date", "eps", "dt_eps", "bps", "ocfps", "cfps",
    "grossprofit_margin", "netprofit_margin", "roe", "roe_dt", "roe_waa",
    "roa", "ar_turn", "assets_turn", "debt_to_assets", "current_ratio",
    "quick_ratio", "op_yoy", "or_yoy", "netprofit_yoy", "eqt_yoy",
)

_HK_FINA_COLUMNS = (
    ("ts_code", "ci.symbol"),
    ("end_date", "c.end_date"),
    ("name", "ci.name"),
    ("report_type", "NULL"),
    ("std_report_date", "NULL"),
    ("operate_income", "NULL"),
    ("operate_income_yoy", "c.or_yoy"),
    ("operate_income_qoq", "NULL"),
    ("gross_profit", "NULL"),
    ("gross_profit_yoy", "NULL"),
    ("gross_profit_ratio", "c.grossprofit_margin"),
    ("holder_profit", "NULL"),
    ("holder_profit_yoy", "c.netprofit_yoy"),
    ("basic_eps", "c.basic_eps"),
    ("diluted_eps", "c.dt_eps"),
    ("eps_ttm", "NULL"),
    ("bps", "c.bps"),
    ("per_oi", "NULL"),
    ("per_netcash_operate", "c.ocfps"),
)

_HK_FINA_COMPARABLE = (
    "operate_income_yoy", "gross_profit_ratio", "holder_profit_yoy",
    "basic_eps", "diluted_eps", "bps", "per_netcash_operate",
)

_US_FINA_COLUMNS = (
    ("ts_code", "ci.code"),
    ("end_date", "c.end_date"),
    ("security_name_abbr", "ci.name"),
    ("report_type", "NULL"),
    ("ind_type", "NULL"),
    ("date_type", "NULL"),
    ("currency", "ci.currency"),
    ("notice_date", "c.ann_date"),
    ("operate_income", "NULL"),
    ("operate_income_yoy", "c.or_yoy"),
    ("gross_profit", "NULL"),
    ("gross_profit_yoy", "NULL"),
    ("parent_holder_netprofit", "NULL"),
    ("parent_holder_netprofit_yoy", "c.netprofit_yoy"),
    ("basic_eps", "c.basic_eps"),
    ("diluted_eps", "c.dt_eps"),
    ("gross_profit_ratio", "c.grossprofit_margin"),
    ("net_profit_ratio", "c.netprofit_margin"),
    ("roe_avg", "c.roe"),
    ("roa", "c.roa"),
)

_US_FINA_COMPARABLE = (
    "notice_date", "operate_income_yoy", "parent_holder_netprofit_yoy",
    "basic_eps", "diluted_eps", "gross_profit_ratio", "net_profit_ratio",
    "roe_avg", "roa",
)

_ETF_DAILY_COLUMNS = (
    ("ts_code", "ci.symbol"),
    ("trade_date", "k.trade_date"),
    ("open", "k.open"),
    ("high", "k.high"),
    ("low", "k.low"),
    ("close", "k.close"),
    ("pre_close", "k.pre_close"),
    ("change", "k.change"),
    ("pct_chg", "k.pct_chg"),
    ("vol", "k.vol"),
    ("amount", "k.amount"),
)

_ETF_DAILY_COMPARABLE = tuple(name for name, _expr in _ETF_DAILY_COLUMNS[2:])

_SW_SECTOR_COLUMNS = (
    ("ts_code", "ci.symbol"),
    ("trade_date", "k.trade_date"),
    ("name", "ci.name"),
    ("open", "k.open"),
    ("low", "k.low"),
    ("high", "k.high"),
    ("close", "k.close"),
    ("change", "k.change"),
    ("pct_change", "k.pct_chg"),
    ("vol", "k.vol"),
    ("amount", "k.amount"),
    ("pe", "b.pe"),
    ("pb", "b.pb"),
    ("float_mv", "b.circ_mv"),
    ("total_mv", "b.total_mv"),
)

_SW_SECTOR_COMPARABLE = tuple(name for name, _expr in _SW_SECTOR_COLUMNS[2:])

CANONICAL_SPECS: dict[str, CanonicalSpec] = {
    "a_daily": CanonicalSpec(
        "market_daily_kline", "c",
        tuple((name, expr.format(symbol="ci.symbol")) for name, expr in _DAILY_COLUMNS),
        _DAILY_COMPARABLE, "A",
    ),
    "hk_daily": CanonicalSpec(
        "market_daily_kline", "c",
        tuple((name, expr.format(symbol="ci.symbol")) for name, expr in _DAILY_COLUMNS),
        _DAILY_COMPARABLE, "HK",
    ),
    "us_daily": CanonicalSpec(
        "market_daily_kline", "c",
        (
            ("ts_code", "ci.code"), ("trade_date", "c.trade_date"),
            ("close", "c.close"), ("open", "c.open"), ("high", "c.high"),
            ("low", "c.low"), ("pre_close", "c.pre_close"),
            ("pct_change", "c.pct_chg"), ("vol", "c.vol"),
            ("amount", "c.amount"), ("vwap", "c.vwap"),
        ),
        ("close", "open", "high", "low", "pre_close", "pct_change", "vol", "amount", "vwap"),
        "US",
    ),
    "a_daily_basic": CanonicalSpec(
        "market_daily_basic", "c", _DAILY_BASIC_COLUMNS,
        tuple(name for name, _expr in _DAILY_BASIC_COLUMNS[2:]), "A",
    ),
    "adj_factor": CanonicalSpec(
        "market_adj_factor", "c",
        (("ts_code", "ci.symbol"), ("trade_date", "c.trade_date"),
         ("adj_factor", "c.adj_factor")),
        ("adj_factor",), "ANY",
    ),
    "a_fina_indicator": CanonicalSpec(
        "fundamental_fina_indicator", "c", _A_FINA_COLUMNS,
        _A_FINA_COMPARABLE, "A",
    ),
    "hk_fina_indicator": CanonicalSpec(
        "fundamental_fina_indicator", "c", _HK_FINA_COLUMNS,
        _HK_FINA_COMPARABLE, "HK",
    ),
    "us_fina_indicator": CanonicalSpec(
        "fundamental_fina_indicator", "c", _US_FINA_COLUMNS,
        _US_FINA_COMPARABLE, "US",
    ),
    "sw_sector_daily": CanonicalSpec(
        "market_daily_kline", "k",
        _SW_SECTOR_COLUMNS,
        _SW_SECTOR_COMPARABLE,
        "SW",
    ),
    "etf_daily": CanonicalSpec(
        "market_daily_kline", "k",
        _ETF_DAILY_COLUMNS,
        _ETF_DAILY_COMPARABLE,
        "ETF",
    ),
}

LEGACY_LOCAL_TABLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "etf_daily": (
        "etf_daily",
        (
            "ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
            "change", "pct_chg", "vol", "amount",
        ),
    ),
}

LOCAL_DATE_COL = {**TABLE_DATE_COL, "etf_daily": "trade_date"}

UNSUPPORTED_CANONICAL = {
    "fund_nav": "fund_nav_daily 尚未创建/接线（待 Phase 1-5/2）",
}


def get_read_source() -> ReadSource:
    raw = (os.environ.get("FIN_DATA_READ_SOURCE") or DEFAULT_READ_SOURCE).strip().lower()
    if raw in VALID_READ_SOURCES:
        return raw  # type: ignore[return-value]
    if raw not in _INVALID_VALUES_LOGGED:
        log.error("invalid FIN_DATA_READ_SOURCE=%r; falling back to shadow", raw)
        _INVALID_VALUES_LOGGED.add(raw)
    return DEFAULT_READ_SOURCE


def canonical_supported(source: str) -> bool:
    return source in CANONICAL_SPECS


def canonical_table(source: str) -> str | None:
    spec = CANONICAL_SPECS.get(source)
    return spec.table if spec else None


def _compact_date(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y%m%d")
    text = str(value)
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10].replace("-", "")
    return text.replace("-", "")[:8] if len(text) >= 8 else text


def _iso_date(value: str | None) -> str | None:
    if not value:
        return value
    compact = value.replace("-", "")
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
    return value


def _row_dict(row: Any, columns: list[str]) -> dict[str, Any]:
    if isinstance(row, dict):
        return {column: row.get(column) for column in columns}
    try:
        return {column: row[column] for column in columns}
    except (KeyError, TypeError):
        return {column: row[idx] for idx, column in enumerate(columns)}


def _normalize_output_row(source: str, row: dict[str, Any]) -> dict[str, Any]:
    date_columns = {LOCAL_DATE_COL.get(source, "trade_date"), "ann_date", "notice_date", "std_report_date"}
    return {
        key: _compact_date(value) if key in date_columns and value is not None else value
        for key, value in row.items()
    }


def _market_predicate(spec: CanonicalSpec, ts_code: str | None) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if spec.market == "A":
        clauses.append("ci.market IN ('SH','SZ','BJ')")
        if ts_code:
            clauses.append("ci.symbol = %s")
            params.append(ts_code.upper())
    elif spec.market == "HK":
        clauses.append("ci.market = 'HK'")
        if ts_code:
            clauses.append("ci.symbol = %s")
            params.append(ts_code.upper())
    elif spec.market == "US":
        clauses.append("ci.market = 'US'")
        if ts_code:
            clauses.append("ci.code = %s")
            params.append(ts_code.upper().removesuffix(".US"))
    elif spec.market == "SW":
        clauses.append("ci.asset_type = 'SW_INDEX'")
        if ts_code:
            clauses.append("ci.symbol = %s")
            params.append(ts_code.upper())
    elif spec.market == "ETF":
        clauses.append("ci.asset_type IN ('ETF','LOF','REIT')")
        if ts_code:
            clauses.append("ci.symbol = %s")
            params.append(ts_code.upper())
    elif ts_code:
        code = ts_code.upper()
        if code.endswith((".SH", ".SZ", ".BJ", ".HK", ".US")):
            clauses.append("ci.symbol = %s")
            params.append(code)
        else:
            clauses.extend(("ci.market = 'US'", "ci.code = %s"))
            params.append(code)
    return " AND ".join(clauses), params


def query_canonical_rows(
    source: str,
    *,
    ts_code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    dates: list[str] | None = None,
    limit: int | None = None,
    descending: bool = True,
) -> list[dict[str, Any]]:
    spec = CANONICAL_SPECS.get(source)
    if spec is None:
        raise ValueError(UNSUPPORTED_CANONICAL.get(source, f"unknown source: {source}"))
    date_col = LOCAL_DATE_COL.get(source, "trade_date")
    output_columns = [name for name, _expr in spec.columns]
    projection = ", ".join(f"{expr} AS {name}" for name, expr in spec.columns)

    if source == "sw_sector_daily":
        sql = (
            f"SELECT {projection} FROM {spec.table} {spec.alias} "
            "JOIN core_instruments ci ON ci.id = k.instrument_id "
            "LEFT JOIN market_daily_basic b "
            "ON b.instrument_id = k.instrument_id AND b.trade_date = k.trade_date"
        )
        date_ref = "k.trade_date"
    elif source == "etf_daily":
        sql = (
            f"SELECT {projection} FROM {spec.table} {spec.alias} "
            "JOIN core_instruments ci ON ci.id = k.instrument_id"
        )
        date_ref = "k.trade_date"
    else:
        sql = (
            f"SELECT {projection} FROM {spec.table} {spec.alias} "
            "JOIN core_instruments ci ON ci.id = c.instrument_id"
        )
        date_ref = f"c.{date_col}"

    clauses: list[str] = []
    params: list[Any] = []
    market_sql, market_params = _market_predicate(spec, ts_code)
    if market_sql:
        clauses.append(market_sql)
        params.extend(market_params)
    if dates:
        clauses.append(f"{date_ref} IN ({', '.join(['%s'] * len(dates))})")
        params.extend(_iso_date(item) for item in dates)
    else:
        if start_date:
            clauses.append(f"{date_ref} >= %s")
            params.append(_iso_date(start_date))
        if end_date:
            clauses.append(f"{date_ref} <= %s")
            params.append(_iso_date(end_date))
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    direction = "DESC" if descending else "ASC"
    order_symbol = spec.columns[0][1]
    sql += f" ORDER BY {date_ref} {direction}, {order_symbol} {direction}"
    if limit:
        sql += " LIMIT %s"
        params.append(limit)

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(sql, tuple(params))
        return [
            _normalize_output_row(source, _row_dict(row, output_columns))
            for row in cur.fetchall()
        ]
    finally:
        conn.close()


def query_mirror_rows(
    source: str,
    *,
    ts_code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    dates: list[str] | None = None,
    limit: int | None = None,
    descending: bool = True,
) -> list[dict[str, Any]]:
    if source in TABLE_COLS:
        table, columns = TABLE_COLS[source]
    elif source in LEGACY_LOCAL_TABLES:
        table, columns = LEGACY_LOCAL_TABLES[source]
    else:
        raise ValueError(f"unknown source: {source}")
    date_col = LOCAL_DATE_COL.get(source, "trade_date")
    clauses: list[str] = []
    params: list[Any] = []
    if ts_code:
        clauses.append("ts_code = %s")
        params.append(ts_code)
    if dates:
        clauses.append(f"{date_col} IN ({', '.join(['%s'] * len(dates))})")
        params.extend(item.replace("-", "") for item in dates)
    else:
        if start_date:
            clauses.append(f"{date_col} >= %s")
            params.append(start_date.replace("-", ""))
        if end_date:
            clauses.append(f"{date_col} <= %s")
            params.append(end_date.replace("-", ""))
    sql = f"SELECT {', '.join(columns)} FROM {table}"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    direction = "DESC" if descending else "ASC"
    sql += f" ORDER BY {date_col} {direction}, ts_code {direction}"
    if limit:
        sql += " LIMIT %s"
        params.append(limit)
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(sql, tuple(params))
        return [
            _normalize_output_row(source, _row_dict(row, columns))
            for row in cur.fetchall()
        ]
    finally:
        conn.close()


def _key(source: str, row: dict[str, Any]) -> tuple[str, str]:
    return (
        str(row.get("ts_code") or "").upper(),
        str(_compact_date(row.get(LOCAL_DATE_COL.get(source, "trade_date"))) or ""),
    )


def _values_equal(source: str, column: str, left: Any, right: Any) -> bool:
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, (int, float, Decimal)) and isinstance(right, (int, float, Decimal)):
        lf, rf = float(left), float(right)
        if not math.isfinite(lf) or not math.isfinite(rf):
            return (math.isnan(lf) and math.isnan(rf)) or lf == rf
        if column == "vol" and source in {"a_daily", "hk_daily"}:
            return round(lf) == round(rf)
        return math.isclose(lf, rf, rel_tol=1e-9, abs_tol=1e-8)
    return str(left).strip() == str(right).strip()


def _row_compact_date(source: str, row: dict[str, Any]) -> str:
    raw = _compact_date(row.get(LOCAL_DATE_COL.get(source, "trade_date")))
    return str(raw or "")


def align_capped_sides(
    source: str,
    mirror_rows: list[dict[str, Any]],
    canonical_rows: list[dict[str, Any]],
    limit: int | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Drop dates older than the shared floor when either side hit ``limit``.

    Callers such as onepage pass ``limit=250`` (display) or ``750`` (kline).
    Canonical applies that as ``ORDER BY date DESC LIMIT n``. Mirror in
    ``get_or_fetch`` has no SQL limit and is sliced in Python, so the two
    "latest N" sets can start on different dates when one side has holes.
    Rows strictly older than the newer of those floors are cap artifacts.
    They are counted as ``cap_excluded`` and are not missing or canonical-only.
    """
    if not limit or limit <= 0:
        return list(mirror_rows), list(canonical_rows), 0

    def _oldest(rows: list[dict[str, Any]]) -> str:
        dates = [day for row in rows if (day := _row_compact_date(source, row))]
        return min(dates) if dates else ""

    floors: list[str] = []
    if len(mirror_rows) >= limit:
        oldest = _oldest(mirror_rows)
        if oldest:
            floors.append(oldest)
    if len(canonical_rows) >= limit:
        oldest = _oldest(canonical_rows)
        if oldest:
            floors.append(oldest)
    if not floors:
        return list(mirror_rows), list(canonical_rows), 0
    floor = max(floors)

    def _keep(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
        kept: list[dict[str, Any]] = []
        dropped = 0
        for row in rows:
            day = _row_compact_date(source, row)
            if day and day < floor:
                dropped += 1
                continue
            kept.append(row)
        return kept, dropped

    mirror_kept, mirror_dropped = _keep(mirror_rows)
    canonical_kept, canonical_dropped = _keep(canonical_rows)
    return mirror_kept, canonical_kept, mirror_dropped + canonical_dropped


def compare_rows(
    source: str,
    mirror_rows: list[dict[str, Any]],
    canonical_rows: list[dict[str, Any]],
    limit: int | None = None,
) -> dict[str, Any]:
    """Compare one window.

    Blocking counts (``missing_in_canonical``, ``value_diff``) are the latest
    trade date in the aligned key set only. Older mirror gaps and
    ``canonical_only`` (holes in the old mirror table) stay in the judgment
    sample and do not make ``day_ok`` false. ``mirror_count`` /
    ``canonical_count`` stay the fetched lengths, so a 250-vs-262 cap is still
    visible. ``a_daily`` and ``hk_daily`` share this function.
    """
    spec = CANONICAL_SPECS[source]
    fetched_mirror = len(mirror_rows)
    fetched_canonical = len(canonical_rows)
    aligned_mirror, aligned_canonical, cap_excluded = align_capped_sides(
        source, mirror_rows, canonical_rows, limit,
    )
    mirror_by_key = {_key(source, row): row for row in aligned_mirror}
    canonical_by_key = {_key(source, row): row for row in aligned_canonical}
    mirror_keys = set(mirror_by_key)
    canonical_keys = set(canonical_by_key)
    common = mirror_keys & canonical_keys
    differing: list[tuple[tuple[str, str], list[str]]] = []
    for key in sorted(common):
        fields = [
            column for column in spec.comparable
            if not _values_equal(
                source, column,
                mirror_by_key[key].get(column), canonical_by_key[key].get(column),
            )
        ]
        if fields:
            differing.append((key, fields))

    session_dates = [key[1] for key in (mirror_keys | canonical_keys) if key[1]]
    session_date = max(session_dates) if session_dates else None
    missing_keys = sorted(mirror_keys - canonical_keys)
    canonical_only_keys = sorted(canonical_keys - mirror_keys)
    same_day_missing = [key for key in missing_keys if key[1] == session_date]
    historical_missing = [key for key in missing_keys if key[1] != session_date]
    same_day_diffs = [item for item in differing if item[0][1] == session_date]
    historical_diffs = [item for item in differing if item[0][1] != session_date]
    day_ok = not same_day_missing and not same_day_diffs

    def _value_sample(key: tuple[str, str], fields: list[str]) -> dict[str, Any]:
        return {
            "kind": "value_diff",
            "key": list(key),
            "fields": {
                field: {
                    "mirror": mirror_by_key[key].get(field),
                    "canonical": canonical_by_key[key].get(field),
                }
                for field in fields[:3]
            },
        }

    judgment = {
        "kind": "judgment",
        "session_date": session_date,
        "day_ok": day_ok,
        "same_day_missing": len(same_day_missing),
        "same_day_value_diff": len(same_day_diffs),
        "historical_missing": len(historical_missing),
        "historical_value_diff": len(historical_diffs),
        "canonical_only": len(canonical_only_keys),
        "cap_excluded": cap_excluded,
        "mirror_fetched": fetched_mirror,
        "canonical_fetched": fetched_canonical,
        "limit": limit,
    }
    examples: list[dict[str, Any]] = []
    for key in same_day_missing:
        examples.append({"kind": "missing_in_canonical", "key": list(key), "scope": "session"})
        if len(examples) == 3:
            break
    if len(examples) < 3:
        for key, fields in same_day_diffs:
            examples.append(_value_sample(key, fields))
            if len(examples) == 3:
                break
    if len(examples) < 3:
        for key in historical_missing:
            examples.append({"kind": "missing_in_canonical", "key": list(key), "scope": "historical"})
            if len(examples) == 3:
                break
    if len(examples) < 3:
        for key, fields in historical_diffs:
            sample = _value_sample(key, fields)
            sample["scope"] = "historical"
            examples.append(sample)
            if len(examples) == 3:
                break
    if len(examples) < 3:
        for key in canonical_only_keys:
            examples.append({"kind": "canonical_only_improvement", "key": list(key)})
            if len(examples) == 3:
                break

    return {
        "mirror_count": fetched_mirror,
        "canonical_count": fetched_canonical,
        "matched": len(common) - len(differing),
        "missing_in_canonical": len(same_day_missing),
        "canonical_only": len(canonical_only_keys),
        "value_diff": len(same_day_diffs),
        "samples": [judgment, *examples],
        "day_ok": day_ok,
        "session_date": session_date,
        "same_day_missing": len(same_day_missing),
        "same_day_value_diff": len(same_day_diffs),
        "historical_missing": len(historical_missing),
        "historical_value_diff": len(historical_diffs),
        "cap_excluded": cap_excluded,
    }


def _json_default(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return repr(value)


def _write_audit(
    *,
    source: str,
    path: str,
    mode: str,
    ts_code: str | None,
    start_date: str | None,
    end_date: str | None,
    status: str,
    metrics: dict[str, Any],
    duration_ms: int,
    error: str | None = None,
) -> None:
    if (os.environ.get("FIN_DATA_SHADOW_AUDIT_ENABLED") or "1").strip().lower() in {
        "0", "false", "off", "no",
    }:
        return
    sql = f"""
        INSERT INTO {AUDIT_TABLE} (
            route_path, source_key, read_mode, ts_code, window_start, window_end,
            mirror_count, canonical_count, matched, missing_in_canonical,
            canonical_only, value_diff, status, samples_json, error_message,
            duration_ms
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """
    values = (
        path[:191], source[:64], mode[:16], ts_code[:64] if ts_code else None,
        start_date, end_date,
        int(metrics.get("mirror_count", 0)), int(metrics.get("canonical_count", 0)),
        int(metrics.get("matched", 0)), int(metrics.get("missing_in_canonical", 0)),
        int(metrics.get("canonical_only", 0)), int(metrics.get("value_diff", 0)),
        status[:32],
        json.dumps(metrics.get("samples", []), ensure_ascii=False, default=_json_default),
        error[:500] if error else None, max(0, duration_ms),
    )
    conn = get_connection()
    try:
        conn.cursor().execute(sql, values)
        conn.commit()
    finally:
        conn.close()


def _safe_write_audit(**kwargs: Any) -> None:
    try:
        _write_audit(**kwargs)
    except Exception as ex:  # noqa: BLE001
        log.warning("shadow audit write failed source=%s path=%s err=%r",
                    kwargs.get("source"), kwargs.get("path"), ex)


def start_shadow_probe(
    source: str,
    *,
    path: str,
    ts_code: str | None,
    start_date: str | None,
    end_date: str | None,
    dates: list[str] | None = None,
    limit: int | None = None,
    descending: bool = True,
) -> ShadowProbe | None:
    if get_read_source() != "shadow":
        return None
    started = monotonic()
    if not canonical_supported(source):
        return ShadowProbe(
            source, path, ts_code, start_date, end_date, started, None,
            UNSUPPORTED_CANONICAL.get(source, "canonical mapping unavailable"),
            limit,
        )
    future = _SHADOW_POOL.submit(
        query_canonical_rows,
        source,
        ts_code=ts_code,
        start_date=start_date,
        end_date=end_date,
        dates=dates,
        limit=limit,
        descending=descending,
    )
    return ShadowProbe(
        source, path, ts_code, start_date, end_date, started, future, limit=limit,
    )


def finish_shadow_probe(probe: ShadowProbe | None, mirror_rows: list[dict[str, Any]]) -> None:
    if probe is None:
        return
    duration_ms = int((monotonic() - probe.started) * 1000)
    if probe.unsupported_reason:
        _safe_write_audit(
            source=probe.source, path=probe.path, mode="shadow",
            ts_code=probe.ts_code, start_date=probe.start_date, end_date=probe.end_date,
            status="SKIPPED_UNSUPPORTED",
            metrics={"mirror_count": len(mirror_rows)}, duration_ms=duration_ms,
            error=probe.unsupported_reason,
        )
        return
    timeout_s = max(0.1, float(os.environ.get("FIN_DATA_SHADOW_TIMEOUT_SECONDS", "3")))
    try:
        canonical_rows = probe.future.result(timeout=timeout_s) if probe.future else []
        metrics = compare_rows(
            probe.source, mirror_rows, canonical_rows, limit=probe.limit,
        )
        status = "PASS" if metrics["day_ok"] else "DIFF"
        _safe_write_audit(
            source=probe.source, path=probe.path, mode="shadow",
            ts_code=probe.ts_code, start_date=probe.start_date, end_date=probe.end_date,
            status=status, metrics=metrics,
            duration_ms=int((monotonic() - probe.started) * 1000),
        )
        log.info(
            "shadow read path=%s source=%s status=%s day_ok=%s session=%s "
            "same_day_missing=%d same_day_value_diff=%d historical_missing=%d "
            "canonical_only=%d cap_excluded=%d",
            probe.path, probe.source, status, metrics["day_ok"], metrics["session_date"],
            metrics["same_day_missing"], metrics["same_day_value_diff"],
            metrics["historical_missing"], metrics["canonical_only"], metrics["cap_excluded"],
        )
    except TimeoutError:
        if probe.future:
            probe.future.cancel()
        _safe_write_audit(
            source=probe.source, path=probe.path, mode="shadow",
            ts_code=probe.ts_code, start_date=probe.start_date, end_date=probe.end_date,
            status="ERROR", metrics={"mirror_count": len(mirror_rows)},
            duration_ms=int((monotonic() - probe.started) * 1000),
            error=f"canonical shadow query timed out after {timeout_s:.1f}s",
        )
    except Exception as ex:  # noqa: BLE001
        _safe_write_audit(
            source=probe.source, path=probe.path, mode="shadow",
            ts_code=probe.ts_code, start_date=probe.start_date, end_date=probe.end_date,
            status="ERROR", metrics={"mirror_count": len(mirror_rows)},
            duration_ms=int((monotonic() - probe.started) * 1000), error=repr(ex),
        )
        log.warning("canonical shadow query failed source=%s path=%s err=%r",
                    probe.source, probe.path, ex)


def read_local_rows(
    source: str,
    *,
    path: str,
    ts_code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    dates: list[str] | None = None,
    limit: int | None = None,
    descending: bool = True,
) -> list[dict[str, Any]]:
    """Read a local source without upstream fetch, honoring the three-state flag."""
    mode = get_read_source()
    if mode == "canonical" and canonical_supported(source):
        return query_canonical_rows(
            source, ts_code=ts_code, start_date=start_date, end_date=end_date,
            dates=dates, limit=limit, descending=descending,
        )
    probe = start_shadow_probe(
        source, path=path, ts_code=ts_code, start_date=start_date,
        end_date=end_date, dates=dates, limit=limit, descending=descending,
    )
    rows = query_mirror_rows(
        source, ts_code=ts_code, start_date=start_date, end_date=end_date,
        dates=dates, limit=limit, descending=descending,
    )
    if mode == "canonical" and not canonical_supported(source):
        _safe_write_audit(
            source=source, path=path, mode="canonical", ts_code=ts_code,
            start_date=start_date, end_date=end_date, status="FALLBACK_UNSUPPORTED",
            metrics={"mirror_count": len(rows)}, duration_ms=0,
            error=UNSUPPORTED_CANONICAL.get(source, "canonical mapping unavailable"),
        )
    finish_shadow_probe(probe, rows)
    return rows


def source_relation(source: str) -> str:
    """Return a read relation for legacy aggregate SQL that cannot use row helpers.

    Shadow intentionally returns mirror here.  Supported aggregate paths should
    still perform one explicit ``read_local_rows`` comparison in their serving
    function; this helper only keeps their date discovery aligned with the flag.
    """
    mode = get_read_source()
    if mode != "canonical" or not canonical_supported(source):
        if source in TABLE_COLS:
            return TABLE_COLS[source][0]
        if source in LEGACY_LOCAL_TABLES:
            return LEGACY_LOCAL_TABLES[source][0]
        return TABLE_COLS[source][0]
    spec = CANONICAL_SPECS[source]
    projection = ", ".join(f"{expr} AS {name}" for name, expr in spec.columns)
    market_sql, _params = _market_predicate(spec, None)
    if source == "sw_sector_daily":
        sql = (
            f"SELECT {projection} FROM {spec.table} k "
            "JOIN core_instruments ci ON ci.id=k.instrument_id "
            "LEFT JOIN market_daily_basic b "
            "ON b.instrument_id=k.instrument_id AND b.trade_date=k.trade_date"
        )
    elif source == "etf_daily":
        sql = (
            f"SELECT {projection} FROM {spec.table} k "
            "JOIN core_instruments ci ON ci.id=k.instrument_id"
        )
    else:
        sql = (
            f"SELECT {projection} FROM {spec.table} c "
            "JOIN core_instruments ci ON ci.id=c.instrument_id"
        )
    if market_sql:
        sql += f" WHERE {market_sql}"
    return f"({sql}) AS read_source_{source}"
