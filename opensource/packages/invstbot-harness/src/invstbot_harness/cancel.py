"""Cooperative cancellation that propagates from a run to its tools and children."""
from __future__ import annotations

import asyncio


class RunCancelled(Exception):
    def __init__(self, reason: str = "cancelled") -> None:
        self.reason = reason
        super().__init__(reason)


class CancelToken:
    def __init__(self, parent: CancelToken | None = None) -> None:
        self._event = asyncio.Event()
        self.reason: str | None = None
        self._children: list[CancelToken] = []
        if parent is not None:
            parent._children.append(self)
            if parent.cancelled:
                self.cancel(parent.reason or "parent cancelled")

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self, reason: str = "cancelled") -> None:
        if self._event.is_set():
            return
        self.reason = str(reason or "cancelled")[:200]
        self._event.set()
        for child in self._children:
            child.cancel(f"parent cancelled: {self.reason}")

    def child(self) -> CancelToken:
        return CancelToken(parent=self)

    async def wait(self) -> None:
        await self._event.wait()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise RunCancelled(self.reason or "cancelled")
