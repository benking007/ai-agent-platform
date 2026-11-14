"""Run state machine plus a wall clock that stops while waiting for the user."""
from __future__ import annotations

import time

from invstbot_contracts import EventKind, RunStatus, can_transition

from .events import EventEmitter


class InvalidTransition(RuntimeError):
    pass


class RunLifecycle:
    def __init__(self, emitter: EventEmitter) -> None:
        self.emitter = emitter
        self.status = RunStatus.QUEUED
        self._started = time.monotonic()
        self._paused_total = 0.0
        self._paused_since: float | None = None

    def transition(self, target: RunStatus, *, reason: str | None = None) -> None:
        if target is self.status:
            return
        if not can_transition(self.status, target):
            raise InvalidTransition(f"{self.status.value} -> {target.value}")
        now = time.monotonic()
        if target in (RunStatus.WAITING_USER, RunStatus.PAUSED):
            self._paused_since = now
        elif self._paused_since is not None:
            self._paused_total += now - self._paused_since
            self._paused_since = None
        previous, self.status = self.status, target
        data = {"from": previous.value, "to": target.value}
        if reason:
            data["reason"] = reason
        self.emitter.emit(EventKind.STATUS_CHANGED, **data)

    @property
    def waiting(self) -> bool:
        return self._paused_since is not None

    def active_seconds(self) -> float:
        now = time.monotonic()
        paused = self._paused_total + (now - self._paused_since if self._paused_since else 0)
        return now - self._started - paused
