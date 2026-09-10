"""Persistence helpers for screening and harness bad cases."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone

from .db import get_conn

logger = logging.getLogger(__name__)

_SURFACES = frozenset({"chat", "automation"})
_MAX_LIST_LIMIT = 500
_HARNESS_DEDUP_SECONDS = 60.0
_HARNESS_DEDUP_LOCK = threading.Lock()
_HARNESS_DEDUP_SEEN: dict[tuple[str, str, str], float] = {}


def _payload_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    parsed = int(value)
    return parsed if parsed > 0 else None


def _normalize_datetime(value: datetime | str | None) -> datetime | str | None:
    if not isinstance(value, datetime):
        return value
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%d %H:%M:%S.%f")


def _row_dict(row) -> dict:
    return {
        "id": int(row["id"]),
        "created_at": str(row["created_at"] or ""),
        "tool": None if row["tool"] is None else str(row["tool"]),
        "user_id": None if row["user_id"] is None else int(row["user_id"]),
        "surface": str(row["surface"] or ""),
        "trace_id": str(row["trace_id"] or ""),
        "task_id": None if row["task_id"] is None else int(row["task_id"]),
        "raw_query": str(row["raw_query"] or ""),
        "stage": str(row["stage"] or ""),
        "fail_code": str(row["fail_code"] or ""),
        "reason": str(row["reason"] or ""),
        "parsed_contract": row["parsed_contract"],
        "upstream_response": row["upstream_response"],
        "reviewed": bool(row["reviewed"]),
        "review_note": row["review_note"],
    }


def insert_screen_badcase(
    *,
    user_id: int | str | None,
    surface: str,
    trace_id: str | None,
    task_id: int | str | None,
    raw_query: str,
    stage: str,
    fail_code: str,
    reason: str,
    parsed_contract: object = None,
    upstream_response: object = None,
    tool: str | None = None,
) -> int | None:
    """Insert a bad case, degrading silently when persistence is unavailable."""
    try:
        normalized_surface = str(surface or "").strip().lower()
        if normalized_surface not in _SURFACES:
            normalized_surface = "automation" if _optional_int(task_id) else "chat"
        with get_conn() as conn:
            cursor = conn.execute(
                "INSERT INTO screen_badcase "
                "(tool, user_id, surface, trace_id, task_id, raw_query, stage, "
                "fail_code, reason, parsed_contract, upstream_response) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(tool or "").strip()[:64] or None,
                    _optional_int(user_id),
                    normalized_surface,
                    str(trace_id or "").strip()[:64] or None,
                    _optional_int(task_id),
                    str(raw_query),
                    str(stage or "").strip()[:32],
                    str(fail_code or "").strip()[:48],
                    str(reason or "").strip()[:512],
                    _payload_text(parsed_contract),
                    _payload_text(upstream_response),
                ),
            )
            return int(cursor.lastrowid)
    except Exception:  # telemetry must never break the agent path
        logger.warning("screen badcase persistence failed", exc_info=True)
        return None


def record_harness_badcase(
    tool: str,
    stage: str,
    fail_code: str,
    reason: str,
    *,
    surface: str | None = None,
    trace_id: str | None = None,
    task_id: int | str | None = None,
    user_id: int | str | None = None,
    tool_input: object = None,
    upstream_response: object = None,
) -> int | None:
    """Best-effort harness telemetry with a 60-second trace/tool/code dedupe."""
    try:
        normalized_tool = str(tool or "").strip()[:64]
        normalized_trace = str(trace_id or "").strip()[:64]
        normalized_fail_code = str(fail_code or "").strip()[:48]
        dedupe_key = (normalized_trace, normalized_tool, normalized_fail_code)
        now = time.monotonic()
        with _HARNESS_DEDUP_LOCK:
            stale_before = now - _HARNESS_DEDUP_SECONDS
            stale_keys = [
                key for key, recorded_at in _HARNESS_DEDUP_SEEN.items()
                if recorded_at <= stale_before
            ]
            for key in stale_keys:
                _HARNESS_DEDUP_SEEN.pop(key, None)
            if dedupe_key in _HARNESS_DEDUP_SEEN:
                return None

            tool_input_text = _payload_text(tool_input) or ""
            badcase_id = insert_screen_badcase(
                tool=normalized_tool or None,
                user_id=user_id,
                surface=str(surface or ""),
                trace_id=normalized_trace or None,
                task_id=task_id,
                raw_query=tool_input_text,
                stage=stage,
                fail_code=normalized_fail_code,
                reason=reason,
                parsed_contract=tool_input,
                upstream_response=upstream_response,
            )
            if badcase_id is not None:
                _HARNESS_DEDUP_SEEN[dedupe_key] = now
            return badcase_id
    except Exception:  # telemetry must never break the agent path
        logger.warning("harness badcase recording failed", exc_info=True)
        return None


def list_screen_badcases(
    *,
    reviewed: bool | None = None,
    fail_code: str | None = None,
    tool: str | None = None,
    from_dt: datetime | str | None = None,
    to_dt: datetime | str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """List bad cases with stable newest-first pagination."""
    where: list[str] = []
    params: list[object] = []
    if reviewed is not None:
        where.append("reviewed = ?")
        params.append(int(reviewed))
    normalized_fail_code = str(fail_code or "").strip()
    if normalized_fail_code:
        where.append("fail_code = ?")
        params.append(normalized_fail_code)
    normalized_tool = str(tool or "").strip()
    if normalized_tool:
        where.append("tool = ?")
        params.append(normalized_tool)
    if from_dt is not None:
        where.append("created_at >= ?")
        params.append(_normalize_datetime(from_dt))
    if to_dt is not None:
        where.append("created_at <= ?")
        params.append(_normalize_datetime(to_dt))

    clause = f" WHERE {' AND '.join(where)}" if where else ""
    safe_limit = max(1, min(int(limit), _MAX_LIST_LIMIT))
    safe_offset = max(0, int(offset))
    with get_conn() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS total FROM screen_badcase{clause}", params
        ).fetchone()
        rows = conn.execute(
            "SELECT * FROM screen_badcase"
            f"{clause} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return {
        "items": [_row_dict(row) for row in rows],
        "total": int(total_row["total"] or 0),
    }


def mark_reviewed(badcase_id: int, note: str | None = None) -> dict | None:
    """Idempotently mark one bad case reviewed and return its current record."""
    normalized_note = None if note is None else str(note).strip()[:1024]
    with get_conn() as conn:
        conn.execute(
            "UPDATE screen_badcase SET reviewed = 1, review_note = ? WHERE id = ?",
            (normalized_note, int(badcase_id)),
        )
        row = conn.execute(
            "SELECT * FROM screen_badcase WHERE id = ?", (int(badcase_id),)
        ).fetchone()
    return _row_dict(row) if row is not None else None
