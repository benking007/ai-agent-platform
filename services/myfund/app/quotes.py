# -*- coding: utf-8 -*-
"""自选行情：读/写 quote_cache，异步刷新腾讯实时价 + A 股 52 周高低。"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from .db import get_conn
from .proxy import _proxy_get, _to_xtick_symbol

logger = logging.getLogger(__name__)

STALE_SECONDS = 3  # 盘中行情过期阈值（3 秒），前端 3s 轮询实现近实时刷新
_KLINE_GAP = 1.0 / 3.0  # 52w 限速 3 次/秒
_52W_TTL_SECONDS = 3600  # 52 周高低是日线级数据，盘中不变：1 小时 TTL 复用，避免每次 45s 刷新重拉上游
_52W_CACHE_MAX = 512
_52W_CACHE: OrderedDict[str, tuple[float, float | None, float | None]] = OrderedDict()
_52W_LOCK = asyncio.Lock()
_REFRESH_RUNNING = False  # 刷新任务去重：3s 轮询下并发 stale 请求不重复堆任务


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def is_stale(updated_at: str | None) -> bool:
    dt = parse_ts(updated_at)
    if dt is None:
        return True
    return (datetime.now(timezone.utc) - dt).total_seconds() > STALE_SECONDS


def to_quote_symbol(
    symbol: str,
    type_: str = "stock",
    market: str | None = None,
    exchange: str | None = None,
) -> str:
    """watchlist symbol → 腾讯 / realtime quotes 前缀（sh/sz/bj/hk/us）。"""
    s = (symbol or "").strip()
    low = s.lower()
    if low.startswith(("sh", "sz", "bj", "hk")):
        return low
    if low.startswith("us") and re.fullmatch(r"us[a-zA-Z0-9.\-]+", low):
        return "us" + s[2:]
    body = re.sub(r"^(sh|sz|bj|hk|us)", "", s, flags=re.I)
    body = body.split(".")[0]
    mkt = (market or "").upper()
    ex = (exchange or "").upper()
    if type_ == "hk" or mkt == "HK" or ex == "HKEX":
        digits = "".join(ch for ch in body if ch.isdigit()).zfill(5)
        return f"hk{digits}"
    if type_ == "us" or mkt == "US":
        return f"us{body}"
    digits = "".join(ch for ch in body if ch.isdigit())
    if type_ == "fund" and len(digits) == 6:
        if ex == "XSHG" or digits[0] in "56":
            return f"sh{digits}"
        return f"sz{digits}"
    if ex == "XSHG" or (len(digits) == 6 and digits[0] in "569"):
        return f"sh{digits}"
    if ex == "BJ" or (len(digits) == 6 and digits[0] in "48"):
        return f"bj{digits}"
    if len(digits) == 6:
        return f"sz{digits}"
    return s


def quote_kind(type_: str, market: str | None = None) -> str:
    """watchlist 行 → 行情类别：stock（A股）/ hk（港股）/ us（美股）/ fund（基金）。"""
    t = (type_ or "").strip().lower()
    mkt = (market or "").upper()
    if t in ("hk", "us"):
        return t
    if mkt in ("HK", "US"):
        return mkt.lower()
    if t == "fund":
        return "fund"
    return "stock"


def is_otc_fund(symbol: str | None) -> bool:
    """场外基金：symbol 带 .OF（大小写不敏感）。"""
    return ".of" in (symbol or "").lower()


def is_52w_eligible(type_: str, market: str | None = None, symbol: str | None = None) -> bool:
    """A 股/港股/美股都拉 52 周；场内 ETF（type=fund 且不含 .OF）也拉；场外基金不拉。"""
    if quote_kind(type_, market) != "fund":
        return True
    return bool(symbol) and not is_otc_fund(symbol)


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def _index_quotes(payload: Any) -> dict[str, dict]:
    raw = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return {}
    out: dict[str, dict] = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        key = str(row.get("symbol") or "").strip().lower()
        if key:
            out[key] = row
    return out


def upsert_quote_row(conn, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO quote_cache (
            symbol, item_id, name, price, change, change_pct, market_cap,
            day_high, day_low, high_52w, low_52w, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(symbol) DO UPDATE SET
            name = COALESCE(excluded.name, quote_cache.name),
            price = excluded.price,
            change = excluded.change,
            change_pct = excluded.change_pct,
            market_cap = COALESCE(excluded.market_cap, quote_cache.market_cap),
            day_high = excluded.day_high,
            day_low = excluded.day_low,
            high_52w = COALESCE(excluded.high_52w, quote_cache.high_52w),
            low_52w = COALESCE(excluded.low_52w, quote_cache.low_52w),
            updated_at = excluded.updated_at
        """,
        (
            row["symbol"],
            row.get("item_id"),
            row.get("name"),
            _num(row.get("price")),
            _num(row.get("change")),
            _num(row.get("change_pct")),
            _num(row.get("market_cap")),
            _num(row.get("day_high")),
            _num(row.get("day_low")),
            _num(row.get("high_52w")),
            _num(row.get("low_52w")),
            row.get("updated_at") or now_iso(),
        ),
    )


async def fetch_realtime_map(symbols: Iterable[str]) -> dict[str, dict]:
    parts = [s.strip() for s in symbols if s and s.strip()]
    if not parts:
        return {}
    payload = await _proxy_get("/api/v1/realtime/quotes", {"symbols": ",".join(parts)})
    return _index_quotes(payload)


def _etf_ts_codes(symbol: str) -> list[str]:
    """场内 ETF → Tushare ts_code 候选（按交易所前缀试 SH/SZ）。"""
    digits = "".join(ch for ch in (symbol or "") if ch.isdigit())
    if len(digits) != 6:
        return []
    primary = "SH" if digits[0] in "569" else "SZ"
    secondary = "SZ" if primary == "SH" else "SH"
    return [f"{digits}.{primary}", f"{digits}.{secondary}"]


def _extrema_hl(rows: list) -> tuple[float | None, float | None]:
    highs: list[float] = []
    lows: list[float] = []
    for row in rows[-250:]:
        if not isinstance(row, dict):
            continue
        h = _num(row.get("high") or row.get("h"))
        lo = _num(row.get("low") or row.get("l"))
        if h is not None:
            highs.append(h)
        if lo is not None:
            lows.append(lo)
    if not highs or not lows:
        return None, None
    return max(highs), min(lows)


async def _fetch_52w_etf_daily(
    symbol: str, start: date, end: date
) -> tuple[float | None, float | None]:
    """xtick 对 ETF 无日线时，走 tushare etf/daily（实测 588200.SH 有 high/low）。"""
    codes = _etf_ts_codes(symbol)
    for i, ts_code in enumerate(codes):
        if i:
            await asyncio.sleep(1.5)
        try:
            data = await _proxy_get(
                "/api/v1/tushare/etf/daily",
                {
                    "ts_code": ts_code,
                    "start_date": start.strftime("%Y%m%d"),
                    "end_date": end.strftime("%Y%m%d"),
                    "limit": 250,
                },
                timeout=15,
            )
        except Exception as exc:  # noqa: BLE001 - 上游失败不阻断实时价
            logger.info("52w etf daily skip %s: %s", ts_code, exc)
            continue
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            continue
        hi, lo = _extrema_hl(items)
        if hi is not None:
            return hi, lo
    return None, None


async def fetch_52w(symbol: str, kind: str = "stock", *, rate_limit: bool = False) -> tuple[float | None, float | None]:
    """52 周高低：A 股/港股走 xtick 日 K；美股走 web/history；场内 ETF 先 xtick 再 etf/daily。

    kind: stock（A股，默认）/ hk（港股 xtick 同样支持）/ us（美股 web/history）/ fund（场内 ETF）。
    1 小时 TTL 缓存复用（52w 是日线级数据，盘中不变），避免 3s 实时刷新反复打上游。
    rate_limit=True 时仅在缓存 miss（真正拉上游）前限速，命中缓存不 sleep（3s 轮询下不拖慢刷新）。
    """
    cache_key = f"{kind}:{symbol}"
    now = time.monotonic()
    async with _52W_LOCK:
        hit = _52W_CACHE.get(cache_key)
        if hit and now - hit[0] < _52W_TTL_SECONDS:
            _52W_CACHE.move_to_end(cache_key)
            return hit[1], hit[2]
    if rate_limit:
        await asyncio.sleep(_KLINE_GAP)
    hi, lo = await _fetch_52w_uncached(symbol, kind)
    if hi is None or lo is None:
        logger.warning(
            "52w result empty; skip cache symbol=%s kind=%s high=%r low=%r",
            symbol,
            kind,
            hi,
            lo,
        )
        return hi, lo
    async with _52W_LOCK:
        _52W_CACHE[cache_key] = (time.monotonic(), hi, lo)
        _52W_CACHE.move_to_end(cache_key)
        while len(_52W_CACHE) > _52W_CACHE_MAX:
            _52W_CACHE.popitem(last=False)
    return hi, lo


async def _fetch_52w_uncached(symbol: str, kind: str) -> tuple[float | None, float | None]:
    end = date.today()
    start = end - timedelta(days=400)
    if kind == "us":
        try:
            body = re.sub(r"^(sh|sz|bj|hk|us)", "", (symbol or "").strip(), flags=re.I)
            data = await _proxy_get(
                "/api/v1/web/history",
                {"symbol": body, "market": "US", "days": 365},
                timeout=20,
            )
        except Exception as exc:  # noqa: BLE001 - 上游失败不阻断实时价
            logger.info("52w us history skip %s: %s", symbol, exc)
            return None, None
        points = data.get("points") if isinstance(data, dict) else None
        if not isinstance(points, list) or not points:
            return None, None
        closes: list[float] = []
        for p in points:
            if isinstance(p, dict):
                n = _num(p.get("close") if p.get("close") is not None else p.get("c"))
                if n is not None:
                    closes.append(n)
        if not closes:
            return None, None
        return max(closes), min(closes)
    try:
        if kind == "hk":
            digits = "".join(ch for ch in (symbol or "") if ch.isdigit()).zfill(5)
            xtick_symbol = f"hk{digits}" if digits else _to_xtick_symbol(symbol)
        else:
            xtick_symbol = _to_xtick_symbol(symbol)
        data = await _proxy_get(
            "/api/v1/xtick/kline-market",
            {
                "symbol": xtick_symbol,
                "period": "1d",
                "fq": 1,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "limit": 250,
            },
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001 - 上游失败不阻断实时价
        logger.info("52w kline skip %s: %s", symbol, exc)
        data = {}
    rows = data.get("rows") if isinstance(data, dict) else None
    if isinstance(rows, list) and rows:
        hi, lo = _extrema_hl(rows)
        if hi is not None:
            return hi, lo
    if kind == "fund":
        return await _fetch_52w_etf_daily(symbol, start, end)
    return None, None


def _row_from_quote(item: dict, quote: dict | None, high_52w, low_52w) -> dict:
    q = quote or {}
    return {
        "symbol": item["symbol"],
        "item_id": item.get("id"),
        "name": item.get("name") or q.get("name"),
        "price": _num(q.get("last") if q.get("last") is not None else q.get("price")),
        "change": _num(q.get("change")),
        "change_pct": _num(q.get("change_percent") if q.get("change_percent") is not None else q.get("change_pct")),
        "market_cap": _num(q.get("market_cap")),
        "day_high": _num(q.get("high") if q.get("high") is not None else q.get("day_high")),
        "day_low": _num(q.get("low") if q.get("low") is not None else q.get("day_low")),
        "high_52w": high_52w,
        "low_52w": low_52w,
        "updated_at": now_iso(),
    }


async def refresh_quotes_for_items(
    items: list[dict],
    *,
    with_52w: bool = True,
    rate_limit_52w: bool = False,
) -> dict:
    """批量刷新 items 的 quote_cache。返回统计。

    去重：3s 轮询下刷新任务耗时（~5s）> 轮询间隔，并发 stale 请求会重复 create_task；
    _REFRESH_RUNNING 保证同一时刻只有一个刷新任务在跑，多余触发直接跳过（下一轮轮询再触发）。
    """
    global _REFRESH_RUNNING
    if not items:
        return {"refreshed": 0, "failed": 0, "w52": 0}
    if _REFRESH_RUNNING:
        return {"refreshed": 0, "failed": 0, "w52": 0, "skipped": True}
    _REFRESH_RUNNING = True
    try:
        return await _refresh_quotes_inner(items, with_52w=with_52w, rate_limit_52w=rate_limit_52w)
    finally:
        _REFRESH_RUNNING = False


async def _refresh_quotes_inner(
    items: list[dict],
    *,
    with_52w: bool,
    rate_limit_52w: bool,
) -> dict:
    qmap_keys = []
    key_of: dict[int, str] = {}
    for it in items:
        key = to_quote_symbol(
            it["symbol"], it.get("type") or "stock", it.get("market"), it.get("exchange")
        )
        qmap_keys.append(key)
        key_of[it["id"]] = key
    try:
        qmap = await fetch_realtime_map(qmap_keys)
    except Exception as exc:  # noqa: BLE001
        logger.warning("realtime quotes refresh failed: %s", exc)
        return {"refreshed": 0, "failed": len(items), "w52": 0}

    w52_ok = 0
    with get_conn() as conn:
        for it in items:
            high_52w = low_52w = None
            kind = quote_kind(it.get("type") or "stock", it.get("market"))
            if with_52w and is_52w_eligible(
                it.get("type") or "stock", it.get("market"), it.get("symbol")
            ):
                # 限速已由 fetch_52w 内部处理（仅缓存 miss 拉上游时 sleep），命中缓存不拖慢刷新
                high_52w, low_52w = await fetch_52w(it["symbol"], kind, rate_limit=rate_limit_52w)
                if high_52w is not None:
                    w52_ok += 1
            key = (key_of[it["id"]] or "").strip().lower()
            quote = qmap.get(key)
            upsert_quote_row(conn, _row_from_quote(it, quote, high_52w, low_52w))
    return {"refreshed": len(items), "failed": 0, "w52": w52_ok}


async def refresh_all_quotes() -> dict:
    """全用户自选刷新（脚本入口）。实时价一次批量，52w 限速 3/s。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, symbol, name, type, market, exchange FROM watchlist_item"
        ).fetchall()
        items = [dict(r) for r in rows]
    stats = await refresh_quotes_for_items(items, with_52w=True, rate_limit_52w=True)
    stats["items"] = len(items)
    return stats
