# -*- coding: utf-8 -*-
"""Finnhub proxy routes for fin-data.

The health route is intentionally local-only and does not require an API key.
Data routes require FINNHUB_API_KEY and return a sanitized 503 on upstream
or configuration failures.
"""

from __future__ import annotations

import os
from typing import Any

import requests
from fastapi import APIRouter, Query

from core._error_utils import safe_error

FINNHUB_BASE = os.getenv("FINNHUB_BASE_URL", "https://finnhub.io/api/v1").rstrip("/")
FINNHUB_TIMEOUT = float(os.getenv("FINNHUB_TIMEOUT_SEC", "10"))

router = APIRouter(prefix="/api/v1/finnhub", tags=["finnhub"])


def _api_key() -> str:
    key = os.getenv("FINNHUB_API_KEY", "").strip()
    if not key:
        raise RuntimeError("FINNHUB_API_KEY not set")
    return key


def _get(endpoint: str, params: dict[str, Any]) -> Any:
    q = dict(params)
    q["token"] = _api_key()
    resp = requests.get(
        f"{FINNHUB_BASE}{endpoint}",
        params=q,
        timeout=FINNHUB_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


@router.get("/health")
def finnhub_health():
    return {
        "status": "ok",
        "configured": bool(os.getenv("FINNHUB_API_KEY", "").strip()),
        "base_url": FINNHUB_BASE,
        "endpoints": ["quote", "profile", "news", "financials", "metrics"],
    }


@router.get("/quote")
def finnhub_quote(symbol: str = Query(..., min_length=1, max_length=32)):
    try:
        sym = symbol.strip().upper()
        return {
            "symbol": sym,
            "quote": _get("/quote", {"symbol": sym}),
            "_source": "finnhub/quote",
        }
    except Exception as e:  # noqa: BLE001
        return safe_error("finnhub_failed", e, status=503)


@router.get("/profile")
def finnhub_profile(symbol: str = Query(..., min_length=1, max_length=32)):
    try:
        sym = symbol.strip().upper()
        return {
            "symbol": sym,
            "profile": _get("/stock/profile2", {"symbol": sym}),
            "_source": "finnhub/stock/profile2",
        }
    except Exception as e:  # noqa: BLE001
        return safe_error("finnhub_failed", e, status=503)


@router.get("/news")
def finnhub_news(
    category: str = Query("general", min_length=1, max_length=32),
    count: int = Query(10, ge=1, le=50),
):
    try:
        items = _get("/news", {"category": category.strip().lower()})
        if not isinstance(items, list):
            items = []
        items = items[:count]
        return {
            "category": category,
            "count": len(items),
            "items": items,
            "_source": "finnhub/news",
        }
    except Exception as e:  # noqa: BLE001
        return safe_error("finnhub_failed", e, status=503)


@router.get("/financials")
def finnhub_financials(
    symbol: str = Query(..., min_length=1, max_length=32),
    freq: str = Query("quarterly", pattern="^(annual|quarterly)$"),
):
    try:
        sym = symbol.strip().upper()
        return {
            "symbol": sym,
            "freq": freq,
            "financials": _get("/stock/financials", {"symbol": sym, "freq": freq}),
            "_source": "finnhub/stock/financials",
        }
    except Exception as e:  # noqa: BLE001
        return safe_error("finnhub_failed", e, status=503)


@router.get("/metrics")
def finnhub_metrics(
    symbol: str = Query(..., min_length=1, max_length=32),
    metric: str = Query("all", min_length=1, max_length=32),
):
    try:
        sym = symbol.strip().upper()
        return {
            "symbol": sym,
            "metric": metric,
            "metrics": _get("/stock/metric", {"symbol": sym, "metric": metric}),
            "_source": "finnhub/stock/metric",
        }
    except Exception as e:  # noqa: BLE001
        return safe_error("finnhub_failed", e, status=503)
