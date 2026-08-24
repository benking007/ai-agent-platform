"""/api/v1/composite/gold-cross-ratios

交叉比价（金铂 / 金铜 / 金油）+ 矿业股 ETF（GDX / GDXJ / SIL / SILJ）。

缓存：
- 金银铂本地源（precious-metals）60s
- 矿股现价（GDX/GDXJ/SIL/SILJ）：美股时段腾讯 us* 优先，TTL 60s；非美股时段 yahoo 6h
- 铜油 yfinance / web-quote 仍 6h
- yfinance 失败结果缓存 10 分钟，避免 429 连环重打
- 国内期货主力（mapping + daily）成功 6h / 失败 10min

单项失败独立降级，不阻断其他项。总等待 ≤8s。
金铜 / 金油：yfinance（HG=F / CL=F）失败时回退 SHFE/INE 主力日线（国内口径）。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter

from ._fetchers import fetch_json
from core.quote_cache import cache_quote, db_cache_quote_result, read_quote_cache

log = logging.getLogger("fin-data.gold-cross-ratios")

router = APIRouter()

BJ_TZ = timezone(timedelta(hours=8))

TTL_PM = 60
TTL_YF_OK = 6 * 3600
TTL_YF_FAIL = 10 * 60
TTL_MINER_LIVE = 60
OVERALL_TIMEOUT = 8.0
YF_ITEM_TIMEOUT = 12.0  # yfinance 上游慢（常态 1-8s），2.5s 过紧会导致全部误判超时回退国内口径
PM_TIMEOUT = 3.0
DOM_ITEM_TIMEOUT = 2.5
# 给国内回退预留时间（yfinance 单项已有 2.5s 上限）
YF_GATHER_BUDGET = max(0.4, OVERALL_TIMEOUT - 3.0)

YF_SYMBOLS = ("HG=F", "CL=F", "GDX", "GDXJ", "SIL", "SILJ")
MINER_SYMBOLS = ("GDX", "GDXJ", "SIL", "SILJ")
# 矿业指数 4 只并发易被 yfinance 限流（SIL/SILJ 先超时）；限制并行度
_YF_MINER_SEM = asyncio.Semaphore(2)

# 1 金衡盎司 = 31.1035 克（沪金 元/克 → 元/盎司）
TROY_OZ_GRAMS = 31.1035
# 沪铜报价 元/吨 → 元/克
TON_TO_GRAM = 1_000_000.0

# mapping 连续/主力代码。拿不到 mapping_ts_code 时回退下方写死主力。
# 维护：临近换月若 mapping 持续失败，改 _DOM_FALLBACK_TS。
_DOM_MAPPING_TS = {
    "AU": "AU.SHF",
    "CU": "CU.SHF",
    "SC": "SC.INE",
}
_DOM_FALLBACK_TS = {
    "AU": "AU2610.SHF",
    "CU": "CU2610.SHF",
    "SC": "SC2610.INE",
}

NOTE_PT = "伦敦金 USD/oz ÷ 铂金 USD/oz（本地实时）"
NOTE_CU_INTL = "伦敦金 USD/oz ÷ COMEX 铜 HG=F USD/lb"
NOTE_CU_DOM = "沪金主力(元/克) ÷ 沪铜主力(元/克)（国内口径）"
NOTE_OIL_INTL = "伦敦金 USD/oz ÷ WTI CL=F USD/桶"
NOTE_OIL_DOM = "沪金(元/盎司) ÷ INE SC 原油(元/桶)（国内口径）"

_cache: dict[str, dict[str, Any]] = {}


def _now_iso() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _cache_get(key: str) -> Any | None:
    ent = _cache.get(key)
    if not ent:
        return None
    if time.time() - float(ent["ts"]) > float(ent["ttl"]):
        return None
    return ent["data"]


def _cache_put(key: str, data: Any, ttl: float) -> None:
    _cache[key] = {"ts": time.time(), "ttl": ttl, "data": data}


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(n):
        return None
    return n


def _ratio_block(numer: float | None, denom: float | None, note: str) -> dict[str, Any]:
    if numer is not None and denom is not None and denom > 0:
        return {
            "value": round(numer / denom, 4),
            "available": True,
            "note": note,
        }
    return {
        "value": None,
        "available": False,
        "note": note,
        "error": "missing_price",
    }


def _quote_to_price(raw: dict[str, Any]) -> tuple[float | None, float | None]:
    price = _as_float(
        raw.get("price") or raw.get("current_price") or raw.get("regularMarketPrice")
    )
    chg = _as_float(
        raw.get("change_percent")
        or raw.get("change_pct")
        or raw.get("regularMarketChangePercent")
    )
    if price is None or price <= 0:
        return None, chg
    return price, chg


async def _fetch_pm_prices() -> dict[str, float]:
    cached = _cache_get("pm")
    if isinstance(cached, dict):
        return cached
    try:
        data = await asyncio.wait_for(
            fetch_json(
                "/api/v1/realtime/precious-metals", {"products": "hf_XAU,hf_XPT"}
            ),
            timeout=PM_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("gold-cross-ratios pm fetch failed: %s", exc)
        return {}
    out: dict[str, float] = {}
    for item in (data or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("product_key") or "")
        price = _as_float(item.get("current_price"))
        if key and price is not None and price > 0:
            out[key] = price
    if out:
        _cache_put("pm", out, TTL_PM)
    return out


def _yf_unavailable(error: str) -> dict[str, Any]:
    return {
        "available": False,
        "price": None,
        "change_percent": None,
        "error": (error or "unavailable")[:240],
    }


async def _fetch_tencent_miner(symbol: str) -> dict[str, Any]:
    """腾讯现价兜底：web/quote（Yahoo）失败时用 qt 实时价。"""
    try:
        raw = await asyncio.wait_for(
            fetch_json("/api/v1/realtime/quotes", {"symbols": "us" + symbol}),
            timeout=PM_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        return _yf_unavailable(f"tencent: {type(exc).__name__}")
    items = (raw or {}).get("items") or []
    it = items[0] if isinstance(items, list) and items else (
        items.get("us" + symbol) if isinstance(items, dict) else None
    )
    if not it:
        return _yf_unavailable("tencent: no_item")
    try:
        price = _as_float(it.get("last") or it.get("price"))
        chg = _as_float(it.get("change_percent") or it.get("change_pct"))
    except (TypeError, ValueError):
        return _yf_unavailable("tencent: bad_value")
    if price is None:
        return _yf_unavailable("tencent: no_price")
    return {
        "available": True,
        "price": price,
        "change_percent": chg,
        "source": "tencent",
    }


def _us_equity_session(now: datetime | None = None) -> bool:
    """美股常规时段粗口径（北京 21:00–次日 05:00，周一晚–周六晨）。"""
    now = now or datetime.now(BJ_TZ)
    wd = now.weekday()
    minutes = now.hour * 60 + now.minute
    if wd <= 4 and minutes >= 21 * 60:
        return True
    if 1 <= wd <= 5 and minutes < 5 * 60:
        return True
    return False


def _miner_mem_ttl(result: dict[str, Any]) -> float:
    """矿股现价：美股时段 60s；非时段 yahoo 6h；DB 缓存不伪装新鲜。"""
    src = str(result.get("source") or "")
    if not result.get("available"):
        return TTL_YF_FAIL
    if src.startswith("db_cache:"):
        return TTL_YF_FAIL
    if src == "tencent" or _us_equity_session():
        return TTL_MINER_LIVE
    return TTL_YF_OK


async def _after_yf_fail(symbol: str, result: dict[str, Any]) -> dict[str, Any]:
    """Yahoo 失败：腾讯 → DB 缓存。成功路径 cache_quote 落库。"""
    if symbol not in MINER_SYMBOLS:
        return result
    fb = await _fetch_tencent_miner(symbol)
    if fb.get("available"):
        await cache_quote(symbol, fb.get("price"), fb.get("change_percent"), "tencent")
        return fb
    cached = await read_quote_cache(symbol)
    if cached and cached.get("price"):
        return db_cache_quote_result(cached)
    return result


async def _fetch_yf_quote_uncapped(symbol: str) -> dict[str, Any]:
    cache_key = f"yf:{symbol}"
    cached = _cache_get(cache_key)
    if isinstance(cached, dict):
        return cached
    if symbol in MINER_SYMBOLS and _us_equity_session():
        tc = await _fetch_tencent_miner(symbol)
        if tc.get("available"):
            await cache_quote(symbol, tc.get("price"), tc.get("change_percent"), "tencent")
            _cache_put(cache_key, tc, TTL_MINER_LIVE)
            return tc
    params: dict[str, Any] = {"symbol": symbol, "market": "US"}
    # SIL/SILJ 的 Google 主路径常 10s+ 才 fallback；矿业 ETF 直走 Yahoo v8
    if symbol in MINER_SYMBOLS:
        params["source"] = "yahoo"
    try:
        raw = await asyncio.wait_for(
            fetch_json("/api/v1/web/quote", params),
            timeout=YF_ITEM_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        result = await _after_yf_fail(
            symbol, _yf_unavailable(f"{type(exc).__name__}: {exc}")
        )
        _cache_put(cache_key, result, _miner_mem_ttl(result))
        return result
    if not isinstance(raw, dict) or raw.get("success") is False or raw.get("error"):
        err = str(
            (raw or {}).get("error") or (raw or {}).get("detail") or "web_quote_failed"
        )
        result = await _after_yf_fail(symbol, _yf_unavailable(err))
        _cache_put(cache_key, result, _miner_mem_ttl(result))
        return result
    price, chg = _quote_to_price(raw)
    if price is None:
        result = await _after_yf_fail(symbol, _yf_unavailable("no_price"))
        _cache_put(cache_key, result, _miner_mem_ttl(result))
        return result
    result = {
        "available": True,
        "price": price,
        "change_percent": chg,
        "source": "yahoo",
    }
    if symbol in MINER_SYMBOLS:
        await cache_quote(symbol, price, chg, "yahoo")
        _cache_put(cache_key, result, _miner_mem_ttl(result))
        return result
    _cache_put(cache_key, result, TTL_YF_OK)
    return result


async def _fetch_yf_quote(symbol: str) -> dict[str, Any]:
    cached = _cache_get(f"yf:{symbol}")
    if isinstance(cached, dict):
        return cached
    if symbol in MINER_SYMBOLS:
        async with _YF_MINER_SEM:
            return await _fetch_yf_quote_uncapped(symbol)
    return await _fetch_yf_quote_uncapped(symbol)


def _miner_block(quote: dict[str, Any]) -> dict[str, Any]:
    if quote.get("available"):
        out: dict[str, Any] = {
            "price": quote.get("price"),
            "change_percent": quote.get("change_percent"),
            "available": True,
        }
        if quote.get("source"):
            out["source"] = quote["source"]
        if quote.get("note"):
            out["note"] = quote["note"]
        return out
    return {
        "price": None,
        "change_percent": None,
        "available": False,
        "error": quote.get("error") or "unavailable",
    }


def _dom_unavailable(error: str, ts_code: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "available": False,
        "price": None,
        "error": (error or "unavailable")[:240],
    }
    if ts_code:
        out["ts_code"] = ts_code
    return out


async def _resolve_main_ts(product: str) -> str:
    """fut/mapping 取主力；失败回退写死合约（换月窗口改 _DOM_FALLBACK_TS）。"""
    cache_key = f"dom:map:{product}"
    cached = _cache_get(cache_key)
    if isinstance(cached, str) and cached:
        return cached
    mapping_code = _DOM_MAPPING_TS[product]
    fallback = _DOM_FALLBACK_TS[product]
    try:
        data = await asyncio.wait_for(
            fetch_json(
                "/api/v1/tushare/fut/mapping", {"ts_code": mapping_code, "limit": 1}
            ),
            timeout=DOM_ITEM_TIMEOUT,
        )
        items = (data or {}).get("items") or []
        ts_code = items[0].get("mapping_ts_code") if items else None
        if isinstance(ts_code, str) and ts_code:
            _cache_put(cache_key, ts_code, TTL_YF_OK)
            return ts_code
    except Exception as exc:  # noqa: BLE001
        log.warning("gold-cross-ratios mapping %s failed: %s", product, exc)
    # mapping 未拿到：短缓存写死主力，便于换月后尽快重试 mapping
    _cache_put(cache_key, fallback, TTL_YF_FAIL)
    return fallback


async def _fetch_dom_close(product: str) -> dict[str, Any]:
    """国内期货主力最新 close。成功 6h / 失败 10min。"""
    cache_key = f"dom:close:{product}"
    cached = _cache_get(cache_key)
    if isinstance(cached, dict):
        return cached
    ts_code = await _resolve_main_ts(product)
    try:
        data = await asyncio.wait_for(
            fetch_json("/api/v1/tushare/fut/daily", {"ts_code": ts_code, "limit": 1}),
            timeout=DOM_ITEM_TIMEOUT,
        )
        items = (data or {}).get("items") or []
        row = items[0] if items else None
        close = _as_float((row or {}).get("close")) if isinstance(row, dict) else None
        if close is not None and close > 0:
            result = {
                "available": True,
                "price": close,
                "ts_code": ts_code,
                "trade_date": (row or {}).get("trade_date"),
            }
            _cache_put(cache_key, result, TTL_YF_OK)
            return result
        result = _dom_unavailable("no_close", ts_code)
    except Exception as exc:  # noqa: BLE001
        result = _dom_unavailable(f"{type(exc).__name__}: {exc}", ts_code)
    _cache_put(cache_key, result, TTL_YF_FAIL)
    return result


def _cached_dom(product: str) -> dict[str, Any]:
    cached = _cache_get(f"dom:close:{product}")
    if isinstance(cached, dict):
        return cached
    return _dom_unavailable("missing_cache")


SERIES_LIMIT = 95
SERIES_MIN_POINTS = 5
SERIES_ITEM_TIMEOUT = 3.5


def _percentile_of(value: float, series: list[float]) -> float | None:
    """value 在 series 中的百分位（0-100，越大越靠上）。"""
    if not series or value is None:
        return None
    below = sum(1 for x in series if x <= value)
    return round(below / len(series) * 100, 1)


def _series_cache_key(product: str) -> str:
    return f"dom:daily{SERIES_LIMIT}:{product}"


def _cached_series(product: str) -> dict[str, Any]:
    cached = _cache_get(_series_cache_key(product))
    if isinstance(cached, dict):
        return cached
    return {"available": False, "items": [], "error": "missing_cache"}


async def _fetch_dom_daily_series(product: str) -> dict[str, Any]:
    """主力日线 close 序列（limit=95），成功 6h / 失败 10min。单项失败独立降级。"""
    cache_key = _series_cache_key(product)
    cached = _cache_get(cache_key)
    if isinstance(cached, dict):
        return cached
    ts_code = await _resolve_main_ts(product)
    try:
        data = await asyncio.wait_for(
            fetch_json(
                "/api/v1/tushare/fut/daily",
                {"ts_code": ts_code, "limit": SERIES_LIMIT},
            ),
            timeout=SERIES_ITEM_TIMEOUT,
        )
        items = (data or {}).get("items") or []
        rows: list[dict[str, Any]] = []
        for row in items:
            if not isinstance(row, dict):
                continue
            close = _as_float(row.get("close"))
            date = row.get("trade_date")
            if close is not None and close > 0 and date:
                rows.append({"trade_date": str(date), "close": close})
        if len(rows) >= SERIES_MIN_POINTS:
            result = {"available": True, "ts_code": ts_code, "items": rows}
            _cache_put(cache_key, result, TTL_YF_OK)
            return result
        result = {
            "available": False,
            "ts_code": ts_code,
            "items": rows,
            "error": "insufficient_rows",
        }
    except Exception as exc:  # noqa: BLE001
        result = {
            "available": False,
            "ts_code": ts_code,
            "items": [],
            "error": f"{type(exc).__name__}: {exc}",
        }
    _cache_put(cache_key, result, TTL_YF_FAIL)
    return result


def _series_close_map(series: dict[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not series or not series.get("available"):
        return out
    for row in series.get("items") or []:
        if not isinstance(row, dict):
            continue
        date = str(row.get("trade_date") or "")
        close = _as_float(row.get("close"))
        if date and close is not None and close > 0:
            out[date] = close
    return out


def _interp_aligned_ratio(
    name: str,
    left_s: dict[str, Any] | None,
    right_s: dict[str, Any] | None,
    fn,
    high: str,
    low: str,
    value_digits: int = 1,
) -> str | None:
    left = _series_close_map(left_s)
    right = _series_close_map(right_s)
    if not left or not right:
        return None
    vals: list[float] = []
    for date in sorted(set(left) & set(right)):
        try:
            raw = fn(left[date], right[date])
        except Exception:  # noqa: BLE001
            continue
        ratio = _as_float(raw)
        if ratio is not None and ratio > 0:
            vals.append(ratio)
    if len(vals) > 90:
        vals = vals[-90:]
    if len(vals) < SERIES_MIN_POINTS:
        return None
    current = vals[-1]
    pct = _percentile_of(current, vals)
    if pct is None:
        return None
    base = f"{name} {current:.{value_digits}f}，处于近 90 日 {pct:.0f}% 分位"
    if pct > 80:
        return f"{base}（{high}）"
    if pct < 20:
        return f"{base}（{low}）"
    return f"{base}（正常）"


def _attach_interpretation(
    payload: dict[str, Any],
    au_s: dict[str, Any] | None,
    cu_s: dict[str, Any] | None,
    sc_s: dict[str, Any] | None,
) -> dict[str, Any]:
    """顶层 interpretation: string[]；任一项失败跳过；至少 1 条才写入。"""
    lines: list[str] = []
    try:
        line = _interp_aligned_ratio(
            "金铜比",
            au_s,
            cu_s,
            lambda au, cu: au / (cu / TON_TO_GRAM),
            high="黄金相对铜强势，避险/滞胀交易",
            low="工业需求回暖/风险偏好回升",
        )
        if line:
            lines.append(line)
    except Exception as exc:  # noqa: BLE001
        log.debug("gold-cross-ratios interp copper: %s", exc)
    try:
        line = _interp_aligned_ratio(
            "金油比",
            au_s,
            sc_s,
            lambda au, sc: au * TROY_OZ_GRAMS / sc,
            high="地缘/通胀对冲溢价",
            low="风险偏好回升",
        )
        if line:
            lines.append(line)
    except Exception as exc:  # noqa: BLE001
        log.debug("gold-cross-ratios interp oil: %s", exc)
    try:
        gp = ((payload.get("ratios") or {}).get("gold_platinum") or {})
        value = _as_float(gp.get("value")) if gp.get("available") else None
        if value is not None and value > 0:
            lines.append(
                f"金铂比 {value:.2f}（历史经验：>2.5 铂金相对低估，<1.5 铂金相对高估）"
            )
    except Exception as exc:  # noqa: BLE001
        log.debug("gold-cross-ratios interp platinum: %s", exc)
    if lines:
        payload["interpretation"] = lines
    return payload


async def _await_series(
    tasks: dict[str, asyncio.Task[dict[str, Any]]],
    timeout: float,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not tasks:
        return out

    async def _one(key: str, task: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        try:
            val = await asyncio.wait_for(
                asyncio.shield(task), timeout=max(0.15, timeout)
            )
            if isinstance(val, dict):
                return val
        except Exception as exc:  # noqa: BLE001
            log.debug("gold-cross-ratios series await %s: %s", key, exc)
        return _cached_series(key)

    keys = list(tasks)
    vals = await asyncio.gather(*[_one(k, tasks[k]) for k in keys])
    for key, val in zip(keys, vals):
        out[key] = val if isinstance(val, dict) else _cached_series(key)
    return out


def _yf_price_ok(quote: dict[str, Any]) -> float | None:
    if not quote.get("available"):
        return None
    price = _as_float(quote.get("price"))
    if price is None or price <= 0:
        return None
    return price


def _ratio_gold_copper(
    xau: float | None,
    copper: dict[str, Any],
    au_dom: dict[str, Any],
    cu_dom: dict[str, Any],
) -> dict[str, Any]:
    hg = _yf_price_ok(copper)
    if hg is not None:
        return _ratio_block(xau, hg, NOTE_CU_INTL)
    au = _as_float(au_dom.get("price")) if au_dom.get("available") else None
    cu_ton = _as_float(cu_dom.get("price")) if cu_dom.get("available") else None
    cu_g = (cu_ton / TON_TO_GRAM) if cu_ton is not None and cu_ton > 0 else None
    block = _ratio_block(au, cu_g, NOTE_CU_DOM)
    if block["available"]:
        return block
    if au is None:
        block["error"] = au_dom.get("error") or copper.get("error") or "au_daily_failed"
    elif cu_g is None:
        block["error"] = cu_dom.get("error") or copper.get("error") or "cu_daily_failed"
    else:
        block["error"] = copper.get("error") or "missing_price"
    return block


def _ratio_gold_oil(
    xau: float | None,
    oil: dict[str, Any],
    au_dom: dict[str, Any],
    sc_dom: dict[str, Any],
) -> dict[str, Any]:
    cl = _yf_price_ok(oil)
    if cl is not None:
        return _ratio_block(xau, cl, NOTE_OIL_INTL)
    au = _as_float(au_dom.get("price")) if au_dom.get("available") else None
    sc = _as_float(sc_dom.get("price")) if sc_dom.get("available") else None
    au_oz = (au * TROY_OZ_GRAMS) if au is not None else None
    block = _ratio_block(au_oz, sc, NOTE_OIL_DOM)
    if block["available"]:
        return block
    if au is None:
        block["error"] = au_dom.get("error") or oil.get("error") or "au_daily_failed"
    elif sc is None:
        block["error"] = sc_dom.get("error") or oil.get("error") or "sc_daily_failed"
    else:
        block["error"] = oil.get("error") or "missing_price"
    return block


def _compose_payload(
    xau: float | None,
    xpt: float | None,
    quotes: dict[str, dict[str, Any]],
    au_dom: dict[str, Any],
    cu_dom: dict[str, Any],
    sc_dom: dict[str, Any],
) -> dict[str, Any]:
    copper = quotes.get("HG=F") or {}
    oil = quotes.get("CL=F") or {}
    gold_copper = _ratio_gold_copper(xau, copper, au_dom, cu_dom)
    gold_oil = _ratio_gold_oil(xau, oil, au_dom, sc_dom)
    used_dom = (
        gold_copper.get("note") == NOTE_CU_DOM or gold_oil.get("note") == NOTE_OIL_DOM
    )
    source = (
        "precious-metals+yfinance+shfe-ine" if used_dom else "precious-metals+yfinance"
    )
    return {
        "success": True,
        "as_of": _now_iso(),
        "ratios": {
            "gold_platinum": _ratio_block(xau, xpt, NOTE_PT),
            "gold_copper": gold_copper,
            "gold_oil": gold_oil,
        },
        "miners": {sym: _miner_block(quotes.get(sym) or {}) for sym in MINER_SYMBOLS},
        "source": source,
    }


async def _await_dom(
    tasks: dict[str, asyncio.Task[dict[str, Any]]],
    timeout: float,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not tasks:
        return out

    async def _one(key: str, task: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        try:
            val = await asyncio.wait_for(
                asyncio.shield(task), timeout=max(0.2, timeout)
            )
            if isinstance(val, dict):
                return val
        except Exception as exc:  # noqa: BLE001
            log.debug("gold-cross-ratios dom await %s: %s", key, exc)
        return _cached_dom(key)

    keys = list(tasks)
    vals = await asyncio.gather(*[_one(k, tasks[k]) for k in keys])
    for key, val in zip(keys, vals):
        out[key] = val if isinstance(val, dict) else _cached_dom(key)
    return out


async def collect_gold_cross_ratios() -> dict[str, Any]:
    t0 = time.monotonic()
    pm_task = asyncio.create_task(_fetch_pm_prices())
    yf_tasks = {sym: asyncio.create_task(_fetch_yf_quote(sym)) for sym in YF_SYMBOLS}
    # 与 yfinance 并行预取国内主力，避免 HG=F/CL=F 超时后预算不够
    dom_tasks = {
        prod: asyncio.create_task(_fetch_dom_close(prod)) for prod in ("AU", "CU", "SC")
    }
    # 90 日分位序列并行预取，不挤占主 payload 路径
    series_tasks = {
        prod: asyncio.create_task(_fetch_dom_daily_series(prod))
        for prod in ("AU", "CU", "SC")
    }

    try:
        pm = await asyncio.wait_for(asyncio.shield(pm_task), timeout=PM_TIMEOUT)
    except Exception:  # noqa: BLE001
        cached_pm = _cache_get("pm")
        pm = cached_pm if isinstance(cached_pm, dict) else {}

    async def _all_yf() -> dict[str, Any]:
        values = await asyncio.gather(
            *[asyncio.shield(t) for t in yf_tasks.values()],
            return_exceptions=True,
        )
        return dict(zip(yf_tasks.keys(), values))

    try:
        raw_quotes = await asyncio.wait_for(_all_yf(), timeout=YF_GATHER_BUDGET)
    except Exception:  # noqa: BLE001
        raw_quotes = {}

    quotes: dict[str, dict[str, Any]] = {}
    missing_miners: list[str] = []
    for sym in YF_SYMBOLS:
        val = raw_quotes.get(sym)
        if isinstance(val, dict):
            quotes[sym] = val
            continue
        cached = _cache_get(f"yf:{sym}")
        if isinstance(cached, dict):
            quotes[sym] = cached
            continue
        err = "timeout" if val is None else f"{type(val).__name__}: {val}"
        quotes[sym] = _yf_unavailable(err)
        # 总预算内未完成：不写 10min 失败缓存，让 shield 后台任务自行回填
        if val is not None:
            _cache_put(f"yf:{sym}", quotes[sym], TTL_YF_FAIL)
        # 矿业 ETF：Yahoo gather 超时 → 腾讯现价并行兜底（主流程，不依赖 shield 回填）
        if sym in MINER_SYMBOLS:
            missing_miners.append(sym)

    if missing_miners:
        tc_results = await asyncio.gather(
            *[asyncio.shield(_fetch_tencent_miner(sym)) for sym in missing_miners],
            return_exceptions=True,
        )
        still_missing: list[str] = []
        for sym, val in zip(missing_miners, tc_results):
            if isinstance(val, dict) and val.get("available"):
                quotes[sym] = val
                _cache_put(f"yf:{sym}", val, _miner_mem_ttl(val))
                await cache_quote(
                    sym, val.get("price"), val.get("change_percent"), "tencent"
                )
            else:
                still_missing.append(sym)
        if still_missing:
            db_rows = await asyncio.gather(
                *[read_quote_cache(sym) for sym in still_missing],
                return_exceptions=True,
            )
            for sym, row in zip(still_missing, db_rows):
                if isinstance(row, dict) and row.get("price"):
                    quotes[sym] = db_cache_quote_result(row)
                    _cache_put(f"yf:{sym}", quotes[sym], TTL_YF_FAIL)

    remain = OVERALL_TIMEOUT - (time.monotonic() - t0) - 0.2
    hg_miss = not quotes.get("HG=F", {}).get("available")
    cl_miss = not quotes.get("CL=F", {}).get("available")
    wait_keys = [
        k
        for k, flag in (("AU", hg_miss or cl_miss), ("CU", hg_miss), ("SC", cl_miss))
        if flag
    ]
    wanted = {k: dom_tasks[k] for k in wait_keys}
    dom = await _await_dom(wanted, timeout=max(0.3, remain))
    au_dom = dom.get("AU") or _cached_dom("AU")
    cu_dom = dom.get("CU") or _cached_dom("CU")
    sc_dom = dom.get("SC") or _cached_dom("SC")

    xau = _as_float(pm.get("hf_XAU"))
    xpt = _as_float(pm.get("hf_XPT"))
    payload = _compose_payload(xau, xpt, quotes, au_dom, cu_dom, sc_dom)
    remain = OVERALL_TIMEOUT - (time.monotonic() - t0) - 0.15
    series = await _await_series(series_tasks, timeout=max(0.2, remain))
    return _attach_interpretation(
        payload,
        series.get("AU") or _cached_series("AU"),
        series.get("CU") or _cached_series("CU"),
        series.get("SC") or _cached_series("SC"),
    )


@router.get("/gold-cross-ratios")
async def gold_cross_ratios() -> dict[str, Any]:
    """交叉比价 + 矿业指数；yfinance 项失败不阻断金铂比，金铜/金油回退国内主力。"""
    try:
        return await asyncio.wait_for(
            collect_gold_cross_ratios(), timeout=OVERALL_TIMEOUT
        )
    except asyncio.TimeoutError:
        log.warning("gold-cross-ratios overall timeout")
        xau = None
        xpt = None
        pm = _cache_get("pm")
        if isinstance(pm, dict):
            xau = _as_float(pm.get("hf_XAU"))
            xpt = _as_float(pm.get("hf_XPT"))
        quotes: dict[str, dict[str, Any]] = {}
        for sym in YF_SYMBOLS:
            cached = _cache_get(f"yf:{sym}")
            quotes[sym] = (
                cached if isinstance(cached, dict) else _yf_unavailable("timeout")
            )
        payload = _compose_payload(
            xau,
            xpt,
            quotes,
            _cached_dom("AU"),
            _cached_dom("CU"),
            _cached_dom("SC"),
        )
        return _attach_interpretation(
            payload,
            _cached_series("AU"),
            _cached_series("CU"),
            _cached_series("SC"),
        )
