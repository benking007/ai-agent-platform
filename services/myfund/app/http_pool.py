# -*- coding: utf-8 -*-
"""Per-event-loop httpx.AsyncClient 池。

httpx 客户端绑死创建时的 loop，进程级单例会在 uvicorn loop 与
asyncio.run（build 线程 / run_agent_sync）之间炸出
"Event loop is closed / bound to a different event loop"。

本模块封装了按 event-loop id 缓存 AsyncClient 的通用逻辑，
proxy.py 和 llm.py 各自创建独立的 ``LoopBoundPool`` 实例。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections.abc import Callable

import httpx

logger = logging.getLogger(__name__)


class LoopBoundPool:
    """Per-event-loop httpx.AsyncClient 缓存池。

    Parameters
    ----------
    factory:
        无参可调用，返回新建的 ``httpx.AsyncClient``。
    """

    def __init__(self, factory: Callable[[], httpx.AsyncClient]) -> None:
        self._factory = factory
        self._clients: dict[int, httpx.AsyncClient] = {}
        self._loop_refs: dict[int, weakref.ref] = {}
        self._lock = threading.Lock()

    def _drop_cached(self, key: int) -> httpx.AsyncClient | None:
        self._loop_refs.pop(key, None)
        return self._clients.pop(key, None)

    def _on_loop_gone(self, key: int) -> None:
        with self._lock:
            self._drop_cached(key)

    def get(self) -> httpx.AsyncClient:
        """返回当前 running event loop 对应的 AsyncClient（同 loop 复用）。"""
        loop = asyncio.get_running_loop()
        key = id(loop)
        with self._lock:
            client = self._clients.get(key)
            loop_ref = self._loop_refs.get(key)
            stale = (
                client is None
                or client.is_closed
                or loop.is_closed()
                or (loop_ref is not None and loop_ref() is not loop)
            )
            if stale:
                if client is not None:
                    self._drop_cached(key)
                client = self._factory()
                self._clients[key] = client
                self._loop_refs[key] = weakref.ref(
                    loop, lambda _ref, k=key: self._on_loop_gone(k)
                )
            return client

    def reset_for_tests(self) -> None:
        """单测清理缓存；不 aclose（调用方应先 close）。"""
        with self._lock:
            self._clients.clear()
            self._loop_refs.clear()

    async def close(self) -> None:
        """关闭当前 running loop 上的 client；无 running loop 时关闭全部。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            await self.close_all()
            return
        key = id(loop)
        with self._lock:
            client = self._drop_cached(key)
        if client is not None and not client.is_closed:
            await client.aclose()

    async def close_all(self) -> None:
        """关闭池中所有缓存的 client。"""
        with self._lock:
            items = list(self._clients.values())
            self._clients.clear()
            self._loop_refs.clear()
        for client in items:
            if client is not None and not client.is_closed:
                try:
                    await client.aclose()
                except Exception:
                    logger.debug("close cached http client failed", exc_info=True)
