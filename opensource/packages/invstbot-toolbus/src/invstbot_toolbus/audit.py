"""Tool-call audit trail: who called which tool, when, with what outcome.

Records never hold argument values or results, only argument names.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class AuditRecord:
    run_id: str
    trace_id: str
    user_id: str | None
    surface: str
    tool: str
    access: str
    credential_scope: str | None
    decision: str
    ok: bool
    error_code: str | None
    duration_ms: int
    argument_names: tuple[str, ...] = ()
    ts_ms: int = field(default_factory=lambda: int(time.time() * 1000))


class AuditSink(Protocol):
    def record(self, entry: AuditRecord) -> None: ...


class MemoryAuditSink:
    def __init__(self, limit: int = 10_000) -> None:
        self.records: list[AuditRecord] = []
        self._limit = limit

    def record(self, entry: AuditRecord) -> None:
        self.records.append(entry)
        if len(self.records) > self._limit:
            del self.records[: len(self.records) - self._limit]


class NullAuditSink:
    def record(self, entry: AuditRecord) -> None:
        return None
