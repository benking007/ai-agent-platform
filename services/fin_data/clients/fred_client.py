"""Small FRED client for credit-spread series used by composite signals."""

from __future__ import annotations

import asyncio
import csv
import math
import os
from datetime import datetime, timedelta, timezone
from io import StringIO
from typing import Any

try:
    from curl_cffi import requests as _curl_requests
except Exception:  # noqa: BLE001
    _curl_requests = None  # type: ignore[assignment]

try:
    import requests as _requests
except Exception:  # noqa: BLE001
    _requests = None  # type: ignore[assignment]

FRED_OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_GRAPH_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

FRED_CREDIT_SERIES = {
    "hy_oas": {
        "series_id": "BAMLH0A0HYM2",
        "name": "ICE BofA US High Yield Index Option-Adjusted Spread",
    },
    "ig_oas": {
        "series_id": "BAMLC0A0CM",
        "name": "ICE BofA US Corporate Index Option-Adjusted Spread",
    },
}

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json,text/csv,application/csv,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
}
BJ_TZ = timezone(timedelta(hours=8))


def _generated_at() -> str:
    return datetime.now(BJ_TZ).isoformat(timespec="seconds")


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        out = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _clean_observations(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        value = _as_float(row.get("value"))
        date = str(row.get("date") or row.get("observation_date") or "").strip()
        if not date or value is None:
            continue
        out.append({"date": date, "value": value})
    out.sort(key=lambda item: item["date"])
    return out


def _limit_latest(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if limit <= 0:
        return rows
    return rows[-limit:]


def _success_payload(
    *,
    series_id: str,
    source: str,
    observations: list[dict[str, Any]],
    api_key_configured: bool,
) -> dict[str, Any]:
    latest = observations[-1] if observations else None
    generated_at = _generated_at()
    return {
        "success": bool(observations),
        "series_id": series_id,
        "source": source,
        "api_key_configured": api_key_configured,
        "count": len(observations),
        "latest": latest,
        "sourceAsOf": latest.get("date") if isinstance(latest, dict) else None,
        "observations": observations,
        "generated_at": generated_at,
        "asOf": generated_at,
        "updated": generated_at,
    }


def _sync_get(url: str, *, params: dict[str, Any], timeout: float):
    if _curl_requests is not None:
        return _curl_requests.get(
            url,
            params=params,
            headers=_HEADERS,
            impersonate="chrome120",
            timeout=timeout,
        )
    if _requests is not None:
        return _requests.get(url, params=params, headers=_HEADERS, timeout=timeout)
    raise RuntimeError("No HTTP client available for FRED requests")


async def _fetch_series_api(
    series_id: str,
    *,
    api_key: str,
    limit: int,
    timeout: float,
) -> dict[str, Any]:
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "limit": str(limit),
        "sort_order": "desc",
    }
    try:
        resp = await asyncio.to_thread(_sync_get, FRED_OBSERVATIONS_URL, params=params, timeout=timeout)
        payload = resp.json()
        if resp.status_code >= 400 or payload.get("error_code"):
            return {
                "success": False,
                "series_id": series_id,
                "source": "fred_api",
                "api_key_configured": True,
                "status_code": resp.status_code,
                "error": payload.get("error_message") or payload.get("error_code") or "fred_api_error",
                "generated_at": _generated_at(),
            }
        observations = _limit_latest(_clean_observations(payload.get("observations")), limit)
        return _success_payload(
            series_id=series_id,
            source="fred_api",
            observations=observations,
            api_key_configured=True,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "series_id": series_id,
            "source": "fred_api",
            "api_key_configured": True,
            "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            "generated_at": _generated_at(),
        }


async def _fetch_series_csv(
    series_id: str,
    *,
    limit: int,
    timeout: float,
    api_key_configured: bool,
) -> dict[str, Any]:
    try:
        resp = await asyncio.to_thread(_sync_get, FRED_GRAPH_CSV_URL, params={"id": series_id}, timeout=timeout)
        if resp.status_code >= 400:
            return {
                "success": False,
                "series_id": series_id,
                "source": "fred_graph_csv",
                "api_key_configured": api_key_configured,
                "status_code": resp.status_code,
                "error": f"fred_csv_http_{resp.status_code}",
                "generated_at": _generated_at(),
            }
        reader = csv.DictReader(StringIO(resp.text))
        rows = []
        for row in reader:
            value = _as_float(row.get(series_id))
            date = str(row.get("observation_date") or row.get("DATE") or "").strip()
            if date and value is not None:
                rows.append({"date": date, "value": value})
        observations = _limit_latest(_clean_observations(rows), limit)
        payload = _success_payload(
            series_id=series_id,
            source="fred_graph_csv",
            observations=observations,
            api_key_configured=api_key_configured,
        )
        payload["note"] = "Used official FRED graph CSV fallback because FRED_API_KEY is not configured or API failed."
        return payload
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "series_id": series_id,
            "source": "fred_graph_csv",
            "api_key_configured": api_key_configured,
            "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            "generated_at": _generated_at(),
        }


async def fetch_fred_series_observations(
    series_id: str,
    *,
    limit: int = 1260,
    timeout: float = 8.0,
    api_key: str | None = None,
    allow_csv_fallback: bool = True,
) -> dict[str, Any]:
    """Fetch latest FRED observations.

    The documented FRED Web Services API requires an API key. For operational
    continuity, callers may allow the official FRED graph CSV as a read-only
    fallback when a key is not configured.
    """
    normalized = (series_id or "").strip().upper()
    if not normalized:
        return {"success": False, "error": "empty_series_id", "generated_at": _generated_at()}

    key = (api_key or os.getenv("FRED_API_KEY") or "").strip()
    limit = max(1, min(int(limit), 5000))
    if key:
        payload = await _fetch_series_api(normalized, api_key=key, limit=limit, timeout=timeout)
        if payload.get("success") or not allow_csv_fallback:
            return payload

    if allow_csv_fallback:
        return await _fetch_series_csv(
            normalized,
            limit=limit,
            timeout=timeout,
            api_key_configured=bool(key),
        )

    return {
        "success": False,
        "series_id": normalized,
        "source": "fred_api",
        "api_key_configured": False,
        "error": "FRED_API_KEY is not configured",
        "generated_at": _generated_at(),
    }


async def fetch_credit_spreads(*, limit: int = 1260, timeout: float = 8.0) -> dict[str, Any]:
    """Fetch HY and investment-grade OAS series from FRED."""
    tasks = {
        key: fetch_fred_series_observations(
            cfg["series_id"],
            limit=limit,
            timeout=timeout,
            allow_csv_fallback=True,
        )
        for key, cfg in FRED_CREDIT_SERIES.items()
    }
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    series: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for key, result in zip(tasks.keys(), results):
        if isinstance(result, Exception):
            series[key] = {"success": False, "error": f"{type(result).__name__}: {str(result)[:180]}"}
            errors[key] = series[key]["error"]
            continue
        cfg = FRED_CREDIT_SERIES[key]
        result["name"] = cfg["name"]
        series[key] = result
        if not result.get("success"):
            errors[key] = str(result.get("error") or "unknown")

    successful = [key for key, payload in series.items() if isinstance(payload, dict) and payload.get("success")]
    source_dates = [
        str(payload.get("sourceAsOf"))
        for payload in series.values()
        if isinstance(payload, dict) and payload.get("sourceAsOf")
    ]
    generated_at = _generated_at()
    return {
        "success": bool(successful),
        "source": "fred",
        "sourceAsOf": max(source_dates) if source_dates else None,
        "series": series,
        "successful_series": successful,
        "errors": errors,
        "generated_at": generated_at,
        "asOf": generated_at,
        "updated": generated_at,
    }
