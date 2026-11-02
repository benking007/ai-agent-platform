"""US financials for tickers Tushare finance does not cover.

``us_fina_indicator`` / ``us_income`` return no rows for BRK.B (verified in
``sync/tushare_financial_backfill.py``). This read-path fallback uses, in order:

1. yfinance annual statements when the package is installed and has revenue
2. SEC companyfacts (no API key): ``Revenues`` and ``NetIncomeLoss`` for BRK-B

Figures are copied from the upstream filing or statement. Empty stays empty.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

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


def _headers() -> dict[str, str]:
    return {
        # SEC 拒绝不含联系邮箱的 UA（company_tickers 会 403）。可用 SEC_USER_AGENT 换成真实联系人。
        "User-Agent": os.getenv(
            "SEC_USER_AGENT",
            "ai-agent-platform fin-data research@example.com",
        ),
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


def bundle_for(ts_code: str, *, limit: int = 3) -> dict[str, list[dict[str, Any]]]:
    """Cached wide rows keyed by indicator/income/balancesheet/cashflow."""
    key = str(ts_code or "").strip().upper()
    if not key:
        return {}
    now = time.time()
    cached = _cache.get(key)
    if cached and now - cached[0] < _CACHE_TTL_S:
        return cached[1]
    bundle: dict[str, list[dict[str, Any]]] = {}
    frames = _yf_frames(key)
    if frames:
        mapped = rows_from_concept_map(
            _yf_label_map(frames), ts_code=key, source=YF_SOURCE, limit=limit
        )
        if mapped.get("indicator"):
            bundle = mapped
    if not bundle.get("indicator"):
        try:
            bundle = _sec_bundle(key, limit=max(limit, 3))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            # 不把瞬时失败写进 6 小时缓存，否则一次 403 会把 BRK.B 钉成空财务。
            return {}
    _cache[key] = (now, bundle)
    return bundle


def rows_for(ts_code: str, table: str, *, limit: int = 3) -> list[dict[str, Any]]:
    bundle = bundle_for(ts_code, limit=limit)
    rows = bundle.get(table) or []
    return list(rows)[: max(1, int(limit or 3))]


def clear_cache() -> None:
    global _cik_cache
    _cache.clear()
    _cik_cache = None
