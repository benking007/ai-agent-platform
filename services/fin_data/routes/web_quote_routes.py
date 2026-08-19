"""/api/v1/web/* — web quote fallback 端点。

设计目的：Tushare 港股/美股 fina/indicator 偶尔限频或无覆盖（如 016665 基金、小盘港股），
通过 Google Finance / Yahoo Finance 数据补缺，特别是 Tushare 不提供的字段：
  - 分析师一致目标价 (target_mean / target_low / target_high)
  - 分析师评级 (recommendation: buy/hold/sell)
  - 前向 PE / 前向 EPS（forward PE / EPS）
  - 52 周高低位
  - beta / 股息率
"""

from __future__ import annotations

import asyncio as _asyncio
from concurrent.futures import ThreadPoolExecutor as _TPE

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core._error_utils import safe_error

# 独立线程池 — yfinance 是阻塞 IO
_WEB_POOL = _TPE(max_workers=4, thread_name_prefix="web_quote")
_WEB_TIMEOUT = 30.0


async def _run(fn, *args, **kwargs):
    loop = _asyncio.get_running_loop()
    fut = loop.run_in_executor(_WEB_POOL, lambda: fn(*args, **kwargs))
    return await _asyncio.wait_for(fut, timeout=_WEB_TIMEOUT)


try:
    from clients.web_quote_yf import fetch_web_quote as _fetch_yfinance
except Exception:
    _fetch_yfinance = None  # type: ignore[assignment]

try:
    from clients.yahoo_finance_client import fetch_quote as _fetch_yahoo_v8
    from clients.yahoo_finance_client import YAHOO_INDEX_MAP
except Exception:
    _fetch_yahoo_v8 = None  # type: ignore[assignment]
    YAHOO_INDEX_MAP = {}  # type: ignore[assignment]

try:
    from clients.web_quote_google import fetch_from_google_finance as _fetch_google
except Exception:
    _fetch_google = None  # type: ignore[assignment]


router = APIRouter(prefix="/api/v1/web", tags=["web-quote"])


def _is_yahoo_index_symbol(symbol: str) -> bool:
    return (symbol or "").strip().upper() in YAHOO_INDEX_MAP


def _google_quote_is_sparse(data: dict) -> bool:
    """Detect Google index failures where the response shell has too many nulls."""
    if not data.get("success"):
        return True
    has_prev = data.get("previous_close") is not None or data.get("prev_close") is not None
    critical_missing = [
        data.get("price") is None,
        data.get("change_pct") is None,
        not has_prev,
    ]
    return sum(critical_missing) >= 2


async def _fetch_yahoo_quote(symbol: str, market: str) -> dict:
    if _fetch_yahoo_v8 is None:
        return {"success": False, "error": "yahoo_finance_unavailable", "reason": "httpx client missing"}
    return await _fetch_yahoo_v8(symbol, range="1d", interval="1d", market=market)


async def _fetch_hybrid(symbol: str, market: str) -> dict:
    """hybrid 默认策略：指数走 Yahoo v8；普通标的先 Google，稀疏/失败再兜底。

    Google 字段：price/prev_close/change/PE/EPS/52w/currency/longname/dividend
    Yahoo v8 字段：price/previous_close/change/52w，支持 .INX/.NDX/.VIX 等指数
    yfinance 独有：target_mean/recommendation/forward_pe/n_analysts/beta
    """
    if _is_yahoo_index_symbol(symbol) and _fetch_yahoo_v8 is not None:
        y = await _fetch_yahoo_quote(symbol, market)
        if y.get("success"):
            y["_strategy"] = "yahoo_primary"
            return y

    google_result = None
    if _fetch_google is not None:
        try:
            g = await _run(_fetch_google, symbol, market)
        except Exception as exc:  # noqa: BLE001
            g = {"success": False, "error": f"google_finance_error: {type(exc).__name__}: {str(exc)[:200]}"}
        google_result = g
        if g.get("success") and not _google_quote_is_sparse(g):
            g["_strategy"] = "google_primary"
            return g

    if _fetch_yahoo_v8 is not None:
        y = await _fetch_yahoo_quote(symbol, market)
        if y.get("success"):
            y["_strategy"] = "yahoo_fallback" if google_result else "yahoo_primary"
            if google_result:
                y["_fallback_from"] = "google_sparse_or_failed"
            return y

    if _fetch_yfinance is not None:
        yf = await _run(_fetch_yfinance, symbol, market)
        yf["_strategy"] = "yfinance_fallback"
        return yf

    if google_result is not None:
        google_result["_strategy"] = "google_sparse_no_fallback"
        return google_result

    return {"success": False, "error": "no_source_available"}


@router.get("/quote")
async def api_web_quote(
    symbol: str = Query(..., description="股票代码。HK: 1357 / 01357 / 1357.HK；US: AAPL"),
    market: str = Query("auto", description="HK / US / auto"),
    source: str = Query(
        "auto",
        description="数据源：auto(Google 主+Yahoo v8 兜底) / google / yahoo / yfinance",
    ),
):
    """股票综合行情 + 基本面 + 分析师共识。

    **source=auto（默认）**: Google Finance 优先，指数或稀疏结果 fallback Yahoo v8，再 fallback yfinance
    **source=google**: 强制 Google
    **source=yahoo**: 强制 Yahoo Finance v8 chart JSON（适合 .INX/.NDX/.VIX 指数价格）
    **source=yfinance**: 强制 yfinance（拿 target_mean / recommendation / forward_pe）

    详见 fin-data-stock-web-quote skill。
    """
    src = (source or "auto").lower()
    if src not in {"auto", "google", "yahoo", "yfinance"}:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_source", "valid": ["auto", "google", "yahoo", "yfinance"]},
        )
    try:
        if src == "google":
            if _fetch_google is None:
                return JSONResponse(status_code=503, content={"error": "google_finance_unavailable", "reason": "curl_cffi missing"})
            return await _run(_fetch_google, symbol, market)
        if src == "yahoo":
            if _fetch_yahoo_v8 is None:
                return JSONResponse(status_code=503, content={"error": "yahoo_finance_unavailable", "reason": "httpx client missing"})
            return await _fetch_yahoo_quote(symbol, market)
        if src == "yfinance":
            if _fetch_yfinance is None:
                return JSONResponse(status_code=503, content={"error": "yfinance_unavailable", "reason": "yfinance missing"})
            return await _run(_fetch_yfinance, symbol, market)
        return await _fetch_hybrid(symbol, market)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "web_quote_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("web_quote_error", e, status=502)
