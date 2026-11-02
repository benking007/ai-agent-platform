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
import json as _json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor as _TPE
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core._error_utils import safe_error

_log = logging.getLogger("fin-data.web_quote")

# 独立线程池 — yfinance 是阻塞 IO
_WEB_POOL = _TPE(max_workers=4, thread_name_prefix="web_quote")
_WEB_TIMEOUT = 30.0
# yfinance 日线偏慢；2.5s 级超时会误判失败（与 gold-cross-ratios 对齐）
_HISTORY_TIMEOUT = 15.0
_HIST_TTL_OK = 6 * 3600
_HIST_TTL_FAIL = 10 * 60
_hist_cache: dict[str, dict[str, Any]] = {}

# 全局 yfinance 节流 + 429 退避（仅真正打上游时排队；缓存命中不占）
YF_MIN_INTERVAL = 1.5
_YF_COOLDOWN_BASE = 60.0
_YF_COOLDOWN_CAP = 900.0
_yf_throttle_lock = _asyncio.Lock()
_last_yf_ts: float = 0.0
_yf_cooldown_until: float = 0.0
_yf_strikes: int = 0


async def _run(fn, *args, timeout: float | None = None, **kwargs):
    loop = _asyncio.get_running_loop()
    fut = loop.run_in_executor(_WEB_POOL, lambda: fn(*args, **kwargs))
    return await _asyncio.wait_for(fut, timeout=timeout or _WEB_TIMEOUT)


def _hist_cache_get(key: str) -> dict[str, Any] | None:
    ent = _hist_cache.get(key)
    if not ent:
        return None
    if time.time() - float(ent["ts"]) > float(ent["ttl"]):
        return None
    data = ent.get("data")
    return data if isinstance(data, dict) else None


def _hist_cache_put(key: str, data: dict[str, Any], ttl: float) -> None:
    _hist_cache[key] = {"ts": time.time(), "ttl": ttl, "data": data}


def _cooldown_remaining() -> float:
    return max(0.0, _yf_cooldown_until - time.time())


def _yf_rate_snapshot(*, limited: bool) -> dict[str, Any]:
    remaining = _cooldown_remaining()
    return {
        "limited": bool(limited),
        "retry_after": math.ceil(remaining) if limited and remaining > 0 else 0,
        "strikes": int(_yf_strikes),
    }


def _with_yf_rate(payload: Any, *, limited: bool | None = None) -> dict[str, Any]:
    out = dict(payload) if isinstance(payload, dict) else {"success": False, "error": "invalid_result"}
    is_limited = bool(limited) if limited is not None else (out.get("error") == "yf_rate_limited")
    out["_yf_rate"] = _yf_rate_snapshot(limited=is_limited)
    return out


def _yf_limited_error(**extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "success": False,
        "error": "yf_rate_limited",
        "_yf_rate": _yf_rate_snapshot(limited=True),
    }
    out.update(extra)
    return out


def _is_yf_rate_limit_exc(exc: BaseException) -> bool:
    name = type(exc).__name__
    msg = str(exc)
    if "RateLimit" in name or name in {"YFRateLimitError", "TooManyRequests"}:
        return True
    return "429" in msg or "TooManyRequests" in msg or "RateLimit" in msg


def _result_indicates_rate_limit(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    blob = " ".join(str(data.get(k) or "") for k in ("error", "_note"))
    return (
        "YFRateLimit" in blob
        or "RateLimit" in blob
        or "TooManyRequests" in blob
        or "429" in blob
    )


def _record_yf_rate_limit() -> None:
    global _yf_strikes, _yf_cooldown_until
    _yf_strikes += 1
    cooldown = min(_YF_COOLDOWN_BASE * (2 ** (_yf_strikes - 1)), _YF_COOLDOWN_CAP)
    _yf_cooldown_until = time.time() + cooldown
    _log.warning(
        "yfinance rate limited: strikes=%s cooldown=%.0fs retry_after=%.0fs",
        _yf_strikes,
        cooldown,
        _cooldown_remaining(),
    )


def _record_yf_success() -> None:
    global _yf_strikes, _yf_cooldown_until
    _yf_strikes = 0
    _yf_cooldown_until = 0.0


def _json_with_yf_rate(resp: JSONResponse) -> JSONResponse:
    try:
        body = _json.loads(resp.body)
    except Exception:  # noqa: BLE001
        return resp
    if not isinstance(body, dict):
        return resp
    return JSONResponse(status_code=resp.status_code, content=_with_yf_rate(body))


async def _throttled_yf_call(fn, *args, timeout: float | None = None, **kwargs):
    """asyncio 层排队：先拿锁 → 退避检查 → 间隔补齐 → to_thread 调上游。

    缓存命中不走本函数。退避期内不打上游。非 429 异常不累计 strikes。
    """
    global _last_yf_ts
    async with _yf_throttle_lock:
        remaining = _cooldown_remaining()
        if remaining > 0:
            return _yf_limited_error()
        now = time.time()
        wait = YF_MIN_INTERVAL - (now - _last_yf_ts)
        if wait > 0:
            await _asyncio.sleep(wait)
        try:
            result = await _run(fn, *args, timeout=timeout, **kwargs)
        except _asyncio.TimeoutError:
            _last_yf_ts = time.time()
            raise
        except Exception as exc:
            _last_yf_ts = time.time()
            if _is_yf_rate_limit_exc(exc):
                _record_yf_rate_limit()
                return _yf_limited_error()
            raise
        _last_yf_ts = time.time()
        if _result_indicates_rate_limit(result):
            _record_yf_rate_limit()
            if isinstance(result, dict) and result.get("success"):
                return result
            out = dict(result) if isinstance(result, dict) else {}
            out["success"] = False
            out["error"] = "yf_rate_limited"
            return out
        if isinstance(result, dict) and result.get("success"):
            _record_yf_success()
        return result


def _period_for_days(days: int) -> str:
    if days <= 90:
        return "6mo"
    if days <= 180:
        return "1y"
    if days <= 500:
        return "2y"
    return "5y"


def _close_series_from_hist(hist: Any) -> Any | None:
    if hist is None or getattr(hist, "empty", True):
        return None
    cols = getattr(hist, "columns", None)
    if cols is not None and "Close" in cols:
        series = hist["Close"]
        if getattr(series, "ndim", 1) > 1:
            series = series.iloc[:, 0]
        return series
    try:
        series = hist.xs("Close", axis=1, level=0)
        if getattr(series, "ndim", 1) > 1:
            series = series.iloc[:, 0]
        return series
    except Exception:
        return None


def _points_from_hist(hist: Any, days: int) -> list[dict[str, Any]]:
    series = _close_series_from_hist(hist)
    if series is None:
        return []
    points: list[dict[str, Any]] = []
    for idx, value in series.items():
        try:
            close = float(value)
        except (TypeError, ValueError):
            continue
        if math.isnan(close):
            continue
        if hasattr(idx, "strftime"):
            date = idx.strftime("%Y-%m-%d")
        else:
            date = str(idx)[:10]
        if len(date) >= 10:
            date = date[:10]
        points.append({"date": date, "close": close})
    points.sort(key=lambda p: p["date"])
    if days and len(points) > days:
        points = points[-days:]
    return points


def _fetch_yf_history(symbol: str, market: str, days: int) -> dict[str, Any]:
    """阻塞：yfinance Ticker.history，空结果再 download(period)。"""
    try:
        from clients.web_quote_yf import normalize_symbol

        norm = normalize_symbol(symbol, market)
    except Exception:
        norm = (symbol or "").strip().upper()
    if not norm:
        return {
            "success": False,
            "symbol": symbol,
            "error": "bad_symbol",
            "points": [],
            "source": "yfinance history",
        }

    try:
        import yfinance as yf
    except Exception as exc:  # noqa: BLE001
        return {
            "success": False,
            "symbol": norm,
            "error": f"yfinance_unavailable: {type(exc).__name__}",
            "points": [],
            "source": "yfinance history",
        }

    period = _period_for_days(days)
    hist = None
    last_err = ""
    try:
        hist = yf.Ticker(norm).history(period=period, auto_adjust=True)
    except Exception as exc:  # noqa: BLE001
        if _is_yf_rate_limit_exc(exc):
            raise
        last_err = f"{type(exc).__name__}: {str(exc)[:200]}"
        hist = None
    if hist is None or getattr(hist, "empty", True):
        try:
            hist = yf.download(
                norm,
                period=period,
                progress=False,
                auto_adjust=True,
                threads=False,
            )
        except Exception as exc:  # noqa: BLE001
            if _is_yf_rate_limit_exc(exc):
                raise
            last_err = f"{type(exc).__name__}: {str(exc)[:200]}"
            hist = None

    points = _points_from_hist(hist, days)
    if len(points) < 2:
        return {
            "success": False,
            "symbol": norm,
            "error": last_err or "insufficient_points",
            "points": points,
            "source": "yfinance history",
        }
    return {
        "success": True,
        "symbol": norm,
        "points": points,
        "source": "yfinance history",
    }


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
        yf = await _throttled_yf_call(_fetch_yfinance, symbol, market)
        if not isinstance(yf, dict):
            yf = {"success": False, "error": "invalid_yfinance_result"}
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
            content=_with_yf_rate({"error": "bad_source", "valid": ["auto", "google", "yahoo", "yfinance"]}),
        )
    try:
        if src == "google":
            if _fetch_google is None:
                return JSONResponse(
                    status_code=503,
                    content=_with_yf_rate({"error": "google_finance_unavailable", "reason": "curl_cffi missing"}),
                )
            return _with_yf_rate(await _run(_fetch_google, symbol, market))
        if src == "yahoo":
            if _fetch_yahoo_v8 is None:
                return JSONResponse(
                    status_code=503,
                    content=_with_yf_rate({"error": "yahoo_finance_unavailable", "reason": "httpx client missing"}),
                )
            return _with_yf_rate(await _fetch_yahoo_quote(symbol, market))
        if src == "yfinance":
            if _fetch_yfinance is None:
                return JSONResponse(
                    status_code=503,
                    content=_with_yf_rate({"error": "yfinance_unavailable", "reason": "yfinance missing"}),
                )
            return _with_yf_rate(await _throttled_yf_call(_fetch_yfinance, symbol, market))
        return _with_yf_rate(await _fetch_hybrid(symbol, market))
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content=_with_yf_rate({"error": "web_quote_timeout"}))
    except Exception as e:  # noqa: B902
        return _json_with_yf_rate(safe_error("web_quote_error", e, status=502))


@router.get("/history")
async def api_web_history(
    symbol: str = Query(..., description="股票/ETF 代码。US: GDX / AAPL"),
    market: str = Query("US", description="HK / US / auto"),
    days: int = Query(90, ge=1, le=1100, description="返回最近 N 个交易日收盘价，默认 90，上限 1100"),
):
    """yfinance 日线收盘价。成功 6h / 失败 10min 模块缓存。"""
    symbol = (symbol or "").strip()
    if not symbol:
        return _with_yf_rate({
            "success": False,
            "symbol": symbol,
            "error": "symbol_required",
            "points": [],
            "source": "yfinance history",
        })

    cache_key = f"hist:{(market or 'US').upper()}:{symbol.upper()}:{int(days)}"
    cached = _hist_cache_get(cache_key)
    if cached is not None:
        out = dict(cached)
        out["_cached"] = True
        return _with_yf_rate(out)

    try:
        result = await _throttled_yf_call(
            _fetch_yf_history, symbol, market, int(days), timeout=_HISTORY_TIMEOUT
        )
    except _asyncio.TimeoutError:
        result = {
            "success": False,
            "symbol": symbol,
            "error": "web_history_timeout",
            "points": [],
            "source": "yfinance history",
        }
    except Exception as e:  # noqa: B902
        if _is_yf_rate_limit_exc(e):
            _record_yf_rate_limit()
            return _yf_limited_error(
                symbol=symbol,
                points=[],
                source="yfinance history",
            )
        result = {
            "success": False,
            "symbol": symbol,
            "error": f"{type(e).__name__}: {str(e)[:200]}",
            "points": [],
            "source": "yfinance history",
        }

    if not isinstance(result, dict):
        result = {
            "success": False,
            "symbol": symbol,
            "error": "invalid_history_result",
            "points": [],
            "source": "yfinance history",
        }

    if result.get("error") == "yf_rate_limited":
        result.setdefault("symbol", symbol)
        result.setdefault("points", [])
        result.setdefault("source", "yfinance history")
        return _with_yf_rate(result, limited=True)

    ttl = _HIST_TTL_OK if result.get("success") else _HIST_TTL_FAIL
    _hist_cache_put(cache_key, result, ttl)
    return _with_yf_rate(result)
