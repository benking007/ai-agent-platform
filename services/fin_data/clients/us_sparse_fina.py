"""US financials for tickers Tushare finance does not cover.

``us_fina_indicator`` / ``us_income`` return no rows for BRK.B (verified in
``sync/tushare_financial_backfill.py``). This read-path fallback uses, in order:

1. yfinance annual statements when the package is installed and has revenue
2. SEC companyfacts (no API key): ``Revenues`` and ``NetIncomeLoss`` for BRK-B

Figures are copied from the upstream filing or statement. Empty stays empty.

SEC fair access requires ``SEC_USER_AGENT`` (application name plus a contact
email). The variable is read only here. When it is missing, the SEC leg
raises ``SecUserAgentError`` instead of sending an empty or placeholder
User-Agent. yfinance does not need the variable.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("fin-data.us_sparse_fina")

_SEC_UA_MESSAGE = (
    "SEC_USER_AGENT 未配置或未包含联系邮箱。"
    "SEC fair access 要求 User-Agent 同时写明应用名和可联系邮箱"
    "（https://www.sec.gov/os/accessing-edgar-data）。"
    "请在 fin-data 的 .env（生产也可写在 /etc/fin-data-prod.env）设置，例如 "
    "SEC_USER_AGENT=ai-agent-platform fin-data ops@example.com。"
    "未配置时不会发 SEC 请求，也不会把这次失败记成空数据。"
)


class SecUserAgentError(RuntimeError):
    """``SEC_USER_AGENT`` is unset or has no contact email."""


SEC_SOURCE = "sec/companyfacts"
YF_SOURCE = "yfinance/annual"
_TICKER_URL = "https://www.sec.gov/files/company_tickers.json"
_CONCEPT_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{concept}.json"
)
_CACHE_TTL_S = float(os.getenv("US_SPARSE_FINA_CACHE_TTL_S", "21600"))
_cache: dict[str, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
_cik_cache: dict[str, str] | None = None

_SEC_FIELDS = {
    "income": {
        "operate_income": ("Revenues", "SalesRevenueNet", "RevenueFromContractWithCustomerExcludingAssessedTax"),
        "total_revenue": ("Revenues", "SalesRevenueNet"),
        "revenue": ("Revenues", "SalesRevenueNet"),
        "parent_holder_netprofit": ("NetIncomeLoss",),
        "n_income": ("NetIncomeLoss",),
    },
    "balancesheet": {
        "total_assets": ("Assets",),
        "total_liab": ("Liabilities",),
        "money_cap": (
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ),
    },
    "cashflow": {
        "n_cashflow_act": ("NetCashProvidedByUsedInOperatingActivities",),
        "c_pay_acq_const_fiolta": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    },
}

_YF_FIELDS = {
    "income": {
        "operate_income": ("Total Revenue", "Operating Revenue"),
        "total_revenue": ("Total Revenue", "Operating Revenue"),
        "revenue": ("Total Revenue", "Operating Revenue"),
        "parent_holder_netprofit": ("Net Income Common Stockholders", "Net Income"),
        "n_income": ("Net Income Common Stockholders", "Net Income"),
        "gross_profit": ("Gross Profit",),
        "basic_eps": ("Basic EPS",),
        "diluted_eps": ("Diluted EPS",),
    },
    "balancesheet": {
        "total_assets": ("Total Assets",),
        "total_liab": (
            "Total Liabilities Net Minority Interest",
            "Total Liabilities",
        ),
        "money_cap": (
            "Cash And Cash Equivalents",
            "Cash Cash Equivalents And Short Term Investments",
        ),
    },
    "cashflow": {
        "n_cashflow_act": ("Operating Cash Flow",),
        "c_pay_acq_const_fiolta": ("Capital Expenditure",),
    },
}


def sec_ticker(ts_code: str) -> str:
    text = str(ts_code or "").strip().upper()
    text = re.sub(r"\.(US|NASDAQ|NYSE|AMEX)$", "", text)
    return text.replace(".", "-")


def sec_user_agent() -> str:
    """Return the configured SEC User-Agent, or raise if it cannot be used.

    SEC rejects anonymous clients. A placeholder address is not a substitute:
    operators set a real contact in the environment, and this function refuses
    to invent one.
    """
    raw = os.getenv("SEC_USER_AGENT", "").strip()
    if raw and "@" in raw:
        return raw
    logger.error(_SEC_UA_MESSAGE)
    raise SecUserAgentError(_SEC_UA_MESSAGE)


def _headers() -> dict[str, str]:
    return {
        "User-Agent": sec_user_agent(),
        "Accept": "application/json",
    }


def _get_json(url: str, *, timeout: float = 20) -> Any:
    request = urllib.request.Request(url, headers=_headers())
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _compact_date(value: str) -> str | None:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) < 8:
        return None
    return digits[:8]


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


def annual_concept_values(payload: Any) -> dict[str, float]:
    """Latest filed 10-K FY value per period end (``YYYY-MM-DD``)."""
    if not isinstance(payload, dict):
        return {}
    units = payload.get("units") if isinstance(payload.get("units"), dict) else {}
    series = units.get("USD") or units.get("USD/shares") or []
    best: dict[str, tuple[str, float]] = {}
    for rec in series:
        if not isinstance(rec, dict):
            continue
        if rec.get("form") not in {"10-K", "10-K/A"}:
            continue
        if rec.get("fp") not in {None, "FY"}:
            continue
        end = str(rec.get("end") or "")
        value = _num(rec.get("val"))
        if not end or value is None:
            continue
        filed = str(rec.get("filed") or "")
        prev = best.get(end)
        if prev is None or filed >= prev[0]:
            best[end] = (filed, value)
    return {end: value for end, (_, value) in best.items()}


def rows_from_concept_map(
    concept_values: dict[str, dict[str, float]],
    *,
    ts_code: str,
    source: str,
    limit: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """Pivot concept-or-label series into wide statement rows plus an indicator row."""
    field_map = _SEC_FIELDS if source == SEC_SOURCE else _YF_FIELDS
    tables: dict[str, list[dict[str, Any]]] = {}
    for table, fields in field_map.items():
        by_end: dict[str, dict[str, Any]] = {}
        for column, names in fields.items():
            series: dict[str, float] = {}
            for name in names:
                found = concept_values.get(name) or {}
                for end, value in found.items():
                    series.setdefault(end, value)
            for end, value in series.items():
                row = by_end.setdefault(end, {
                    "ts_code": ts_code,
                    "end_date": _compact_date(end),
                    "currency": "USD",
                    "report_type": "FY",
                    "_source": source,
                })
                if column not in row:
                    row[column] = value
        ordered = [
            by_end[end]
            for end in sorted(by_end, reverse=True)
            if by_end[end].get("end_date")
        ]
        tables[table] = ordered[: max(1, int(limit or 3))]
    indicator: list[dict[str, Any]] = []
    for row in tables.get("income") or []:
        if row.get("operate_income") is None and row.get("parent_holder_netprofit") is None:
            continue
        indicator.append({
            "ts_code": ts_code,
            "end_date": row.get("end_date"),
            "currency": "USD",
            "report_type": "FY",
            "operate_income": row.get("operate_income"),
            "parent_holder_netprofit": row.get("parent_holder_netprofit"),
            "basic_eps": row.get("basic_eps"),
            "diluted_eps": row.get("diluted_eps"),
            "gross_profit": row.get("gross_profit"),
            "_source": source,
        })
    tables["indicator"] = indicator[: max(1, int(limit or 3))]
    return tables


def _lookup_cik(ticker: str) -> str | None:
    global _cik_cache
    if _cik_cache is None:
        payload = _get_json(_TICKER_URL, timeout=30)
        mapping: dict[str, str] = {}
        if isinstance(payload, dict):
            for row in payload.values():
                if not isinstance(row, dict):
                    continue
                key = str(row.get("ticker") or "").upper()
                cik = row.get("cik_str")
                if key and cik is not None:
                    mapping[key] = str(int(cik)).zfill(10)
        _cik_cache = mapping
    return _cik_cache.get(ticker)


def _sec_bundle(ts_code: str, *, limit: int) -> dict[str, list[dict[str, Any]]]:
    ticker = sec_ticker(ts_code)
    cik = _lookup_cik(ticker)
    if not cik:
        return {}
    wanted = []
    for fields in _SEC_FIELDS.values():
        for names in fields.values():
            for name in names:
                if name not in wanted:
                    wanted.append(name)
    concept_values: dict[str, dict[str, float]] = {}
    for concept in wanted:
        try:
            payload = _get_json(_CONCEPT_URL.format(cik=cik, concept=concept), timeout=20)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            continue
        series = annual_concept_values(payload)
        if series:
            concept_values[concept] = series
    if not concept_values:
        return {}
    return rows_from_concept_map(
        concept_values, ts_code=ts_code, source=SEC_SOURCE, limit=limit
    )


def _yf_label_map(frames: dict[str, list[dict[str, Any]]]) -> dict[str, dict[str, float]]:
    """``frames`` is statement → [{end, fields:{label: value}}]."""
    concept_values: dict[str, dict[str, float]] = {}
    for rows in frames.values():
        for row in rows:
            end = str(row.get("end") or "")
            fields = row.get("fields") if isinstance(row.get("fields"), dict) else {}
            for label, value in fields.items():
                number = _num(value)
                if not end or number is None:
                    continue
                concept_values.setdefault(str(label), {}).setdefault(end, number)
    return concept_values


def _yf_frames(symbol: str) -> dict[str, list[dict[str, Any]]]:
    try:
        import yfinance as yf  # type: ignore
    except ImportError:
        return {}
    ticker = yf.Ticker(sec_ticker(symbol))
    frames = {
        "income": getattr(ticker, "income_stmt", None),
        "balancesheet": getattr(ticker, "balance_sheet", None),
        "cashflow": getattr(ticker, "cashflow", None),
    }
    parsed: dict[str, list[dict[str, Any]]] = {}
    for name, frame in frames.items():
        if frame is None or getattr(frame, "empty", True):
            continue
        rows = []
        for col in frame.columns:
            end = col.date().isoformat() if hasattr(col, "date") else str(col)[:10]
            fields = {}
            for idx in frame.index:
                fields[str(idx)] = frame.loc[idx, col]
            rows.append({"end": end, "fields": fields})
        parsed[name] = rows
    return parsed


def _db_path() -> Path:
    raw = os.getenv("US_SPARSE_FINA_DB")
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / "data" / "us_sparse_fina.sqlite"


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS us_sparse_fina (
            ts_code TEXT NOT NULL,
            table_name TEXT NOT NULL,
            rows_json TEXT NOT NULL,
            source TEXT,
            PRIMARY KEY (ts_code, table_name)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS us_sparse_fina_status (
            ts_code TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            row_count INTEGER,
            source TEXT,
            error TEXT,
            fetched_at TEXT NOT NULL
        )
        """
    )
    return conn


def _max_age_hours() -> float:
    try:
        return float(os.getenv("US_SPARSE_FINA_MAX_AGE_HOURS", "96"))
    except ValueError:
        return 96.0


def _is_fresh(stamp: str | None) -> bool:
    if not stamp:
        return False
    text = str(stamp).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)
    return age.total_seconds() <= _max_age_hours() * 3600


def read_status(ts_code: str) -> dict[str, Any] | None:
    key = str(ts_code or "").strip().upper()
    if not key or not _db_path().exists():
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM us_sparse_fina_status WHERE ts_code = ?",
            (key,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def mark_status(
    ts_code: str,
    status: str,
    *,
    row_count: int | None = None,
    source: str | None = None,
    error: str | None = None,
) -> None:
    key = str(ts_code or "").strip().upper()
    if not key:
        return
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO us_sparse_fina_status
                (ts_code, status, row_count, source, error, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(ts_code) DO UPDATE SET
                status=excluded.status,
                row_count=excluded.row_count,
                source=excluded.source,
                error=excluded.error,
                fetched_at=excluded.fetched_at
            """,
            (
                key,
                status,
                row_count,
                source,
                error,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def read_store(ts_code: str) -> dict[str, list[dict[str, Any]]]:
    key = str(ts_code or "").strip().upper()
    if not key or not _db_path().exists():
        return {}
    conn = _connect()
    try:
        found = conn.execute(
            "SELECT table_name, rows_json FROM us_sparse_fina WHERE ts_code = ?",
            (key,),
        ).fetchall()
    finally:
        conn.close()
    bundle: dict[str, list[dict[str, Any]]] = {}
    for row in found:
        try:
            parsed = json.loads(row["rows_json"])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            bundle[str(row["table_name"])] = parsed
    return bundle


def write_store(ts_code: str, bundle: dict[str, list[dict[str, Any]]]) -> int:
    """Persist a live bundle. Refuses to store a bundle with no indicator rows."""
    key = str(ts_code or "").strip().upper()
    indicator = bundle.get("indicator") or []
    if not key or not indicator:
        return 0
    source = str(indicator[0].get("_source") or "")
    conn = _connect()
    try:
        conn.execute("DELETE FROM us_sparse_fina WHERE ts_code = ?", (key,))
        for table, rows in bundle.items():
            if not rows:
                continue
            conn.execute(
                """
                INSERT INTO us_sparse_fina (ts_code, table_name, rows_json, source)
                VALUES (?, ?, ?, ?)
                """,
                (key, table, json.dumps(rows, ensure_ascii=False), source),
            )
        conn.commit()
    finally:
        conn.close()
    mark_status(key, "ok", row_count=len(indicator), source=source)
    return len(indicator)


def list_stored_codes() -> list[str]:
    if not _db_path().exists():
        return []
    conn = _connect()
    try:
        found = conn.execute(
            "SELECT ts_code FROM us_sparse_fina_status WHERE status = 'ok' ORDER BY ts_code"
        ).fetchall()
    finally:
        conn.close()
    return [str(row["ts_code"]) for row in found]


def _live_bundle(ts_code: str, *, limit: int) -> dict[str, list[dict[str, Any]]]:
    """yfinance annual, then SEC companyfacts. Does not touch Tushare."""
    bundle: dict[str, list[dict[str, Any]]] = {}
    frames = _yf_frames(ts_code)
    if frames:
        mapped = rows_from_concept_map(
            _yf_label_map(frames), ts_code=ts_code, source=YF_SOURCE, limit=limit
        )
        if mapped.get("indicator"):
            bundle = mapped
    if not bundle.get("indicator"):
        bundle = _sec_bundle(ts_code, limit=max(limit, 3))
    return bundle


def bundle_for(ts_code: str, *, limit: int = 3, refresh: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Wide rows keyed by indicator/income/balancesheet/cashflow.

    A fresh sqlite snapshot wins over a cold SEC call. ``refresh=True`` is the
    daily preheat path and always pulls upstream.
    """
    key = str(ts_code or "").strip().upper()
    if not key:
        return {}
    now = time.time()
    if not refresh:
        cached = _cache.get(key)
        if cached and now - cached[0] < _CACHE_TTL_S:
            return cached[1]
        status = read_status(key)
        if status and _is_fresh(status.get("fetched_at")):
            if status.get("status") == "empty":
                return {}
            stored = read_store(key)
            if stored.get("indicator") and status.get("status") in {"ok", "error"}:
                _cache[key] = (now, stored)
                return stored
        if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("US_SPARSE_FINA_LIVE") != "1":
            return read_store(key)
    try:
        bundle = _live_bundle(key, limit=limit)
    except SecUserAgentError as exc:
        mark_status(key, "error", error=str(exc))
        raise
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        mark_status(key, "error", error=f"{type(exc).__name__}: {exc}")
        # 日更必须把失败抛回去，cron 才能重试并记 failed。读路径才允许退回上次快照。
        if refresh:
            raise
        stored = read_store(key)
        if stored.get("indicator"):
            return stored
        return {}
    if bundle.get("indicator"):
        try:
            write_store(key, bundle)
        except sqlite3.Error:
            pass
        _cache[key] = (now, bundle)
        return bundle
    mark_status(key, "empty", row_count=0)
    return {}


def refresh_sparse_fina(ts_code: str, *, limit: int = 3) -> list[dict[str, Any]]:
    """Daily preheat. Empty upstream does not invent rows or touch Tushare watermarks."""
    bundle = bundle_for(ts_code, limit=limit, refresh=True)
    return list(bundle.get("indicator") or [])


def rows_for(ts_code: str, table: str, *, limit: int = 3) -> list[dict[str, Any]]:
    bundle = bundle_for(ts_code, limit=limit)
    rows = bundle.get(table) or []
    return list(rows)[: max(1, int(limit or 3))]


def clear_cache() -> None:
    global _cik_cache
    _cache.clear()
    _cik_cache = None
