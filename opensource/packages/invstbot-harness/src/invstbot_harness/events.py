"""Per-run event emitter: gap-free ``seq``, identity correlation, fan-out."""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from invstbot_contracts import EventKind, RunEvent, RunIdentity

logger = logging.getLogger(__name__)

EventSink = Callable[[RunEvent], None]


class EventEmitter:
    def __init__(self, identity: RunIdentity, sinks: Iterable[EventSink] = ()) -> None:
        self.identity = identity
        self.sinks: list[EventSink] = list(sinks)
        self.events: list[RunEvent] = []
        self._seq = 0

    def emit(self, kind: EventKind | str, **data: Any) -> RunEvent:
        self._seq += 1
        event = RunEvent(
            kind=EventKind(kind),
            run_id=self.identity.run_id,
            trace_id=self.identity.trace_id,
            seq=self._seq,
            parent_run_id=self.identity.parent_run_id,
            data=data,
        )
        self.events.append(event)
        for sink in self.sinks:
            try:
                sink(event)
            except Exception:  # noqa: BLE001 - a broken sink must not kill the run
                logger.exception("event sink failed for %s", self.identity.run_id)
        return event

    def since(self, seq: int) -> list[RunEvent]:
        return [event for event in self.events if event.seq > seq]
