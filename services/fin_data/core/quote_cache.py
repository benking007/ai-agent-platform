# -*- coding: utf-8 -*-
"""realtime_quote_cache 读写。凭证走 core.db / .env。写失败仅日志、不抛、不阻塞。"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

log = logging.getLogger("fin-data.quote-cache")

BJ_TZ = timezone(timedelta(hours=8))


def _norm_symbol(symbol: str) -> str:
    return str(symbol or "").strip().upper()[:24]


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        value = float(value)
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if n != n:  # NaN
        return None
    return n


def _now_naive() -> datetime:
    return datetime.now(BJ_TZ).replace(tzinfo=None)


def _cache_quote_sync(
    symbol: str,
    price: float,
    change_pct: float | None,
    source: str,
    currency: str,
    note: str,
) -> None:
    from core.db import get_connection

    sql = (
        "INSERT INTO realtime_quote_cache "
        "(symbol, price, change_pct, currency, source, fetched_at, note) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE "
        "price=VALUES(price), "
        "change_pct=COALESCE(VALUES(change_pct), change_pct), "
        "currency=VALUES(currency), source=VALUES(source), "
        "fetched_at=VALUES(fetched_at), note=VALUES(note)"
    )
    conn = get_connection()
    try:
        conn.execute(
            sql,
            (
                symbol,
                price,
                change_pct,
                currency,
                source,
                _now_naive(),
                note,
            ),
        )
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        log.warning("cache_quote write failed symbol=%s: %s", symbol, exc)
    finally:
        conn.close()


async def cache_quote(
    symbol: str,
    price: Any,
    change_pct: Any,
    source: str,
    *,
    currency: str = "USD",
    note: str = "",
) -> None:
    """upsert 一行缓存。失败仅日志。"""
    sym = _norm_symbol(symbol)
    px = _num(price)
    if not sym or px is None or px <= 0:
        return
    src = str(source or "unknown")[:32]
    cur = str(currency or "USD")[:8]
    note_s = str(note or "")[:128]
    try:
        await asyncio.to_thread(
            _cache_quote_sync, sym, px, _num(change_pct), src, cur, note_s
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("cache_quote failed symbol=%s: %s", sym, exc)


def _read_quote_cache_sync(symbol: str) -> dict[str, Any] | None:
    from core.db import get_connection

    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT symbol, price, change_pct, currency, source, fetched_at, note "
            "FROM realtime_quote_cache WHERE symbol=%s",
            (symbol,),
        ).fetchone()
        if not row:
            return None
        item = dict(row) if not isinstance(row, dict) else row
        price = _num(item.get("price"))
        if price is None or price <= 0:
            return None
        fetched = item.get("fetched_at")
        if isinstance(fetched, datetime):
            fetched_s = fetched.strftime("%Y-%m-%d %H:%M:%S")
        else:
            fetched_s = str(fetched or "")
        return {
            "price": price,
            "change_pct": _num(item.get("change_pct")),
            "source": str(item.get("source") or ""),
            "fetched_at": fetched_s,
            "currency": str(item.get("currency") or "USD"),
            "note": str(item.get("note") or ""),
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("read_quote_cache failed symbol=%s: %s", symbol, exc)
        return None
    finally:
        conn.close()


async def read_quote_cache(symbol: str) -> dict[str, Any] | None:
    """读最新行 {price, change_pct, source, fetched_at}；无行/失败返回 None。"""
    sym = _norm_symbol(symbol)
    if not sym:
        return None
    try:
        return await asyncio.to_thread(_read_quote_cache_sync, sym)
    except Exception as exc:  # noqa: BLE001
        log.warning("read_quote_cache failed symbol=%s: %s", sym, exc)
        return None


def db_cache_quote_result(row: dict[str, Any]) -> dict[str, Any]:
    """把缓存行转成行情块；source 标明 db_cache，不伪装新鲜。"""
    src = str(row.get("source") or "unknown")
    fetched = str(row.get("fetched_at") or "")
    return {
        "available": True,
        "price": row.get("price"),
        "change_percent": row.get("change_pct"),
        "source": f"db_cache:{src}",
        "note": f"DB缓存 {fetched}".strip(),
    }
