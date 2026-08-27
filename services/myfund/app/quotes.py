# -*- coding: utf-8 -*-
"""自选行情：读/写 quote_cache，异步刷新腾讯实时价 + A 股 52 周高低。"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from .db import get_conn
from .proxy import _proxy_get, _to_xtick_symbol

logger = logging.getLogger(__name__)

STALE_SECONDS = 600  # 10 分钟
_KLINE_GAP = 1.0 / 3.0  # 52w 限速 3 次/秒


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


def is_cn_equity(type_: str, market: str | None = None) -> bool:
    """仅 A 股拉 52 周；港股 / 美股留空。"""
    if type_ in ("hk", "us"):
        return False
    if (market or "").upper() in ("HK", "US"):
        return False
    return type_ == "stock"


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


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
            item_id = excluded.item_id,
            name = excluded.name,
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
            row.get("price"),
            row.get("change"),
            row.get("change_pct"),
            row.get("market_cap"),
            row.get("day_high"),
            row.get("day_low"),
            row.get("high_52w"),
            row.get("low_52w"),
            row.get("updated_at") or now_iso(),
        ),
    )


async def fetch_realtime_map(symbols: Iterable[str]) -> dict[str, dict]:
    parts = [s.strip() for s in symbols if s and s.strip()]
    if not parts:
        return {}
    payload = await _proxy_get("/api/v1/realtime/quotes", {"symbols": ",".join(parts)})
    return _index_quotes(payload)


async def fetch_52w(symbol: str) -> tuple[float | None, float | None]:
    """A 股 52 周高低：优先 xtick 日 K；失败留空。"""
    end = date.today()
    start = end - timedelta(days=400)
    try:
        data = await _proxy_get(
            "/api/v1/xtick/kline-market",
            {
                "symbol": _to_xtick_symbol(symbol),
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
        return None, None
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return None, None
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
    """批量刷新 items 的 quote_cache。返回统计。"""
    if not items:
        return {"refreshed": 0, "failed": 0, "w52": 0}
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
            if with_52w and is_cn_equity(it.get("type") or "stock", it.get("market")):
                if rate_limit_52w:
                    await asyncio.sleep(_KLINE_GAP)
                high_52w, low_52w = await fetch_52w(it["symbol"])
                if high_52w is not None:
                    w52_ok += 1
            quote = qmap.get(key_of[it["id"]])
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
