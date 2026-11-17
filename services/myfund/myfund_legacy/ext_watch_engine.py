"""60 秒 tick；同步批量行情和事务检查放入 worker，asyncio 负责生命周期。"""

from __future__ import annotations

import asyncio
import logging
import operator
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Any

from app import ext_watch_store as store
from app.asset_identity import resolve_asset_identity
from app.background_tasks import spawn_background_task
from app.db import get_conn
from .ext_analyze import _load_tech_snapshot
from .ext_watch_notify import send_notification

logger = logging.getLogger(__name__)
TICK_SECONDS = 60
WORKER_JOIN_TIMEOUT_SECONDS = 1.0
STOP_TIMEOUT_SECONDS = 1.25
_LOCAL_LOCK = threading.Lock()
_WORKERS_LOCK = threading.Lock()


@dataclass(eq=False)
class _TickWorker:
    stop: threading.Event
    started: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task[Any] | None = None


# A timed-out await is not a terminated thread. Keep late work alive until its
# physical worker exits, and observe its Task result even after the engine ends.
_WORKERS: set[_TickWorker] = set()


def _stopping(stop: threading.Event | None) -> bool:
    return stop is not None and stop.is_set()


def _execute_tick(worker: _TickWorker) -> int:
    worker.started.set()
    try:
        return 0 if worker.stop.is_set() else tick(stop=worker.stop)
    except Exception:
        # This also reports errors after the asyncio wrapper was cancelled.
        # Avoid request URLs, DB parameters or credentials in shutdown logs.
        logger.warning("watch=engine result=error")
        raise
    finally:
        worker.finished.set()
        with _WORKERS_LOCK:
            _WORKERS.discard(worker)


def _observe_worker(worker: _TickWorker, task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()  # retrieve late failures; _execute_tick reports them
    else:
        worker.stop.set()
        if not worker.started.is_set():
            # No tick started. Any still-queued call owns its arguments and
            # checks stop before beginning I/O, even if its Task was cancelled.
            with _WORKERS_LOCK:
                _WORKERS.discard(worker)
        elif not worker.finished.is_set():
            logger.warning("watch=engine shutdown=wrapper_cancelled underlying_io_may_still_run")


async def _bounded_join(task: asyncio.Task[Any], timeout: float, *, label: str) -> bool:
    done, _ = await asyncio.wait({task}, timeout=max(0.0, timeout))
    if not done:
        logger.warning("watch=engine shutdown=timeout pending=%s", label)
    elif not task.cancelled():
        task.exception()
    return bool(done)


@lru_cache(maxsize=1)
def tech_module():
    return _load_tech_snapshot()


def realtime_code(symbol: str, market: str) -> str:
    return resolve_asset_identity(
        symbol, asset_kind="equity", market="CN" if market == "A" else market
    ).output("realtime")


def fetch_quotes(
    keys: list[tuple[str, str]], *, stop: threading.Event | None = None,
) -> dict[tuple[str, str], dict]:
    """Reuse tech_snapshot's synchronous feed client, with one deduplicated batch.

    Avoid snapshot(): its daily-history fallback could trigger stale price alerts.
    Match by provider symbol, never by list position (partial responses are common).
    """
    if _stopping(stop):
        return {}
    codes = {key: realtime_code(*key) for key in set(keys)}
    tech = tech_module()
    if _stopping(stop):
        return {}
    payload = tech.fetch_json(
        "/api/v1/realtime/quotes", {"symbols": ",".join(sorted(set(codes.values())))}
    )
    if _stopping(stop):
        return {}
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
    if _stopping(stop):
        return 0
    now = now or datetime.now(store.TZ)
    if not _LOCAL_LOCK.acquire(blocking=False):
        return 0
    try:
        if _stopping(stop):
            return 0
        # Named lock also prevents duplicate notifications across service workers.
        with get_conn() as lock_conn:
            if _stopping(stop):
                return 0
            if (
                lock_conn.execute(
                    "SELECT GET_LOCK('myfund_ext_watch_tick', 0)"
                ).fetchone()[0]
                != 1
            ):
                return 0
            try:
                if _stopping(stop):
                    return 0
                watches = store.due_watches(now)
                if _stopping(stop) or not watches:
                    return 0
                try:
                    keys = [(w["symbol"], w["market"]) for w in watches]
                    quotes = (fetch_quotes(keys, stop=stop)
                              if stop is not None else fetch_quotes(keys))
                except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
                    quotes = {}
                if _stopping(stop):
                    return 0
                processed = 0
                for watch in watches:
                    if _stopping(stop):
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
                        if _stopping(stop):
                            break
                        event_id, send = store.record_check(watch, now, result, payload)
                        if _stopping(stop):
                            # Close an already-committed reservation without
                            # starting a notification after shutdown began.
                            if send:
                                store.finish_notification(
                                    watch["install_id"], event_id, "failed:shutdown"
                                )
                            processed += 1
                            break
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
                        if _stopping(stop):
                            break
                    except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
                        logger.warning("watch=%s result=error", watch["watch_id"][:10])
                return processed
            finally:
                lock_conn.execute("SELECT RELEASE_LOCK('myfund_ext_watch_tick')")
    finally:
        _LOCAL_LOCK.release()


async def engine_loop(stop: threading.Event | None = None) -> None:
    stop = stop if stop is not None else threading.Event()
    task = asyncio.current_task()
    if task is not None:
        task._ext_watch_stop = stop
    worker: _TickWorker | None = None
    try:
        while not stop.is_set():
            await asyncio.sleep(TICK_SECONDS)
            if stop.is_set():
                break
            worker = _TickWorker(stop)
            with _WORKERS_LOCK:
                _WORKERS.add(worker)
            worker.task = asyncio.create_task(
                asyncio.to_thread(_execute_tick, worker), name="myfund-ext-watch-tick"
            )
            worker.task.add_done_callback(lambda task, worker=worker: _observe_worker(worker, task))
            try:
                await asyncio.shield(worker.task)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
                pass  # observed/logged even if this engine has already stopped
    finally:
        stop.set()
        if worker is not None and worker.task is not None:
            # Do not cancel the wrapper: that cannot terminate synchronous I/O.
            # asyncio.wait also never waits for cancellation-resistant cleanup.
            await _bounded_join(worker.task, WORKER_JOIN_TIMEOUT_SECONDS, label="tick_worker")
            if not worker.finished.is_set() and worker.started.is_set():
                logger.warning("watch=engine shutdown=thread_still_running")


def engine_enabled() -> bool:
    return os.getenv("MYFUND_EXT_WATCH_ENGINE", "on").strip().lower() not in {
        "off",
        "0",
        "false",
        "no",
    }


def start_engine() -> asyncio.Task | None:
    if not engine_enabled():
        return None
    stop = threading.Event()
    task = spawn_background_task(engine_loop(stop), name="myfund-ext-watch")
    task._ext_watch_stop = stop
    return task


async def stop_engine(task: asyncio.Task | None) -> None:
    if task is not None:
        stop = getattr(task, "_ext_watch_stop", None)
        if isinstance(stop, threading.Event):
            stop.set()
        task.cancel()
        await _bounded_join(task, STOP_TIMEOUT_SECONDS, label="engine_task")


async def run_engine() -> None:
    """Run as an InvstBot control component: until cancelled, then ``stop_engine``."""
    task = start_engine()
    if task is None:
        return
    try:
        await asyncio.shield(task)
    finally:
        await stop_engine(task)
