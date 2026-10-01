"""
/services/realtime_market_breadth.py — 全市场涨跌家数与成交额（盘中实时）。

数据源：腾讯 qt.gtimg.cn 批量实时行情（每批 60 只，8 并发），不落库、默认 60s
进程内缓存。用于 A 股总览盘中「上涨/下跌/成交」——tushare daily 当日盘中不
出数，此源是本机已验证可用的补位（东财 push2 本机 502，雪球 403，均不可用）。

返回结构：
{
  "source": "qt.gtimg.cn:universe",
  "fetched_at": "2026-08-24T12:30:00+08:00",
  "universe": 5201,          # 沪深上市个股（粗类 equity，排除隔离、指数、ETF）
  "up": 920, "down": 4159, "flat": 122,
  "limit_up": 95,            # 粗略（change_percent >= 9.9），仅供参考——涨停权威数走选股通
  "limit_down": 23,          # 粗略（<= -9.9）
  "amount_yi": 16357.1,      # 两市成交额（亿元）
  "amount_avg20_yi": None,   # 预留：20 日均（日频表里取，由调用方计算）
  "elapsed_s": 6.0,          # 本轮耗时（秒）
  "_cached": false,
}
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Optional

try:
    from core.db import get_connection
except Exception:  # pragma: no cover
    get_connection = None  # type: ignore[assignment]

from core.symbol_utils import listed_equity_sql

try:
    from services.realtime_quotes import fetch_realtime_quotes
except Exception:  # pragma: no cover
    fetch_realtime_quotes = None  # type: ignore[assignment]

_CACHE_TTL = 60.0
_BATCH = 60
_WORKERS = 8
_LIMIT_UP_PCT = 9.9
_LIMIT_DOWN_PCT = -9.9

_lock = threading.Lock()
_cache: dict[str, Any] = {}
_universe_lock = threading.Lock()
_universe_cache: dict[str, Any] = {"ts": 0.0, "symbols": []}


def _beijing_now_iso() -> str:
    try:
        from core._timeutil import beijing_now_iso  # type: ignore
        return beijing_now_iso()
    except Exception:
        from datetime import timezone, timedelta
        return datetime.now(timezone(timedelta(hours=8))).isoformat()


def _breadth_universe_sql(alias: str = "") -> str:
    """沪深上市个股：粗类 equity、非隔离、非指数。ETF 粗类不会进来。"""
    prefix = f"{alias}." if alias else ""
    return (
        f"{prefix}list_status='L' AND {prefix}market IN ('SH','SZ') "
        f"AND {listed_equity_sql(alias)}"
    )


def _load_universe() -> list[str]:
    """沪深上市个股（粗类 equity，排除隔离 / 指数 / ETF），24h 缓存。"""
    now = time.time()
    with _universe_lock:
        if _universe_cache["symbols"] and now - _universe_cache["ts"] < 24 * 3600:
            return _universe_cache["symbols"]
    symbols: list[str] = []
    if get_connection is not None:
        try:
            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT code, market FROM core_instruments "
                    f"WHERE {_breadth_universe_sql()}"
                )
                for row in cur.fetchall():
                    code = str(row.get("code") or "")
                    market = str(row.get("market") or "")
                    if not code or len(code) != 6:
                        continue
                    symbols.append(("sh" if market == "SH" else "sz") + code)
        except Exception:
            symbols = []
    with _universe_lock:
        _universe_cache["ts"] = now
        _universe_cache["symbols"] = symbols
    return symbols


def _load_sw_l1_map() -> dict[str, str]:
    """沪深上市个股 code -> 申万 L1。口径与涨跌家数宇宙相同，24h 缓存。"""
    now = time.time()
    with _universe_lock:
        cached = _universe_cache.get("sw_map")
        if cached and now - _universe_cache.get("sw_map_ts", 0.0) < 24 * 3600:
            return cached
    m: dict[str, str] = {}
    if get_connection is not None:
        try:
            with get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT ci.code, c.name FROM core_instruments ci "
                    "JOIN core_instrument_industry_map im ON im.instrument_id = ci.id "
                    "AND im.standard='SW' AND im.level=1 AND im.expire_date IS NULL "
                    "JOIN core_industry_classification c ON c.id = im.industry_id "
                    f"WHERE {_breadth_universe_sql('ci')}"
                )
                for row in cur.fetchall():
                    code = str(row.get("code") or "")
                    name = str(row.get("name") or "")
                    if len(code) == 6 and name:
                        m[code] = name
        except Exception:
            m = {}
    with _universe_lock:
        _universe_cache["sw_map"] = m
        _universe_cache["sw_map_ts"] = now
    return m


def _fetch_batch(symbols: list[str]) -> list[dict[str, Any]]:
    if fetch_realtime_quotes is None:
        return []
    try:
        data = fetch_realtime_quotes(symbols, timeout=6.0)
    except Exception:
        return []
    return [it for it in (data or {}).get("items", []) if isinstance(it, dict)]


def fetch_market_breadth(force: bool = False, ttl: float | None = None) -> dict[str, Any]:
    """全市场涨跌家数 + 成交额。默认 60s 缓存。失败返回 success=False。"""
    global _cache
    ttl = ttl or _CACHE_TTL
    now = time.time()
    with _lock:
        if not force and _cache.get("_at") and now - _cache["_at"] < ttl:
            out = dict(_cache)
            out["_cached"] = True
            return out

    t0 = time.time()
    symbols = _load_universe()
    if not symbols:
        return {"success": False, "error": "symbol universe 空", "source": "qt.gtimg.cn:universe"}

    batches = [symbols[i : i + _BATCH] for i in range(0, len(symbols), _BATCH)]
    results: list[list[dict[str, Any]]] = []
    with ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        results = list(ex.map(_fetch_batch, batches))

    up = down = flat = 0
    amount_wan = 0.0
    limit_up = limit_down = 0
    n_items = 0
    for batch_items in results:
        for it in batch_items:
            n_items += 1
            last = _num(it.get("last"))
            prev = _num(it.get("prev_close"))
            pct = _num(it.get("change_percent"))
            if last > prev and prev > 0:
                up += 1
            elif last < prev and prev > 0:
                down += 1
            elif prev > 0:
                flat += 1
            amount_wan += _num(it.get("amount"))
            if pct >= _LIMIT_UP_PCT:
                limit_up += 1
            elif pct <= _LIMIT_DOWN_PCT:
                limit_down += 1

    elapsed = time.time() - t0
    result = {
        "source": "qt.gtimg.cn:universe",
        "fetched_at": _beijing_now_iso(),
        "universe": len(symbols),
        "quoted": n_items,
        "up": up,
        "down": down,
        "flat": flat,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "amount_yi": round(amount_wan / 1e4, 1),
        "elapsed_s": round(elapsed, 1),
        "sectors": _aggregate_sectors(results, symbols),
        "_cached": False,
    }
    with _lock:
        _cache = dict(result)
        _cache["_at"] = now
    return result


def _aggregate_sectors(batches: list[list[dict[str, Any]]], symbols: list[str]) -> list[dict[str, Any]]:
    """按申万 L1 聚合实时行业涨跌：等权均涨跌幅 + 涨跌家数 + 成交额 + 领涨前 3。"""
    sw_map = _load_sw_l1_map()
    if not sw_map:
        return []
    idx = 0
    code_of: dict[str, str] = {}
    for sym in symbols:
        code_of[sym[2:]] = sym  # 6 位 code -> symbol
    acc: dict[str, dict[str, Any]] = {}
    for batch_items in batches:
        for it in batch_items:
            sym = str(it.get("symbol") or "")
            code = sym[2:]
            name = sw_map.get(code)
            if not name:
                continue
            pct = _num(it.get("change_percent"))
            last = _num(it.get("last"))
            prev = _num(it.get("prev_close"))
            amt = _num(it.get("amount"))
            g = acc.setdefault(
                name,
                {"name": name, "count": 0, "up": 0, "down": 0, "flat": 0,
                 "pct_sum": 0.0, "amount_wan": 0.0, "leaders": []},
            )
            g["count"] += 1
            if last > prev and prev > 0:
                g["up"] += 1
            elif last < prev and prev > 0:
                g["down"] += 1
            elif prev > 0:
                g["flat"] += 1
            g["pct_sum"] += pct
            g["amount_wan"] += amt
            g["leaders"].append({"code": code, "symbol": sym, "pct": pct})
    out: list[dict[str, Any]] = []
    for name, g in acc.items():
        leaders = sorted(g["leaders"], key=lambda x: x["pct"], reverse=True)[:3]
        out.append(
            {
                "name": name,
                "count": g["count"],
                "up": g["up"],
                "down": g["down"],
                "flat": g["flat"],
                "pct": round(g["pct_sum"] / g["count"], 2) if g["count"] else None,
                "amount_yi": round(g["amount_wan"] / 1e4, 1),
                "leaders": leaders,
            }
        )
    out.sort(key=lambda x: (x["pct"] if x["pct"] is not None else -999), reverse=True)
    return out


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except Exception:
        return 0.0
