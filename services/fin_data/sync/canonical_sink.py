"""Canonical write sink for the Tushare localization transition.

Callers write the mirror row first, then invoke this sink on the same
connection.  Canonical DML is isolated by a savepoint: a canonical failure
rolls back only that savepoint, records a replayable ``shadow_write_audit``
row, and returns ``status="failed"`` without raising.  HK/US callers may still
commit the mirror write.  A-share daily triad callers (``a_daily``,
``a_daily_basic``, ``adj_factor``) must not: product truth is ``market_*``,
so a failed canonical upsert has to roll the mirror DML back as well.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from core.db_connection import execute_schema, get_connection
from core.symbol_utils import SymbolError, instrument_in_expected_types, parse_ts_code

log = logging.getLogger("fin-data.canonical-sink")

ConnectionFactory = Callable[[], Any]
WRITE_CHUNK_SIZE = 500
AUDIT_TABLE = "shadow_write_audit"

SHADOW_WRITE_AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS shadow_write_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ingest_run_id TEXT NOT NULL,
    source_key TEXT NOT NULL,
    lineage_source TEXT NOT NULL,
    mirror_table TEXT,
    canonical_table TEXT,
    status TEXT NOT NULL,
    row_count INTEGER NOT NULL DEFAULT 0,
    mapped_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    error_class TEXT,
    error_message TEXT,
    payload_json TEXT,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at DATETIME
);
CREATE INDEX IF NOT EXISTS idx_shadow_write_status_created
ON shadow_write_audit(status, created_at);
CREATE INDEX IF NOT EXISTS idx_shadow_write_run
ON shadow_write_audit(ingest_run_id);
"""


@dataclass(frozen=True)
class CanonicalWriteResult:
    source_key: str
    canonical_table: str | None
    attempted: int
    mapped: int
    written: int
    skipped: int
    status: str
    ingest_run_id: str
    audit_id: int | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass(frozen=True)
class _Instrument:
    instrument_id: int
    symbol: str
    code: str
    market: str
    instrument_type: str | None
    asset_type: str | None = None
    governance_flag: str | None = None


@dataclass(frozen=True)
class _SourceSpec:
    table: str
    date_column: str
    key_columns: tuple[str, ...]
    business_columns: tuple[str, ...]
    expected_markets: frozenset[str] | None
    expected_types: frozenset[str] | None = None
    preserve_non_null: bool = False
    include_lineage: bool = True


_KLINE_COLUMNS = (
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change",
    "pct_chg",
    "vol",
    "amount",
    "vwap",
    "cached_at",
)
_DAILY_BASIC_COLUMNS = (
    "close",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dv_ratio",
    "dv_ttm",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
)
_FINA_COLUMNS = (
    "ann_date",
    "roe",
    "roa",
    "roe_dt",
    "roe_waa",
    "grossprofit_margin",
    "netprofit_margin",
    "ebit_of_gr",
    "npta",
    "debt_to_assets",
    "current_ratio",
    "quick_ratio",
    "debt_to_eqt",
    "inventory_turnover",
    "ar_turnover",
    "assets_turn",
    "ca_turn",
    "cashflow_ratio",
    "ocfps",
    "cfps",
    "fcff",
    "yoy_netprofit",
    "yoy_revenue",
    "netprofit_yoy",
    "or_yoy",
    "op_yoy",
    "equity_yoy",
    "basic_eps",
    "dt_eps",
    "bps",
    "q_roe",
    "cached_at",
)
_STATEMENT_COLUMNS = (
    "ann_date",
    "comp_type",
    "basic_eps",
    "diluted_eps",
    "revenue",
    "total_revenue",
    "operate_profit",
    "n_income",
    "net_income",
    "net_income_attr",
    "total_assets",
    "total_liab",
    "total_hldr_eqy_exc_min_int",
    "n_cashflow_act",
    "n_cashflow_inv_act",
    "n_cash_flows_fnc_act",
    "items_json",
    "currency",
    "cached_at",
)

_SPECS: dict[str, _SourceSpec] = {
    "a_daily": _SourceSpec(
        "market_daily_kline",
        "trade_date",
        ("instrument_id", "trade_date"),
        _KLINE_COLUMNS,
        frozenset({"SH", "SZ", "BJ"}),
    ),
    "hk_daily": _SourceSpec(
        "market_daily_kline",
        "trade_date",
        ("instrument_id", "trade_date"),
        _KLINE_COLUMNS,
        frozenset({"HK"}),
    ),
    "us_daily": _SourceSpec(
        "market_daily_kline",
        "trade_date",
        ("instrument_id", "trade_date"),
        _KLINE_COLUMNS,
        frozenset({"US"}),
    ),
    "etf_daily": _SourceSpec(
        "market_daily_kline",
        "trade_date",
        ("instrument_id", "trade_date"),
        _KLINE_COLUMNS,
        frozenset({"SH", "SZ", "BJ"}),
        frozenset({"ETF", "LOF", "REIT"}),
    ),
    "sw_sector_daily_kline": _SourceSpec(
        "market_daily_kline",
        "trade_date",
        ("instrument_id", "trade_date"),
        _KLINE_COLUMNS,
        frozenset({"SI"}),
        frozenset({"SW_INDEX"}),
    ),
    "sw_sector_daily_basic": _SourceSpec(
        "market_daily_basic",
        "trade_date",
        ("instrument_id", "trade_date"),
        _DAILY_BASIC_COLUMNS,
        frozenset({"SI"}),
        frozenset({"SW_INDEX"}),
    ),
    # preserve_non_null：缺键或显式 NULL 不覆盖已有业务列。lineage 仍整列更新。
    # 申万 sw_sector_daily_basic 仍允许把 ps_ttm / turnover_rate_f 写成空，
    # 但那只落到 SI 指数，不和沪深京个股共用 instrument_id。
    "a_daily_basic": _SourceSpec(
        "market_daily_basic",
        "trade_date",
        ("instrument_id", "trade_date"),
        _DAILY_BASIC_COLUMNS,
        frozenset({"SH", "SZ", "BJ"}),
        preserve_non_null=True,
    ),
    "adj_factor": _SourceSpec(
        "market_adj_factor",
        "trade_date",
        ("instrument_id", "trade_date"),
        ("adj_factor",),
        None,
    ),
    "a_fina_indicator": _SourceSpec(
        "fundamental_fina_indicator",
        "end_date",
        ("instrument_id", "end_date"),
        _FINA_COLUMNS,
        frozenset({"SH", "SZ", "BJ"}),
        preserve_non_null=True,
    ),
    "hk_fina_indicator": _SourceSpec(
        "fundamental_fina_indicator",
        "end_date",
        ("instrument_id", "end_date"),
        _FINA_COLUMNS,
        frozenset({"HK"}),
        preserve_non_null=True,
    ),
    "us_fina_indicator": _SourceSpec(
        "fundamental_fina_indicator",
        "end_date",
        ("instrument_id", "end_date"),
        _FINA_COLUMNS,
        frozenset({"US"}),
        preserve_non_null=True,
    ),
    **{
        source_key: _SourceSpec(
            "fundamental_financial_statement",
            "end_date",
            ("instrument_id", "report_type", "end_date", "statement_type"),
            _STATEMENT_COLUMNS,
            markets,
            include_lineage=False,
        )
        for source_key, markets in (
            ("a_income", frozenset({"SH", "SZ", "BJ"})),
            ("a_balancesheet", frozenset({"SH", "SZ", "BJ"})),
            ("a_cashflow", frozenset({"SH", "SZ", "BJ"})),
            ("hk_income", frozenset({"HK"})),
            ("hk_balancesheet", frozenset({"HK"})),
            ("hk_cashflow", frozenset({"HK"})),
            ("us_income", frozenset({"US"})),
            ("us_balancesheet", frozenset({"US"})),
            ("us_cashflow", frozenset({"US"})),
        )
    },
}

UNSUPPORTED_SOURCES = {
    "fund_nav": "fund_nav_daily 尚未落地，Phase 2 接线",
}

_DEFAULT_MARKET = {
    "hk_daily": "HK",
    "hk_fina_indicator": "HK",
    "us_daily": "US",
    "us_fina_indicator": "US",
    "hk_income": "HK",
    "hk_balancesheet": "HK",
    "hk_cashflow": "HK",
    "us_income": "US",
    "us_balancesheet": "US",
    "us_cashflow": "US",
}

_LINEAGE_COLUMNS = (
    "source",
    "fetched_at",
    "ingest_run_id",
    "raw_hash",
    "quality_status",
)


def ensure_canonical_sink_schema(
    connection_factory: ConnectionFactory = get_connection,
) -> None:
    conn = connection_factory()
    try:
        execute_schema(conn, SHADOW_WRITE_AUDIT_DDL)
        conn.commit()
    finally:
        conn.close()


def _json_default(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def _json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )


def _raw_hash(row: Mapping[str, Any]) -> bytes:
    return hashlib.sha256(_json(dict(row)).encode("utf-8")).digest()


def _iso_date(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    compact = str(value or "").strip().replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError(f"invalid business date: {value!r}")
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _value(row: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if row.get(name) is not None:
            return row[name]
    return None


def _symbol(source_key: str, row: Mapping[str, Any]) -> str:
    raw = row.get("ts_code") or row.get("symbol") or row.get("code")
    if not raw:
        raise SymbolError("missing ts_code/symbol/code")
    if source_key in {"sw_sector_daily", "sw_sector_daily_kline", "sw_sector_daily_basic"}:
        return str(raw).upper()
    return parse_ts_code(str(raw), _DEFAULT_MARKET.get(source_key))["symbol"]


def _instrument_rows(cur: Any, where: str, params: Sequence[Any]) -> list[Any]:
    # 先读粗类型和细类两列。只读 COALESCE 时，分类后的 instrument_type='index'
    # 会挡住 asset_type='SW_INDEX'。缺列的旧库逐级退回。
    statements = (
        "SELECT id,symbol,code,market,instrument_type,asset_type,governance_flag "
        f"FROM core_instruments WHERE {where}",
        "SELECT id,symbol,code,market,instrument_type,asset_type,"
        f"NULL AS governance_flag FROM core_instruments WHERE {where}",
        "SELECT id,symbol,code,market,NULL AS instrument_type,asset_type,"
        f"NULL AS governance_flag FROM core_instruments WHERE {where}",
        "SELECT id,symbol,code,market,NULL AS instrument_type,NULL AS asset_type,"
        f"NULL AS governance_flag FROM core_instruments WHERE {where}",
    )
    last_error: Exception | None = None
    for index, sql in enumerate(statements):
        savepoint = f"instrument_probe_{index}"
        try:
            cur.execute(f"SAVEPOINT {savepoint}")
            cur.execute(sql, params)
            rows = list(cur.fetchall())
            cur.execute(f"RELEASE SAVEPOINT {savepoint}")
            return rows
        except Exception as exc:  # noqa: BLE001 - fallback supports pre-lineage test schemas
            last_error = exc
            try:
                cur.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            except Exception:
                pass
    if last_error is not None:
        raise last_error
    return []


def _load_instruments(
    conn: Any, source_key: str, rows: Sequence[Mapping[str, Any]]
) -> tuple[dict[int, _Instrument], dict[str, _Instrument]]:
    symbols = []
    for row in rows:
        if row.get("instrument_id"):
            continue
        try:
            symbols.append(_symbol(source_key, row))
        except (SymbolError, ValueError):
            continue

    found: list[Any] = []
    cur = conn.cursor()
    for values, column in ((sorted(set(symbols)), "symbol"),):
        for offset in range(0, len(values), WRITE_CHUNK_SIZE):
            chunk = values[offset : offset + WRITE_CHUNK_SIZE]
            placeholders = ",".join(["%s"] * len(chunk))
            found.extend(_instrument_rows(cur, f"{column} IN ({placeholders})", chunk))

    by_id: dict[int, _Instrument] = {}
    by_symbol: dict[str, _Instrument] = {}
    for row in found:
        values = dict(row)
        item = _Instrument(
            instrument_id=int(values["id"]),
            symbol=str(values["symbol"]).upper(),
            code=str(values["code"]).upper(),
            market=str(values["market"]).upper(),
            instrument_type=(
                str(values["instrument_type"]) if values.get("instrument_type") else None
            ),
            asset_type=(str(values["asset_type"]) if values.get("asset_type") else None),
            governance_flag=(
                str(values["governance_flag"]) if values.get("governance_flag") else None
            ),
        )
        by_id[item.instrument_id] = item
        by_symbol[item.symbol] = item
    return by_id, by_symbol


def _validate_instrument(spec: _SourceSpec, instrument: _Instrument) -> None:
    if spec.expected_markets and instrument.market not in spec.expected_markets:
        raise ValueError(
            f"instrument {instrument.symbol} market={instrument.market} is out of scope"
        )
    flag = (instrument.governance_flag or "").strip().lower()
    if flag == "quarantine" or (instrument.instrument_type or "").strip().upper() == "QUARANTINE":
        raise ValueError(f"instrument {instrument.symbol} is quarantined")
    if spec.expected_types and not instrument_in_expected_types(
        instrument.instrument_type,
        instrument.asset_type,
        spec.expected_types,
    ):
        raise ValueError(
            f"instrument {instrument.symbol} type={instrument.instrument_type} "
            f"asset_type={instrument.asset_type} is out of scope"
        )


def _kline_values(row: Mapping[str, Any], fetched_at: str) -> dict[str, Any]:
    return {
        "open": row.get("open"),
        "high": row.get("high"),
        "low": row.get("low"),
        "close": row.get("close"),
        "pre_close": row.get("pre_close"),
        "change": row.get("change"),
        "pct_chg": _value(row, "pct_chg", "pct_change"),
        "vol": _value(row, "vol", "volume"),
        "amount": row.get("amount"),
        "vwap": row.get("vwap"),
        "cached_at": row.get("cached_at") or fetched_at,
    }


def _sw_basic_values(row: Mapping[str, Any], fetched_at: str) -> dict[str, Any]:
    return {
        "close": row.get("close"),
        "pe": row.get("pe"),
        "pe_ttm": None,
        "pb": row.get("pb"),
        "ps": None,
        "ps_ttm": None,
        "dv_ratio": None,
        "dv_ttm": None,
        "total_share": None,
        "float_share": None,
        "free_share": None,
        "total_mv": row.get("total_mv"),
        "circ_mv": _value(row, "circ_mv", "float_mv"),
        "turnover_rate": None,
        "turnover_rate_f": None,
        "volume_ratio": None,
    }


def _fina_values(row: Mapping[str, Any], fetched_at: str) -> dict[str, Any]:
    return {
        "ann_date": (
            _iso_date(_value(row, "ann_date", "notice_date"))
            if _value(row, "ann_date", "notice_date")
            else None
        ),
        # us_fina_indicator exposes both roe_avg (general companies) and roe
        # (financial-company fallback).  Prefer the average metric when both
        # are present, matching tushare_financial_backfill's canonical mapping.
        "roe": _value(row, "roe_avg", "roe"),
        "roa": row.get("roa"),
        "roe_dt": row.get("roe_dt"),
        "roe_waa": row.get("roe_waa"),
        "grossprofit_margin": _value(
            row, "grossprofit_margin", "gross_profit_ratio", "gross_margin"
        ),
        "netprofit_margin": _value(row, "netprofit_margin", "net_profit_ratio"),
        "ebit_of_gr": row.get("ebit_of_gr"),
        "npta": row.get("npta"),
        "debt_to_assets": _value(row, "debt_to_assets", "debt_asset_ratio"),
        "current_ratio": row.get("current_ratio"),
        "quick_ratio": _value(row, "quick_ratio", "speed_ratio"),
        "debt_to_eqt": row.get("debt_to_eqt"),
        "inventory_turnover": _value(row, "inventory_turnover", "inventory_tr"),
        "ar_turnover": _value(row, "ar_turnover", "ar_turn", "accounts_rece_tr"),
        "assets_turn": _value(row, "assets_turn", "total_assets_tr"),
        "ca_turn": row.get("ca_turn"),
        "cashflow_ratio": row.get("cashflow_ratio"),
        "ocfps": _value(row, "ocfps", "per_netcash_operate"),
        "cfps": row.get("cfps"),
        "fcff": row.get("fcff"),
        "yoy_netprofit": _value(
            row,
            "yoy_netprofit",
            "netprofit_yoy",
            "holder_profit_yoy",
            "parent_holder_netprofit_yoy",
        ),
        "yoy_revenue": _value(row, "yoy_revenue", "or_yoy", "operate_income_yoy"),
        "netprofit_yoy": _value(
            row,
            "netprofit_yoy",
            "holder_profit_yoy",
            "parent_holder_netprofit_yoy",
        ),
        "or_yoy": _value(row, "or_yoy", "operate_income_yoy"),
        "op_yoy": row.get("op_yoy"),
        "equity_yoy": _value(row, "equity_yoy", "eqt_yoy"),
        "basic_eps": _value(row, "basic_eps", "eps"),
        "dt_eps": _value(row, "dt_eps", "diluted_eps"),
        "bps": row.get("bps"),
        "q_roe": row.get("q_roe"),
        "cached_at": fetched_at,
    }


def _business_values(
    source_key: str, row: Mapping[str, Any], fetched_at: str
) -> dict[str, Any]:
    if source_key in {"a_daily", "hk_daily", "us_daily", "etf_daily", "sw_sector_daily_kline"}:
        return _kline_values(row, fetched_at)
    if source_key == "sw_sector_daily_basic":
        return _sw_basic_values(row, fetched_at)
    if source_key == "a_daily_basic":
        return {name: row.get(name) for name in _DAILY_BASIC_COLUMNS}
    if source_key == "adj_factor":
        return {"adj_factor": row.get("adj_factor")}
    if source_key.endswith(("_income", "_balancesheet", "_cashflow")):
        return {
            column: fetched_at if column == "cached_at" else row.get(column)
            for column in _STATEMENT_COLUMNS
        }
    return _fina_values(row, fetched_at)


def _prepare_rows(
    conn: Any,
    source_key: str,
    spec: _SourceSpec,
    rows: Sequence[Mapping[str, Any]],
    *,
    lineage_source: str,
    fetched_at: str,
    ingest_run_id: str,
    quality_status: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_id, by_symbol = _load_instruments(conn, source_key, rows)
    prepared: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for raw_row in rows:
        row = dict(raw_row)
        try:
            instrument = None
            if row.get("instrument_id"):
                instrument = by_id.get(int(row["instrument_id"]))
                if instrument is None:
                    # Backfill adapters already obtained this id from core_instruments.
                    # Trust that typed internal hand-off while still validating its
                    # market from the accompanying normalized symbol.
                    parsed = parse_ts_code(
                        str(row.get("ts_code") or row.get("symbol")),
                        _DEFAULT_MARKET.get(source_key),
                    )
                    instrument = _Instrument(
                        int(row["instrument_id"]),
                        parsed["symbol"],
                        parsed["code"],
                        parsed["market"],
                        str(row.get("instrument_type") or "") or None,
                        str(row.get("asset_type") or "") or None,
                        str(row.get("governance_flag") or "") or None,
                    )
            if instrument is None:
                instrument = by_symbol.get(_symbol(source_key, row))
            if instrument is None:
                raise ValueError("instrument is not mapped in core_instruments")
            _validate_instrument(spec, instrument)
            values = {
                key: (
                    instrument.instrument_id
                    if key == "instrument_id"
                    else _iso_date(row.get(key))
                    if key == spec.date_column
                    else row.get(key)
                )
                for key in spec.key_columns
            }
            values.update(_business_values(source_key, row, fetched_at))
            if spec.include_lineage:
                values.update(
                    {
                        "source": lineage_source,
                        "fetched_at": fetched_at,
                        "ingest_run_id": ingest_run_id,
                        "raw_hash": _raw_hash(row),
                        "quality_status": quality_status,
                    }
                )
            prepared.append(values)
        except Exception as exc:  # noqa: BLE001 - row is preserved for replay
            skipped.append({"row": row, "error": f"{type(exc).__name__}: {exc}"})
    return prepared, skipped


def _upsert_sql(spec: _SourceSpec) -> str:
    lineage_columns = _LINEAGE_COLUMNS if spec.include_lineage else ()
    columns = (*spec.key_columns, *spec.business_columns, *lineage_columns)
    column_sql = ",".join(f"`{column}`" for column in columns)
    placeholders = ",".join(["%s"] * len(columns))
    updates = []
    for column in (*spec.business_columns, *lineage_columns):
        if spec.preserve_non_null and column in spec.business_columns:
            updates.append(f"`{column}`=COALESCE(excluded.{column},`{column}`)")
        else:
            updates.append(f"`{column}`=excluded.{column}")
    keys = ",".join(spec.key_columns)
    return (
        f"INSERT INTO `{spec.table}` ({column_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT({keys}) DO UPDATE SET {','.join(updates)}"
    )


def _execute_upsert(
    conn: Any, spec: _SourceSpec, rows: Sequence[dict[str, Any]]
) -> None:
    lineage_columns = _LINEAGE_COLUMNS if spec.include_lineage else ()
    columns = (*spec.key_columns, *spec.business_columns, *lineage_columns)
    sql = _upsert_sql(spec)
    for offset in range(0, len(rows), WRITE_CHUNK_SIZE):
        chunk = rows[offset : offset + WRITE_CHUNK_SIZE]
        conn.cursor().executemany(
            sql,
            [tuple(row.get(column) for column in columns) for row in chunk],
        )


def _write_sw_sector_rows(
    conn: Any,
    rows: Sequence[Mapping[str, Any]],
    *,
    mirror_table: str | None,
    lineage_source: str,
    fetched_at: str,
    ingest_run_id: str,
    quality_status: str,
    owns_connection: bool,
) -> CanonicalWriteResult:
    """Split SW mirror rows into market_daily_kline + market_daily_basic."""
    materialized = [dict(row) for row in rows]
    run_id = ingest_run_id
    kline_spec = _SPECS["sw_sector_daily_kline"]
    basic_spec = _SPECS["sw_sector_daily_basic"]
    kline_prepared: list[dict[str, Any]] = []
    basic_prepared: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for raw_row in materialized:
        row = dict(raw_row)
        try:
            _by_id, by_symbol = _load_instruments(conn, "sw_sector_daily_kline", [row])
            instrument = by_symbol.get(_symbol("sw_sector_daily_kline", row))
            if instrument is None:
                raise ValueError("instrument is not mapped in core_instruments")
            _validate_instrument(kline_spec, instrument)
            trade_date = _iso_date(row.get("trade_date"))
            lineage = {
                "source": lineage_source,
                "fetched_at": fetched_at,
                "ingest_run_id": run_id,
                "raw_hash": _raw_hash(row),
                "quality_status": quality_status,
            }
            kline_prepared.append(
                {
                    "instrument_id": instrument.instrument_id,
                    "trade_date": trade_date,
                    **_business_values("sw_sector_daily_kline", row, fetched_at),
                    **lineage,
                }
            )
            if any(
                row.get(field) is not None
                for field in ("close", "pe", "pb", "float_mv", "total_mv")
            ):
                basic_prepared.append(
                    {
                        "instrument_id": instrument.instrument_id,
                        "trade_date": trade_date,
                        **_business_values("sw_sector_daily_basic", row, fetched_at),
                        **lineage,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            skipped.append({"row": row, "error": f"{type(exc).__name__}: {exc}"})

    audit_id = None
    try:
        if kline_prepared or basic_prepared:
            conn.cursor().execute("SAVEPOINT canonical_sink")
            try:
                if kline_prepared:
                    _execute_upsert(conn, kline_spec, kline_prepared)
                if basic_prepared:
                    _execute_upsert(conn, basic_spec, basic_prepared)
                conn.cursor().execute("RELEASE SAVEPOINT canonical_sink")
            except Exception:
                conn.cursor().execute("ROLLBACK TO SAVEPOINT canonical_sink")
                conn.cursor().execute("RELEASE SAVEPOINT canonical_sink")
                raise
        if skipped:
            audit_id = _record_audit(
                conn,
                ingest_run_id=run_id,
                source_key="sw_sector_daily",
                lineage_source=lineage_source,
                mirror_table=mirror_table,
                canonical_table="market_daily_kline+market_daily_basic",
                status="PARTIAL",
                row_count=len(materialized),
                mapped_count=len(kline_prepared),
                skipped_count=len(skipped),
                payload={"rows": skipped},
                error=f"{len(skipped)} rows could not be mapped/normalized",
            )
        if owns_connection:
            conn.commit()
        written = len(kline_prepared) + len(basic_prepared)
        status = "ok" if not skipped else "partial"
        return CanonicalWriteResult(
            "sw_sector_daily",
            "market_daily_kline+market_daily_basic",
            len(materialized),
            len(kline_prepared),
            written,
            len(skipped),
            status,
            run_id,
            audit_id,
            None if not skipped else f"{len(skipped)} rows skipped",
        )
    except Exception as exc:  # noqa: BLE001
        try:
            audit_id = _record_audit(
                conn,
                ingest_run_id=run_id,
                source_key="sw_sector_daily",
                lineage_source=lineage_source,
                mirror_table=mirror_table,
                canonical_table="market_daily_kline+market_daily_basic",
                status="FAILED",
                row_count=len(materialized),
                mapped_count=len(kline_prepared),
                skipped_count=len(materialized),
                payload={"rows": materialized},
                error=exc,
            )
            if owns_connection:
                conn.commit()
        except Exception:
            if owns_connection:
                conn.rollback()
        return CanonicalWriteResult(
            "sw_sector_daily",
            "market_daily_kline+market_daily_basic",
            len(materialized),
            len(kline_prepared),
            0,
            len(materialized),
            "failed",
            run_id,
            audit_id,
            f"{type(exc).__name__}: {exc}",
        )


_AUDIT_COPY_COLUMNS = (
    "ingest_run_id",
    "source_key",
    "lineage_source",
    "mirror_table",
    "canonical_table",
    "status",
    "row_count",
    "mapped_count",
    "skipped_count",
    "error_class",
    "error_message",
    "payload_json",
)


def snapshot_audit(conn: Any, audit_id: int | None) -> dict[str, Any] | None:
    """Copy an uncommitted audit row before the caller rolls mirror DML back."""
    if not audit_id:
        return None
    columns = ", ".join(_AUDIT_COPY_COLUMNS)
    cur = conn.cursor()
    cur.execute(f"SELECT {columns} FROM {AUDIT_TABLE} WHERE id=%s", (audit_id,))
    row = cur.fetchone()
    if not row:
        return None
    if isinstance(row, Mapping):
        return {column: row[column] for column in _AUDIT_COPY_COLUMNS}
    return dict(zip(_AUDIT_COPY_COLUMNS, row, strict=True))


def restore_audit(conn: Any, row: Mapping[str, Any] | None) -> int | None:
    """Re-insert a snapshotted audit row. The caller commits."""
    if not row:
        return None
    columns = ", ".join(_AUDIT_COPY_COLUMNS)
    placeholders = ", ".join(["%s"] * len(_AUDIT_COPY_COLUMNS))
    cur = conn.cursor()
    cur.execute(
        f"INSERT INTO {AUDIT_TABLE} ({columns}) VALUES ({placeholders})",
        tuple(row.get(column) for column in _AUDIT_COPY_COLUMNS),
    )
    return int(cur.lastrowid) if cur.lastrowid is not None else None


def _record_audit(
    conn: Any,
    *,
    ingest_run_id: str,
    source_key: str,
    lineage_source: str,
    mirror_table: str | None,
    canonical_table: str | None,
    status: str,
    row_count: int,
    mapped_count: int,
    skipped_count: int,
    payload: Any,
    error: BaseException | str | None,
) -> int | None:
    error_class = type(error).__name__ if isinstance(error, BaseException) else None
    error_message = str(error)[:512] if error else None
    cur = conn.cursor()
    cur.execute(
        f"""
        INSERT INTO {AUDIT_TABLE} (
          ingest_run_id,source_key,lineage_source,mirror_table,canonical_table,
          status,row_count,mapped_count,skipped_count,error_class,error_message,payload_json
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            ingest_run_id,
            source_key,
            lineage_source,
            mirror_table,
            canonical_table,
            status,
            row_count,
            mapped_count,
            skipped_count,
            error_class,
            error_message,
            _json(payload),
        ),
    )
    return int(cur.lastrowid) if cur.lastrowid is not None else None


def write_canonical_rows(
    source_key: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    conn: Any | None = None,
    connection_factory: ConnectionFactory = get_connection,
    mirror_table: str | None = None,
    lineage_source: str = "tushare",
    fetched_at: str | None = None,
    ingest_run_id: str | None = None,
    quality_status: str = "UNVERIFIED",
) -> CanonicalWriteResult:
    """Idempotently upsert normalized rows and never raise a canonical error.

    When ``conn`` is supplied, the caller owns commit/rollback.  The caller may
    already have uncommitted mirror DML; only canonical statements are wrapped
    in the ``canonical_sink`` savepoint.  A ``failed`` result means the market
    upsert was rolled back.  A-share triad callers must roll their mirror DML
    back too.  HK/US callers may still commit the mirror rows.
    """

    materialized = [dict(row) for row in rows]
    run_id = ingest_run_id or str(uuid.uuid4())
    fetched = fetched_at or _utc_now()
    owns_connection = conn is None
    if owns_connection:
        ensure_canonical_sink_schema(connection_factory)
        conn = connection_factory()
    assert conn is not None

    if source_key == "sw_sector_daily":
        try:
            return _write_sw_sector_rows(
                conn,
                materialized,
                mirror_table=mirror_table,
                lineage_source=lineage_source,
                fetched_at=fetched,
                ingest_run_id=run_id,
                quality_status=quality_status,
                owns_connection=owns_connection,
            )
        finally:
            if owns_connection and not getattr(conn, "_closed", False):
                try:
                    conn.close()
                except Exception as close_exc:  # noqa: BLE001
                    log.debug("sw sector sink connection close failed: %r", close_exc)

    spec = _SPECS.get(source_key)
    if spec is None:
        reason = UNSUPPORTED_SOURCES.get(source_key, f"unknown source: {source_key}")
        audit_id = None
        try:
            try:
                audit_id = _record_audit(
                    conn,
                    ingest_run_id=run_id,
                    source_key=source_key,
                    lineage_source=lineage_source,
                    mirror_table=mirror_table,
                    canonical_table=None,
                    status="SKIPPED",
                    row_count=len(materialized),
                    mapped_count=0,
                    skipped_count=len(materialized),
                    payload={"reason": reason, "rows": materialized},
                    error=reason,
                )
                if owns_connection:
                    conn.commit()
            except Exception as audit_exc:  # noqa: BLE001
                log.error(
                    "canonical skip audit failed source=%s run=%s error=%r",
                    source_key,
                    run_id,
                    audit_exc,
                )
                if owns_connection:
                    conn.rollback()
        finally:
            if owns_connection:
                conn.close()
        return CanonicalWriteResult(
            source_key,
            None,
            len(materialized),
            0,
            0,
            len(materialized),
            "skipped",
            run_id,
            audit_id,
            reason,
        )

    audit_id = None
    prepared: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    try:
        prepared, skipped = _prepare_rows(
            conn,
            source_key,
            spec,
            materialized,
            lineage_source=lineage_source,
            fetched_at=fetched,
            ingest_run_id=run_id,
            quality_status=quality_status,
        )
        if prepared:
            conn.cursor().execute("SAVEPOINT canonical_sink")
            try:
                _execute_upsert(conn, spec, prepared)
                conn.cursor().execute("RELEASE SAVEPOINT canonical_sink")
            except Exception:
                conn.cursor().execute("ROLLBACK TO SAVEPOINT canonical_sink")
                conn.cursor().execute("RELEASE SAVEPOINT canonical_sink")
                raise
        if skipped:
            audit_id = _record_audit(
                conn,
                ingest_run_id=run_id,
                source_key=source_key,
                lineage_source=lineage_source,
                mirror_table=mirror_table,
                canonical_table=spec.table,
                status="PARTIAL",
                row_count=len(materialized),
                mapped_count=len(prepared),
                skipped_count=len(skipped),
                payload={"rows": skipped},
                error=f"{len(skipped)} rows could not be mapped/normalized",
            )
        if owns_connection:
            conn.commit()
        status = "ok" if not skipped else "partial"
        return CanonicalWriteResult(
            source_key,
            spec.table,
            len(materialized),
            len(prepared),
            len(prepared),
            len(skipped),
            status,
            run_id,
            audit_id,
            None if not skipped else f"{len(skipped)} rows skipped",
        )
    except Exception as exc:  # noqa: BLE001 - mirror success must survive
        try:
            audit_id = _record_audit(
                conn,
                ingest_run_id=run_id,
                source_key=source_key,
                lineage_source=lineage_source,
                mirror_table=mirror_table,
                canonical_table=spec.table,
                status="FAILED",
                row_count=len(materialized),
                mapped_count=len(prepared),
                skipped_count=len(materialized),
                payload={"rows": materialized},
                error=exc,
            )
            if owns_connection:
                conn.commit()
        except Exception as audit_exc:  # noqa: BLE001
            log.error(
                "canonical sink audit failed source=%s run=%s error=%r audit_error=%r",
                source_key,
                run_id,
                exc,
                audit_exc,
            )
            if owns_connection:
                conn.rollback()
        finally:
            if owns_connection:
                conn.close()
        log.warning(
            "canonical sink failed source=%s table=%s rows=%d run=%s error=%r",
            source_key,
            spec.table,
            len(materialized),
            run_id,
            exc,
        )
        return CanonicalWriteResult(
            source_key,
            spec.table,
            len(materialized),
            len(prepared),
            0,
            len(materialized),
            "failed",
            run_id,
            audit_id,
            f"{type(exc).__name__}: {exc}",
        )
    finally:
        if owns_connection and not getattr(conn, "_closed", False):
            try:
                conn.close()
            except Exception as close_exc:  # noqa: BLE001
                log.debug("canonical sink connection close failed: %r", close_exc)


def replay_audit(
    audit_id: int,
    *,
    connection_factory: ConnectionFactory = get_connection,
) -> CanonicalWriteResult:
    ensure_canonical_sink_schema(connection_factory)
    conn = connection_factory()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT * FROM {AUDIT_TABLE} WHERE id=%s LIMIT 1",
            (audit_id,),
        )
        audit_row = cur.fetchone()
        if not audit_row:
            raise ValueError(f"shadow write audit id={audit_id} not found")
        audit = dict(audit_row)
        payload = json.loads(audit["payload_json"] or "{}")
        entries = payload.get("rows") or []
        rows = [
            entry.get("row", entry) if isinstance(entry, dict) else entry
            for entry in entries
        ]
        result = write_canonical_rows(
            audit["source_key"],
            rows,
            conn=conn,
            mirror_table=audit.get("mirror_table"),
            lineage_source=audit["lineage_source"],
        )
        if result.ok:
            cur.execute(
                f"UPDATE {AUDIT_TABLE} SET status='REPLAYED',resolved_at=%s WHERE id=%s",
                (_utc_now(), audit_id),
            )
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


__all__ = [
    "AUDIT_TABLE",
    "SHADOW_WRITE_AUDIT_DDL",
    "UNSUPPORTED_SOURCES",
    "CanonicalWriteResult",
    "ensure_canonical_sink_schema",
    "replay_audit",
    "restore_audit",
    "snapshot_audit",
    "write_canonical_rows",
]
