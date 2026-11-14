"""Process-wide capacity governor keyed by ``surface × stage × backend``.

Separate keys get separate pools, so a burst of routines cannot starve chat.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from fnmatch import fnmatchcase


class CapacityExceeded(RuntimeError):
    pass


class CapacityGovernor:
    def __init__(
        self,
        limits: Mapping[str, int] | None = None,
        *,
        default_limit: int = 16,
        acquire_timeout_sec: float = 10.0,
    ) -> None:
        # Pattern keys are "surface:stage:backend" with fnmatch wildcards;
        # the first matching pattern wins, in insertion order.
        self._limits = dict(limits or {})
        self._default = default_limit
        self._timeout = acquire_timeout_sec
        self._pools: dict[str, asyncio.Semaphore] = {}
        self._in_use: dict[str, int] = {}

    def limit_for(self, key: str) -> int:
        for pattern, limit in self._limits.items():
            if fnmatchcase(key, pattern):
                return int(limit)
        return self._default

    @asynccontextmanager
    async def slot(self, surface: str, stage: str, backend: str) -> AsyncIterator[None]:
        key = f"{surface}:{stage}:{backend}"
        pool = self._pools.get(key)
        if pool is None:
            pool = self._pools[key] = asyncio.Semaphore(self.limit_for(key))
        try:
            await asyncio.wait_for(pool.acquire(), timeout=self._timeout)
        except asyncio.TimeoutError:
            raise CapacityExceeded(f"no capacity for {key}") from None
        self._in_use[key] = self._in_use.get(key, 0) + 1
        try:
            yield
        finally:
            self._in_use[key] -= 1
            pool.release()

    def stats(self) -> dict[str, dict[str, int]]:
        return {
            key: {"in_use": self._in_use.get(key, 0), "limit": self.limit_for(key)}
            for key in self._pools
        }
