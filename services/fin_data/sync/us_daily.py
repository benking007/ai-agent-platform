"""US daily adapter: Tushare → Yahoo → Google, then canonical + mirror.

This module performs no schema creation.  Production entry points are guarded
by ``require_mysql_production`` and all connections come from the shared pool.
Tests inject providers and a temporary SQLite connection, so they never fetch
external data or write a production database.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from clients.tushare_client_pool import call as tushare_call
from core.db_config import require_mysql_production
from core.db_connection import get_connection
from core.symbol_utils import parse_ts_code
from core.job_errors import is_retryable_job_error
from sync.canonical_sink import write_canonical_rows
from sync.watermark import (
    advance_watermark,
    build_watermark_key,
    normalize_date,
    resolve_incremental_start,
)

DATASET = "us_daily"
MARKET = "US"
TARGET = "market_daily_kline"
SOURCE_ORDER = ("tushare", "yahoo", "google")
HTTP_TIMEOUT = (5, 15)
MAX_NETWORK_ATTEMPTS = 3

Provider = Callable[[str, str, str], Any]
Logger = Callable[[str], None]


class USFetchError(RuntimeError):
    """All configured US-daily sources failed or returned unusable data."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = bool(retryable)


@dataclass(frozen=True)
class FetchBatch:
    symbol: str
    source: str
    start_date: str
    end_date: str
    rows: list[dict[str, Any]]


@dataclass(frozen=True)
class SyncResult:
    symbol: str
    source: str
    start_date: str
    end_date: str
    last_complete_date: str
    rows_in: int
    canonical_written: int
    mirror_written: int
    watermark_advanced: bool


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _frame_to_records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [dict(row) for row in value if isinstance(row, Mapping)]
    if hasattr(value, "to_dict"):
        rows = value.to_dict(orient="records")
        return [dict(row) for row in rows if isinstance(row, Mapping)]
    return [dict(row) for row in value if isinstance(row, Mapping)]


def _normalize_rows(
    raw_rows: Any,
    *,
    symbol: str,
    start_date: str,
    end_date: str,
) -> list[dict[str, Any]]:
    start_iso = normalize_date(start_date)
    end_iso = normalize_date(end_date)
    by_date: dict[str, dict[str, Any]] = {}
    for raw in _frame_to_records(raw_rows):
        try:
            trade_date = normalize_date(raw.get("trade_date") or raw.get("date"))
        except ValueError:
            continue
        if not start_iso <= trade_date <= end_iso:
            continue
        close = _float_or_none(raw.get("close") if "close" in raw else raw.get("Close"))
        if close is None:
            continue
        by_date[trade_date] = {
            "ts_code": symbol,
            "trade_date": trade_date,
            "open": _float_or_none(
                raw.get("open") if "open" in raw else raw.get("Open")
            ),
            "high": _float_or_none(
                raw.get("high") if "high" in raw else raw.get("High")
            ),
            "low": _float_or_none(raw.get("low") if "low" in raw else raw.get("Low")),
            "close": close,
            "pre_close": _float_or_none(raw.get("pre_close")),
            "change": _float_or_none(raw.get("change")),
            "pct_chg": _float_or_none(
                raw.get("pct_chg")
                if raw.get("pct_chg") is not None
                else raw.get("pct_change")
            ),
            "vol": _float_or_none(
                raw.get("vol")
                if raw.get("vol") is not None
                else raw.get("volume", raw.get("Volume"))
            ),
            "amount": _float_or_none(raw.get("amount")),
            "vwap": _float_or_none(raw.get("vwap")),
        }

    rows = [by_date[key] for key in sorted(by_date)]
    for index, row in enumerate(rows):
        previous = row["pre_close"]
        if previous is None and index:
            previous = rows[index - 1]["close"]
            row["pre_close"] = previous
        if row["change"] is None and previous is not None:
            row["change"] = row["close"] - previous
        if row["pct_chg"] is None and previous:
            row["pct_chg"] = (row["close"] - previous) / previous * 100.0
    return rows


def _validate_rows(rows: list[dict[str, Any]], end_date: str, source: str) -> None:
    if not rows:
        raise ValueError("empty")
    latest = rows[-1]["trade_date"]
    expected = normalize_date(end_date)
    if latest < expected:
        raise ValueError(f"stale latest={latest}, expected={expected}")
    if any(row.get("close") is None for row in rows):
        raise ValueError("missing close")


def _get_with_network_retry(
    session: requests.Session,
    url: str,
    *,
    params: dict[str, Any] | None = None,
) -> requests.Response:
    """Retry only connection/timeout failures, with at most three attempts."""

    network_errors = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)
    for attempt in range(MAX_NETWORK_ATTEMPTS):
        try:
            response = session.get(url, params=params, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            return response
        except network_errors:
            if attempt + 1 >= MAX_NETWORK_ATTEMPTS:
                raise
            time.sleep(0.25 * (2**attempt))
    raise AssertionError("network retry loop exhausted")


def fetch_tushare(symbol: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
    code = parse_ts_code(symbol)["code"]
    result = tushare_call(
        "us_daily",
        ttl=0,
        ts_code=code,
        start_date=normalize_date(start_date).replace("-", ""),
        end_date=normalize_date(end_date).replace("-", ""),
    )
    return _frame_to_records(result)


def fetch_yahoo(symbol: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
    code = parse_ts_code(symbol)["code"]
    start = datetime.strptime(normalize_date(start_date), "%Y-%m-%d").replace(
        tzinfo=timezone.utc
    )
    end_exclusive = datetime.strptime(normalize_date(end_date), "%Y-%m-%d").replace(
        tzinfo=timezone.utc
    ) + timedelta(days=1)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}"
    params = {
        "period1": int(start.timestamp()),
        "period2": int(end_exclusive.timestamp()),
        "interval": "1d",
        "events": "history",
    }
    with requests.Session() as session:
        response = _get_with_network_retry(session, url, params=params)
    payload = response.json()
    result = (((payload or {}).get("chart") or {}).get("result") or [None])[0]
    if not isinstance(result, dict):
        return []
    timestamps = result.get("timestamp") or []
    quote_sets = (result.get("indicators") or {}).get("quote") or []
    quotes = quote_sets[0] if quote_sets else {}

    def value_at(name: str, index: int) -> Any:
        values = quotes.get(name) or []
        return values[index] if index < len(values) else None

    rows = []
    for index, stamp in enumerate(timestamps):
        rows.append(
            {
                "trade_date": datetime.fromtimestamp(stamp, timezone.utc)
                .date()
                .isoformat(),
                "open": value_at("open", index),
                "high": value_at("high", index),
                "low": value_at("low", index),
                "close": value_at("close", index),
                "vol": value_at("volume", index),
            }
        )
    return rows


_GOOGLE_ROW_RE = re.compile(
    r"\[(\d+(?:\.\d+)?),(\d+(?:\.\d+)?),(\d+(?:\.\d+)?),"
    r'(\d+(?:\.\d+)?),"(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}:\d{2}'
    r'(?:Z|[+-]\d{2}:\d{2})",(\d+)\]'
)
_GOOGLE_ETFS = {
    "ARKK",
    "DIA",
    "EEM",
    "GLD",
    "HYG",
    "IEF",
    "IWM",
    "LQD",
    "MCHI",
    "QQQ",
    "SLV",
    "SMH",
    "SOXX",
    "SPY",
    "SQQQ",
    "TLT",
    "TQQQ",
    "VTI",
    "VOO",
}
_GOOGLE_NYSE = {
    "ABBV",
    "BABA",
    "BAC",
    "BRK.B",
    "CVX",
    "DIS",
    "GE",
    "GS",
    "IBM",
    "JPM",
    "KO",
    "LLY",
    "MA",
    "MCD",
    "NIO",
    "ORCL",
    "PFE",
    "T",
    "UBER",
    "V",
    "WMT",
    "XOM",
    "XPEV",
    "YUMC",
}


def _google_exchange(code: str) -> str:
    if code in _GOOGLE_ETFS:
        return "NYSEARCA"
    if code in _GOOGLE_NYSE:
        return "NYSE"
    return "NASDAQ"


def fetch_google(symbol: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
    code = parse_ts_code(symbol)["code"]
    exchange = _google_exchange(code)
    url = f"https://www.google.com/finance/quote/{code}:{exchange}?window=1Y"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
        )
    }
    with requests.Session() as session:
        session.headers.update(headers)
        response = _get_with_network_retry(session, url)
    rows = []
    for match in _GOOGLE_ROW_RE.findall(response.text):
        open_, close, high, low, trade_date, volume = match
        if normalize_date(start_date) <= trade_date <= normalize_date(end_date):
            rows.append(
                {
                    "trade_date": trade_date,
                    "open": open_,
                    "close": close,
                    "high": high,
                    "low": low,
                    "vol": volume,
                }
            )
    return rows


def default_providers() -> dict[str, Provider]:
    return {
        "tushare": fetch_tushare,
        "yahoo": fetch_yahoo,
        "google": fetch_google,
    }


def _fetch_in_order(
    normalized_symbol: str,
    end_date: str,
    *,
    providers: Mapping[str, Provider],
    start_for_source: Callable[[str], str],
    log: Logger | None,
) -> FetchBatch:
    """Single fallback implementation shared by fetch-only and sync paths."""

    end_iso = normalize_date(end_date)
    errors: list[str] = []
    retryable = False
    for source in SOURCE_ORDER:
        provider = providers.get(source)
        if provider is None:
            continue
        try:
            start_iso = normalize_date(start_for_source(source))
            if start_iso > end_iso:
                raise ValueError("start_date must be <= end_date")
            rows = _normalize_rows(
                provider(normalized_symbol, start_iso, end_iso),
                symbol=normalized_symbol,
                start_date=start_iso,
                end_date=end_iso,
            )
            _validate_rows(rows, end_iso, source)
            if log:
                log(f"US daily {normalized_symbol} source={source} rows={len(rows)}")
            return FetchBatch(normalized_symbol, source, start_iso, end_iso, rows)
        except Exception as exc:  # noqa: BLE001 - source isolation drives fallback
            errors.append(f"{source}:{exc}")
            retryable = retryable or is_retryable_job_error(exc)
            if log:
                log(f"US daily {normalized_symbol} source={source} unavailable: {exc}")
    detail = " | ".join(errors) if errors else "no providers configured"
    raise USFetchError(
        f"US daily {normalized_symbol} all sources failed: {detail}",
        retryable=retryable,
    )


def fetch_us_daily(
    symbol: str,
    start_date: str,
    end_date: str,
    *,
    providers: Mapping[str, Provider] | None = None,
    log: Logger | None = None,
) -> FetchBatch:
    """Fetch and normalize one instrument with the canonical fallback order."""

    parsed = parse_ts_code(symbol)
    if parsed["market"] != MARKET:
        raise ValueError(f"US daily adapter does not accept {symbol!r}")
    normalized_symbol = parsed["symbol"]
    start_iso = normalize_date(start_date)
    return _fetch_in_order(
        normalized_symbol,
        end_date,
        providers=providers if providers is not None else default_providers(),
        start_for_source=lambda _source: start_iso,
        log=log,
    )


_MIRROR_UPSERT = (
    "INSERT INTO `mirror_us_daily` "
    "(ts_code,trade_date,close,open,high,low,pre_close,pct_change,vol,amount,vwap,"
    "source,fetched_at,as_of,cached_at) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
    "ON CONFLICT(ts_code,trade_date) DO UPDATE SET "
    "close=excluded.close, open=excluded.open, high=excluded.high, low=excluded.low, "
    "pre_close=excluded.pre_close, pct_change=excluded.pct_change, vol=excluded.vol, "
    "amount=excluded.amount, vwap=excluded.vwap, source=excluded.source, "
    "fetched_at=excluded.fetched_at, as_of=excluded.as_of, cached_at=excluded.cached_at"
)


def _write_batch(
    conn: Any,
    *,
    instrument_id: int,
    batch: FetchBatch,
    fetched_at: str,
    log: Logger | None,
) -> tuple[int, int, bool]:
    as_of = batch.rows[-1]["trade_date"]
    mirror_rows = [
        (
            batch.symbol.removesuffix(".US"),
            row["trade_date"].replace("-", ""),
            row["close"],
            row["open"],
            row["high"],
            row["low"],
            row["pre_close"],
            row["pct_chg"],
            row["vol"],
            row["amount"],
            row["vwap"],
            batch.source,
            fetched_at,
            as_of,
            fetched_at,
        )
        for row in batch.rows
    ]
    key = build_watermark_key(
        DATASET, MARKET, batch.symbol.removesuffix(".US"), batch.source
    )
    try:
        cur = conn.cursor()
        cur.executemany(_MIRROR_UPSERT, mirror_rows)
        sink_result = write_canonical_rows(
            DATASET,
            [dict(row, instrument_id=instrument_id) for row in batch.rows],
            conn=conn,
            mirror_table="mirror_us_daily",
            lineage_source=batch.source,
            fetched_at=fetched_at,
            quality_status="VERIFIED",
        )
        watermark_advanced = sink_result.ok
        if watermark_advanced:
            try:
                advance_watermark(
                    conn,
                    target=TARGET,
                    source=batch.source,
                    watermark_key=key,
                    last_complete_date=as_of,
                )
            except Exception as exc:  # noqa: BLE001 - table rollout must not block data
                watermark_advanced = False
                if log:
                    log(f"watermark advance skipped for {key}: {exc}")
        elif log:
            log(
                f"mirror committed; canonical {sink_result.status} "
                f"run={sink_result.ingest_run_id} audit={sink_result.audit_id}"
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return sink_result.written, len(mirror_rows), watermark_advanced


def sync_us_daily(
    symbol: str,
    instrument_id: int,
    *,
    end_date: str,
    start_date: str | None = None,
    fallback_start: str | None = None,
    providers: Mapping[str, Provider] | None = None,
    log: Logger | None = None,
) -> SyncResult:
    """Fetch one US instrument, dual-write it, then advance its source watermark."""

    require_mysql_production("sync.us_daily")
    if instrument_id <= 0:
        raise ValueError("instrument_id must be positive")
    parsed = parse_ts_code(symbol)
    if parsed["market"] != MARKET:
        raise ValueError(f"US daily adapter does not accept {symbol!r}")
    normalized_symbol = parsed["symbol"]
    end_iso = normalize_date(end_date)
    explicit_start = normalize_date(start_date) if start_date else None
    default_start = normalize_date(fallback_start or start_date or end_iso)

    def start_for_source(source: str) -> str:
        if explicit_start is not None:
            return explicit_start
        conn = get_connection()
        try:
            key = build_watermark_key(
                DATASET,
                MARKET,
                normalized_symbol.removesuffix(".US"),
                source,
            )
            return resolve_incremental_start(
                conn,
                target=TARGET,
                source=source,
                watermark_key=key,
                default_start=default_start,
                end_date=end_iso,
                log=log,
            ).start_date
        finally:
            conn.close()

    selected = _fetch_in_order(
        normalized_symbol,
        end_iso,
        providers=providers if providers is not None else default_providers(),
        start_for_source=start_for_source,
        log=log,
    )

    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    conn = get_connection()
    try:
        canonical_written, mirror_written, watermark_advanced = _write_batch(
            conn,
            instrument_id=instrument_id,
            batch=selected,
            fetched_at=fetched_at,
            log=log,
        )
    finally:
        conn.close()
    last_complete = selected.rows[-1]["trade_date"]
    return SyncResult(
        symbol=selected.symbol,
        source=selected.source,
        start_date=selected.start_date,
        end_date=selected.end_date,
        last_complete_date=last_complete,
        rows_in=len(selected.rows),
        canonical_written=canonical_written,
        mirror_written=mirror_written,
        watermark_advanced=watermark_advanced,
    )
