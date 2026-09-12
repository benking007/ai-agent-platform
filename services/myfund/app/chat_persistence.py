# -*- coding: utf-8 -*-
"""Chat artifact lookup and terminal assistant-message persistence."""

from __future__ import annotations

import importlib
import json
import sys
from typing import Any, Optional

from .db import get_conn as _default_get_conn
from .facade_compat import resolve_facade_dependency
from .session_store import default_store as _default_store

_ORIGINAL_NOT_GIVEN = object()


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


def _persist_duplicate_assistant_jsonl(
    session_uuid: str, last: dict[str, Any], events
) -> None:
    """jsonl 已有对应助理消息时，仅补 artifact。"""
    artifact_from_events = _resolve_chat_dependency(
        "_artifact_from_events",
        _artifact_from_events,
        _ORIGINAL_ARTIFACT_FROM_EVENTS,
    )
    artifact = artifact_from_events(events)
    if not artifact:
        return
    parse_stored_events = _resolve_chat_dependency("_parse_stored_events")
    append_artifact = _resolve_chat_dependency(
        "_append_artifact_if_missing",
        _append_artifact_if_missing,
        _ORIGINAL_APPEND_ARTIFACT_IF_MISSING,
    )
    default_store = _resolve_chat_dependency("default_store", _default_store)
    stored_events = parse_stored_events(last.get("events"))
    updated = append_artifact(stored_events, artifact)
    if updated is not None:
        default_store().update_message_events(
            session_uuid, str(last.get("id") or ""), updated
        )


_ORIGINAL_PERSIST_DUPLICATE_ASSISTANT_JSONL = _persist_duplicate_assistant_jsonl


def _persist_duplicate_assistant_mysql(conn, session_id: int, events) -> None:
    """存量回退：旧会话助理正文相同，仅补 chat_message.events。"""
    artifact_from_events = _resolve_chat_dependency(
        "_artifact_from_events",
        _artifact_from_events,
        _ORIGINAL_ARTIFACT_FROM_EVENTS,
    )
    artifact = artifact_from_events(events)
    if not artifact:
        return
    stored = conn.execute(
        "SELECT id, events FROM chat_message WHERE session_id = ? "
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
    updated = append_artifact(stored_events, artifact)
    if updated is not None:
        conn.execute(
            "UPDATE chat_message SET events = ? WHERE id = ?",
            (json.dumps(updated, ensure_ascii=False), stored["id"]),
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

    任何异常都退化为不写，避免收口失败把已完成 job 打成 failed。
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
                    persist_duplicate_jsonl(sid, last, events)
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
                    and last["content"] == content
                ):
                    persist_duplicate_mysql(conn, session_id, events)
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
            except Exception:
                pass
    except Exception:
        pass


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
