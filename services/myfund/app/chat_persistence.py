# -*- coding: utf-8 -*-
"""Chat artifact lookup and terminal assistant-message persistence."""

from __future__ import annotations

import importlib
import json
import logging
import os
import sys
import threading
from typing import Any, Optional

from .db import get_conn as _default_get_conn
from .facade_compat import resolve_facade_dependency
from .session_store import _coerce_session_id, _session_lock
from .session_store import default_store as _default_store

logger = logging.getLogger(__name__)

_ORIGINAL_NOT_GIVEN = object()
# 与 recovery 的截断标记对齐；不反向 import，避免环依赖。
_DRAFT_TRUNCATION_MARK = "\n…[truncated]"
_FINALIZE_LOCKS_GUARD = threading.Lock()
_FINALIZE_LOCKS: dict[str, threading.Lock] = {}
_FINALIZE_LOCKS_MAX = 256


def _resolve_chat_dependency(
    name: str,
    current=None,
    original=_ORIGINAL_NOT_GIVEN,
):
    """Prefer the compatibility facade so existing ``app.chat`` patches work."""
    facade_name = f"{__package__}.chat"
    if original is not _ORIGINAL_NOT_GIVEN:
        return resolve_facade_dependency(facade_name, name, current, original)
    facade = sys.modules.get(facade_name)
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    if current is not None:
        return current
    return getattr(importlib.import_module(facade_name), name)


def _artifact_from_events(events) -> Optional[dict]:
    """从消息/状态事件中取规范化的分析产物元数据。"""
    for event in reversed(events or []):
        if not isinstance(event, dict) or event.get("kind") != "artifact":
            continue
        md_rel = str(event.get("md_rel") or "").strip()
        html_rel = str(event.get("html_rel") or "").strip()
        if not md_rel or not html_rel:
            continue
        return {
            "title": str(event.get("title") or "分析报告").strip() or "分析报告",
            "md_rel": md_rel,
            "html_rel": html_rel,
        }
    return None


_ORIGINAL_ARTIFACT_FROM_EVENTS = _artifact_from_events


def _session_artifact_event(session_id: int) -> Optional[dict]:
    """从已落库的助理消息中取已有产物，避免轮询重复生成。"""
    get_conn = _resolve_chat_dependency("get_conn", _default_get_conn)
    assistant_event_rows = _resolve_chat_dependency("_assistant_event_rows")
    artifact_from_events = _resolve_chat_dependency(
        "_artifact_from_events",
        _artifact_from_events,
        _ORIGINAL_ARTIFACT_FROM_EVENTS,
    )
    try:
        with get_conn() as conn:
            rows = assistant_event_rows(conn, session_id)
    except Exception:
        return None
    for _mid, evs in rows:
        artifact = artifact_from_events(evs)
        if artifact:
            return artifact
    return None


def _job_artifact_event(job_id: str, session_id: int) -> dict | None:
    """只复用当前 job 的 JSONL 助理产物；无 job 关联的旧消息不参与判重。"""
    get_conn = _resolve_chat_dependency("get_conn", _default_get_conn)
    lookup_session_uuid = _resolve_chat_dependency("_lookup_session_uuid")
    session_store_messages = _resolve_chat_dependency("_session_store_messages")
    parse_stored_events = _resolve_chat_dependency("_parse_stored_events")
    artifact_from_events = _resolve_chat_dependency(
        "_artifact_from_events",
        _artifact_from_events,
        _ORIGINAL_ARTIFACT_FROM_EVENTS,
    )
    if not job_id:
        return None
    try:
        with get_conn() as conn:
            sid = lookup_session_uuid(conn, session_id)
        # 不截断历史：用户仍可能轮询超过最近 500 条消息的旧 job。
        stored = session_store_messages(sid, limit=0, include_events=True)
    except Exception:  # noqa: BLE001 - 产物读取失败不影响 chat 的完成状态。
        return None
    for message in reversed(stored or []):
        if message.get("role") != "assistant" or message.get("job_id") != job_id:
            continue
        artifact = artifact_from_events(parse_stored_events(message.get("events")))
        if artifact:
            return artifact
    return None


def _append_artifact_if_missing(events_list: list, artifact: dict) -> Optional[list]:
    """已有产物则 None；否则返回追加 artifact 后的新列表。"""
    artifact_from_events = _resolve_chat_dependency(
        "_artifact_from_events",
        _artifact_from_events,
        _ORIGINAL_ARTIFACT_FROM_EVENTS,
    )
    if artifact_from_events(events_list) is not None:
        return None
    updated = list(events_list)
    updated.append({"kind": "artifact", **artifact})
    return updated


_ORIGINAL_APPEND_ARTIFACT_IF_MISSING = _append_artifact_if_missing


def _draft_rank(content: str) -> int:
    """助理正文强度：0 空稿，1 截断残稿，2 完整稿。"""
    text = content or ""
    if not text.strip():
        return 0
    if text.endswith((_DRAFT_TRUNCATION_MARK, "…[truncated]")):
        return 1
    return 2


def _should_upgrade_assistant_content(stored: str, incoming: str) -> bool:
    """后续终态可否覆盖已落库正文。单调：只升不降，同文不重写。

    判据（同时满足才覆盖）：
    1. incoming 与 stored 不完全相同（同文幂等，不写）。
    2. incoming 必须是完整稿（rank=2）。空稿、截断稿（…[truncated]）不能当升级目标。
    3. stored 更弱（空/空白或截断，rank<2）→ 允许空→非空、截断→完整。
    4. 两边都是完整稿时，仅当 stored 是 incoming 的严格前缀（流式残稿被补全）。
    5. 两篇互不为前缀的完整稿：先到者获胜，拒绝「被忽略的第二稿」这类平行稿。
    """
    stored_text = stored or ""
    incoming_text = incoming or ""
    if incoming_text == stored_text:
        return False
    if _draft_rank(incoming_text) < 2:
        return False
    if _draft_rank(stored_text) < 2:
        return True
    return bool(stored_text) and incoming_text.startswith(stored_text)


def _finalize_lock_key(session_id: int, job_id: str | None) -> str:
    if job_id:
        return f"job:{job_id}"
    return f"session:{session_id}"


def _finalize_lock(key: str) -> threading.Lock:
    """job_id（或无 job 时 session）粒度锁，把查重和写入放进同一临界区。"""
    with _FINALIZE_LOCKS_GUARD:
        lock = _FINALIZE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _FINALIZE_LOCKS[key] = lock
            extra = len(_FINALIZE_LOCKS) - _FINALIZE_LOCKS_MAX
            if extra > 0:
                for stale in list(_FINALIZE_LOCKS)[:extra]:
                    candidate = _FINALIZE_LOCKS.get(stale)
                    if candidate is not None and not candidate.locked():
                        _FINALIZE_LOCKS.pop(stale, None)
        return lock


def _rewrite_jsonl_message(
    session_uuid: str,
    message_id: str,
    *,
    content: str | None = None,
    events=None,
    set_content: bool = False,
    set_events: bool = False,
) -> bool:
    """持 session 锁改写一条 jsonl 消息。文件或消息不存在返回 False。"""
    if not set_content and not set_events:
        return False
    mid = str(message_id or "").strip()
    if not mid:
        return False
    default_store = _resolve_chat_dependency("default_store", _default_store)
    sid = _coerce_session_id(session_uuid)
    path = default_store().session_path(sid)
    with _session_lock(sid):
        if not path.is_file():
            return False
        raw_lines = path.read_text(encoding="utf-8").splitlines()
        new_lines: list[str] = []
        found = False
        for line in raw_lines:
            text = line.strip()
            if not text:
                continue
            try:
                rec = json.loads(text)
            except json.JSONDecodeError:
                new_lines.append(text)
                continue
            if (
                isinstance(rec, dict)
                and rec.get("type") == "message"
                and str(rec.get("id")) == mid
            ):
                if set_content:
                    rec["content"] = content
                if set_events:
                    rec["events"] = events
                new_lines.append(json.dumps(rec, ensure_ascii=False))
                found = True
            else:
                new_lines.append(text)
        if not found:
            return False
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
        return True


def _persist_duplicate_assistant_jsonl(
    session_uuid: str,
    last: dict[str, Any],
    events,
    content: str | None = None,
) -> None:
    """jsonl 已有对应助理消息时：按单调性升级正文，并补 artifact。"""
    artifact_from_events = _resolve_chat_dependency(
        "_artifact_from_events",
        _artifact_from_events,
        _ORIGINAL_ARTIFACT_FROM_EVENTS,
    )
    parse_stored_events = _resolve_chat_dependency("_parse_stored_events")
    append_artifact = _resolve_chat_dependency(
        "_append_artifact_if_missing",
        _append_artifact_if_missing,
        _ORIGINAL_APPEND_ARTIFACT_IF_MISSING,
    )
    default_store = _resolve_chat_dependency("default_store", _default_store)
    stored_events = parse_stored_events(last.get("events"))
    stored_content = last.get("content") or ""
    incoming = stored_content if content is None else (content or "")
    upgrade = content is not None and _should_upgrade_assistant_content(
        stored_content, incoming
    )
    artifact = artifact_from_events(events)
    updated_events = append_artifact(stored_events, artifact) if artifact else None
    message_id = str(last.get("id") or "")
    if upgrade and updated_events is not None:
        _rewrite_jsonl_message(
            session_uuid,
            message_id,
            content=incoming,
            events=updated_events,
            set_content=True,
            set_events=True,
        )
        return
    if upgrade:
        _rewrite_jsonl_message(
            session_uuid, message_id, content=incoming, set_content=True
        )
        return
    if updated_events is not None:
        default_store().update_message_events(session_uuid, message_id, updated_events)


_ORIGINAL_PERSIST_DUPLICATE_ASSISTANT_JSONL = _persist_duplicate_assistant_jsonl


def _persist_duplicate_assistant_mysql(
    conn, session_id: int, events, content: str | None = None
) -> None:
    """存量回退：旧会话按单调性升级正文，并补 chat_message.events。"""
    artifact_from_events = _resolve_chat_dependency(
        "_artifact_from_events",
        _artifact_from_events,
        _ORIGINAL_ARTIFACT_FROM_EVENTS,
    )
    stored = conn.execute(
        "SELECT id, content, events FROM chat_message WHERE session_id = ? "
        "AND role = 'assistant' ORDER BY id DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if stored is None:
        return
    parse_stored_events = _resolve_chat_dependency("_parse_stored_events")
    append_artifact = _resolve_chat_dependency(
        "_append_artifact_if_missing",
        _append_artifact_if_missing,
        _ORIGINAL_APPEND_ARTIFACT_IF_MISSING,
    )
    stored_events = parse_stored_events(stored["events"])
    stored_content = stored["content"] or ""
    incoming = stored_content if content is None else (content or "")
    upgrade = content is not None and _should_upgrade_assistant_content(
        stored_content, incoming
    )
    artifact = artifact_from_events(events)
    updated = append_artifact(stored_events, artifact) if artifact else None
    if not upgrade and updated is None:
        return
    new_content = incoming if upgrade else stored_content
    new_events = updated if updated is not None else stored_events
    conn.execute(
        "UPDATE chat_message SET content = ?, events = ? WHERE id = ?",
        (new_content, json.dumps(new_events, ensure_ascii=False), stored["id"]),
    )


_ORIGINAL_PERSIST_DUPLICATE_ASSISTANT_MYSQL = _persist_duplicate_assistant_mysql


def finalize_chat_message(
    session_id: int,
    content: str,
    events,
    job_id: Optional[str] = None,
    orchestration: Optional[dict] = None,
    research_decision: Optional[dict] = None,
) -> None:
    """终态按 job_id 幂等写恰好一条助理消息；无 job 的旧调用沿用末条正文判重。

    同一 job 的后续完整稿可按单调性覆盖空稿/残稿；同文不重写。
    任何异常都退化为不写（记 error 日志），避免收口失败把已完成 job 打成 failed。
    """
    try:
        if not content and not events:
            return
        content = content or ""
        get_conn = _resolve_chat_dependency("get_conn", _default_get_conn)
        lookup_session_uuid = _resolve_chat_dependency("_lookup_session_uuid")
        session_store_messages = _resolve_chat_dependency("_session_store_messages")
        ensure_chat_message_table = _resolve_chat_dependency(
            "_ensure_chat_message_table"
        )
        persist_duplicate_jsonl = _resolve_chat_dependency(
            "_persist_duplicate_assistant_jsonl",
            _persist_duplicate_assistant_jsonl,
            _ORIGINAL_PERSIST_DUPLICATE_ASSISTANT_JSONL,
        )
        persist_duplicate_mysql = _resolve_chat_dependency(
            "_persist_duplicate_assistant_mysql",
            _persist_duplicate_assistant_mysql,
            _ORIGINAL_PERSIST_DUPLICATE_ASSISTANT_MYSQL,
        )
        insert_chat_message = _resolve_chat_dependency("_insert_chat_message")
        ensure_chat_session_columns = _resolve_chat_dependency(
            "_ensure_chat_session_columns"
        )
        with _finalize_lock(_finalize_lock_key(session_id, job_id)):
            with get_conn() as conn:
                sid = lookup_session_uuid(conn, session_id)
                stored = (
                    session_store_messages(
                        sid, limit=0 if job_id else 1, include_events=True
                    )
                    if sid
                    else None
                )
                if stored:
                    last = (
                        next(
                            (
                                message
                                for message in reversed(stored)
                                if message.get("role") == "assistant"
                                and message.get("job_id") == job_id
                            ),
                            None,
                        )
                        if job_id
                        else stored[-1]
                    )
                    if (
                        last
                        and last.get("role") == "assistant"
                        and (job_id or last.get("content") == content)
                    ):
                        persist_duplicate_jsonl(sid, last, events, content)
                        return
                elif stored is None and not job_id:
                    # chat_message 没有 job_id，不能以相同正文认定为当前 job。
                    ensure_chat_message_table(conn)
                    last = conn.execute(
                        "SELECT role, content FROM chat_message WHERE session_id = ? "
                        "ORDER BY id DESC LIMIT 1",
                        (session_id,),
                    ).fetchone()
                    if (
                        last is not None
                        and last["role"] == "assistant"
                        and (
                            last["content"] == content
                            or _should_upgrade_assistant_content(
                                last["content"] or "", content
                            )
                        )
                    ):
                        persist_duplicate_mysql(conn, session_id, events, content)
                        return
                insert_chat_message(
                    conn,
                    session_id,
                    "assistant",
                    content,
                    events,
                    session_uuid=sid,
                    job_id=job_id,
                    orchestration=orchestration,
                    research_decision=research_decision,
                )
                try:
                    ensure_chat_session_columns(conn)
                    conn.execute(
                        "UPDATE chat_session SET updated_at = datetime('now') WHERE id = ?",
                        (session_id,),
                    )
                except Exception:  # noqa: BLE001 - 时间戳失败不得阻断终态降级
                    logger.exception(
                        "finalize_chat_message session stamp failed "
                        "session_id=%s job_id=%s",
                        session_id,
                        job_id,
                    )
    except Exception:  # noqa: BLE001 - 落库失败降级为不写，避免把已完成 job 打成 failed
        logger.exception(
            "finalize_chat_message failed session_id=%s job_id=%s",
            session_id,
            job_id,
        )


def _persist_assistant_if_needed(
    session_id: int,
    content: str,
    events,
    job_id: Optional[str] = None,
    orchestration: Optional[dict] = None,
    research_decision: Optional[dict] = None,
) -> None:
    """兼容旧名：转发到 ``finalize_chat_message``。"""
    finalize_chat_message(
        session_id,
        content,
        events,
        job_id=job_id,
        orchestration=orchestration,
        research_decision=research_decision,
    )
