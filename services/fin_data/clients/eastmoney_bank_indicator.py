"""A-share bank regulatory metrics from Eastmoney F10 main indicators.

Tushare ``fina_indicator`` does not carry 净息差 / 不良率 / 拨备覆盖率 / CET1.
Eastmoney ``ZYZBAjaxNew`` publishes those disclosed figures for ``ORG_TYPE=银行``.
Values are copied as published percentages. Nothing is derived or filled in.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SOURCE = "eastmoney/ZYZBAjaxNew"
_URL = (
    "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/"
    "ZYZBAjaxNew?type=0&code={em_code}"
)
_CACHE_TTL_S = float(os.getenv("BANK_INDICATOR_CACHE_TTL_S", "21600"))
_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

_FIELDS = {
    "nim": "NET_INTEREST_MARGIN",
    "npl_ratio": "NONPERLOAN",
    "provision_coverage": "BLDKBBL",
    "cet1": "HXYJBCZL",
}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or abs(number) == float("inf"):
        return None
    return number


def em_symbol(code: str) -> str:
    """Bare or suffixed A-share code → Eastmoney ``SH600036`` style symbol."""
    text = str(code or "").strip().upper()
    if text.startswith(("SH", "SZ", "BJ")) and text[2:8].isdigit():
        return text[:8]
    bare = text.split(".", 1)[0]
    if not bare.isdigit():
        return text
    suffix = text.split(".", 1)[1] if "." in text else ""
    if suffix == "SZ" or bare.startswith(("0", "3")):
        venue = "SZ"
    elif suffix == "BJ" or bare.startswith(("4", "8")):
        venue = "BJ"
    else:
        venue = "SH"
    return f"{venue}{bare}"


def parse_bank_indicator(payload: Any) -> list[dict[str, Any]]:
    """Return disclosed bank rows, newest first. Non-bank or null metrics are dropped."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    rows: list[dict[str, Any]] = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        item = {
            "ts_code": raw.get("SECUCODE") or None,
            "name": raw.get("SECURITY_NAME_ABBR") or None,
            "org_type": raw.get("ORG_TYPE") or None,
            "end_date": str(raw.get("REPORT_DATE") or "")[:10] or None,
            "ann_date": str(raw.get("NOTICE_DATE") or "")[:10] or None,
            "report_name": raw.get("REPORT_DATE_NAME") or None,
            "source": SOURCE,
        }
        for key, field in _FIELDS.items():
            item[key] = _num(raw.get(field))
        if any(item[key] is not None for key in _FIELDS):
            rows.append(item)
    return rows


def bare_code(code: str) -> str:
    """Stable store key: ``600036`` from ``600036.SH`` / ``SH600036``."""
    text = str(code or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    for prefix in ("SH", "SZ", "BJ"):
        if text.startswith(prefix) and text[len(prefix):].isdigit():
            text = text[len(prefix):]
            break
    return text


def _db_path() -> Path:
    raw = os.getenv("BANK_INDICATOR_DB")
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / "data" / "bank_indicator.sqlite"


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bank_indicator (
            code TEXT NOT NULL,
            end_date TEXT NOT NULL,
            ts_code TEXT,
            name TEXT,
            org_type TEXT,
            nim REAL,
            npl_ratio REAL,
            provision_coverage REAL,
            cet1 REAL,
            ann_date TEXT,
            report_name TEXT,
            source TEXT,
            PRIMARY KEY (code, end_date)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bank_indicator_status (
            code TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            row_count INTEGER,
            error TEXT,
            fetched_at TEXT NOT NULL
        )
        """
    )
    return conn


def _max_age_hours() -> float:
    try:
        return float(os.getenv("BANK_INDICATOR_MAX_AGE_HOURS", "96"))
    except ValueError:
        return 96.0


def _is_fresh(stamp: str | None, *, now=None) -> bool:
    if not stamp:
        return False
    text = str(stamp).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    age = clock - parsed.astimezone(timezone.utc)
    return age.total_seconds() <= _max_age_hours() * 3600


def read_status(code: str) -> dict[str, Any] | None:
    key = bare_code(code)
    path = _db_path()
    if not key or not path.exists():
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM bank_indicator_status WHERE code = ?",
            (key,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def mark_status(code: str, status: str, *, row_count: int | None = None, error: str | None = None) -> None:
    key = bare_code(code)
    if not key:
        return
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO bank_indicator_status (code, status, row_count, error, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                status=excluded.status,
                row_count=excluded.row_count,
                error=excluded.error,
                fetched_at=excluded.fetched_at
            """,
            (
                key,
                status,
                row_count,
                error,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def read_store(code: str) -> list[dict[str, Any]]:
    key = bare_code(code)
    path = _db_path()
    if not key or not path.exists():
        return []
    conn = _connect()
    try:
        found = conn.execute(
            "SELECT * FROM bank_indicator WHERE code = ? ORDER BY end_date DESC",
            (key,),
        ).fetchall()
    finally:
        conn.close()
    rows = []
    for row in found:
        item = dict(row)
        item.pop("code", None)
        rows.append(item)
    return rows


def write_store(code: str, rows: list[dict[str, Any]]) -> int:
    """Persist disclosed rows. An empty list does not invent or delete history."""
    key = bare_code(code)
    if not key or not rows:
        return 0
    conn = _connect()
    try:
        for row in rows:
            conn.execute(
                """
                INSERT INTO bank_indicator (
                    code, end_date, ts_code, name, org_type, nim, npl_ratio,
                    provision_coverage, cet1, ann_date, report_name, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code, end_date) DO UPDATE SET
                    ts_code=excluded.ts_code,
                    name=excluded.name,
                    org_type=excluded.org_type,
                    nim=excluded.nim,
                    npl_ratio=excluded.npl_ratio,
                    provision_coverage=excluded.provision_coverage,
                    cet1=excluded.cet1,
                    ann_date=excluded.ann_date,
                    report_name=excluded.report_name,
                    source=excluded.source
                """,
                (
                    key,
                    row.get("end_date") or "",
                    row.get("ts_code"),
                    row.get("name"),
                    row.get("org_type"),
                    row.get("nim"),
                    row.get("npl_ratio"),
                    row.get("provision_coverage"),
                    row.get("cet1"),
                    row.get("ann_date"),
                    row.get("report_name"),
                    row.get("source") or SOURCE,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    mark_status(key, "ok", row_count=len(rows))
    return len(rows)


def list_stored_codes() -> list[str]:
    path = _db_path()
    if not path.exists():
        return []
    conn = _connect()
    try:
        found = conn.execute(
            "SELECT code FROM bank_indicator_status WHERE status = 'ok' ORDER BY code"
        ).fetchall()
    finally:
        conn.close()
    return [str(row["code"]) for row in found]


def fetch_bank_indicator(code: str, *, opener=None, now=None, use_cache: bool = True) -> list[dict[str, Any]]:
    """Fetch one bank's disclosed four-piece. Empty when the source has none."""
    symbol = em_symbol(code)
    clock = time.time if now is None else now
    cached = _cache.get(symbol)
    if use_cache and cached and clock() - cached[0] < _CACHE_TTL_S:
        return list(cached[1])
    url = _URL.format(em_code=symbol)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": os.getenv(
                "EASTMONEY_USER_AGENT",
                "ai-agent-platform fin-data",
            ),
            "Referer": "https://emweb.securities.eastmoney.com/",
        },
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        raise
    rows = parse_bank_indicator(payload)
    _cache[symbol] = (clock(), rows)
    return list(rows)


def load_bank_indicator(code: str, *, opener=None) -> list[dict[str, Any]]:
    """Prefer a fresh daily snapshot. Live Eastmoney runs only on a miss.

    Pytest stays offline unless BANK_INDICATOR_LIVE=1. A fresh ``empty`` status
    stays empty. A fresh ``error`` keeps the last disclosed rows.
    """
    status = read_status(code)
    stored = read_store(code)
    if status and _is_fresh(status.get("fetched_at")):
        if status.get("status") == "empty":
            return []
        if stored and status.get("status") in {"ok", "error"}:
            return stored
    elif stored and not status:
        return stored
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("BANK_INDICATOR_LIVE") != "1":
        return stored
    try:
        rows = fetch_bank_indicator(code, opener=opener, use_cache=False)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        mark_status(code, "error", error=f"{type(exc).__name__}: {exc}", row_count=len(stored))
        if stored:
            return stored
        raise
    if rows:
        try:
            write_store(code, rows)
        except sqlite3.Error:
            pass
        return rows
    mark_status(code, "empty", row_count=0)
    return []


def refresh_bank_indicator(code: str, *, opener=None) -> list[dict[str, Any]]:
    """Daily job entry: always hit the source. Empty upstream writes no metric rows."""
    try:
        rows = fetch_bank_indicator(code, opener=opener, use_cache=False)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        mark_status(code, "error", error=f"{type(exc).__name__}: {exc}")
        raise
    if rows:
        write_store(code, rows)
    else:
        mark_status(code, "empty", row_count=0)
    return rows


def clear_cache() -> None:
    _cache.clear()
