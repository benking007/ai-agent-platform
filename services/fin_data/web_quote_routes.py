"""/api/v1/web/* — yfinance web fallback 端点。

设计目的：Tushare 港股/美股 fina/indicator 偶尔限频或无覆盖（如 016665 基金、小盘港股），
通过 yfinance 拉 Yahoo Finance 数据补缺，特别是 Tushare 不提供的字段：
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

from _error_utils import safe_error

# 独立线程池 — yfinance 是阻塞 IO
_WEB_POOL = _TPE(max_workers=4, thread_name_prefix="web_quote")
_WEB_TIMEOUT = 30.0


async def _run(fn, *args, **kwargs):
    loop = _asyncio.get_running_loop()
    fut = loop.run_in_executor(_WEB_POOL, lambda: fn(*args, **kwargs))
    return await _asyncio.wait_for(fut, timeout=_WEB_TIMEOUT)


try:
    from web_quote_yf import fetch_web_quote as _fetch_yahoo
except Exception:
    _fetch_yahoo = None  # type: ignore[assignment]

try:
    from web_quote_google import fetch_from_google_finance as _fetch_google
except Exception:
    _fetch_google = None  # type: ignore[assignment]


router = APIRouter(prefix="/api/v1/web", tags=["web-quote"])


def _fetch_hybrid(symbol: str, market: str) -> dict:
    """hybrid 默认策略：先 Google（快、稳），若 caller 想要更深字段再用 /yahoo 端点。

    Google 字段：price/prev_close/change/PE/EPS/52w/currency/longname/dividend
    Yahoo 独有：target_mean/recommendation/forward_pe/n_analysts/beta
    """
    if _fetch_google is not None:
        g = _fetch_google(symbol, market)
        if g.get("success"):
            g["_strategy"] = "google_primary"
            return g
    # Google 失败 → fallback Yahoo
    if _fetch_yahoo is not None:
        y = _fetch_yahoo(symbol, market)
        y["_strategy"] = "yahoo_fallback"
        return y
    return {"success": False, "error": "no_source_available"}


@router.get("/quote")
async def api_web_quote(
    symbol: str = Query(..., description="股票代码。HK: 1357 / 01357 / 1357.HK；US: AAPL"),
    market: str = Query("auto", description="HK / US / auto"),
    source: str = Query(
        "auto",
        description="数据源：auto(Google 主+Yahoo 兜底) / google / yahoo（拿 target/rating 用 yahoo）",
    ),
):
    """股票综合行情 + 基本面 + 分析师共识。

    **source=auto（默认）**: Google Finance 优先（curl_cffi 模拟 Chrome120，限频宽松），失败 fallback yfinance
    **source=google**: 强制 Google
    **source=yahoo**: 强制 yfinance（拿 target_mean / recommendation / forward_pe）

    详见 fin-data-stock-web-quote skill。
    """
    src = (source or "auto").lower()
    if src not in {"auto", "google", "yahoo"}:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_source", "valid": ["auto", "google", "yahoo"]},
        )
    try:
        if src == "google":
            if _fetch_google is None:
                return JSONResponse(status_code=503, content={"error": "google_finance_unavailable", "reason": "curl_cffi missing"})
            return await _run(_fetch_google, symbol, market)
        if src == "yahoo":
            if _fetch_yahoo is None:
                return JSONResponse(status_code=503, content={"error": "yahoo_unavailable", "reason": "yfinance missing"})
            return await _run(_fetch_yahoo, symbol, market)
        return await _run(_fetch_hybrid, symbol, market)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "web_quote_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("web_quote_error", e, status=502)
