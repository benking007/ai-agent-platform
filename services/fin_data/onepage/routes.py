"""OnePage 个股投研报告聚合 JSON 端点（M2）。

本模块通过 HTTP 反查 fin-data 自身的原子端点，保留各原子端点已有的
参数校验、缓存和数据源行为。每个数据源独立捕获异常，单源故障只影响
对应字段并写入 ``errors``，不会把整份 OnePage 变成 5xx。
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import os
import time
from contextvars import ContextVar
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse, JSONResponse

from core.dossier_identity import enrich_subject

from . import page_cache, peers, query_history, score_history, token_cost
from .calculator import (
    DEFAULT_MA_WINDOWS,
    annualized_volatility,
    beta,
    calculate_moving_averages,
    detect_cashflow_divergence,
    flow_score_from_20d,
    fundamental_score_from_metrics,
    historical_percentile,
    maximum_drawdown,
    risk_penalty,
    sentiment_score_from_proxies,
    technical_score_from_signals,
    valuation_score_from_percentiles,
)
from .cards import (
    apply_industry_percentiles,
    build_cards,
    build_industry,
    build_rule_conclusion,
    ensure_v2_aggregate,
    infer_peers_reason,
    is_bank_industry,
    score_from_cards,
)
from .profile import build_profile, profile_revision_changed
from .holder_number import fetch_holder_number, latest_from_rows
from .ifund_holdings import attach_float_ratio, fetch_stock_holdings
from .moneyflow import fetch_moneyflow

log = logging.getLogger("fin-data.onepage")

router = APIRouter(prefix="/api/v1/composite", tags=["onepage"])
page_router = APIRouter(tags=["onepage-page"])

INTERNAL_BASE_URL = os.getenv("FIN_DATA_INTERNAL_BASE_URL", "http://127.0.0.1:8000")
INTERNAL_TIMEOUT_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_TIMEOUT", "20"))
EXTRA_TIMEOUT_SECONDS = float(os.getenv("FIN_DATA_ONEPAGE_EXTRA_TIMEOUT", "5"))
INDICATOR_LIMIT = 16
PAGE_TEMPLATE_PATH = Path(__file__).with_name("template.html")
PAGE_CSS_PATH = Path(__file__).with_name("static") / "onepage.css"
PAGE_JS_PATH = Path(__file__).with_name("static") / "onepage.js"
PAGE_PHASE2_JS_PATH = Path(__file__).with_name("static") / "onepage_phase2.js"
ECHARTS_VENDOR_PATH = Path(__file__).with_name("static") / "echarts.min.js"
ECHARTS_VENDOR_URL = "https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"
DISPLAY_WINDOW = 250
HISTORICAL_VALUATION_LIMIT = 1000
KLINE_SOURCE_LIMIT = 750


def _ts_code(code: str) -> str:
    """Convert a six-digit A-share code to the Tushare form."""
    return f"{code}.SH" if code.startswith("6") else f"{code}.SZ"


def _quote_symbol(code: str) -> str:
    """Convert a six-digit A-share code to the Tencent quote form."""
    return f"sh{code}" if code.startswith("6") else f"sz{code}"


def _date_value(row: dict[str, Any]) -> str:
    for key in ("trade_date", "date", "time", "ann_date", "end_date"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _normalise_date(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if "T" in text:
        return text[:10]
    return text


def _sorted_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return rows oldest-first for calculations and chart arrays."""
    return sorted(rows, key=_date_value)


def _latest_row(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {}
    return max(rows, key=_date_value)


def _items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("items", "records", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _first_value(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _record_query_history(code: str, name: Any = "") -> None:
    """Record a user query without breaking the report response."""
    try:
        query_history.record(code, name=str(name or ""))
    except Exception as exc:  # noqa: BLE001 - history must stay best-effort
        log.warning("onepage query history record failed code=%s error=%s", code, exc)


def _record_score_history(code: str, as_of: Any, score: Any, profile: Any = None) -> None:
    """Append a score snapshot after generate/recompute. Never breaks the report."""
    payload = score if isinstance(score, dict) else {}
    tags = profile if isinstance(profile, dict) else {}
    try:
        score_history.append(
            code,
            as_of=as_of,
            score=payload.get("total"),
            rating=payload.get("rating"),
            breakdown=payload.get("breakdown") if isinstance(payload.get("breakdown"), dict) else {},
            style=tags.get("style"),
            industry_class=tags.get("industry_class"),
        )
    except Exception as exc:  # noqa: BLE001 - history must stay best-effort
        log.warning("onepage score history record failed code=%s error=%s", code, exc)


def _fund_needs_backfill(fund: Any) -> bool:
    """True when a cached fund_portfolio is an empty object or unusable stub."""
    if not isinstance(fund, dict) or not fund:
        return True
    if fund.get("available") and (fund.get("holder_count") or 0) > 0:
        return False
    if _items(fund):
        return False
    return not fund.get("available") or fund.get("holder_count") in (None, 0)


def _fund_backfill_enabled() -> bool:
    explicit = os.getenv("ONEPAGE_FUND_BACKFILL")
    if explicit is not None:
        return explicit != "0"
    return "PYTEST_CURRENT_TEST" not in os.environ


def _bank_indicator_enabled() -> bool:
    explicit = os.getenv("ONEPAGE_BANK_INDICATOR")
    if explicit is not None:
        return explicit != "0"
    return "PYTEST_CURRENT_TEST" not in os.environ


def _bank_needs_fetch(raw: Any) -> bool:
    if not isinstance(raw, dict) or not _bank_indicator_enabled():
        return False
    if not is_bank_industry(raw.get("industry") if isinstance(raw.get("industry"), dict) else {}):
        return False
    bank = raw.get("bank_indicator")
    return not (isinstance(bank, dict) and bank.get("checked"))


def _attach_bank_indicator(code: str, raw: dict[str, Any]) -> bool:
    """Copy disclosed bank metrics onto the aggregate. Returns True when a fetch ran."""
    if not _bank_needs_fetch(raw):
        return False
    from clients.eastmoney_bank_indicator import fetch_bank_indicator

    try:
        items = fetch_bank_indicator(code)
    except Exception as exc:  # noqa: BLE001 - bank metrics are optional
        log.warning("onepage bank indicator failed code=%s error=%s", code, exc)
        raw["bank_indicator"] = {
            "checked": False,
            "items": [],
            "error": type(exc).__name__,
        }
        return False
    raw["bank_indicator"] = {
        "checked": True,
        "items": items,
        "source": "eastmoney/ZYZBAjaxNew",
    }
    return True


def _mark_aggregate_status(result: dict[str, Any]) -> dict[str, Any]:
    degraded = page_cache.aggregate_is_degraded(result)
    result["degraded"] = degraded
    result["status"] = "degraded" if degraded else "fresh"
    return result


def _peer_warmup_enabled() -> bool:
    explicit = os.getenv("ONEPAGE_PEER_WARMUP")
    if explicit is not None:
        return explicit != "0"
    # pytest 直接 await 路由时不打真实同业接口；单测用 monkeypatch 覆盖
    return "PYTEST_CURRENT_TEST" not in os.environ


async def _attach_industry_percentiles(code: str, cards: Any) -> tuple[Any, dict[str, Any]]:
    """Fill industry-percentile slots; sync-warm peers when the cache is cold."""
    started = time.monotonic()
    percentiles = peers.peek_percentiles(code)
    missing = percentiles.get("status") != "cached" or all(
        percentiles.get(key) is None for key in ("pe_ttm", "roe", "grossprofit_margin")
    )
    if missing and _peer_warmup_enabled():
        percentiles = await peers.warmup_percentiles(code)
        percentiles = dict(percentiles)
        percentiles["warmup_ms"] = round((time.monotonic() - started) * 1000, 1)
    else:
        percentiles = dict(percentiles)
    if percentiles.get("reason") is None:
        inferred = infer_peers_reason(percentiles)
        if inferred:
            percentiles["reason"] = inferred
    if isinstance(cards, dict):
        cards = apply_industry_percentiles(cards, percentiles)
    return cards, percentiles


def _bad_code_response() -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"error": "bad_code", "detail": "code 必须是 6 位数字"},
    )


def _is_unknown_stock(name: Any, snapshot: dict[str, Any], kline: dict[str, Any]) -> bool:
    """True when the 6-digit code produced no identifiable A-share payload."""
    if str(name or "").strip():
        return False
    if snapshot.get("price") not in (None, ""):
        return False
    dates = kline.get("dates") if isinstance(kline, dict) else None
    return not (isinstance(dates, list) and dates)


def _unknown_code_response(code: str) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={
            "error": "unknown_code",
            "detail": f"未找到该股票（{code}），请检查 6 位 A 股代码",
        },
    )


_rebuilds_in_flight: set[str] = set()
_keep_interpret: ContextVar[bool] = ContextVar("onepage_keep_interpret", default=False)


async def _rebuild_stale_aggregate(code: str) -> None:
    """Refresh an expired aggregate without clearing a still-valid interpret."""
    token = _keep_interpret.set(True)
    try:
        await onepage(code=code, refresh=True)
    except Exception as exc:  # noqa: BLE001 - background rebuild must not raise
        log.warning("onepage stale rebuild failed code=%s error=%s", code, exc)
    finally:
        _keep_interpret.reset(token)
        _rebuilds_in_flight.discard(code)


def _bg_rebuild_enabled() -> bool:
    explicit = os.getenv("ONEPAGE_CACHE_BG_REBUILD")
    if explicit is not None:
        return explicit == "1"
    # pytest / 直接 await 路由时不甩后台任务，避免单测打到真实数据源
    return "PYTEST_CURRENT_TEST" not in os.environ


def _schedule_stale_rebuild(code: str) -> None:
    if not _bg_rebuild_enabled() or code in _rebuilds_in_flight:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _rebuilds_in_flight.add(code)
    loop.create_task(_rebuild_stale_aggregate(code))


def _error_payload(path: str, exc: Exception, started: float) -> dict[str, Any]:
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    if status_code is not None:
        message = f"HTTP {status_code}"
    else:
        message = str(exc) or exc.__class__.__name__
    return {
        "error": message[:300],
        "path": path,
        "status_code": status_code,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
    }


def _not_loaded_comparable() -> dict[str, Any]:
    return {
        "available": False,
        "items": [],
        "status": "not_loaded",
    }


async def _fetch_one(
    client: httpx.AsyncClient,
    path: str,
    params: dict[str, Any],
) -> tuple[Any, dict[str, Any] | None]:
    """Fetch one internal source and turn any failure into an error object."""
    started = time.monotonic()
    try:
        response = await client.get(path, params=params)
        response.raise_for_status()
        return response.json(), None
    except Exception as exc:  # noqa: BLE001 - source isolation is intentional
        return {}, _error_payload(path, exc, started)


async def _fetch_sources(
    code: str,
    ts_code: str,
) -> dict[str, tuple[Any, dict[str, Any] | None]]:
    """Fetch the OnePage source set concurrently."""
    today = datetime.now().date()
    event_start = today.strftime("%Y%m%d")
    event_end = (today + timedelta(days=90)).strftime("%Y%m%d")
    repurchase_start = (today - timedelta(days=365 * 2)).strftime("%Y%m%d")
    requests = {
        "snapshot_daily_basic": (
            "/api/v1/tushare/stock/daily-basic",
            # The same long sample feeds the current snapshot and the PE/PB
            # historical percentile calculation.
            {"ts_code": ts_code, "limit": HISTORICAL_VALUATION_LIMIT},
        ),
        "snapshot_realtime": (
            "/api/v1/realtime/quotes",
            {"symbols": _quote_symbol(code)},
        ),
        "kline_daily": (
            "/api/v1/tushare/stock/quote/daily",
            {"ts_code": ts_code, "limit": KLINE_SOURCE_LIMIT},
        ),
        "kline_factor": (
            "/api/v1/tushare/stock/quote/factor",
            {"ts_code": ts_code, "limit": KLINE_SOURCE_LIMIT},
        ),
        "fundamental": (
            "/api/v1/tushare/fina/indicator",
            {"ts_code": ts_code, "limit": INDICATOR_LIMIT},
        ),
        "cashflow": (
            "/api/v1/tushare/fina/cashflow",
            {"ts_code": ts_code, "limit": INDICATOR_LIMIT},
        ),
        "balance_sheet": (
            "/api/v1/tushare/fina/balancesheet",
            {"ts_code": ts_code, "limit": INDICATOR_LIMIT},
        ),
        "income": (
            "/api/v1/tushare/fina/income",
            {"ts_code": ts_code, "limit": INDICATOR_LIMIT},
        ),
        "pledge": (
            "/api/v1/tushare/fina/pledge-stat",
            {"ts_code": ts_code, "limit": 8},
        ),
        "northbound": (
            "/api/v1/tushare/flow/hsgt/hold",
            {"ts_code": ts_code, "limit": 120},
        ),
        # fina-event was never a real route. Use the three real event sources
        # and combine them into one page-facing events object below.
        "events_dividend": (
            "/api/v1/tushare/fina/dividend",
            {"ts_code": ts_code, "limit": 50},
        ),
        "events_share_float": (
            "/api/v1/tushare/fina/share-float",
            {
                "ts_code": ts_code,
                "start_date": event_start,
                "end_date": event_end,
                "limit": 50,
            },
        ),
        "events_repurchase": (
            "/api/v1/tushare/fina/repurchase",
            {
                "start_date": repurchase_start,
                "end_date": event_end,
                "limit": 500,
            },
        ),
        "forecast": (
            "/api/v1/aspd/eps-forecast",
            {"code": code},
        ),
        "research": (
            "/api/v1/aspd/research/reports",
            {"code": code, "max_pages": 1},
        ),
        # M1 beta needs a benchmark; the existing index daily route supplies
        # 000300.SH without changing any existing endpoint behavior.
        "benchmark": (
            "/api/v1/tushare/index/quote/daily",
            {"ts_code": "000300.SH", "limit": DISPLAY_WINDOW},
        ),
    }

    extra_requests = {
        "mainbz": (
            "/api/v1/tushare/fina/mainbz",
            {"ts_code": ts_code, "type": "P", "limit": 50},
        ),
        "sw_industry": (
            "/api/v1/tushare/index/member/sw",
            {"ts_code": ts_code, "is_new": "Y"},
        ),
        "announcements": (
            "/api/v1/aspd/announcements",
            {"code": code, "page_size": 30, "page_num": 1},
        ),
        "holder_number": (
            "/api/v1/tushare/fina/holdernumber",
            {"ts_code": ts_code, "limit": 16},
        ),
    }
    timeout = httpx.Timeout(INTERNAL_TIMEOUT_SECONDS, connect=3.0)
    extra_timeout = httpx.Timeout(EXTRA_TIMEOUT_SECONDS, connect=2.0)
    limits = httpx.Limits(max_connections=24, max_keepalive_connections=10)

    async def _gather(client: httpx.AsyncClient, mapping: dict[str, tuple[str, dict[str, Any]]]):
        values = await asyncio.gather(
            *(_fetch_one(client, path, params) for path, params in mapping.values())
        )
        return dict(zip(mapping.keys(), values))

    async with httpx.AsyncClient(
        base_url=INTERNAL_BASE_URL,
        timeout=timeout,
        limits=limits,
    ) as client, httpx.AsyncClient(
        base_url=INTERNAL_BASE_URL,
        timeout=extra_timeout,
        limits=limits,
    ) as extra_client:
        primary, extras = await asyncio.gather(
            _gather(client, requests),
            _gather(extra_client, extra_requests),
        )
    primary.update(extras)
    started = time.monotonic()
    fund_payload, flow_payload = await asyncio.gather(
        asyncio.to_thread(fetch_stock_holdings, code),
        fetch_moneyflow(code, ts_code=ts_code),
        return_exceptions=True,
    )
    if isinstance(fund_payload, Exception):
        primary["fund_portfolio"] = ({}, _error_payload("ifund/fund_holdings", fund_payload, started))
    else:
        fund_error = None
        if not fund_payload.get("available") and fund_payload.get("error"):
            fund_error = {
                "error": str(fund_payload.get("error")),
                "path": "ifund/fund_holdings",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        primary["fund_portfolio"] = (fund_payload, fund_error)
    if isinstance(flow_payload, Exception):
        primary["flow"] = ({}, _error_payload("onepage/moneyflow", flow_payload, started))
    else:
        flow_error = None
        if not flow_payload.get("available"):
            flow_error = {
                "error": str(flow_payload.get("error") or "unavailable"),
                "path": flow_payload.get("source") or "onepage/moneyflow",
                "reason": flow_payload.get("note") or flow_payload.get("aspd_error"),
            }
        primary["flow"] = (flow_payload, flow_error)

    holder_http, holder_http_error = primary.get("holder_number", ({}, None))
    holder_rows = _items(holder_http)
    if holder_http_error is None and holder_rows:
        holder_payload = latest_from_rows(holder_rows)
        holder_payload["source"] = "tushare/fina/holdernumber"
        holder_error = None if holder_payload.get("available") else {
            "error": str(holder_payload.get("error") or "unavailable"),
            "path": "/api/v1/tushare/fina/holdernumber",
            "reason": holder_payload.get("note"),
        }
    else:
        try:
            holder_payload = await fetch_holder_number(ts_code)
        except Exception as exc:  # noqa: BLE001 - 进程内兜底失败仍要降级
            holder_payload = {}
            holder_error = holder_http_error or _error_payload("tushare/stk_holdernumber", exc, started)
        else:
            holder_error = None
            if not holder_payload.get("available"):
                holder_error = holder_http_error or {
                    "error": str(holder_payload.get("error") or "unavailable"),
                    "path": "tushare/stk_holdernumber",
                    "reason": holder_payload.get("note"),
                }
            elif holder_http_error is not None:
                holder_payload = dict(holder_payload)
                holder_payload["note"] = (
                    (holder_payload.get("note") or "tushare stk_holdernumber")
                    + "；HTTP 不可用时进程内兜底"
                )
    primary["holder_number"] = (holder_payload, holder_error)
    return primary


def _stock_code(value: Any) -> str:
    """Return the bare stock code used to de-duplicate comparable rows."""
    return str(value or "").strip().upper().split(".", 1)[0]


def _latest_roe(payload: Any) -> float | None:
    rows = _sorted_rows(_items(payload))
    latest = _latest_row(rows)
    return _as_float(_first_value(latest, "roe", "roe_dt"))


def _build_comparable(
    code: str,
    rank_payload: Any,
    valuation_payload: Any,
    roe_payloads: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map the industry-valuation response to the OnePage comparable contract.

    The upstream endpoint exposes PE/PB for its top-five lists. ROE is only
    copied when the upstream row or a real fina_indicator response provides it;
    missing ROE remains ``None`` rather than being inferred.
    """
    rank = rank_payload if isinstance(rank_payload, dict) else {}
    valuation = valuation_payload if isinstance(valuation_payload, dict) else {}
    sector = rank.get("sector") if isinstance(rank.get("sector"), dict) else {}
    sector_l1 = sector.get("L1") if isinstance(sector.get("L1"), dict) else {}
    industry = valuation.get("industry") if isinstance(valuation.get("industry"), dict) else {}
    industry_code = industry.get("ts_code") or sector_l1.get("ts_code")
    industry_name = industry.get("name") or sector_l1.get("name")
    candidates = []
    for list_name in ("top5_cheapest", "top5_dearest"):
        rows = valuation.get(list_name)
        if isinstance(rows, list):
            candidates.extend(row for row in rows if isinstance(row, dict))

    target = _stock_code(code)
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    roe_payloads = roe_payloads or {}
    for row in candidates:
        ts_code = row.get("ts_code") or row.get("code")
        bare_code = _stock_code(ts_code)
        if not bare_code or bare_code == target or bare_code in seen:
            continue
        seen.add(bare_code)
        pe_ttm = _as_float(_first_value(row, "pe_ttm", "pe"))
        pb = _as_float(_first_value(row, "pb"))
        roe = _as_float(_first_value(row, "roe", "roe_dt"))
        if roe is None:
            roe = _latest_roe(roe_payloads.get(str(ts_code).upper()))
        items.append(
            {
                "ts_code": str(ts_code),
                "name": str(row.get("name") or ""),
                "pe": pe_ttm,
                "pe_ttm": pe_ttm,
                "pb": pb,
                "roe": roe,
            }
        )
        if len(items) >= 5:
            break

    return {
        "available": bool(items),
        "items": items,
        "status": "loaded" if items else "not_loaded",
        "industry": {
            "ts_code": industry_code,
            "name": industry_name,
            "level": industry.get("level") or "L1",
            "stock_count": industry.get("stock_count"),
        },
        "date": valuation.get("date"),
        "source": "composite/industry-valuation",
        "roe_available_count": sum(item["roe"] is not None for item in items),
    }


async def _fetch_comparable(code: str, ts_code: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Fetch the stock's SW industry and up to five real peer observations."""
    timeout = httpx.Timeout(INTERNAL_TIMEOUT_SECONDS, connect=3.0)
    limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)
    async with httpx.AsyncClient(
        base_url=INTERNAL_BASE_URL,
        timeout=timeout,
        limits=limits,
    ) as client:
        rank_payload, rank_error = await _fetch_one(
            client,
            "/api/v1/composite/industry-valuation/rank",
            {"ts_code": ts_code},
        )
        if rank_error is not None:
            return _not_loaded_comparable(), rank_error

        rank = rank_payload if isinstance(rank_payload, dict) else {}
        sector = rank.get("sector") if isinstance(rank.get("sector"), dict) else {}
        sector_l1 = sector.get("L1") if isinstance(sector.get("L1"), dict) else {}
        industry_code = str(sector_l1.get("ts_code") or "").strip()
        if not industry_code:
            return _not_loaded_comparable(), {
                "error": "industry_not_found",
                "path": "/api/v1/composite/industry-valuation/rank",
                "status_code": None,
            }

        valuation_payload, valuation_error = await _fetch_one(
            client,
            "/api/v1/composite/industry-valuation",
            {"ind": industry_code, "level": "L1"},
        )
        if valuation_error is not None:
            return _not_loaded_comparable(), valuation_error

        initial = _build_comparable(code, rank_payload, valuation_payload)
        candidate_codes = [
            str(item.get("ts_code") or "").upper()
            for item in initial["items"]
            if item.get("ts_code")
        ]
        roe_results = await asyncio.gather(
            *(
                _fetch_one(
                    client,
                    "/api/v1/tushare/fina/indicator",
                    {
                        "ts_code": candidate_code,
                        "limit": 1,
                        "fields": "ts_code,end_date,roe",
                    },
                )
                for candidate_code in candidate_codes
            )
        )
        roe_payloads: dict[str, Any] = {}
        roe_error_count = 0
        for candidate_code, (roe_payload, roe_error) in zip(candidate_codes, roe_results):
            if roe_error is not None:
                roe_error_count += 1
            else:
                roe_payloads[candidate_code] = roe_payload

    comparable = _build_comparable(code, rank_payload, valuation_payload, roe_payloads)
    if roe_error_count:
        comparable["roe_status"] = "partial" if comparable["roe_available_count"] else "unavailable"
        comparable["roe_error_count"] = roe_error_count
    return comparable, None


def _ohlc_row(row: dict[str, Any], *, adjusted: bool) -> dict[str, Any]:
    suffix = "_qfq" if adjusted else ""
    return {
        "open": _first_value(row, f"open{suffix}", "open"),
        "high": _first_value(row, f"high{suffix}", "high"),
        "low": _first_value(row, f"low{suffix}", "low"),
        "close": _first_value(row, f"close{suffix}", "close"),
    }


def _build_kline(
    daily_rows: list[dict[str, Any]],
    factor_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[Any]]:
    daily_by_date = {_date_value(row): row for row in daily_rows if _date_value(row)}
    factor_by_date = {_date_value(row): row for row in factor_rows if _date_value(row)}
    dates = sorted(set(daily_by_date) | set(factor_by_date))

    raw_ohlc: list[dict[str, Any]] = []
    qfq_ohlc: list[dict[str, Any]] = []
    qfq_closes: list[Any] = []
    volumes: list[Any] = []
    amounts: list[Any] = []
    for date in dates:
        daily = daily_by_date.get(date, {})
        factor = factor_by_date.get(date, {})
        raw = daily or factor
        raw_ohlc.append(_ohlc_row(raw, adjusted=False))
        qfq_ohlc.append(_ohlc_row(factor or raw, adjusted=True))
        qfq_close = _first_value(factor, "close_qfq", "close")
        qfq_closes.append(qfq_close if qfq_close is not None else _first_value(raw, "close"))
        volume = _first_value(daily, "vol")
        volumes.append(volume if volume is not None else _first_value(factor, "vol"))
        amount = _first_value(daily, "amount")
        amounts.append(amount if amount is not None else _first_value(factor, "amount"))

    # MA values must be calculated on the complete 750-day source sequence;
    # only the serialized display arrays are reduced to the latest 250 days.
    full_ma = calculate_moving_averages(qfq_closes)
    full_volume_ma = calculate_moving_averages(volumes, windows=(5, 10))
    display_start = max(0, len(dates) - DISPLAY_WINDOW)

    def _tail(values: list[Any]) -> list[Any]:
        return values[display_start:]

    first_valid_dates = {
        f"ma{window}": (
            _normalise_date(dates[window - 1])
            if len(dates) >= window
            else None
        )
        for window in DEFAULT_MA_WINDOWS
    }
    volume = {
        "dates": [_normalise_date(date) for date in _tail(dates)],
        "vol": _tail(volumes),
        "amount": _tail(amounts),
        "vol_ma5": _tail(full_volume_ma["ma5"]),
        "vol_ma10": _tail(full_volume_ma["ma10"]),
    }
    return {
        "dates": [_normalise_date(date) for date in _tail(dates)],
        "ohlc": _tail(raw_ohlc),
        "ohlc_qfq": _tail(qfq_ohlc),
        "close_qfq": _tail(qfq_closes),
        "ma": {name: _tail(values) for name, values in full_ma.items()},
        "full_count": len(dates),
        "display_count": len(_tail(dates)),
        "ma_calculation_start": first_valid_dates,
        "ma_calculation_note": (
            "MA5/10/20/60/120/250 使用完整源序列 close_qfq 计算，"
            "再截取最近 250 个交易日展示；首个有效日期按窗口长度记录。"
        ),
    }, volume


def _dividend_yield(daily: dict[str, Any]) -> Any:
    """Prefer Tushare TTM yield over ``dv_ratio``.

    ``dv_ratio`` is a non-TTM / cumulative ratio and can be several times
    ``dv_ttm`` (五粮液 has shown 11.47 vs a ~3% TTM yield). Using the
    inflated figure as "股息率" systematically overstates the safety pad.
    """
    dv_ttm = _as_float(_first_value(daily, "dv_ttm"))
    dv_ratio = _as_float(_first_value(daily, "dv_ratio"))
    if dv_ttm is not None and dv_ttm >= 0:
        return dv_ttm
    if dv_ratio is not None and dv_ratio >= 0:
        return dv_ratio
    return None


def _build_snapshot(
    daily_basic_rows: list[dict[str, Any]],
    realtime_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    daily = _latest_row(daily_basic_rows)
    realtime = _latest_row(realtime_rows)
    snapshot = {
        "price": _first_value(realtime, "last", "price", "close") or _first_value(daily, "close"),
        "change": _first_value(realtime, "change") or _first_value(daily, "change"),
        "change_percent": _first_value(realtime, "change_percent", "changePercent") or _first_value(daily, "pct_chg"),
        "pe": _first_value(daily, "pe", "pe_ttm"),
        "pe_ttm": _first_value(daily, "pe_ttm", "pe"),
        "pb": _first_value(daily, "pb"),
        "ps": _first_value(daily, "ps", "ps_ttm"),
        "ps_ttm": _first_value(daily, "ps_ttm", "ps"),
        "total_mv": _first_value(daily, "total_mv"),
        "circ_mv": _first_value(daily, "circ_mv"),
        "turnover": _first_value(daily, "turnover_rate"),
        "turnover_rate": _first_value(daily, "turnover_rate"),
        "dividend_yield": _dividend_yield(daily),
        "dv_ttm": _first_value(daily, "dv_ttm"),
        "dv_ratio": _first_value(daily, "dv_ratio"),
        "trade_date": _normalise_date(_date_value(daily)),
        "source": {
            "daily_basic": "tushare/stock/daily-basic",
            "realtime": "realtime/quotes",
        },
    }
    return snapshot, str(realtime.get("name") or "")


def _build_factors(factor_rows: list[dict[str, Any]]) -> dict[str, Any]:
    latest = _latest_row(factor_rows)
    return {
        "macd": {
            "dif": latest.get("macd_dif"),
            "dea": latest.get("macd_dea"),
            "hist": latest.get("macd"),
        },
        "kdj": {
            "k": latest.get("kdj_k"),
            "d": latest.get("kdj_d"),
            "j": latest.get("kdj_j"),
        },
        "rsi": {
            "rsi6": latest.get("rsi_6"),
            "rsi12": latest.get("rsi_12"),
            "rsi24": latest.get("rsi_24"),
        },
        "boll": {
            "upper": latest.get("boll_upper"),
            "mid": latest.get("boll_mid"),
            "lower": latest.get("boll_lower"),
        },
        "latest": latest,
        "history": factor_rows,
    }


def _build_valuation(rows: list[dict[str, Any]]) -> dict[str, Any]:
    chronological = _sorted_rows(rows)
    # Negative/zero PE and PB are not meaningful valuation observations and
    # must not distort the historical percentile denominator.
    pe_values = [
        value for value in (_as_float(_first_value(row, "pe_ttm", "pe")) for row in chronological)
        if value is not None and value > 0
    ]
    pb_values = [
        value for value in (_as_float(_first_value(row, "pb")) for row in chronological)
        if value is not None and value > 0
    ]
    latest = _latest_row(rows)
    current_pe = _as_float(_first_value(latest, "pe_ttm", "pe"))
    current_pb = _as_float(_first_value(latest, "pb"))
    pe_percentile = (
        historical_percentile(
            pe_values,
            window=HISTORICAL_VALUATION_LIMIT,
            current=current_pe,
        )
        if current_pe is not None and current_pe > 0
        else None
    )
    pb_percentile = (
        historical_percentile(
            pb_values,
            window=HISTORICAL_VALUATION_LIMIT,
            current=current_pb,
        )
        if current_pb is not None and current_pb > 0
        else None
    )
    return {
        "pe": _first_value(latest, "pe"),
        "pe_ttm": _first_value(latest, "pe_ttm", "pe"),
        "pb": _first_value(latest, "pb"),
        "pe_percentile": pe_percentile,
        "pb_percentile": pb_percentile,
        "pe_historical_percentile": pe_percentile,
        "pb_historical_percentile": pb_percentile,
        "percentile_window": HISTORICAL_VALUATION_LIMIT,
        "sample_count": {"pe": len(pe_values), "pb": len(pb_values)},
        "percentile_status": {
            "pe": {
                "available": pe_percentile is not None,
                "sample_count": len(pe_values),
            },
            "pb": {
                "available": pb_percentile is not None,
                "sample_count": len(pb_values),
            },
        },
        "history": [
            {
                "date": _normalise_date(_date_value(row)),
                "pe": _first_value(row, "pe_ttm", "pe"),
                "pb": _first_value(row, "pb"),
            }
            for row in chronological
        ],
    }


def _build_fundamental(rows: list[dict[str, Any]]) -> dict[str, Any]:
    chronological = _sorted_rows(rows)
    latest = _latest_row(rows)
    return {
        "roe": latest.get("roe"),
        "grossprofit_margin": latest.get("grossprofit_margin"),
        "netprofit_margin": latest.get("netprofit_margin"),
        "tr_yoy": latest.get("tr_yoy"),
        "netprofit_yoy": latest.get("netprofit_yoy"),
        "debt_to_assets": latest.get("debt_to_assets"),
        "latest": latest,
        "history": chronological,
    }


def _fundamental_period(latest: dict[str, Any]) -> str:
    """Return the report period that supplied the fundamental score inputs."""
    return _normalise_date(_first_value(latest, "end_date", "period", "ann_date")) or "unknown"


def _fundamental_score(
    latest: dict[str, Any],
    cashflow_rows: list[dict[str, Any]],
) -> float:
    latest_cashflow = _latest_row(cashflow_rows)
    cfo = _as_float(
        _first_value(
            latest_cashflow,
            "n_cashflow_act",
            "im_net_cashflow_oper_act",
            "net_cashflow_oper_act",
        )
    )
    return fundamental_score_from_metrics(
        revenue_growth=latest.get("tr_yoy"),
        netprofit_growth=latest.get("netprofit_yoy"),
        roe=latest.get("roe"),
        cashflow_positive=(cfo > 0) if cfo is not None else None,
    )


def _valuation_score(valuation: dict[str, Any]) -> float:
    return valuation_score_from_percentiles(
        valuation.get("pe_percentile"),
        valuation.get("pb_percentile"),
    )


def _flow_score(flow_payload: Any) -> float:
    records = _items(flow_payload)
    values = [_as_float(record.get("main_net")) for record in records]
    values = [value for value in values if value is not None]
    if not values:
        return 50.0
    recent = values[-20:]
    net_flow = sum(recent)
    reference = max(abs(sum(recent) / len(recent)) * 5.0, 1.0)
    return flow_score_from_20d(net_flow, reference=reference)


def _technical_score(latest_factor: dict[str, Any], ma: dict[str, list[Any]]) -> float:
    signals: list[bool | None] = []
    close = _as_float(_first_value(latest_factor, "close_qfq", "close"))
    ma20 = _as_float(ma.get("ma20", [])[-1]) if ma.get("ma20") else None
    ma60 = _as_float(ma.get("ma60", [])[-1]) if ma.get("ma60") else None
    ma250 = _as_float(ma.get("ma250", [])[-1]) if ma.get("ma250") else None
    macd = _as_float(latest_factor.get("macd"))
    dif = _as_float(latest_factor.get("macd_dif"))
    dea = _as_float(latest_factor.get("macd_dea"))
    rsi = _as_float(latest_factor.get("rsi_6"))
    if close is not None and ma20 is not None:
        signals.append(close >= ma20)
    if close is not None and ma60 is not None:
        signals.append(close >= ma60)
    if ma20 is not None and ma60 is not None and ma250 is not None:
        signals.append(ma20 >= ma60 >= ma250)
    if dif is not None and dea is not None:
        signals.append(dif >= dea)
    elif macd is not None:
        signals.append(macd >= 0)
    if rsi is not None:
        signals.append(30.0 <= rsi <= 70.0)
    return technical_score_from_signals(signals)


def _sentiment_score(
    events_payload: dict[str, Any],
    forecast_payload: Any,
    research_payload: Any,
) -> float:
    research_rows = _items(research_payload)
    positive = sum(
        1
        for row in research_rows
        if str(_first_value(row, "emRatingName", "rating") or "").strip()
        in {"买入", "增持", "强烈推荐", "推荐"}
    )
    negative = sum(
        1
        for row in research_rows
        if str(_first_value(row, "emRatingName", "rating") or "").strip()
        in {"卖出", "减持", "回避"}
    )
    forecast_rows = _items(forecast_payload)
    event_count = sum(
        len(_items(events_payload.get(name)))
        for name in ("dividend", "share_float", "repurchase")
    )
    return sentiment_score_from_proxies(
        research_count=len(research_rows),
        positive_research_count=positive,
        negative_research_count=negative,
        catalyst_event_count=min(event_count, 2),
        forecast_count=len(forecast_rows),
    )


def _holder_snapshot(payload: Any) -> dict[str, Any]:
    """Normalize holder_number for the risk object. Missing stays missing."""
    row = payload if isinstance(payload, dict) else {}
    value = _as_float(row.get("value") or row.get("holder_num"))
    available = bool(row.get("available")) and value is not None
    return {
        "available": available,
        "value": value if available else None,
        "end_date": row.get("end_date"),
        "ann_date": row.get("ann_date"),
        "status": "loaded" if available else "unavailable",
        "source": row.get("source") or "tushare/stk_holdernumber",
        "note": row.get("note"),
        # 优先 /api/v1/tushare/fina/holdernumber，进程内 stk_holdernumber 兜底。
    }


def _build_risk(
    qfq_closes: list[Any],
    benchmark_payload: Any,
    pledge_payload: Any,
    balance_rows: list[dict[str, Any]],
    fundamental_latest: dict[str, Any],
    cashflow_rows: list[dict[str, Any]],
    holder_payload: Any = None,
) -> dict[str, Any]:
    benchmark_rows = _sorted_rows(_items(benchmark_payload))
    benchmark_closes = [_first_value(row, "close") for row in benchmark_rows]
    pledge_rows = _sorted_rows(_items(pledge_payload))
    latest_pledge = _latest_row(pledge_rows)
    pledge_ratio = _as_float(_first_value(latest_pledge, "pledge_ratio"))
    if pledge_ratio is None:
        pledged = _as_float(_first_value(latest_pledge, "unrest_pledge"))
        total_share = _as_float(_first_value(latest_pledge, "total_share"))
        if pledged is not None and total_share and total_share > 0:
            pledge_ratio = pledged / total_share * 100.0

    latest_balance = _latest_row(balance_rows)
    goodwill = _as_float(
        _first_value(fundamental_latest, "goodwill")
        if _first_value(fundamental_latest, "goodwill") is not None
        else _first_value(latest_balance, "goodwill")
    )
    net_assets = _as_float(
        _first_value(
            fundamental_latest,
            "net_assets",
            "total_hldr_eqy_exc_min_int",
            "total_hldr_eqy_inc_min_int",
        )
        if _first_value(
            fundamental_latest,
            "net_assets",
            "total_hldr_eqy_exc_min_int",
            "total_hldr_eqy_inc_min_int",
        )
        is not None
        else _first_value(
            latest_balance,
            "net_assets",
            "total_hldr_eqy_exc_min_int",
            "total_hldr_eqy_inc_min_int",
        )
    )
    goodwill_ratio = (
        goodwill / net_assets * 100.0
        if goodwill is not None and net_assets is not None and net_assets > 0
        else None
    )
    cashflow_divergence = detect_cashflow_divergence(cashflow_rows, min_periods=2)
    penalty = risk_penalty(
        pledge_ratio=pledge_ratio,
        goodwill_to_net_assets=goodwill_ratio,
        cashflow_divergence=cashflow_divergence,
    )
    return {
        "volatility_250d": annualized_volatility(qfq_closes, window=250),
        "volatility_250d_annualized": annualized_volatility(qfq_closes, window=250),
        "beta": beta(qfq_closes, benchmark_closes, window=250),
        "beta_benchmark": "000300.SH",
        "maximum_drawdown": maximum_drawdown(qfq_closes, window=250),
        "pledge": {
            "available": pledge_ratio is not None,
            "pledge_ratio": pledge_ratio,
            "latest": latest_pledge,
        },
        "goodwill": {
            "available": goodwill_ratio is not None,
            "goodwill": goodwill,
            "net_assets": net_assets,
            "to_net_assets_percent": goodwill_ratio,
        },
        "holder_number": _holder_snapshot(holder_payload),
        "cashflow_divergence": {
            "available": len(cashflow_rows) > 0,
            "flag": cashflow_divergence,
        },
        "risk_penalty": penalty,
    }


def _build_events(
    code: str,
    dividend_payload: Any,
    share_float_payload: Any,
    repurchase_payload: Any,
) -> dict[str, Any]:
    """Combine the real fina event endpoints into a stable page contract."""
    ts_code = _ts_code(code)
    repurchase_rows = _items(repurchase_payload)
    matching_repurchase = [
        row
        for row in repurchase_rows
        if str(row.get("ts_code") or "").upper() in {ts_code, code}
    ]
    return {
        "dividend": {
            "count": len(_items(dividend_payload)),
            "items": _items(dividend_payload),
        },
        "share_float": {
            "count": len(_items(share_float_payload)),
            "items": _items(share_float_payload),
        },
        "repurchase": {
            "count": len(matching_repurchase),
            "items": matching_repurchase,
            "source_count": len(repurchase_rows),
        },
    }


@router.get("/onepage")
async def onepage(
    code: str | None = Query(None, description="A 股 6 位裸代码，例如 600519"),
    refresh: bool = False,
) -> Any:
    """Return the M1+M2 OnePage data contract for one A-share stock."""
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return _bad_code_response()

    if not refresh:
        cached = page_cache.load(code)
        if cached is not None and isinstance(cached.get("aggregate"), dict):
            raw = dict(cached["aggregate"])
            bank_fetched = _attach_bank_indicator(code, raw)
            if _fund_backfill_enabled() and _fund_needs_backfill(raw.get("fund_portfolio")):
                try:
                    fund = await asyncio.to_thread(fetch_stock_holdings, code)
                    fund = attach_float_ratio(fund, (raw.get("snapshot") or {}).get("circ_mv"))
                    raw["fund_portfolio"] = fund
                except Exception as exc:  # noqa: BLE001 - 读时回填不得打断主路径
                    log.warning("onepage fund backfill failed code=%s error=%s", code, exc)
            payload = enrich_subject(
                ensure_v2_aggregate(raw),
                code=code,
                symbol=str((raw or {}).get("ts_code") or ""),
                market="A",
            )
            if bank_fetched:
                persist = dict(payload)
                for key in ("cache", "interpret", "interpret_stale"):
                    persist.pop(key, None)
                page_cache.save(code, aggregate=persist)
            if _is_unknown_stock(payload.get("name"), payload.get("snapshot") or {}, payload.get("kline") or {}):
                page_cache.invalidate(code)
                return _unknown_code_response(code)
            stale = page_cache.is_aggregate_expired(cached) or profile_revision_changed(
                raw.get("profile") if isinstance(raw.get("profile"), dict) else None
            )
            degraded = page_cache.is_degraded_entry(cached)
            payload["cards"], payload["industry_percentiles"] = await _attach_industry_percentiles(
                code, payload.get("cards")
            )
            payload["degraded"] = degraded
            payload["status"] = "degraded" if degraded else payload.get("status") or "fresh"
            payload["cache"] = {
                "hit": True,
                "cached_at": cached.get("cached_at"),
                "created_at": cached.get("created_at"),
                "as_of": cached.get("as_of"),
                "expires_at": cached.get("expires_at"),
                "stale": stale or degraded,
                "degraded": degraded,
            }
            # 同源缓存中的 AI 解读一并带回，前端可跳过二次请求
            interpret = cached.get("interpret")
            if isinstance(interpret, dict) and not page_cache.is_interpret_expired(cached):
                payload["interpret"] = token_cost.mark_cache_hit(interpret)
            elif isinstance(interpret, dict):
                payload["interpret_stale"] = True
            # 旧 1.0 缓存当场按 2.0 重算后回写，不丢 interpret
            if payload.get("score", {}).get("recomputed_note") == "按 2.0 重算":
                persist = dict(payload)
                persist.pop("interpret", None)
                persist.pop("cache", None)
                persist.pop("interpret_stale", None)
                page_cache.save(code, aggregate=persist)
                _record_score_history(
                    code, payload.get("as_of"), payload.get("score"), payload.get("profile"),
                )
            if stale:
                _schedule_stale_rebuild(code)
            _record_query_history(code, payload.get("name"))
            return payload

    ts_code = _ts_code(code)
    fetched = await _fetch_sources(code, ts_code)
    errors: dict[str, Any] = {
        name: error for name, (_, error) in fetched.items() if error is not None
    }

    def _payload(name: str) -> Any:
        return fetched.get(name, ({}, None))[0]

    def _source_error(name: str) -> dict[str, Any] | None:
        return fetched.get(name, ({}, None))[1]

    daily_basic_rows = _items(_payload("snapshot_daily_basic"))
    realtime_rows = _items(_payload("snapshot_realtime"))
    daily_rows = _sorted_rows(_items(_payload("kline_daily")))
    factor_rows = _sorted_rows(_items(_payload("kline_factor")))
    fundamental_rows = _sorted_rows(_items(_payload("fundamental")))
    cashflow_rows = _sorted_rows(_items(_payload("cashflow")))
    balance_rows = _sorted_rows(_items(_payload("balance_sheet")))
    income_rows = _sorted_rows(_items(_payload("income")))
    mainbz_rows = _sorted_rows(_items(_payload("mainbz")))

    snapshot, name = _build_snapshot(daily_basic_rows, realtime_rows)
    named = enrich_subject(
        {"code": code, "ts_code": ts_code, "name": name, "snapshot": snapshot},
        code=code,
        symbol=ts_code,
        market="A",
    )
    if named.get("name"):
        name = str(named.get("name") or "")
    if isinstance(named.get("snapshot"), dict):
        snapshot = named["snapshot"]
    identity_fields = {
        key: named[key]
        for key in (
            "name_en",
            "instrument_type",
            "governance_flag",
            "governance_label",
            "display_role",
            "name_source",
        )
        if key in named
    }
    kline, volume = _build_kline(daily_rows, factor_rows)
    valuation = _build_valuation(daily_basic_rows)
    fundamental = _build_fundamental(fundamental_rows)
    fundamental["cashflow_history"] = cashflow_rows
    factors = _build_factors(factor_rows)

    flow_payload = _payload("flow") or {}
    northbound_payload = _payload("northbound") or {}
    forecast_payload = _payload("forecast") or {}
    research_payload = _payload("research") or {}
    events_payload = _build_events(
        code,
        _payload("events_dividend"),
        _payload("events_share_float"),
        _payload("events_repurchase"),
    )
    risk = _build_risk(
        kline["close_qfq"],
        _payload("benchmark"),
        _payload("pledge"),
        balance_rows,
        fundamental.get("latest", {}),
        cashflow_rows,
        _payload("holder_number"),
    )

    comparable_started = time.monotonic()
    try:
        comparable, comparable_error = await _fetch_comparable(code, ts_code)
    except Exception as exc:  # noqa: BLE001 - comparable data is optional
        comparable = _not_loaded_comparable()
        comparable_error = _error_payload(
            "/api/v1/composite/industry-valuation",
            exc,
            comparable_started,
        )
    if comparable_error is not None:
        errors["comparable"] = comparable_error

    industry = build_industry(_payload("sw_industry"), comparable)
    profile = build_profile(industry)
    bank_carrier = {"industry": industry}
    _attach_bank_indicator(code, bank_carrier)
    if bank_carrier.get("bank_indicator", {}).get("error"):
        errors["bank_indicator"] = {
            "error": "unavailable",
            "path": "eastmoney/ZYZBAjaxNew",
            "reason": bank_carrier["bank_indicator"].get("error"),
        }
    fund_payload = attach_float_ratio(
        _payload("fund_portfolio") if isinstance(_payload("fund_portfolio"), dict) else {},
        snapshot.get("circ_mv"),
    )
    cards = build_cards({
        "indicator_rows": fundamental_rows,
        "income_rows": income_rows,
        "balance_rows": balance_rows,
        "cashflow_rows": cashflow_rows,
        "mainbz_rows": mainbz_rows,
        "snapshot": snapshot,
        "valuation": valuation,
        "risk": risk,
        "events": events_payload,
        "factors": factors,
        "kline": kline,
        "forecast": forecast_payload,
        "announcements": _payload("announcements"),
        "fund_portfolio": fund_payload,
        "research": research_payload,
        "industry": industry,
        "profile": profile,
        "bank_rows": (bank_carrier.get("bank_indicator") or {}).get("items") or [],
    })
    cards, industry_percentiles = await _attach_industry_percentiles(code, cards)
    score = score_from_cards(
        cards,
        risk_penalties=risk["risk_penalty"]["items"],
        profile=profile,
        indicator_rows=fundamental_rows,
        cashflow_rows=cashflow_rows,
    )

    as_of_candidates = [
        _date_value(row)
        for rows in (daily_basic_rows, daily_rows, factor_rows)
        for row in rows
        if _date_value(row)
    ]
    as_of = _normalise_date(max(as_of_candidates)) if as_of_candidates else datetime.now().strftime("%Y-%m-%d")
    if not name:
        name = str(snapshot.get("name") or "")
    report_period = cards.get("business", {}).get("period") or _fundamental_period(fundamental.get("latest", {}))
    score["data_snapshot"] = {
        "as_of": as_of,
        "fundamental_period": report_period or _fundamental_period(fundamental.get("latest", {})),
        "scored_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }

    # A successful 200 with no benchmark rows is still a valid aggregate, but
    # make the missing risk input explicit to callers.
    if not _items(_payload("benchmark")) and "benchmark" not in errors:
        errors["benchmark"] = {
            "error": "empty_response",
            "path": "/api/v1/tushare/index/quote/daily",
        }

    event_source_errors = {
        source_name.removeprefix("events_"): _source_error(source_name)
        for source_name in ("events_dividend", "events_share_float", "events_repurchase")
        if _source_error(source_name) is not None
    }
    for source_name in ("events_dividend", "events_share_float", "events_repurchase"):
        errors.pop(source_name, None)
    if event_source_errors:
        errors["events"] = {
            "error": "one_or_more_event_sources_unavailable",
            "sources": event_source_errors,
        }

    risk_source_errors: dict[str, Any] = {}
    for source_name, label in (
        ("pledge", "pledge"),
        ("balance_sheet", "goodwill"),
    ):
        source_error = _source_error(source_name)
        errors.pop(source_name, None)
        if source_error is not None:
            if source_name == "balance_sheet":
                errors["balance_sheet"] = source_error
            else:
                risk_source_errors[label] = source_error
    if not risk["holder_number"]["available"]:
        holder_error = _source_error("holder_number")
        risk_source_errors["holder_number"] = holder_error or {
            "error": "unavailable",
            "reason": risk["holder_number"].get("note")
            or "Tushare stk_holdernumber 无记录",
        }
    errors.pop("holder_number", None)
    if risk_source_errors:
        errors["risk"] = {
            "error": "one_or_more_risk_sources_unavailable",
            "sources": risk_source_errors,
        }

    if "sw_industry" in errors:
        errors["industry"] = errors.pop("sw_industry")
    if "fund_portfolio" in errors:
        errors["fund_portfolio"] = errors["fund_portfolio"]
    if "announcements" in errors:
        errors["announcements"] = errors["announcements"]
    if "income" in errors:
        errors["income"] = errors["income"]
    if "mainbz" in errors:
        errors["mainbz"] = errors["mainbz"]

    result = {
        "code": code,
        "ts_code": ts_code,
        "name": name,
        "as_of": as_of,
        "schema_version": "2.0",
        "industry": industry,
        "profile": profile,
        "report_period": report_period,
        "report_period_note": (
            f"{report_period} 报告期，非 TTM" if report_period and report_period != "unknown" else None
        ),
        "snapshot": snapshot,
        "kline": kline,
        "volume": volume,
        "fundamental": fundamental,
        "valuation": valuation,
        "risk": risk,
        "flow": flow_payload,
        "northbound": northbound_payload,
        "factors": factors,
        "events": events_payload,
        "forecast": forecast_payload,
        "research": research_payload,
        "announcements": _payload("announcements"),
        "fund_portfolio": fund_payload,
        "bank_indicator": bank_carrier.get("bank_indicator") or {"checked": False, "items": []},
        "statements": {
            "income": income_rows,
            "balancesheet": balance_rows,
            "cashflow": cashflow_rows,
            "mainbz": mainbz_rows,
        },
        "comparable": comparable,
        "cards": cards,
        "industry_percentiles": industry_percentiles,
        "score": score,
        "rule_conclusion": build_rule_conclusion(
            name=name or None,
            industry_label=industry.get("label"),
            cards=cards,
            rating=score.get("rating"),
            pe_percentile=valuation.get("pe_percentile"),
            profile=profile,
        ),
        "errors": errors,
        "cache": {"hit": False, "cached_at": None, "as_of": as_of, "expires_at": None, "stale": False, "degraded": False},
        **identity_fields,
    }
    _mark_aggregate_status(result)
    result["cache"]["degraded"] = bool(result.get("degraded"))
    if _is_unknown_stock(name, snapshot, kline):
        page_cache.invalidate(code)
        return _unknown_code_response(code)
    # 用户「重新评估」清掉旧解读；TTL 后台重建保留仍有效的 interpret
    keep_interpret = _keep_interpret.get()
    page_cache.save(
        code,
        aggregate=result,
        clear_interpret=bool(refresh) and not keep_interpret,
    )
    if refresh and not keep_interpret:
        result["interpret_stale"] = True
    if not keep_interpret:
        _record_score_history(code, as_of, score, profile)
    _record_query_history(code, result.get("name"))
    return result


def _json_safe(value: Any) -> Any:
    """Convert non-finite values before embedding a snapshot in JSON."""
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, dict):
        return {str(key): _json_safe(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_json_safe(child) for child in value]
    if isinstance(value, tuple):
        return [_json_safe(child) for child in value]
    return value


def _snapshot_script(data: dict[str, Any]) -> str:
    """Serialize snapshot data safely for a script tag."""
    serialized = json.dumps(
        _json_safe(data),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    # Prevent data values from closing the script element when an upstream
    # label contains HTML punctuation.
    return serialized.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


async def _load_echarts_vendor() -> str | None:
    """Use a cached vendor file, downloading it once when network is available."""
    try:
        if ECHARTS_VENDOR_PATH.is_file():
            return ECHARTS_VENDOR_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        log.warning("cannot read ECharts vendor: %s", exc)

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
            response = await client.get(ECHARTS_VENDOR_URL)
            response.raise_for_status()
            vendor = response.text
        ECHARTS_VENDOR_PATH.write_text(vendor, encoding="utf-8")
        return vendor
    except Exception as exc:  # noqa: BLE001 - CDN is an optional download asset
        log.warning("ECharts vendor download unavailable: %s", exc)
        return None


async def _render_download_page(data: dict[str, Any]) -> str:
    template = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")
    css = PAGE_CSS_PATH.read_text(encoding="utf-8")
    javascript = PAGE_JS_PATH.read_text(encoding="utf-8")
    phase2_js = ""
    try:
        if PAGE_PHASE2_JS_PATH.is_file():
            phase2_js = PAGE_PHASE2_JS_PATH.read_text(encoding="utf-8")
    except OSError:
        phase2_js = ""
    code = str(data.get("code") or "")
    rendered = template.replace("__ONEPAGE_CODE__", html.escape(code, quote=True))
    rendered = rendered.replace(
        '<link rel="stylesheet" id="op-css" data-op-css="/onepage/static/onepage.css">',
        f"<style>\n{css}\n</style>",
    )

    vendor = await _load_echarts_vendor()
    if vendor:
        vendor_script = f"<script>\n{vendor.replace('</script', '<\\/script')}\n</script>"
    else:
        vendor_script = (
            "<!-- ECharts vendor unavailable; offline charts are unavailable, "
            "but the embedded data tables remain readable. -->\n"
            '<script src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>'
        )
    rendered = rendered.replace(
        '<script src="https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js"></script>',
        vendor_script,
    )

    data_tag = (
        '<script id="onepage-data" type="application/json">'
        f"{_snapshot_script(data)}"
        "</script>"
    )
    phase2_tag = f"\n<script>\n{phase2_js}\n</script>" if phase2_js else ""
    replacement = f"{data_tag}\n<script>\n{javascript}\n</script>{phase2_tag}"
    rendered = re.sub(
        r"<!--OP_JS_LOADER-->.*",
        lambda _: replacement,
        rendered,
        count=1,
        flags=re.S,
    )
    return rendered


@router.get("/onepage/history")
async def get_onepage_history(
    limit: int = Query(20, ge=1, le=100, description="返回最近检索条数，默认 20"),
) -> dict[str, Any]:
    """Return report query history, newest first, one row per stock code."""
    return {"ok": True, "items": query_history.list_history(limit=limit)}


@router.delete("/onepage/history")
async def delete_onepage_history() -> dict[str, Any]:
    """Clear persisted report query history."""
    return {"ok": True, "items": query_history.clear()}


@router.get("/onepage/score-history")
async def get_onepage_score_history(
    code: str = Query(..., description="A 股 6 位裸代码，例如 600519"),
    limit: int = Query(60, ge=1, le=365, description="返回最近评分条数，默认 60"),
) -> Any:
    """Return append-only score/rating history for one stock, oldest first."""
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return _bad_code_response()
    items = score_history.list_history(code, limit=limit)
    return {"ok": True, "code": code, "items": items}


@router.get("/onepage/peers")
async def get_onepage_peers(
    code: str = Query(..., description="A 股 6 位裸代码，例如 600519"),
    metric: str = Query("pe_ttm", description="pe_ttm / pb / roe / grossprofit_margin"),
    level: str = Query("L2", description="申万行业级别 L1 或 L2"),
) -> Any:
    """Return a 10-name industry comparison table plus industry percentiles."""
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return _bad_code_response()
    return await peers.fetch_peers(code, metric=metric, level=level)


@page_router.get("/onepage", response_class=HTMLResponse)
async def onepage_page(
    code: str = Query("600519", description="A 股 6 位裸代码，例如 600519"),
) -> Any:
    """Serve the browser shell; the page fetches its JSON data client-side."""
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return _bad_code_response()
    try:
        template = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        return JSONResponse(
            status_code=500,
            content={"error": "template_unavailable", "detail": str(exc)},
        )
    rendered = template.replace("__ONEPAGE_CODE__", html.escape(code, quote=True))
    return HTMLResponse(content=rendered)


@page_router.api_route(
    "/onepage/download",
    methods=["GET", "HEAD"],
    response_class=HTMLResponse,
)
async def onepage_download(
    code: str = Query("600519", description="A 股 6 位裸代码，例如 600519"),
) -> Any:
    """Download a self-contained OnePage snapshot without API requests."""
    code = (code or "").strip()
    if not (code.isdigit() and len(code) == 6):
        return _bad_code_response()
    try:
        aggregate = await onepage(code=code)
        if not isinstance(aggregate, dict):
            return aggregate
        # The interpretation is materialized into the same snapshot.  A
        # missing key intentionally becomes a gray fallback in the download;
        # it must not make the download endpoint unusable.
        from .interpret import interpret_for_aggregate

        interpretation = await interpret_for_aggregate(
            code,
            aggregate,
            allow_unavailable=True,
        )
        snapshot = dict(aggregate)
        snapshot["interpret"] = interpretation
        snapshot["static_snapshot"] = True
        snapshot["snapshot_label"] = f"静态快照，数据截至 {aggregate.get('as_of') or time.strftime('%Y-%m-%d')}"
        rendered = await _render_download_page(snapshot)
    except OSError as exc:
        return JSONResponse(status_code=500, content={"error": "download_unavailable", "detail": str(exc)})
    except Exception as exc:  # noqa: BLE001 - preserve a useful API error shape
        log.exception("OnePage download failed code=%s", code)
        return JSONResponse(status_code=500, content={"error": "download_failed", "detail": str(exc)[:300]})

    trade_date = str(aggregate.get("as_of") or time.strftime("%Y-%m-%d"))[:10]
    filename = f"onepage-{code}-{trade_date}.html"
    return HTMLResponse(
        content=rendered,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


__all__ = [
    "get_onepage_peers",
    "get_onepage_score_history",
    "onepage",
    "onepage_download",
    "onepage_page",
    "page_router",
    "router",
]
