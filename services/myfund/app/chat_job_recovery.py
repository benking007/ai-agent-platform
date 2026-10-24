"""Chat job orphan recovery shared by startup, shutdown, sweeper, and polling."""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .db import _is_mysql_conn, get_conn

logger = logging.getLogger(__name__)

# Stable reason, separate from the sentence shown in the chat UI.
CHAT_JOB_RESTART_ERROR = "interrupted_by_restart"
CHAT_JOB_SHUTDOWN_ERROR = "执行被服务关闭中断"
CHAT_JOB_LOST_ERROR = "执行进程异常丢失"
CHAT_JOB_HEARTBEAT_INTERVAL_SECONDS = 30.0
CHAT_JOB_HEARTBEAT_TIMEOUT_SECONDS = 180.0
CHAT_JOB_SWEEP_INTERVAL_SECONDS = 300.0
CHAT_JOB_SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 20.0

_TERMINAL_STATUSES = frozenset({"done", "failed", "stopped"})
CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS = 200000
_SNAPSHOT_ANSWER_TRUNCATION_MARK = "\n…[truncated]"
_heartbeat_warning_emitted = False


def _row_dict(row) -> dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    keys = row.keys() if hasattr(row, "keys") else []
    return {str(key): row[key] for key in keys}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _status_path(job_id: str) -> Path:
    # Local import keeps app.jobs free to import heartbeat constants from here.
    from .jobs import job_paths

    return job_paths(job_id)[1]


def _read_status(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _backup_status(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = path.with_name(f"{path.name}.orphan-{stamp}.bak")
    shutil.copy2(path, backup)
    return backup


def _clip_snapshot_answer(value: Any) -> str | None:
    """Keep snapshot answer as a bounded string; non-text is ignored."""

    if not isinstance(value, str) or not value:
        return None
    if len(value) <= CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS:
        return value
    return value[:CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS] + _SNAPSHOT_ANSWER_TRUNCATION_MARK


def write_chat_job_terminal_status(
    job_id: str,
    status: str,
    *,
    error: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> tuple[str, str | None, bool]:
    """Write one terminal status unless the on-disk snapshot is already terminal.

    Returns ``(terminal_status, terminal_error, rewrote_file)``. Existing terminal
    snapshots are evidence of a completed path and are preserved verbatim.
    When writing a new terminal snapshot, any answer in ``extra`` or the running
    snapshot is copied into extra and truncated to
    ``CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS``.
    """

    terminal_status = str(status or "").strip().lower()
    if terminal_status not in _TERMINAL_STATUSES:
        raise ValueError(f"invalid chat job terminal status: {status!r}")
    terminal_error = None if terminal_status == "done" else (error or terminal_status)
    path = _status_path(job_id)
    existing = _read_status(path) if path.is_file() else None
    disk_status = str((existing or {}).get("status") or "").strip().lower()
    if disk_status in _TERMINAL_STATUSES:
        disk_error = (existing or {}).get("error")
        return (
            disk_status,
            str(disk_error)[:800] if isinstance(disk_error, str) else None,
            False,
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        _backup_status(path)
    now = _now_iso()
    payload = dict(existing or {})
    if extra:
        reserved = {"status", "exit_code", "log_path", "pid", "error", "updated_at"}
        payload.update(
            {key: value for key, value in extra.items() if key not in reserved}
        )
    clipped_answer = _clip_snapshot_answer(payload.get("answer"))
    if clipped_answer is not None:
        payload["answer"] = clipped_answer
    payload.update(
        {
            "status": terminal_status,
            "exit_code": 0 if terminal_status == "done" else -1,
            "log_path": str(path.parent / "log.txt"),
            "pid": None,
            "error": terminal_error,
            "updated_at": now,
        }
    )
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return terminal_status, terminal_error, True


def _set_db_terminal(
    conn,
    row: Mapping[str, Any] | None,
    *,
    job_id: str,
    status: str,
    error: str | None,
    fallback_session_id: int | None,
) -> None:
    if row is not None:
        conn.execute(
            "UPDATE chat_job SET status = ?, error = ?, completed_at = CURRENT_TIMESTAMP "
            "WHERE job_id = ? AND status = 'running'",
            (status, None if status == "done" else error, job_id),
        )

    if fallback_session_id is not None:
        conn.execute(
            "UPDATE chat_session SET status = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND status = 'running'",
            (status, int(fallback_session_id)),
        )
        return

    session_ref = str((row or {}).get("session_id") or "").strip()
    if session_ref:
        conn.execute(
            "UPDATE chat_session SET status = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE status = 'running' AND (session_uuid = ? OR job_id = ?)",
            (status, session_ref, job_id),
        )


def _orphan_session_pk(
    conn,
    row: Mapping[str, Any] | None,
    *,
    job_id: str,
    fallback_session_id: int | None,
) -> int | None:
    if fallback_session_id is not None:
        return int(fallback_session_id)
    session_ref = str((row or {}).get("session_id") or "").strip()
    if not session_ref:
        return None
    found = conn.execute(
        "SELECT id FROM chat_session WHERE session_uuid = ? OR job_id = ?",
        (session_ref, job_id),
    ).fetchone()
    if found is None:
        return None
    return int(found["id"])


def _snapshot_answer_usable_as_final(value: Any) -> str | None:
    """完整快照正文才可收口为终稿；截断或超上限的一律不可用。"""

    if not isinstance(value, str) or not value:
        return None
    if value.endswith(_SNAPSHOT_ANSWER_TRUNCATION_MARK):
        return None
    if len(value) > CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS:
        return None
    return value


def _orphan_billing_context(
    conn,
    row: Mapping[str, Any] | None,
    *,
    job_id: str,
    session_pk: int,
    disk: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Collect who/what to bill for an orphan answer that is about to be persisted.

    ``chat_job`` carries ``user_id``/``prompt``/``model`` per submission; legacy
    sessions without a ``chat_job`` row fall back to ``chat_session``. Looked up
    per orphan so the startup-wide scan never has to load every prompt.
    """

    row = dict(row or {})
    if row.get("user_id") is None or not row.get("prompt"):
        found = conn.execute(
            "SELECT user_id, prompt, model FROM chat_job WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if found is not None:
            row.update(
                {k: v for k, v in _row_dict(found).items() if row.get(k) is None}
            )
    user_id = row.get("user_id")
    prompt = row.get("prompt")
    if user_id is None or not prompt:
        found = conn.execute(
            "SELECT user_id, message FROM chat_session WHERE id = ?",
            (int(session_pk),),
        ).fetchone()
        if found is not None:
            session = _row_dict(found)
            if user_id is None:
                user_id = session.get("user_id")
            if not prompt:
                prompt = session.get("message")
    if user_id is None:
        return None
    disk = disk or {}
    model = row.get("model") or disk.get("model") or "flash"
    usage = disk.get("usage") if isinstance(disk.get("usage"), dict) else None
    if disk.get("partial"):
        # 与 job 协程同规则：降级摘要只按提供方上报的真实用量计费，不按字数估算。
        from .orchestration_core import normalize_usage

        usage = normalize_usage(usage)
        if not usage or (
            int(usage.get("input_tokens") or 0) <= 0
            and int(usage.get("output_tokens") or 0) <= 0
        ):
            return None
    return {
        "user_id": int(user_id),
        "prompt": str(prompt or ""),
        "model": str(model),
        "usage": usage,
    }


def _charge_orphan_answer(
    job_id: str, answer: str, billing: Mapping[str, Any] | None
) -> None:
    """Bill a recovered answer exactly like the job coroutine would have.

    ``charge_llm_result`` is idempotent on ``ref_id=job_id``: if the coroutine
    already charged before dying, this is a no-op; if it died first, the user
    who now reads the persisted answer pays for it once.
    """

    if not billing:
        return
    from .automation_runner import charge_llm_result
    from .points import release_run_reservation

    try:
        charge_llm_result(
            billing["user_id"],
            {
                "ok": True,
                "answer": answer,
                "usage": billing.get("usage"),
                "model": billing.get("model") or "flash",
            },
            str(billing.get("prompt") or ""),
            job_id,
            raise_on_insufficient=False,
            release_reserved_ref=job_id,
        )
    except Exception:
        logger.exception("orphan charge failed; keep answer job_id=%s", job_id)
    release_run_reservation(job_id)


def _orphan_snapshot_persist_target(
    conn,
    job_id: str,
    row: Mapping[str, Any] | None,
    fallback_session_id: int | None,
) -> tuple[str, int, str, list, dict[str, Any] | None] | None:
    """Return persist args when a running orphan snapshot already has a complete answer.

    Truncated snapshots (``…[truncated]`` or longer than
    ``CHAT_JOB_SNAPSHOT_ANSWER_MAX_CHARS``) are not treated as a successful
    final draft: skip persist, log error, leave the job on the failed/retry path.
    The trailing element is the billing context (or ``None`` when the owner is
    unknown) so the caller can charge the same answer it persists.
    """

    disk = _read_status(_status_path(job_id))
    raw_answer = (disk or {}).get("answer")
    answer = _snapshot_answer_usable_as_final(raw_answer)
    if not answer:
        if isinstance(raw_answer, str) and raw_answer:
            logger.error(
                "orphan snapshot answer incomplete; skip final persist "
                "job_id=%s chars=%s truncated=%s",
                job_id,
                len(raw_answer),
                raw_answer.endswith(_SNAPSHOT_ANSWER_TRUNCATION_MARK),
            )
        return None
    events = (disk or {}).get("events")
    events_list = events if isinstance(events, list) else []
    session_pk = _orphan_session_pk(
        conn,
        row,
        job_id=job_id,
        fallback_session_id=fallback_session_id,
    )
    if session_pk is None:
        return None
    try:
        billing = _orphan_billing_context(
            conn, row, job_id=job_id, session_pk=session_pk, disk=disk
        )
    except Exception:  # noqa: BLE001 - 计费上下文缺失不得阻断答案入库
        logger.exception("orphan billing context lookup failed job_id=%s", job_id)
        billing = None
    return (job_id, session_pk, answer, events_list, billing)


def finalize_orphan_chat_jobs(
    error: str,
    *,
    job_ids: list[str] | tuple[str, ...] | None = None,
    fallback_session_ids: Mapping[str, int] | None = None,
) -> list[str]:
    """Finalize or reconcile chat jobs in DB and ``status.json`` through one path.

    With no ``job_ids``, every DB ``running`` row is finalized (startup mode), and
    any DB-terminal row whose disk snapshot is still ``running`` is reconciled to
    the DB status. Existing disk terminal snapshots are never overwritten; a stale
    running DB/session is reconciled to that terminal state.
    ``fallback_session_ids`` supports legacy sessions that predate ``chat_job``.
    DB-still-running orphans with a complete snapshot answer are closed through
    ``finalize_chat_message`` after status writes commit; missing or truncated
    answers are left untouched and never invented or stored as a final draft.
    """

    requested = None if job_ids is None else {str(value) for value in job_ids}
    fallbacks = {
        str(key): int(value) for key, value in (fallback_session_ids or {}).items()
    }
    finalized: list[str] = []
    pending_messages: list[tuple[str, int, str, list, dict[str, Any] | None]] = []

    with get_conn() as conn:
        if requested is None:
            rows = conn.execute(
                "SELECT job_id, session_id, status, error FROM chat_job "
                "WHERE status IN ('running', 'done', 'failed', 'stopped')"
            ).fetchall()
        elif requested:
            placeholders = ",".join("?" for _ in requested)
            rows = conn.execute(
                "SELECT job_id, session_id, status, error FROM chat_job "
                f"WHERE job_id IN ({placeholders})",
                tuple(sorted(requested)),
            ).fetchall()
        else:
            rows = []

        candidates: dict[str, dict[str, Any]] = {}
        divergences: dict[str, dict[str, Any]] = {}
        known: set[str] = set()
        for raw in rows:
            row = _row_dict(raw)
            job_id = str(row.get("job_id") or "")
            if not job_id:
                continue
            known.add(job_id)
            db_status = str(row.get("status") or "").strip().lower()
            if db_status == "running":
                candidates[job_id] = row
            elif db_status in _TERMINAL_STATUSES:
                path = _status_path(job_id)
                disk = _read_status(path) if path.is_file() else None
                if str((disk or {}).get("status") or "").strip().lower() == "running":
                    divergences[job_id] = row

        # Old deployments could have only chat_session.job_id. Keep that zombie
        # path inside the same DB/filesystem finalizer.
        for job_id in requested or ():
            if job_id not in known and job_id in fallbacks:
                candidates[job_id] = {}

        for job_id, row in candidates.items():
            status, disk_error, _rewrote = write_chat_job_terminal_status(
                job_id,
                "failed",
                error=error,
            )
            terminal_error = disk_error or (None if status == "done" else error)
            _set_db_terminal(
                conn,
                row or None,
                job_id=job_id,
                status=status,
                error=terminal_error,
                fallback_session_id=fallbacks.get(job_id),
            )
            finalized.append(job_id)
            try:
                persist_target = _orphan_snapshot_persist_target(
                    conn,
                    job_id,
                    row or None,
                    fallbacks.get(job_id),
                )
                if persist_target is not None:
                    pending_messages.append(persist_target)
            except Exception:
                logger.exception(
                    "orphan assistant persist prepare failed job_id=%s", job_id
                )

        for job_id, row in divergences.items():
            status = str(row.get("status") or "").strip().lower()
            db_error = row.get("error")
            _status, _disk_error, rewrote = write_chat_job_terminal_status(
                job_id,
                status,
                error=str(db_error)[:800] if isinstance(db_error, str) else None,
            )
            if rewrote:
                finalized.append(job_id)

    if pending_messages:
        from .chat_persistence import finalize_chat_message

        for job_id, session_pk, content, events, billing in pending_messages:
            try:
                finalize_chat_message(
                    session_pk,
                    content,
                    events,
                    job_id=job_id,
                )
            except Exception:
                logger.exception("orphan assistant persist failed job_id=%s", job_id)
                continue
            # 答案已入库可读，计费与之同步。扣费失败不得覆盖答案、不得上抛成 5xx。
            _charge_orphan_answer(job_id, content, billing)

    return finalized


def refresh_chat_job_heartbeat(job_id: str) -> bool:
    """Refresh one running DB row; schema/DB failures do not kill the job."""

    global _heartbeat_warning_emitted
    try:
        with get_conn() as conn:
            timestamp = (
                "UTC_TIMESTAMP()" if _is_mysql_conn(conn) else "CURRENT_TIMESTAMP"
            )
            cur = conn.execute(
                f"UPDATE chat_job SET heartbeat_at = {timestamp} "
                "WHERE job_id = ? AND status = 'running'",
                (job_id,),
            )
            return int(getattr(cur, "rowcount", 0) or 0) > 0
    except Exception as exc:  # noqa: BLE001 - heartbeat is best-effort
        if not _heartbeat_warning_emitted:
            logger.warning("chat job heartbeat unavailable: %s", exc)
            _heartbeat_warning_emitted = True
        return False


def heartbeat_is_expired(
    heartbeat_at: Any,
    *,
    now: datetime | None = None,
    timeout_seconds: float = CHAT_JOB_HEARTBEAT_TIMEOUT_SECONDS,
) -> bool:
    """Return whether a DB heartbeat is absent/older than the orphan threshold."""

    if heartbeat_at is None or str(heartbeat_at).strip() == "":
        return True
    value = heartbeat_at
    if not isinstance(value, datetime):
        text = str(value).strip().replace("Z", "+00:00")
        try:
            value = datetime.fromisoformat(text)
        except ValueError:
            return True
    reference = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        # SQLite CURRENT_TIMESTAMP and MySQL UTC_TIMESTAMP() are stored as
        # timezone-less UTC values. Convert an aware reference to UTC before
        # dropping its timezone; merely stripping +08:00 would age the value by
        # eight hours and immediately misclassify a fresh heartbeat as stale.
        if reference.tzinfo is not None:
            reference = reference.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        reference = reference.astimezone(timezone.utc)
    return value < reference - timedelta(seconds=max(0.0, timeout_seconds))


def sweep_orphan_chat_jobs() -> list[str]:
    """Finalize stale running DB jobs that have no live in-process handle."""

    from .jobs import has_live_job

    with get_conn() as conn:
        if _is_mysql_conn(conn):
            rows = conn.execute(
                "SELECT job_id FROM chat_job WHERE status = 'running' AND "
                "(heartbeat_at IS NULL OR heartbeat_at < "
                "DATE_SUB(UTC_TIMESTAMP(), INTERVAL "
                f"{int(CHAT_JOB_HEARTBEAT_TIMEOUT_SECONDS)} SECOND))"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT job_id FROM chat_job WHERE status = 'running' AND "
                "(heartbeat_at IS NULL OR heartbeat_at < "
                f"datetime('now', '-{int(CHAT_JOB_HEARTBEAT_TIMEOUT_SECONDS)} seconds'))"
            ).fetchall()
    stale = [
        str(_row_dict(row).get("job_id") or "")
        for row in rows
        if str(_row_dict(row).get("job_id") or "")
    ]
    orphaned = [job_id for job_id in stale if not has_live_job(job_id)]
    if not orphaned:
        return []
    finalized = finalize_orphan_chat_jobs(
        CHAT_JOB_LOST_ERROR,
        job_ids=orphaned,
    )
    if finalized:
        logger.warning("swept orphaned chat jobs count=%s", len(finalized))
    return finalized
