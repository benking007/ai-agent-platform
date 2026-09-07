"""Append-only specialist audit events inside one automation run directory."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .chat_trace import _atomic_write, _bounded, _json_text, _safe_stem
from .time_semantics import format_utc_iso

logger = logging.getLogger(__name__)


class AutomationRunTraceWriter:
    """Write specialist spans/tool I/O without changing automation outcomes."""

    def __init__(
        self,
        *,
        run_root: str | Path,
        user_id: Any,
        task_id: Any,
        run_id: Any,
        trace_id: str,
    ) -> None:
        self.run_root = Path(run_root).expanduser().resolve()
        self.user_id = int(user_id)
        self.task_id = str(task_id)
        self.run_id = str(run_id)
        self.trace_id = str(trace_id)
        self.path = self.run_root / "events.jsonl"
        self._lock = threading.RLock()
        self._seq = 0
        self._tool_seq = 0
        self._failed = False
        self._started_recorded = False
        self._enabled = True

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def _warn_once(self, operation: str, exc: Exception) -> None:
        if self._failed or not self._enabled:
            return
        self._failed = True
        logger.warning(
            "automation trace persistence failed operation=%s run_id=%s trace_id=%s",
            operation,
            self.run_id,
            self.trace_id,
            exc_info=(type(exc), exc, exc.__traceback__),
        )

    def _append(
        self, event_type: str, payload: Mapping[str, Any] | None = None
    ) -> None:
        if self._failed or not self._enabled:
            return
        try:
            with self._lock:
                self._seq += 1
                record: dict[str, Any] = {
                    "schema_version": 1,
                    "trace_id": self.trace_id,
                    "run_id": self.run_id,
                    "task_id": self.task_id,
                    "user_id": self.user_id,
                    "seq": self._seq,
                    "event_type": str(event_type),
                    "created_at": format_utc_iso(),
                }
                if payload:
                    record.update(_bounded(payload))
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(record, ensure_ascii=False, default=str) + "\n"
                    )
                    handle.flush()
        except Exception as exc:  # noqa: BLE001 -- audit cannot break a run
            self._warn_once(event_type, exc)

    def record_start(self, identity: Mapping[str, Any], **extra: Any) -> None:
        if not self._enabled:
            return
        with self._lock:
            if self._started_recorded:
                return
            self._started_recorded = True
        payload = dict(identity)
        identity_trace = str(payload.pop("trace_id", "") or "")
        if identity_trace and identity_trace != self.trace_id:
            payload["span_trace_id"] = identity_trace
        payload.update(extra)
        self._append("run_started", payload)

    def record_event(self, event: Any) -> None:
        payload = (
            event.as_dict()
            if callable(getattr(event, "as_dict", None))
            else dict(event or {})
        )
        span_trace = str(payload.pop("trace_id", "") or self.trace_id)
        span_run_id = str(payload.pop("run_id", "") or "")
        self._append(
            "agent_event",
            {
                "span_trace_id": span_trace,
                "span_run_id": span_run_id or None,
                "kind": payload.pop("kind", "event"),
                **payload,
            },
        )

    def record_tool_call(
        self,
        *,
        name: str,
        arguments: Any,
        output: Any,
        duration_ms: float | None = None,
        status: str = "completed",
        agent_run: Mapping[str, Any] | None = None,
        round_no: int | None = None,
    ) -> None:
        if self._failed:
            return
        try:
            with self._lock:
                self._tool_seq += 1
                tool_seq = self._tool_seq
                prefix = f"{tool_seq:04d}_{_safe_stem(name)}"
                input_text = _json_text(arguments)
                output_text = (
                    str(output) if isinstance(output, str) else _json_text(output)
                )
                input_ref = f"tool_io/specialists/{prefix}_input.json"
                output_ref = f"tool_io/specialists/{prefix}_output.txt"
                _atomic_write(self.run_root / input_ref, input_text + "\n")
                _atomic_write(self.run_root / output_ref, output_text)
                agent = dict(agent_run or {})
                span_trace = str(agent.get("trace_id") or self.trace_id)
                self._append(
                    "tool_call",
                    {
                        "span_trace_id": span_trace,
                        "agent_run_id": agent.get("run_id"),
                        "role": agent.get("role"),
                        "tool": str(name),
                        "status": str(status),
                        "round": int(round_no) if round_no is not None else None,
                        "duration_ms": max(0, int(duration_ms or 0)),
                        "input": _bounded(input_text, text_limit=2000),
                        "output": _bounded(output_text, text_limit=4000),
                        "input_hash": hashlib.sha256(input_text.encode()).hexdigest(),
                        "output_hash": hashlib.sha256(output_text.encode()).hexdigest(),
                        "input_ref": input_ref,
                        "output_ref": output_ref,
                    },
                )
        except Exception as exc:  # noqa: BLE001 -- audit cannot break tools
            self._warn_once("tool_call", exc)
