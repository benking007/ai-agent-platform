# -*- coding: utf-8 -*-
"""Ask-user extraction, display shaping, and answered-state persistence."""

from __future__ import annotations

import json
import re
from typing import Optional

from .chat_event_parser import _extract_json_object as _default_extract_json_object
from .chat_persistence import _resolve_chat_dependency
from .db import get_conn as _default_get_conn
from .session_store import default_store as _default_store

_ASK_USER_MARK = re.compile(r'\{\s*"ask_user"\s*:')


def _ask_user_view(block: dict, *, answered: bool = False) -> dict:
    return {
        "question": str(block.get("question") or "").strip(),
        "choices": list(block.get("choices") or []),
        "allow_custom": block.get("allow_custom", True) is not False,
        "answered": bool(answered or block.get("answered")),
    }


_ORIGINAL_ASK_USER_VIEW = _ask_user_view


def _ask_user_from_events(events) -> Optional[dict]:
    ask_user_view = _resolve_chat_dependency(
        "_ask_user_view",
        _ask_user_view,
        _ORIGINAL_ASK_USER_VIEW,
    )
    for ev in reversed(events or []):
        if not isinstance(ev, dict):
            continue
        if ev.get("kind") not in ("clarification", "ask_user") and not ev.get(
            "question"
        ):
            continue
        question = str(ev.get("question") or ev.get("text") or "").strip()
        if not question:
            continue
        return ask_user_view(
            {
                "question": question,
                "choices": ev.get("choices") or [],
                "allow_custom": ev.get("allow_custom", True),
                "answered": ev.get("answered"),
            }
        )
    return None


def _session_ask_user_event(session_id: int) -> Optional[dict]:
    """从会话助理消息 events 取最近一条 ask_user / clarification。"""
    get_conn = _resolve_chat_dependency("get_conn", _default_get_conn)
    assistant_event_rows = _resolve_chat_dependency("_assistant_event_rows")
    ask_user_from_events = _resolve_chat_dependency(
        "_ask_user_from_events", _ask_user_from_events
    )
    try:
        with get_conn() as conn:
            rows = assistant_event_rows(conn, session_id)
    except Exception:
        return None
    for _mid, evs in rows:
        found = ask_user_from_events(evs)
        if found:
            return found
    return None


def _mark_events_answered(evs: list, reply: str) -> bool:
    """就地标记 clarification / ask_user 为已答。"""
    changed = False
    for ev in evs:
        if not isinstance(ev, dict):
            continue
        if ev.get("kind") in ("clarification", "ask_user") or ev.get("question"):
            ev["answered"] = True
            ev["answer"] = reply
            changed = True
    return changed


def _mark_ask_user_answered_mysql(conn, pk: int, reply: str) -> bool:
    """存量回退：旧会话 events 仍在 chat_message。"""
    mysql_assistant_event_rows = _resolve_chat_dependency(
        "_mysql_assistant_event_rows"
    )
    mark_events_answered = _resolve_chat_dependency(
        "_mark_events_answered", _mark_events_answered
    )
    for mid, evs in mysql_assistant_event_rows(conn, pk):
        if not evs:
            continue
        if mark_events_answered(evs, reply):
            conn.execute(
                "UPDATE chat_message SET events = ? WHERE id = ?",
                (json.dumps(evs, ensure_ascii=False), mid),
            )
            return True
    return False


def mark_ask_user_answered(session_id, answer: str) -> bool:
    """把最近一条未答/已答澄清事件标为 answered。找不到则返回 False。"""
    if not session_id:
        return False
    reply = str(answer or "").strip()[:1000]
    try:
        get_conn = _resolve_chat_dependency("get_conn", _default_get_conn)
        coerce_session_pk = _resolve_chat_dependency("_coerce_session_pk")
        lookup_session_uuid = _resolve_chat_dependency("_lookup_session_uuid")
        session_store_messages = _resolve_chat_dependency("_session_store_messages")
        parse_stored_events = _resolve_chat_dependency("_parse_stored_events")
        mark_events_answered = _resolve_chat_dependency(
            "_mark_events_answered", _mark_events_answered
        )
        mark_answered_mysql = _resolve_chat_dependency(
            "_mark_ask_user_answered_mysql",
            _mark_ask_user_answered_mysql,
        )
        default_store = _resolve_chat_dependency("default_store", _default_store)
        with get_conn() as conn:
            pk = coerce_session_pk(conn, session_id)
            if not pk:
                return False
            sid = lookup_session_uuid(conn, pk)
            stored = (
                session_store_messages(sid, include_events=True) if sid else None
            )
            if stored is not None:
                for rec in reversed(stored):
                    if rec.get("role") != "assistant":
                        continue
                    evs = parse_stored_events(rec.get("events"))
                    if not evs:
                        continue
                    if mark_events_answered(
                        evs, reply
                    ) and default_store().update_message_events(
                        sid, str(rec.get("id") or ""), evs
                    ):
                        return True
            return mark_answered_mysql(conn, pk, reply)
    except Exception:
        return False


def extract_ask_user(answer: str) -> Optional[dict]:
    """提取 answer 中最后一块 {"ask_user": {...}}。无 question 则返回 None。"""
    if not answer:
        return None
    extract_json_object = _resolve_chat_dependency(
        "_extract_json_object", _default_extract_json_object
    )
    ask_user_mark = _resolve_chat_dependency("_ASK_USER_MARK", _ASK_USER_MARK)
    last = None
    for match in ask_user_mark.finditer(answer):
        blob = extract_json_object(answer, match.start())
        if not blob:
            continue
        try:
            obj = json.loads(blob)
        except (ValueError, TypeError):
            continue
        if not isinstance(obj, dict):
            continue
        block = obj.get("ask_user")
        if not isinstance(block, dict):
            continue
        question = str(block.get("question") or "").strip()
        if not question:
            continue
        raw_choices = block.get("choices")
        choices = []
        if isinstance(raw_choices, list):
            for item in raw_choices:
                label = str(item).strip()
                if label:
                    choices.append(label[:80])
        allow = block.get("allow_custom")
        if allow is None:
            allow = True
        last = {
            "question": question[:1000],
            "choices": choices[:9],
            "allow_custom": bool(allow),
        }
    return last


def _strip_marked_json(answer: str, mark: re.Pattern) -> str:
    """去掉答案中最后一块匹配 mark 的 JSON 对象（及尾部 markdown 围栏）。"""
    if not answer:
        return answer or ""
    last = None
    for match in mark.finditer(answer):
        last = match
    if last is None:
        return answer
    extract_json_object = _resolve_chat_dependency(
        "_extract_json_object", _default_extract_json_object
    )
    blob = extract_json_object(answer, last.start())
    if not blob:
        return answer
    before = answer[: last.start()]
    after = answer[last.start() + len(blob) :]
    text = (before + after).strip()
    text = re.sub(r"```(?:json)?\s*$", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"```(?:json)?\s*$", "", text, flags=re.IGNORECASE).strip()
    return text


def strip_ask_user_json(answer: str) -> str:
    """去掉答案末尾的 ask_user JSON，供展示。"""
    strip_marked_json = _resolve_chat_dependency(
        "_strip_marked_json", _strip_marked_json
    )
    ask_user_mark = _resolve_chat_dependency("_ASK_USER_MARK", _ASK_USER_MARK)
    return strip_marked_json(answer, ask_user_mark)
