"""Persistence helpers for screening and harness bad cases."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone

from .db import get_conn

logger = logging.getLogger(__name__)

_SURFACES = frozenset({"chat", "automation"})
FAIL_CATEGORIES = frozenset(
    {"validation", "translation", "upstream", "semantic_mismatch"}
)
FAIL_CATEGORY_BY_CODE = {
    "intent_unknown": "validation",
    "field_unsupported": "validation",
    "value_out_of_range": "validation",
    "policy_blocked": "validation",
    "validation": "validation",
    "composite_untranslatable": "translation",
    "translation": "translation",
    "upstream_reject": "upstream",
    "upstream_unreachable": "upstream",
    "upstream_timeout": "upstream",
    "upstream_http_error": "upstream",
    "upstream_fault": "upstream",
    "upstream_unavailable": "upstream",
    "tool_exception": "upstream",
    "empty_result": "semantic_mismatch",
    "semantic_mismatch": "semantic_mismatch",
}
# 设施故障仍写入 badcase（不吞错），但不计入调用失败率。
# 不能新增 fail_category：schema CHECK 只允许四值，写入新类别会让 insert 静默失败。
INFRASTRUCTURE_FAIL_CODES = frozenset(
    {
        "upstream_timeout",
        "upstream_unreachable",
        "upstream_http_error",
        "upstream_fault",
        "upstream_unavailable",
    }
)
# 本地预检/护栏拦截同样写入 badcase，但不占调用失败率分母。
# fail_code / fail_category 都不能新增 CHECK 取值；本地拦截复用已有的
# policy_blocked（fail_category 仍是 validation），只靠这套 fail_code 分流。
LOCAL_GUARD_FAIL_CODES = frozenset(
    {
        "policy_blocked",
    }
)
_MAX_LIST_LIMIT = 500
_HARNESS_DEDUP_SECONDS = 60.0
_HARNESS_DEDUP_LOCK = threading.Lock()
_HARNESS_DEDUP_SEEN: dict[tuple[str, ...], float] = {}
_TELEMETRY_DISABLE_VALUES = frozenset({"1", "true", "yes", "on"})
_DEFAULT_RECORD_SOURCE = "prod"


def _telemetry_writes_disabled() -> bool:
    """Replay/harness can suppress business telemetry via env (default off in verifier)."""
    return (
        os.environ.get("MYFUND_BADCASE_DISABLE_WRITE", "").strip().lower()
        in _TELEMETRY_DISABLE_VALUES
    )


def normalize_record_source(raw: str | None = None) -> str:
    """Stable provenance tag. Never derived from owner."""
    value = str(
        raw if raw is not None else os.environ.get("MYFUND_BADCASE_SOURCE") or ""
    ).strip()[:32]
    return value or _DEFAULT_RECORD_SOURCE


def infer_fail_category(
    fail_code: str | None, explicit: str | None = None
) -> str:
    """Map a fail_code onto the closed-loop category, defaulting to upstream.

    设施 vs 调用错误不靠新增 fail_category（CHECK 约束），见 counts_as_call_failure。
    """

    wanted = str(explicit or "").strip().casefold()
    if wanted in FAIL_CATEGORIES:
        return wanted
    return FAIL_CATEGORY_BY_CODE.get(str(fail_code or "").strip(), "upstream")


def counts_as_call_failure(fail_code: str | None) -> bool:
    """True for caller/upstream contract errors; False for infra / local guards."""
    code = str(fail_code or "").strip()
    return code not in INFRASTRUCTURE_FAIL_CODES and code not in LOCAL_GUARD_FAIL_CODES


def _badcase_dedupe_key(
    *,
    trace_id: str,
    call_id: str | None,
    tool: str = "",
    fail_code: str = "",
) -> tuple[str, ...]:
    if call_id:
        return ("call", trace_id, call_id)
    return ("code", trace_id, tool, fail_code)


def _prune_badcase_dedupe(now: float | None = None) -> None:
    current = time.monotonic() if now is None else now
    stale_before = current - _HARNESS_DEDUP_SECONDS
    stale_keys = [
        key
        for key, recorded_at in _HARNESS_DEDUP_SEEN.items()
        if recorded_at <= stale_before
    ]
    for key in stale_keys:
        _HARNESS_DEDUP_SEEN.pop(key, None)


def _is_duplicate_badcase_event(key: tuple[str, ...]) -> bool:
    now = time.monotonic()
    with _HARNESS_DEDUP_LOCK:
        _prune_badcase_dedupe(now)
        return key in _HARNESS_DEDUP_SEEN


def _mark_badcase_event(key: tuple[str, ...]) -> None:
    now = time.monotonic()
    with _HARNESS_DEDUP_LOCK:
        _prune_badcase_dedupe(now)
        _HARNESS_DEDUP_SEEN[key] = now


def _row_get(row, key: str, default=None):
    keys = row.keys() if hasattr(row, "keys") else []
    if key not in keys:
        return default
    return row[key]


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
    fail_code = str(row["fail_code"] or "")
    raw_verified = _row_get(row, "verified", 0)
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
        "fail_code": fail_code,
        "fail_category": infer_fail_category(
            fail_code, _row_get(row, "fail_category")
        ),
        "counts_as_call_failure": counts_as_call_failure(fail_code),
        "reason": str(row["reason"] or ""),
        "parsed_contract": row["parsed_contract"],
        "upstream_response": row["upstream_response"],
        "reviewed": bool(row["reviewed"]),
        "review_note": row["review_note"],
        "call_id": _row_get(row, "call_id"),
        "owner": _row_get(row, "owner"),
        "record_source": str(
            _row_get(row, "record_source") or _DEFAULT_RECORD_SOURCE
        ),
        "fix_version": _row_get(row, "fix_version"),
        "regression_sample": _row_get(row, "regression_sample"),
        "verified": bool(raw_verified),
        "verified_status": "verified" if raw_verified else "pending",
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
    fail_category: str | None = None,
    call_id: str | None = None,
    owner: str | None = None,
    fix_version: str | None = None,
    regression_sample: str | None = None,
    verified: bool | None = None,
) -> int | None:
    """Insert a bad case, degrading silently when persistence is unavailable."""
    try:
        if _telemetry_writes_disabled():
            return None
        # record_source 是独立列，只读 MYFUND_BADCASE_SOURCE；owner 保持原语义。
        record_source = normalize_record_source()
        normalized_surface = str(surface or "").strip().lower()
        if normalized_surface not in _SURFACES:
            normalized_surface = "automation" if _optional_int(task_id) else "chat"
        normalized_tool = str(tool or "").strip()[:64]
        normalized_trace = str(trace_id or "").strip()[:64]
        normalized_fail_code = str(fail_code or "").strip()[:48]
        normalized_call_id = str(call_id or "").strip()[:64] or None
        call_key = (
            _badcase_dedupe_key(
                trace_id=normalized_trace,
                call_id=normalized_call_id,
            )
            if normalized_trace and normalized_call_id
            else None
        )
        if call_key is not None and _is_duplicate_badcase_event(call_key):
            return None
        with get_conn() as conn:
            cursor = conn.execute(
                "INSERT INTO screen_badcase "
                "(tool, user_id, surface, trace_id, task_id, raw_query, stage, "
                "fail_code, reason, parsed_contract, upstream_response, "
                "fail_category, call_id, owner, record_source, fix_version, "
                "regression_sample, verified) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    normalized_tool or None,
                    _optional_int(user_id),
                    normalized_surface,
                    normalized_trace or None,
                    _optional_int(task_id),
                    str(raw_query),
                    str(stage or "").strip()[:32],
                    normalized_fail_code,
                    str(reason or "").strip()[:512],
                    _payload_text(parsed_contract),
                    _payload_text(upstream_response),
                    infer_fail_category(normalized_fail_code, fail_category),
                    normalized_call_id,
                    str(owner or "").strip()[:64] or None,
                    record_source,
                    str(fix_version or "").strip()[:128] or None,
                    str(regression_sample or "").strip()[:2048] or None,
                    int(bool(verified)),
                ),
            )
            inserted = int(cursor.lastrowid)
        if call_key is not None:
            _mark_badcase_event(call_key)
        return inserted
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
    call_id: str | None = None,
    fail_category: str | None = None,
) -> int | None:
    """Best-effort harness telemetry with a 60-second trace/tool/code dedupe."""
    try:
        normalized_tool = str(tool or "").strip()[:64]
        normalized_trace = str(trace_id or "").strip()[:64]
        normalized_fail_code = str(fail_code or "").strip()[:48]
        normalized_call_id = str(call_id or "").strip()[:64] or None
        if normalized_call_id is None and isinstance(tool_input, dict):
            normalized_call_id = str(tool_input.get("call_id") or "").strip()[:64] or None
        code_key = None
        if normalized_trace and not normalized_call_id:
            code_key = _badcase_dedupe_key(
                trace_id=normalized_trace,
                call_id=None,
                tool=normalized_tool,
                fail_code=normalized_fail_code,
            )
            if _is_duplicate_badcase_event(code_key):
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
            fail_category=infer_fail_category(normalized_fail_code, fail_category),
            call_id=normalized_call_id,
        )
        if badcase_id is not None and code_key is not None:
            _mark_badcase_event(code_key)
        return badcase_id
    except Exception:  # telemetry must never break the agent path
        logger.warning("harness badcase recording failed", exc_info=True)
        return None


def list_screen_badcases(
    *,
    reviewed: bool | None = None,
    fail_code: str | None = None,
    fail_category: str | None = None,
    tool: str | None = None,
    verified: bool | None = None,
    record_source: str | None = None,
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
    if verified is not None:
        where.append("verified = ?")
        params.append(int(verified))
    normalized_fail_code = str(fail_code or "").strip()
    if normalized_fail_code:
        where.append("fail_code = ?")
        params.append(normalized_fail_code)
    normalized_category = infer_fail_category(None, fail_category)
    if str(fail_category or "").strip():
        where.append("fail_category = ?")
        params.append(normalized_category)
    normalized_tool = str(tool or "").strip()
    if normalized_tool:
        where.append("tool = ?")
        params.append(normalized_tool)
    normalized_source = str(record_source or "").strip()[:32]
    if normalized_source:
        where.append("record_source = ?")
        params.append(normalized_source)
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


def mark_verified(
    badcase_id: int,
    *,
    note: str | None = None,
    owner: str | None = None,
    fix_version: str | None = None,
    regression_sample: str | None = None,
    verified: bool = True,
) -> dict | None:
    """Mark a bad case verified (or reset to pending) and attach closure fields."""
    assignments = ["verified = ?"]
    params: list[object] = [int(bool(verified))]
    if note is not None:
        assignments.append("review_note = ?")
        params.append(str(note).strip()[:1024] or None)
    if owner is not None:
        assignments.append("owner = ?")
        params.append(str(owner).strip()[:64] or None)
    if fix_version is not None:
        assignments.append("fix_version = ?")
        params.append(str(fix_version).strip()[:128] or None)
    if regression_sample is not None:
        assignments.append("regression_sample = ?")
        params.append(str(regression_sample).strip()[:2048] or None)
    params.append(int(badcase_id))
    with get_conn() as conn:
        conn.execute(
            f"UPDATE screen_badcase SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
        row = conn.execute(
            "SELECT * FROM screen_badcase WHERE id = ?", (int(badcase_id),)
        ).fetchone()
    return _row_dict(row) if row is not None else None
