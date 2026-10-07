#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Yahoo Finance v8 chart client for US equities and indexes.

This module uses Yahoo's lightweight chart JSON endpoint directly instead of
the yfinance package. It is intended for price factors where index symbols such
as .INX/.NDX/.VIX need reliable current/previous-close fields.
"""

from __future__ import annotations

import asyncio as _asyncio
import json
import math
import os
import random
import threading
import time as _time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote as _url_quote

import httpx

from core._timeutil import BJ_TZ

try:
    from curl_cffi import requests as _curl_requests
except Exception:  # noqa: BLE001
    _curl_requests = None  # type: ignore[assignment]

# YAHOO_DATA_SERVER_SIDE_ONLY: All Yahoo requests must go through this fin-data server. No client/browser direct access.
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart"
YAHOO_CHART_FALLBACK_URL = "https://query2.finance.yahoo.com/v8/finance/chart"
_RETRY_STATUS_CODES = {500, 502, 503, 504}

YAHOO_INDEX_MAP = {
    ".INX": "^GSPC",
    ".SPX": "^GSPC",
    "^GSPC": "^GSPC",
    ".NDX": "^NDX",
    "^NDX": "^NDX",
    ".IXIC": "^IXIC",
    "^IXIC": "^IXIC",
    ".DJI": "^DJI",
    "^DJI": "^DJI",
    ".VIX": "^VIX",
    "^VIX": "^VIX",
}

_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

_YAHOO_SESSION_HEADERS = {"Accept": "application/json, text/plain, */*"}
_yahoo_session: Optional["_curl_requests.AsyncSession"] = None  # type: ignore[name-defined]
_yahoo_session_loop: Optional[_asyncio.AbstractEventLoop] = None

YAHOO_V8_CACHE_TTL_SEC = float(os.environ.get("YAHOO_V8_CACHE_TTL_SEC", "60"))
YAHOO_V8_5D_CACHE_TTL_SEC = float(os.environ.get("YAHOO_V8_5D_CACHE_TTL_SEC", "300"))
YAHOO_V8_HISTORY_CACHE_TTL_SEC = float(os.environ.get("YAHOO_V8_HISTORY_CACHE_TTL_SEC", str(24 * 60 * 60)))
YAHOO_CDN_DATA_TYPE = "quote"

_MIN_INTERVAL = float(os.environ.get("YAHOO_V8_MIN_INTERVAL_SEC", "2.0"))
_last_request_time = 0.0
_THROTTLE_LOCK = _asyncio.Lock()

_BACKOFF_BASE = float(os.environ.get("YAHOO_V8_BACKOFF_BASE_SEC", "5.0"))
_MAX_BACKOFF = float(os.environ.get("YAHOO_V8_MAX_BACKOFF_SEC", "120.0"))
_consecutive_429 = 0

_TRANSIENT_CACHE_FIELDS = {"_cached", "_cache_age_s", "_stale", "_note", "_route_cached", "_cache_source"}
_YAHOO_CDN_SCHEMA_READY: set[object] = set()
_YAHOO_CDN_SCHEMA_LOCK = threading.Lock()
_YAHOO_CACHE_DB_LOCK = threading.RLock()
_YAHOO_CACHE_BACKEND: Optional[str] = None
_YAHOO_CACHE_MYSQL_UNAVAILABLE_REASON: Optional[str] = None
_YAHOO_CACHE_MYSQL_WRITABLE: Optional[bool] = None
_YAHOO_CACHE_SQLITE_CONN: Any | None = None
_YAHOO_CACHE_FALLBACK_SQLITE = "sqlite"


_YAHOO_CDN_SCHEMA_MYSQL = """
CREATE TABLE IF NOT EXISTS yahoo_cdn (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    symbol VARCHAR(20) NOT NULL,
    `range` VARCHAR(10) NOT NULL DEFAULT '1d',
    `interval` VARCHAR(5) NOT NULL DEFAULT '1d',
    data_type VARCHAR(20) NOT NULL DEFAULT 'quote',
    payload JSON NOT NULL,
    fetched_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME NOT NULL,
    UNIQUE KEY uk_symbol_range (symbol, `range`, `interval`, data_type),
    INDEX idx_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

_YAHOO_CDN_SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS yahoo_cdn (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    `range` TEXT NOT NULL DEFAULT '1d',
    `interval` TEXT NOT NULL DEFAULT '1d',
    data_type TEXT NOT NULL DEFAULT 'quote',
    payload TEXT NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT NOT NULL,
    UNIQUE(symbol, `range`, `interval`, data_type)
);
CREATE INDEX IF NOT EXISTS idx_yahoo_cdn_expires ON yahoo_cdn(expires_at);
"""


def _cache_ttl_sec(range_value: str) -> float | None:
    if range_value == "1d":
        return YAHOO_V8_CACHE_TTL_SEC
    if range_value == "5d":
        return YAHOO_V8_5D_CACHE_TTL_SEC
    if range_value in {"1mo", "3mo", "6mo", "1y", "5y", "10y", "max"}:
        return YAHOO_V8_HISTORY_CACHE_TTL_SEC
    return None


def _annotate_cached(data: dict, age_s: float, ttl_sec: float, *, source: str) -> dict:
    out = dict(data)
    out["_cached"] = True
    out["_cache_age_s"] = round(age_s, 2)
    out["_stale"] = age_s > ttl_sec
    out["_cache_source"] = source
    return out


def _clean_cache_payload(data: dict) -> dict:
    return {k: v for k, v in data.items() if k not in _TRANSIENT_CACHE_FIELDS}


def _cache_disabled() -> bool:
    return os.environ.get("YAHOO_V8_DB_CACHE_DISABLED", "").lower() in {"1", "true", "yes", "on"}


def _utcnow_naive() -> datetime:
    # 内部缓存 TTL 用 UTC naive，勿与 BJ naive 混比
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_db_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, timezone.utc).replace(tzinfo=None)
        except (ValueError, OSError):
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    return None


def _decode_cache_payload(value: Any) -> Optional[dict]:
    if isinstance(value, dict):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if not isinstance(value, str):
        return None
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _row_get(row: Any, key: str, idx: int) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return row[idx]


def _mark_mysql_cache_unavailable(reason: str) -> None:
    global _YAHOO_CACHE_MYSQL_UNAVAILABLE_REASON
    with _YAHOO_CACHE_DB_LOCK:
        _YAHOO_CACHE_MYSQL_UNAVAILABLE_REASON = reason[:300]


def _cache_backend_for_conn(conn: Any) -> str:
    try:
        from core.db_connection import _schema_uses_mysql

        return "mysql" if _schema_uses_mysql(conn) else "sqlite"
    except Exception:
        return "unknown"


def _is_sqlite_cache_db(conn: Any) -> bool:
    return conn is _YAHOO_CACHE_SQLITE_CONN


def _cache_db_lock(conn: Any):
    if _is_sqlite_cache_db(conn):
        return _YAHOO_CACHE_DB_LOCK
    return nullcontext()


def _close_cache_db(conn: Any | None) -> None:
    if conn is None or _is_sqlite_cache_db(conn):
        return
    conn.close()


def _sqlite_cache_conn_is_usable(conn: Any | None) -> bool:
    if conn is None:
        return False
    try:
        conn.execute("SELECT 1").fetchone()
        return True
    except Exception:
        return False


def _get_sqlite_cache_db():
    global _YAHOO_CACHE_SQLITE_CONN
    from core.db_connection import get_connection, get_yahoo_cache_sqlite_path

    with _YAHOO_CACHE_DB_LOCK:
        if not _sqlite_cache_conn_is_usable(_YAHOO_CACHE_SQLITE_CONN):
            _YAHOO_CACHE_SQLITE_CONN = get_connection(
                db_path=get_yahoo_cache_sqlite_path(),
                check_same_thread=False,
            )
        return _YAHOO_CACHE_SQLITE_CONN


def _get_mysql_conn():
    from core.db_connection import get_connection, get_db_type

    if get_db_type() != "mysql":
        return None

    return get_connection()


def _get_mysql_cache_db():
    try:
        return _get_mysql_conn()
    except Exception as exc:  # noqa: BLE001
        _mark_mysql_cache_unavailable(f"{type(exc).__name__}: {exc}")
        return None


def _is_mysql_writable() -> bool:
    global _YAHOO_CACHE_MYSQL_WRITABLE

    if _YAHOO_CACHE_MYSQL_WRITABLE is not None:
        return _YAHOO_CACHE_MYSQL_WRITABLE

    conn = None
    try:
        conn = _get_mysql_conn()
        if conn is None:
            _YAHOO_CACHE_MYSQL_WRITABLE = False
            return _YAHOO_CACHE_MYSQL_WRITABLE
        row = conn.execute("SELECT @@read_only AS read_only").fetchone()
        read_only = _row_get(row, "read_only", 0)
        _YAHOO_CACHE_MYSQL_WRITABLE = str(read_only).strip().lower() in {"0", "false", "off"}
    except Exception as exc:  # noqa: BLE001
        _mark_mysql_cache_unavailable(f"{type(exc).__name__}: {exc}")
        _YAHOO_CACHE_MYSQL_WRITABLE = False
    finally:
        _close_cache_db(conn)
    return _YAHOO_CACHE_MYSQL_WRITABLE


def _get_cache_db(*, fallback_sqlite: bool = False):
    global _YAHOO_CACHE_BACKEND

    if fallback_sqlite:
        with _YAHOO_CACHE_DB_LOCK:
            _YAHOO_CACHE_BACKEND = _YAHOO_CACHE_FALLBACK_SQLITE
        return _get_sqlite_cache_db()

    forced_backend = os.environ.get("YAHOO_V8_CACHE_BACKEND", "auto").strip().lower()
    if forced_backend == "sqlite":
        with _YAHOO_CACHE_DB_LOCK:
            _YAHOO_CACHE_BACKEND = _YAHOO_CACHE_FALLBACK_SQLITE
        return _get_sqlite_cache_db()
    if forced_backend == "mysql":
        conn = _get_mysql_cache_db()
        if conn is None:
            reason = _YAHOO_CACHE_MYSQL_UNAVAILABLE_REASON or "mysql cache unavailable"
            raise RuntimeError(reason)
        with _YAHOO_CACHE_DB_LOCK:
            _YAHOO_CACHE_BACKEND = "mysql"
        return conn

    conn = _get_mysql_cache_db()
    if conn is not None:
        with _YAHOO_CACHE_DB_LOCK:
            _YAHOO_CACHE_BACKEND = "mysql"
        return conn

    with _YAHOO_CACHE_DB_LOCK:
        _YAHOO_CACHE_BACKEND = "sqlite"
    return _get_sqlite_cache_db()


def _get_write_cache_db(*, fallback_sqlite: bool = False):
    global _YAHOO_CACHE_BACKEND

    if fallback_sqlite:
        return _get_cache_db(fallback_sqlite=True)

    forced_backend = os.environ.get("YAHOO_V8_CACHE_BACKEND", "auto").strip().lower()
    if forced_backend == "sqlite":
        return _get_cache_db(fallback_sqlite=True)
    if forced_backend == "mysql":
        if not _is_mysql_writable():
            reason = _YAHOO_CACHE_MYSQL_UNAVAILABLE_REASON or "mysql cache is not writable"
            raise RuntimeError(reason)
        conn = _get_mysql_cache_db()
        if conn is None:
            reason = _YAHOO_CACHE_MYSQL_UNAVAILABLE_REASON or "mysql cache unavailable"
            raise RuntimeError(reason)
        return conn

    if _is_mysql_writable():
        conn = _get_mysql_cache_db()
        if conn is not None:
            with _YAHOO_CACHE_DB_LOCK:
                _YAHOO_CACHE_BACKEND = "mysql"
            return conn

    return _get_cache_db(fallback_sqlite=True)


def _get_cache_conn():
    return _get_cache_db()


def _yahoo_cdn_schema_key(conn: Any, for_mysql: bool) -> object:
    if for_mysql:
        return ("mysql", "yahoo_cdn")
    return ("sqlite", "yahoo_cdn", id(getattr(conn, "_conn", conn)))


def ensure_yahoo_cdn_table(conn: Any | None = None) -> None:
    """Create the shared Yahoo cache table used by fin-data server-side calls."""
    with _YAHOO_CDN_SCHEMA_LOCK:
        close_conn = False
        if conn is None:
            conn = _get_cache_db()
            close_conn = True
        try:
            from core.db_connection import _schema_uses_mysql

            for_mysql = _schema_uses_mysql(conn)
            key = _yahoo_cdn_schema_key(conn, for_mysql)
            if key in _YAHOO_CDN_SCHEMA_READY:
                return
            try:
                with _cache_db_lock(conn):
                    if for_mysql:
                        conn.execute(_YAHOO_CDN_SCHEMA_MYSQL)
                    else:
                        conn.executescript(_YAHOO_CDN_SCHEMA_SQLITE)
                    conn.commit()
            except Exception as exc:  # noqa: BLE001
                if not for_mysql:
                    raise
                try:
                    conn.rollback()
                except Exception:
                    pass
                _mark_mysql_cache_unavailable(f"create yahoo_cdn failed: {type(exc).__name__}: {exc}")
                if close_conn:
                    _close_cache_db(conn)
                conn = _get_sqlite_cache_db()
                close_conn = False
                for_mysql = False
                key = _yahoo_cdn_schema_key(conn, for_mysql)
                if key in _YAHOO_CDN_SCHEMA_READY:
                    return
                with _cache_db_lock(conn):
                    conn.executescript(_YAHOO_CDN_SCHEMA_SQLITE)
                    conn.commit()
            _YAHOO_CDN_SCHEMA_READY.add(key)
        finally:
            if close_conn:
                _close_cache_db(conn)


def _ensure_yahoo_cdn_table(conn: Any | None = None) -> None:
    ensure_yahoo_cdn_table(conn)


def _read_cache(
    symbol: str,
    range_value: str,
    interval: str,
    *,
    allow_stale: bool = False,
    _retry_sqlite: bool = True,
    _fallback_sqlite: bool = False,
) -> Optional[dict]:
    if _cache_disabled():
        return None
    conn = None
    backend = "unknown"
    try:
        conn = _get_cache_db(fallback_sqlite=_fallback_sqlite)
        backend = _cache_backend_for_conn(conn)
        if backend != "mysql":
            ensure_yahoo_cdn_table(conn)
        with _cache_db_lock(conn):
            row = conn.execute(
                """
                SELECT payload, fetched_at, expires_at
                FROM yahoo_cdn
                WHERE symbol = %s AND `range` = %s AND `interval` = %s AND data_type = %s
                ORDER BY fetched_at DESC
                LIMIT 1
                """,
                (symbol, range_value, interval, YAHOO_CDN_DATA_TYPE),
            ).fetchone()
    except Exception as exc:  # noqa: BLE001
        if backend == "mysql" and _retry_sqlite:
            _mark_mysql_cache_unavailable(f"read yahoo_cdn failed: {type(exc).__name__}: {exc}")
            return _read_cache(
                symbol,
                range_value,
                interval,
                allow_stale=allow_stale,
                _retry_sqlite=False,
                _fallback_sqlite=True,
            )
        return None
    finally:
        if conn is not None:
            _close_cache_db(conn)

    if not row:
        return None

    payload = _decode_cache_payload(_row_get(row, "payload", 0))
    if not payload:
        return None

    fetched_at = _parse_db_datetime(_row_get(row, "fetched_at", 1))
    expires_at = _parse_db_datetime(_row_get(row, "expires_at", 2))
    if expires_at is None:
        return None

    now = _utcnow_naive()  # 内部缓存 TTL 用 UTC naive，勿与 BJ naive 混比
    if expires_at <= now and not allow_stale:
        return None

    if fetched_at is None:
        fetched_at = now
    ttl_sec = max((expires_at - fetched_at).total_seconds(), 0.0)
    if ttl_sec <= 0:
        ttl_sec = _cache_ttl_sec(range_value) or max((now - fetched_at).total_seconds(), 0.0) or 1.0
    age_s = max((now - fetched_at).total_seconds(), 0.0)
    return _annotate_cached(payload, age_s, ttl_sec, source=backend)


def _write_cache(
    symbol: str,
    range_value: str,
    interval: str,
    data: dict,
    ttl_sec: float,
    *,
    _retry_sqlite: bool = True,
    _fallback_sqlite: bool = False,
) -> None:
    global _YAHOO_CACHE_MYSQL_WRITABLE

    if _cache_disabled() or not data.get("success"):
        return
    conn = None
    backend = "unknown"
    try:
        now = _utcnow_naive()  # 内部缓存 TTL 用 UTC naive，勿与 BJ naive 混比
        expires_at = now + timedelta(seconds=ttl_sec)
        payload = json.dumps(_clean_cache_payload(data), ensure_ascii=False, separators=(",", ":"))

        conn = _get_write_cache_db(fallback_sqlite=_fallback_sqlite)
        backend = _cache_backend_for_conn(conn)
        ensure_yahoo_cdn_table(conn)
        with _cache_db_lock(conn):
            conn.execute(
                """
                INSERT INTO yahoo_cdn (symbol, `range`, `interval`, data_type, payload, fetched_at, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(symbol, `range`, `interval`, data_type) DO UPDATE SET
                    payload = excluded.payload,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at
                """,
                (symbol, range_value, interval, YAHOO_CDN_DATA_TYPE, payload, now, expires_at),
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            if conn is not None:
                conn.rollback()
        except Exception:
            pass
        if backend == "mysql" and _retry_sqlite:
            _YAHOO_CACHE_MYSQL_WRITABLE = False
            _mark_mysql_cache_unavailable(f"write yahoo_cdn failed: {type(exc).__name__}: {exc}")
            _write_cache(
                symbol,
                range_value,
                interval,
                data,
                ttl_sec,
                _retry_sqlite=False,
                _fallback_sqlite=True,
            )
    finally:
        if conn is not None:
            _close_cache_db(conn)


def _cache_get(symbol: str, range_value: str, interval: str, max_age_sec: float, *, allow_stale: bool = False) -> Optional[dict]:
    return _read_cache(symbol, range_value, interval, allow_stale=allow_stale)


def _cache_put(symbol: str, range_value: str, interval: str, data: dict, ttl_sec: float) -> None:
    _write_cache(symbol, range_value, interval, data, ttl_sec)


def _error_or_stale(symbol: str, range_value: str, interval: str, payload: dict, max_age_sec: float | None) -> dict:
    if max_age_sec is None:
        return payload
    stale = _cache_get(symbol, range_value, interval, max_age_sec, allow_stale=True)
    if stale:
        stale["_stale"] = True
        stale["_note"] = f"upstream failed ({payload.get('error')}), returning cached yahoo_finance quote"
        return stale
    return payload


async def _throttle(*, max_wait: float | None = None) -> None:
    global _last_request_time

    async with _THROTTLE_LOCK:
        elapsed = _time.time() - _last_request_time
        delay = _MIN_INTERVAL - elapsed
        if delay > 0:
            if max_wait is not None:
                delay = min(delay, max(0.0, max_wait))
            if delay > 0:
                await _asyncio.sleep(delay)
        _last_request_time = _time.time()


async def _handle_429(*, max_wait: float | None = None) -> None:
    global _consecutive_429

    _consecutive_429 += 1
    wait = min(_BACKOFF_BASE * (2 ** (_consecutive_429 - 1)), _MAX_BACKOFF)
    wait += random.uniform(0, wait * 0.3)
    if max_wait is not None:
        wait = min(wait, max(0.0, max_wait))
    if wait > 0:
        await _asyncio.sleep(wait)


def _get_yahoo_session():
    """Return the module-level Yahoo curl_cffi session."""
    global _yahoo_session, _yahoo_session_loop

    if _curl_requests is None:
        raise RuntimeError("curl_cffi is not installed")

    try:
        loop = _asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if _yahoo_session is None or _yahoo_session_loop is not loop:
        _yahoo_session = _curl_requests.AsyncSession(
            impersonate="chrome",
            timeout=15.0,
            headers=_YAHOO_SESSION_HEADERS,
        )
        _yahoo_session_loop = loop
    return _yahoo_session


def _timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, _asyncio.TimeoutError, httpx.TimeoutException)):
        return True
    name = type(exc).__name__.lower()
    return "timeout" in name


async def _send_chart(kind: str, url: str, params: dict, timeout: float):
    """One HTTP attempt. asyncio.wait_for is the timeout that actually fires.

    curl_cffi's session timeout (and a per-request timeout kwarg) has been
    observed to keep the await running well past the caller's budget, and the
    old 3x retry on each transport multiplied that into minutes per symbol.
    """
    left = max(0.05, float(timeout))

    async def _curl():
        client = _get_yahoo_session()
        return await client.get(url, params=params, timeout=left)

    async def _httpx():
        async with httpx.AsyncClient(
            headers=_BROWSER_HEADERS,
            timeout=httpx.Timeout(left),
            follow_redirects=True,
        ) as client:
            return await client.get(url, params=params)

    if kind == "curl":
        return await _asyncio.wait_for(_curl(), timeout=left)
    if kind == "httpx":
        return await _asyncio.wait_for(_httpx(), timeout=left)
    raise RuntimeError(f"unknown yahoo transport {kind}")


async def _request_chart(url: str, params: dict, timeout: float):
    """Try curl_cffi once, then httpx once, inside a single timeout budget.

    A 5xx or transport error may fall through to the other client, but neither
    client is retried in a loop. The call returns when `timeout` elapses.
    """
    deadline = _time.monotonic() + max(0.05, float(timeout))
    resp = None
    kinds = ["httpx"]
    if _curl_requests is not None:
        kinds.insert(0, "curl")
    for kind in kinds:
        left = deadline - _time.monotonic()
        if left <= 0.05:
            break
        try:
            candidate = await _send_chart(kind, url, params, left)
        except Exception as exc:
            resp = None
            if _timeout_error(exc) and deadline - _time.monotonic() <= 0.05:
                break
            continue
        if candidate is None:
            continue
        resp = candidate
        if resp.status_code not in _RETRY_STATUS_CODES:
            return resp
    return resp


def normalize_yahoo_symbol(symbol: str, market: str = "auto") -> str:
    """Normalize user-facing symbols to Yahoo chart symbols."""
    s = (symbol or "").strip().upper()
    if not s:
        raise ValueError("empty symbol")

    mapped = YAHOO_INDEX_MAP.get(s)
    if mapped:
        return mapped
    if s.startswith("^"):
        return s

    market_norm = (market or "auto").upper()
    if market_norm == "AUTO":
        if s.replace(".HK", "").isdigit():
            market_norm = "HK"
        else:
            market_norm = "US"

    if market_norm == "HK":
        core = s.replace(".HK", "").lstrip("0") or "0"
        if len(core) < 4:
            core = core.zfill(4)
        return f"{core}.HK"

    if market_norm.startswith("US"):
        if s.endswith(".US"):
            return s[:-3]
        return s

    return s


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _series_value(values: Any, idx: int, *, integer: bool = False) -> Optional[float | int]:
    if not isinstance(values, list) or idx >= len(values):
        return None
    if integer:
        return _as_int(values[idx])
    return _as_float(values[idx])


def _quote_extreme(quotes: dict, key: str, fn) -> Optional[float]:
    values = quotes.get(key)
    if not isinstance(values, list):
        return None
    cleaned = [_as_float(v) for v in values]
    cleaned = [v for v in cleaned if v is not None]
    if not cleaned:
        return None
    return fn(cleaned)


def _tz_from_meta(meta: dict) -> timezone:
    offset = _as_int(meta.get("gmtoffset"))
    if offset is None:
        return timezone.utc
    return timezone(timedelta(seconds=offset))


def _row_time(meta: dict, ts: Any, interval: str) -> Optional[str]:
    try:
        dt = datetime.fromtimestamp(int(ts), _tz_from_meta(meta))
    except (TypeError, ValueError, OSError):
        return None
    if interval in {"1d", "1wk", "1mo", "3mo"}:
        return dt.date().isoformat()
    return dt.isoformat()


def parse_yahoo_meta(meta: dict, timestamps: list, quotes: dict) -> dict:
    """Parse Yahoo v8 meta/indicators into fin-data web/quote format."""
    previous_close = (
        _as_float(meta.get("previousClose"))
        or _as_float(meta.get("chartPreviousClose"))
        or _as_float(meta.get("regularMarketPreviousClose"))
    )
    price = _as_float(meta.get("regularMarketPrice"))
    if price is None:
        price = previous_close

    change_abs = _as_float(meta.get("regularMarketChange"))
    if change_abs is None and price is not None and previous_close:
        change_abs = round(price - previous_close, 6)

    change_pct = _as_float(meta.get("regularMarketChangePercent"))
    if change_pct is None and price is not None and previous_close:
        change_pct = round((price - previous_close) / previous_close * 100, 6)

    day_high = _as_float(meta.get("regularMarketDayHigh"))
    if day_high is None:
        day_high = _quote_extreme(quotes, "high", max)

    day_low = _as_float(meta.get("regularMarketDayLow"))
    if day_low is None:
        day_low = _quote_extreme(quotes, "low", min)

    out: Dict[str, Any] = {
        "success": True,
        "symbol": meta.get("symbol"),
        "source": "yahoo_finance",
        "currency": meta.get("currency"),
        "longname": meta.get("longName") or meta.get("shortName"),
        "price": price,
        "change_abs": change_abs,
        "change_pct": change_pct,
        "previous_close": previous_close,
        "prev_close": previous_close,
        "day_high": day_high,
        "day_low": day_low,
        "week52_high": _as_float(meta.get("fiftyTwoWeekHigh")),
        "week52_low": _as_float(meta.get("fiftyTwoWeekLow")),
        "market_cap": None,
        "trailing_pe": None,
        "forward_pe": None,
        "trailing_eps": None,
        "eps_forward": None,
        "target_mean": None,
        "target_low": None,
        "target_high": None,
        "n_analysts": None,
        "dividend_yield": None,
        "beta": None,
        "recommendation": None,
        "quote_type": meta.get("instrumentType") or meta.get("quoteType"),
        "_raw_meta": meta,
    }
    return out


def parse_yahoo_history(meta: dict, timestamps: list, quotes: dict, interval: str) -> list:
    """Parse Yahoo v8 timestamp+indicators into OHLCV rows."""
    rows: List[Dict[str, Any]] = []
    if not isinstance(timestamps, list):
        return rows

    for idx, ts in enumerate(timestamps):
        row_time = _row_time(meta, ts, interval)
        if not row_time:
            continue
        row = {
            "date": row_time,
            "open": _series_value(quotes.get("open"), idx),
            "high": _series_value(quotes.get("high"), idx),
            "low": _series_value(quotes.get("low"), idx),
            "close": _series_value(quotes.get("close"), idx),
            "volume": _series_value(quotes.get("volume"), idx, integer=True),
        }
        if all(row[k] is None for k in ("open", "high", "low", "close")):
            continue
        rows.append(row)
    return rows


async def fetch_quote(
    symbol: str,
    range: str = "1d",
    interval: str = "1d",
    timeout: float = 8.0,
    market: str = "auto",
    *,
    max_attempts: int = 2,
    respect_throttle: bool = True,
    retry_429: bool = True,
) -> dict:
    """Yahoo Finance v8 chart JSON API.

    Args:
        symbol: US symbol, e.g. ^NDX, ^GSPC, ^VIX, AAPL, QQQ.
        range: Data range: 1d, 5d, 1mo, 3mo, 6mo, 1y, 5y, 10y, max.
        interval: Bar interval: 1d, 1wk, 1mo.

    Returns:
        A flat fin-data web/quote compatible dict. Network and parse errors
        return success=False instead of raising.
    """
    try:
        norm_sym = normalize_yahoo_symbol(symbol, market)
    except Exception as exc:
        return {"success": False, "symbol": symbol, "error": f"bad_symbol: {exc}"}

    params = {"interval": interval, "range": range}
    cache_ttl_sec = _cache_ttl_sec(range)
    if cache_ttl_sec is not None:
        cached = await _asyncio.to_thread(_cache_get, norm_sym, range, interval, cache_ttl_sec)
        if cached:
            return cached

    resp = None
    last_error = {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": "no_response"}
    # Host failover and 429 backoff share this budget. They must not multiply
    # `timeout` (previously 3 curl + 3 httpx + 1 sync curl, twice, plus up to 120s).
    deadline = _time.monotonic() + max(0.1, float(timeout))
    attempts_left = max(1, int(max_attempts))

    def _remaining() -> float:
        return deadline - _time.monotonic()

    for base_url in (YAHOO_CHART_URL, YAHOO_CHART_FALLBACK_URL):
        if attempts_left <= 0 or _remaining() <= 0.05:
            last_error = {
                "success": False,
                "symbol": norm_sym,
                "source": "yahoo_finance",
                "error": "timeout",
            }
            break
        url = f"{base_url}/{_url_quote(norm_sym, safe='')}"
        attempts_left -= 1
        try:
            if respect_throttle:
                await _throttle(max_wait=max(0.0, _remaining()))
            left = _remaining()
            if left <= 0.05:
                last_error = {
                    "success": False,
                    "symbol": norm_sym,
                    "source": "yahoo_finance",
                    "error": "timeout",
                }
                break
            candidate = await _request_chart(url, params, left)
        except (httpx.TimeoutException, TimeoutError, _asyncio.TimeoutError) as exc:
            last_error = {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": f"timeout: {exc}"}
            if _remaining() <= 0.05:
                break
            continue
        except httpx.RequestError as exc:
            last_error = {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": f"network: {str(exc)[:200]}"}
            continue

        if candidate is None:
            last_error = {
                "success": False,
                "symbol": norm_sym,
                "source": "yahoo_finance",
                "error": "timeout" if _remaining() <= 0.05 else "no_response",
            }
            if _remaining() <= 0.05:
                break
            continue
        resp = candidate
        if resp.status_code == 200:
            global _consecutive_429
            _consecutive_429 = 0
            break
        last_error = {
            "success": False,
            "symbol": norm_sym,
            "source": "yahoo_finance",
            "error": f"http_{resp.status_code}",
            "status_code": resp.status_code,
        }
        if resp.status_code == 429:
            if not retry_429 or _remaining() <= 0.05:
                break
            await _handle_429(max_wait=_remaining())
            if attempts_left <= 0 or _remaining() <= 0.05:
                break
            attempts_left -= 1
            try:
                if respect_throttle:
                    await _throttle(max_wait=max(0.0, _remaining()))
                left = _remaining()
                if left <= 0.05:
                    last_error = {
                        "success": False,
                        "symbol": norm_sym,
                        "source": "yahoo_finance",
                        "error": "timeout_after_429",
                    }
                    break
                retry = await _request_chart(url, params, left)
            except (httpx.TimeoutException, TimeoutError, _asyncio.TimeoutError) as exc:
                return await _asyncio.to_thread(
                    _error_or_stale,
                    norm_sym,
                    range,
                    interval,
                    {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": f"timeout_after_429: {exc}"},
                    cache_ttl_sec,
                )
            except httpx.RequestError as exc:
                return await _asyncio.to_thread(
                    _error_or_stale,
                    norm_sym,
                    range,
                    interval,
                    {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": f"network_after_429: {str(exc)[:200]}"},
                    cache_ttl_sec,
                )
            if retry is not None:
                resp = retry
                if resp.status_code == 200:
                    _consecutive_429 = 0
                    break
                last_error = {
                    "success": False,
                    "symbol": norm_sym,
                    "source": "yahoo_finance",
                    "error": f"http_{resp.status_code}_after_429",
                    "status_code": resp.status_code,
                }
            return await _asyncio.to_thread(_error_or_stale, norm_sym, range, interval, last_error, cache_ttl_sec)

    if resp is None or resp.status_code != 200:
        return await _asyncio.to_thread(_error_or_stale, norm_sym, range, interval, last_error, cache_ttl_sec)

    try:
        payload = resp.json()
    except ValueError as exc:
        return await _asyncio.to_thread(
            _error_or_stale,
            norm_sym,
            range,
            interval,
            {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": f"bad_json: {exc}"},
            cache_ttl_sec,
        )

    chart = payload.get("chart") if isinstance(payload, dict) else None
    if not isinstance(chart, dict):
        return await _asyncio.to_thread(
            _error_or_stale,
            norm_sym,
            range,
            interval,
            {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": "bad_payload"},
            cache_ttl_sec,
        )

    if chart.get("error"):
        return await _asyncio.to_thread(
            _error_or_stale,
            norm_sym,
            range,
            interval,
            {
                "success": False,
                "symbol": norm_sym,
                "source": "yahoo_finance",
                "error": str(chart.get("error"))[:300],
            },
            cache_ttl_sec,
        )

    results = chart.get("result")
    if not isinstance(results, list) or not results:
        return await _asyncio.to_thread(
            _error_or_stale,
            norm_sym,
            range,
            interval,
            {"success": False, "symbol": norm_sym, "source": "yahoo_finance", "error": "no_result"},
            cache_ttl_sec,
        )

    result = results[0] or {}
    meta = result.get("meta") or {}
    timestamps = result.get("timestamp") or []
    quote_list = ((result.get("indicators") or {}).get("quote") or [])
    quotes = quote_list[0] if quote_list else {}

    out = parse_yahoo_meta(meta, timestamps, quotes)
    out["symbol"] = normalize_yahoo_symbol(out.get("symbol") or norm_sym, market)
    out["requested_symbol"] = symbol
    out["_fetched_at"] = datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")

    if range != "1d":
        out["history"] = parse_yahoo_history(meta, timestamps, quotes, interval)

    if out.get("price") is None and out.get("previous_close") is None:
        out["success"] = False
        out["error"] = "no_price_from_yahoo"
        return await _asyncio.to_thread(_error_or_stale, norm_sym, range, interval, out, cache_ttl_sec)

    if cache_ttl_sec is not None:
        await _asyncio.to_thread(_cache_put, norm_sym, range, interval, out, cache_ttl_sec)
    out["_cached"] = False
    out["_cache_age_s"] = 0.0
    out["_stale"] = False
    return out


__all__ = [
    "YAHOO_CHART_URL",
    "YAHOO_INDEX_MAP",
    "_ensure_yahoo_cdn_table",
    "_get_cache_db",
    "_get_yahoo_session",
    "ensure_yahoo_cdn_table",
    "fetch_quote",
    "normalize_yahoo_symbol",
    "parse_yahoo_history",
    "parse_yahoo_meta",
]
