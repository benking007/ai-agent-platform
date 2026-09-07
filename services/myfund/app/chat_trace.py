"""Best-effort JSONL audit traces for orchestrated chat runs."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import config
from .time_semantics import format_utc_iso

logger = logging.getLogger(__name__)

TRACE_SCHEMA_VERSION = 1
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]{1,160}$")
_SAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_SECRET_KEY_RE = re.compile(
    r"(?:api[_-]?key|authorization|cookie|password|secret|token)$", re.IGNORECASE
)
_TEXT_PREVIEW_CHARS = 4000
_INPUT_PREVIEW_CHARS = 2000


class ChatResumeError(ValueError):
    """The referenced trace cannot be resumed safely."""


def _safe_token(name: str, value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if not text or text in {".", ".."} or not _SAFE_TOKEN_RE.fullmatch(text):
        raise ValueError(f"非法 {name}")
    return text


def _safe_stem(value: Any) -> str:
    stem = _SAFE_STEM_RE.sub("_", str(value or "tool")).strip("._")
    return (stem or "tool")[:80]


def _trace_root() -> Path:
    return Path(config.ARTIFACTS_ROOT).expanduser().resolve()


def chat_trace_run_path(user_id: Any, job_id: Any) -> Path:
    user = _safe_token("user_id", user_id)
    job = _safe_token("job_id", job_id)
    root = _trace_root()
    result = (root / user / "chat" / job).resolve()
    try:
        result.relative_to(root)
    except ValueError as exc:
        raise ValueError("chat trace 路径越界") from exc
    return result


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            text_key = str(key)
            is_token_usage = text_key == "token" and isinstance(item, Mapping)
            result[text_key] = (
                "[REDACTED]"
                if _SECRET_KEY_RE.search(text_key) and not is_token_usage
                else _redact(item)
            )
        return result
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_redact(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _bounded(value: Any, *, text_limit: int = _TEXT_PREVIEW_CHARS) -> Any:
    value = _redact(value)
    if isinstance(value, str):
        return (
            value if len(value) <= text_limit else value[:text_limit] + "…[truncated]"
        )
    if isinstance(value, list):
        result = [_bounded(item, text_limit=text_limit) for item in value[:64]]
        if len(value) > 64:
            result.append(f"…[{len(value) - 64} items truncated]")
        return result
    if isinstance(value, Mapping):
        pairs = list(value.items())
        result = {
            str(key): _bounded(item, text_limit=text_limit) for key, item in pairs[:64]
        }
        if len(pairs) > 64:
            result["_truncated_fields"] = len(pairs) - 64
        return result
    return value


def _json_text(value: Any) -> str:
    return json.dumps(
        _redact(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".trace-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class ChatTraceWriter:
    """Append-only trace writer; every filesystem error degrades to one warning."""

    def __init__(
        self,
        *,
        user_id: int | None,
        job_id: str,
        trace_id: str,
        session_id: str | None = None,
        enabled: bool = True,
    ) -> None:
        self.user_id = int(user_id) if user_id is not None else 0
        self.job_id = _safe_token("job_id", job_id)
        self.trace_id = _safe_token("trace_id", trace_id)
        self.session_id = str(session_id or "").removeprefix("myfund-") or None
        self.run_root = chat_trace_run_path(self.user_id, self.job_id)
        self.path = self.run_root / "trace.jsonl"
        self._lock = threading.RLock()
        self._seq = 0
        self._tool_seq = 0
        self._failed = False
        self._started_recorded = False
        self._terminal_recorded = False
        self._enabled = bool(enabled)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    def _warn_once(self, operation: str, exc: Exception) -> None:
        if self._failed or not self._enabled:
            return
        self._failed = True
        logger.warning(
            "chat trace persistence failed operation=%s job_id=%s trace_id=%s",
            operation,
            self.job_id,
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
                    "schema_version": TRACE_SCHEMA_VERSION,
                    "trace_id": self.trace_id,
                    "job_id": self.job_id,
                    "user_id": self.user_id,
                    "session_id": self.session_id,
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
        except Exception as exc:  # noqa: BLE001 - audit cannot block chat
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
        self._append(
            "agent_event",
            {
                "span_trace_id": span_trace,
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
                    str(_redact(output))
                    if isinstance(output, str)
                    else _json_text(output)
                )
                input_ref = f"tool_io/{prefix}_input.json"
                output_ref = f"tool_io/{prefix}_output.txt"
                _atomic_write(self.run_root / input_ref, input_text + "\n")
                _atomic_write(self.run_root / output_ref, output_text)
                agent = dict(agent_run or {})
                span_trace = str(agent.get("trace_id") or self.trace_id)
                self._append(
                    "tool_call",
                    {
                        "span_trace_id": span_trace,
                        "run_id": agent.get("run_id"),
                        "role": agent.get("role"),
                        "tool": str(name),
                        "status": str(status),
                        "round": int(round_no) if round_no is not None else None,
                        "duration_ms": max(0, int(duration_ms or 0)),
                        "input": (
                            input_text
                            if len(input_text) <= _INPUT_PREVIEW_CHARS
                            else input_text[:_INPUT_PREVIEW_CHARS] + "…[truncated]"
                        ),
                        "output": (
                            output_text
                            if len(output_text) <= _TEXT_PREVIEW_CHARS
                            else output_text[:_TEXT_PREVIEW_CHARS] + "…[truncated]"
                        ),
                        "input_hash": hashlib.sha256(input_text.encode()).hexdigest(),
                        "output_hash": hashlib.sha256(output_text.encode()).hexdigest(),
                        "input_ref": input_ref,
                        "output_ref": output_ref,
                    },
                )
        except Exception as exc:  # noqa: BLE001 - audit cannot block tools
            self._warn_once("tool_call", exc)

    def record_terminal(
        self,
        *,
        status: str,
        duration_ms: float,
        usage: Mapping[str, Any] | None = None,
        answer: str = "",
        error: str | None = None,
        finish_reason: str | None = None,
        tool_calls: list[str] | None = None,
    ) -> None:
        with self._lock:
            if self._terminal_recorded:
                return
            self._terminal_recorded = True
        self._append(
            "run_terminal",
            {
                "status": str(status),
                "duration_ms": max(0, int(duration_ms)),
                "token": dict(usage or {}),
                "answer": str(answer or ""),
                "error": str(error or "") or None,
                "finish_reason": str(finish_reason or "") or None,
                "tool_calls": list(tool_calls or []),
            },
        )


def _trace_paths(trace_ref: str) -> list[Path]:
    ref = _safe_token("trace_ref", trace_ref)
    root = _trace_root()
    if not root.is_dir():
        return []
    direct = sorted(root.glob(f"*/chat/{ref}/trace.jsonl"))
    remaining = sorted(root.glob("*/chat/*/trace.jsonl"))
    seen = {path.resolve() for path in direct}
    return direct + [path for path in remaining if path.resolve() not in seen]


def _record_matches_ref(record: Mapping[str, Any], trace_ref: str, path: Path) -> bool:
    if path.parent.name == trace_ref:
        return True
    return trace_ref in {
        str(record.get("trace_id") or ""),
        str(record.get("span_trace_id") or ""),
        str(record.get("job_id") or ""),
        str(record.get("run_id") or ""),
        str(record.get("parent_run_id") or ""),
    }


def _find_trace_path(trace_ref: str) -> Path | None:
    for path in _trace_paths(trace_ref):
        try:
            with path.open("r", encoding="utf-8") as handle:
                for raw in handle:
                    try:
                        record = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(record, Mapping) and _record_matches_ref(
                        record, trace_ref, path
                    ):
                        return path
        except OSError:
            continue
    return None


def load_chat_trace(
    trace_ref: str,
    *,
    offset: int = 0,
    limit: int = 2000,
) -> dict[str, Any] | None:
    path = _find_trace_path(trace_ref)
    if path is None:
        return None
    records: list[dict[str, Any]] = []
    total = 0
    try:
        with path.open("r", encoding="utf-8") as handle:
            for raw in handle:
                try:
                    record = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(record, dict):
                    continue
                if total >= offset and len(records) < limit:
                    records.append(record)
                total += 1
    except OSError:
        return None
    first = records[0] if records else {}
    relative = path.relative_to(_trace_root())
    return {
        "trace_id": first.get("trace_id") or trace_ref,
        "job_id": first.get("job_id") or path.parent.name,
        "user_id": first.get("user_id") or relative.parts[0],
        "trace_file": str(relative),
        "offset": int(offset),
        "limit": int(limit),
        "total": total,
        "has_more": offset + len(records) < total,
        "events": records,
    }


def resolve_chat_trace_file(trace_ref: str, relative_path: str) -> Path | None:
    trace_path = _find_trace_path(trace_ref)
    if trace_path is None:
        return None
    raw = Path(str(relative_path or ""))
    if raw.is_absolute() or ".." in raw.parts or not raw.parts:
        raise ValueError("非法 trace 相对路径")
    run_root = trace_path.parent.resolve()
    target = (run_root / raw).resolve()
    try:
        target.relative_to(run_root)
    except ValueError as exc:
        raise ValueError("trace 文件路径越界") from exc
    return target if target.is_file() else None


def _read_trace_ref_file(trace_ref: str, relative_path: Any) -> str:
    try:
        path = resolve_chat_trace_file(trace_ref, str(relative_path or ""))
    except ValueError as exc:
        raise ChatResumeError("trace 工具输入/输出路径非法，无法安全 resume") from exc
    if path is None:
        raise ChatResumeError("trace 工具输入/输出文件缺失，无法安全 resume")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ChatResumeError("trace 工具输入/输出文件不可读，无法安全 resume") from exc


def load_chat_resume_state(
    trace_ref: str,
    *,
    user_id: int,
) -> dict[str, Any]:
    """Load hash-verified, completed read-only Observations from one chat trace."""

    trace = load_chat_trace(trace_ref, limit=10_000)
    try:
        owner_matches = trace is not None and int(trace.get("user_id") or -1) == int(
            user_id
        )
    except (TypeError, ValueError, OverflowError):
        owner_matches = False
    if not owner_matches:
        raise ChatResumeError("原始 chat trace 不存在")
    assert trace is not None
    if trace.get("has_more"):
        raise ChatResumeError("原始 chat trace 超过安全扫描上限，禁止 resume")

    # Import lazily to keep trace persistence independent from the tool registry.
    from .agent_tools import TOOL_REGISTRY

    observations: list[dict[str, Any]] = []
    completed_rounds: set[int] = set()
    for record in trace.get("events") or []:
        if not isinstance(record, Mapping) or record.get("event_type") != "tool_call":
            continue
        name = str(record.get("tool") or "").strip()
        spec = TOOL_REGISTRY.get(name)
        if spec is None or str(spec.access) != "read":
            raise ChatResumeError(
                f"原运行包含非只读或未知工具 {name or '(empty)'}，禁止 resume"
            )
        if str(record.get("status") or "") not in {"completed", "reused"}:
            continue
        input_text = _read_trace_ref_file(trace_ref, record.get("input_ref")).rstrip(
            "\n"
        )
        output_text = _read_trace_ref_file(trace_ref, record.get("output_ref"))
        if hashlib.sha256(input_text.encode()).hexdigest() != str(
            record.get("input_hash") or ""
        ):
            raise ChatResumeError("trace 工具输入完整性校验失败")
        if hashlib.sha256(output_text.encode()).hexdigest() != str(
            record.get("output_hash") or ""
        ):
            raise ChatResumeError("trace 工具输出完整性校验失败")
        try:
            arguments = json.loads(input_text)
        except (TypeError, ValueError) as exc:
            raise ChatResumeError("trace 工具输入不是合法 JSON") from exc
        if not isinstance(arguments, dict):
            raise ChatResumeError("trace 工具输入必须是对象")
        round_value = record.get("round")
        if isinstance(round_value, int) and round_value > 0:
            completed_rounds.add(round_value)
        observations.append(
            {
                "tool": name,
                "arguments": arguments,
                "output": output_text,
                "input_hash": str(record.get("input_hash") or ""),
                "output_hash": str(record.get("output_hash") or ""),
                "source_span_trace_id": str(record.get("span_trace_id") or ""),
                "source_seq": int(record.get("seq") or 0),
                "round": round_value if isinstance(round_value, int) else None,
            }
        )

    terminal = next(
        (
            dict(item)
            for item in reversed(trace.get("events") or [])
            if isinstance(item, Mapping) and item.get("event_type") == "run_terminal"
        ),
        None,
    )
    return {
        "schema_version": 1,
        "source_job_id": str(trace.get("job_id") or ""),
        "source_trace_id": str(trace.get("trace_id") or trace_ref),
        "completed_tool_calls": observations,
        "completed_rounds": (
            max(completed_rounds) if completed_rounds else len(observations)
        ),
        "terminal": terminal,
    }
