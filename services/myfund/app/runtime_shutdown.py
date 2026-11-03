"""Notify long-lived streams before Uvicorn waits for connection drain.

Uvicorn sends lifespan.shutdown only *after* its request drain. Chain its own
signal handler so an application can stop streaming first without replacing
Uvicorn's process/signal policy. No database/network cleanup runs in a signal.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import logging
import signal
import threading
from typing import Callable

logger = logging.getLogger(__name__)
_SHUTTING_DOWN = False
_WAITERS: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
_LOCK = threading.RLock()


def is_shutting_down() -> bool:
    return _SHUTTING_DOWN


def reset_shutdown_state() -> None:
    """Begin a new service lifespan. Does not erase another loop's listeners."""
    global _SHUTTING_DOWN
    _SHUTTING_DOWN = False


def begin_shutdown(reason: str = "shutdown") -> bool:
    """Set the process drain latch and wake streams; return True once only."""
    global _SHUTTING_DOWN
    with _LOCK:
        if _SHUTTING_DOWN:
            return False
        _SHUTTING_DOWN = True
        listeners = list(_WAITERS)
    logger.info("runtime shutdown requested reason=%s streams=%s", reason, len(listeners))
    for loop, waiter in listeners:
        if not loop.is_closed():
            try:
                loop.call_soon_threadsafe(waiter.set)
            except RuntimeError:
                pass  # Another service/test loop already closed.
    return True


def register_shutdown_waiter(waiter: asyncio.Event) -> Callable[[], None]:
    """Reuse a stream's normal waiter; no polling task for each open stream."""
    listener = (asyncio.get_running_loop(), waiter)
    with _LOCK:
        _WAITERS.add(listener)
        draining = _SHUTTING_DOWN
    if draining:
        waiter.set()

    def unregister():
        with _LOCK:
            _WAITERS.discard(listener)

    return unregister


@contextmanager
def wake_on_shutdown(waiter: asyncio.Event):
    unregister = register_shutdown_waiter(waiter)
    try:
        yield
    finally:
        unregister()


def install_shutdown_signal_handlers(on_shutdown: Callable[[], None] | None = None) -> Callable[[], None]:
    """Chain only an existing main-thread Uvicorn handler, restoring ownership.

    Plain ASGI clients and imports never take over SIG_DFL/SIG_IGN or unrelated
    handlers. call_soon_threadsafe is reentrant/signal-safe; locks, logging and
    admission callbacks execute later in the event loop, not the signal frame.
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return lambda: None
    from uvicorn import Server

    installed = {}

    def notify(sig):
        if begin_shutdown(f"signal:{sig}") and on_shutdown is not None:
            try:
                on_shutdown()
            except Exception:
                logger.exception("runtime shutdown admission callback failed")

    def chain(previous):
        def handler(sig, frame):
            try:
                loop.call_soon_threadsafe(notify, sig)
            except RuntimeError:
                pass
            previous(sig, frame)
        return handler

    for sig in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(sig)
        if not isinstance(getattr(previous, "__self__", None), Server):
            continue
        handler = chain(previous)
        signal.signal(sig, handler)
        installed[sig] = (previous, handler)

    def restore():
        for sig, (previous, handler) in installed.items():
            if signal.getsignal(sig) is handler:
                signal.signal(sig, previous)

    return restore
