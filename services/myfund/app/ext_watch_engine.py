"""60 秒 tick；同步批量行情和事务检查放入 worker，asyncio 负责生命周期。"""

from __future__ import annotations

import asyncio
import logging
import operator
import os
import threading
from datetime import datetime
from functools import lru_cache
from typing import Any

from . import ext_watch_store as store
from .asset_identity import resolve_asset_identity
from .background_tasks import spawn_background_task
from .db import get_conn
from .ext_analyze import _load_tech_snapshot
from .ext_watch_notify import send_notification

logger = logging.getLogger(__name__)
TICK_SECONDS = 60
_LOCAL_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def tech_module():
    return _load_tech_snapshot()


def realtime_code(symbol: str, market: str) -> str:
    return resolve_asset_identity(
        symbol, asset_kind="equity", market="CN" if market == "A" else market
    ).output("realtime")


def fetch_quotes(keys: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    """Reuse tech_snapshot's synchronous feed client, with one deduplicated batch.

    Avoid snapshot(): its daily-history fallback could trigger stale price alerts.
    Match by provider symbol, never by list position (partial responses are common).
    """
    codes = {key: realtime_code(*key) for key in set(keys)}
    tech = tech_module()
    payload = tech.fetch_json(
        "/api/v1/realtime/quotes", {"symbols": ",".join(sorted(set(codes.values())))}
    )
    by_code = {}
    for row in tech.rows(payload):
        code = str(row.get("symbol") or row.get("code") or "").lower()
        by_code[code] = row
    result = {}
    for key, code in codes.items():
        row = by_code.get(code.lower())
        if row is None:
            continue
        price = tech.number(row.get("price", row.get("last")))
        change = tech.number(row.get("change_pct", row.get("change_percent")))
        previous = tech.number(row.get("prev_close", row.get("previous_close")))
        if change is None and price is not None and previous and previous > 0:
            change = (price / previous - 1) * 100
        if price is not None and price > 0:
            result[key] = {
                "price": price,
                "change_pct": change,
                "name": row.get("name") or key[0],
            }
    return result


def evaluate(condition: dict, quote: dict) -> bool:
    kind = condition["type"]
    price = quote.get("price")
    if not store.finite_number(price) or price <= 0:
        raise ValueError("missing price")
    if kind == "price_below":
        return price < condition["value"]
    if kind == "price_above":
        return price > condition["value"]
    if kind == "price_between":
        return condition["low"] <= price <= condition["high"]
    change = quote.get("change_pct")
    if not store.finite_number(change):
        raise ValueError("missing change")
    comparisons = {
        "<": operator.lt,
        "<=": operator.le,
        ">": operator.gt,
        ">=": operator.ge,
        "==": operator.eq,
        "!=": operator.ne,
    }
    return comparisons[condition["op"]](change, condition["value"])


def tick(now: datetime | None = None, stop: threading.Event | None = None) -> int:
    now = now or datetime.now(store.TZ)
    if not _LOCAL_LOCK.acquire(blocking=False):
        return 0
    try:
        # Named lock also prevents duplicate notifications across service workers.
        with get_conn() as lock_conn:
            if (
                lock_conn.execute(
                    "SELECT GET_LOCK('myfund_ext_watch_tick', 0)"
                ).fetchone()[0]
                != 1
            ):
                return 0
            try:
                watches = store.due_watches(now)
                if not watches:
                    return 0
                try:
                    quotes = fetch_quotes([(w["symbol"], w["market"]) for w in watches])
                except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
                    quotes = {}
                processed = 0
                for watch in watches:
                    if stop is not None and stop.is_set():
                        break
                    try:
                        quote = quotes.get((watch["symbol"], watch["market"]), {})
                        try:
                            result = (
                                "hit" if evaluate(watch["condition"], quote) else "miss"
                            )
                            payload = quote
                        except (KeyError, ValueError, TypeError):
                            result, payload = "error", {"code": "QUOTE_UNAVAILABLE"}
                        event_id, send = store.record_check(watch, now, result, payload)
                        if send:
                            text = (
                                f"盯盘宝提醒：{quote.get('name') or watch['symbol']} 现价 {quote['price']}，"
                                f"触发条件「{watch['condition_text']}」。时间 {store.now_text(now)}。"
                            )
                            try:
                                delivery = send_notification(
                                    watch["notify"], text, install=watch["install_id"]
                                )
                            except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
                                delivery = "failed:internal"
                            store.finish_notification(
                                watch["install_id"], event_id, delivery
                            )
                        logger.info(
                            "watch=%s result=%s", watch["watch_id"][:10], result
                        )
                        processed += 1
                    except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
                        logger.warning("watch=%s result=error", watch["watch_id"][:10])
                return processed
            finally:
                lock_conn.execute("SELECT RELEASE_LOCK('myfund_ext_watch_tick')")
    finally:
        _LOCAL_LOCK.release()


async def engine_loop() -> None:
    stop = threading.Event()
    worker: asyncio.Task[Any] | None = None
    try:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            worker = asyncio.create_task(asyncio.to_thread(tick, stop=stop))
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
                logger.warning("watch=engine result=error")
    finally:
        stop.set()
        if worker is not None:
            # Cancellation of to_thread alone cannot stop an in-flight network call.
            # Join it before lifespan closes DB resources; stop prevents further watches.
            await asyncio.gather(worker, return_exceptions=True)


def start_engine() -> asyncio.Task | None:
    if os.getenv("MYFUND_EXT_WATCH_ENGINE", "on").strip().lower() in {
        "off",
        "0",
        "false",
        "no",
    }:
        return None
    return spawn_background_task(engine_loop(), name="myfund-ext-watch")


async def stop_engine(task: asyncio.Task | None) -> None:
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
