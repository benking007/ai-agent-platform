# -*- coding: utf-8 -*-
"""Pill 内 bot↔agent 只读对话流。

复用 ``expert_call`` + ``mybot_message_delivery`` + ``mybot_run.progress_json``，
不建新表。失败只出「投递未完成」，不补假 from。

``continuable`` 固定 false：本轮不在对话流里继续追问同一 ExpertCall。
以后若放开，保持本接口的消息顺序，另加写路径，不要改 pill 文案。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from .answer_cards import build_answer_cards, report_title_from_request_meta
from .db import get_conn, table_columns
from .expert import ensure_expert_call_schema
from .mybot_delivery import (
    AGENT_KIND_MYFUND_EXPERT,
    DEFAULT_AGENT_ICON_URL,
    DEFAULT_AGENT_NAME,
    FAILED_ENVELOPE_STATUSES,
    IN_FLIGHT_STATUSES,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    _delivery_visible,
    ensure_mybot_delivery_schema,
    message_id_from_session,
    mybot_session_id,
    resolve_delivery_agent,
    serialize_delivery,
)
from .mybot_progress import progress_notes_for_api

FAILED_THREAD_TEXT = "投递未完成"
_SUCCESS_STATUSES = {"succeeded", "partial"}


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def dispatch_brief_text(request_json: Any) -> tuple[str, str]:
    """``(text, source)``。优先真正发出的简报，旧行回退审计字段。"""

    payload = _as_dict(request_json)
    direct = str(payload.get("input_text") or "").strip()
    if direct:
        return direct, "input_text"
    nested = payload.get("input")
    if isinstance(nested, dict):
        nested_text = str(nested.get("text") or "").strip()
        if nested_text:
            return nested_text, "input"
    exec_text = str(payload.get("exec_text") or "").strip()
    if exec_text:
        return exec_text, "exec_text"
    user_text = str(payload.get("user_text") or "").strip()
    if user_text:
        return user_text, "user_text"
    return "", ""


def resolve_thread_status(
    *,
    call_status: str,
    run_status: str = "",
    to_status: str = "",
    has_from: bool = False,
) -> str:
    call = str(call_status or "").strip()
    run = str(run_status or "").strip()
    to_status = str(to_status or "").strip()
    if call in FAILED_ENVELOPE_STATUSES or to_status == STATUS_FAILED:
        return "failed"
    if run == STATUS_FAILED and call not in _SUCCESS_STATUSES:
        return "failed"
    if call in IN_FLIGHT_STATUSES or run in IN_FLIGHT_STATUSES or to_status == STATUS_IN_PROGRESS:
        if call not in _SUCCESS_STATUSES:
            return "in_progress"
    if call == "partial":
        return "partial"
    if call == "succeeded" or has_from or run == "succeeded":
        return "succeeded"
    return "in_progress"


def _reader_from_cards(cards: Any) -> dict[str, Any] | None:
    if not isinstance(cards, list):
        return None
    for card in cards:
        if not isinstance(card, dict):
            continue
        if str(card.get("type") or "") != "reader":
            continue
        markdown = str(card.get("markdown") or "").strip()
        if not markdown:
            continue
        toc_raw = card.get("toc") if isinstance(card.get("toc"), list) else []
        toc = [str(item).strip() for item in toc_raw if str(item).strip()][:5]
        return {
            "type": "reader",
            "kind": str(card.get("kind") or "report"),
            "title": str(card.get("title") or "分析报告").strip() or "分析报告",
            "excerpt": str(card.get("excerpt") or "").strip(),
            "toc": toc,
            "markdown": markdown,
        }
    return None


def _reply_message(
    answer_json: Any,
    run_answer: str,
    *,
    request_json: Any = None,
) -> dict[str, Any] | None:
    from .library_page import library_card_from_stored
    from .mybot_public_delivery import public_reader_cards, public_run_text

    run_answer = public_run_text(str(run_answer or "")).text
    library_lead, library_reader = library_card_from_stored(run_answer)
    if library_reader is not None:
        library_reader = public_reader_cards([library_reader])[0]
        summary = str(library_reader.get("excerpt") or library_reader.get("title") or "").strip()
        return {
            "id": "reply",
            "role": "agent",
            "kind": "reply",
            "text": library_lead,
            "summary": summary,
            "reader": library_reader,
        }
    payload = _as_dict(answer_json)
    cards = public_reader_cards(payload.get("cards") if isinstance(payload.get("cards"), list) else [])
    lead = public_run_text(str(payload.get("text") or "").strip()).text
    reader = _reader_from_cards(cards)
    body = lead
    if reader is None:
        source = lead or str(run_answer or "").strip()
        if not source:
            return None
        report_title = report_title_from_request_meta(request_json)
        display, built = build_answer_cards(
            source,
            allow_reader=True,
            report_title=report_title,
        )
        reader = _reader_from_cards(public_reader_cards(built))
        body = str(display or "").strip() or source
    if reader is not None:
        summary = str(reader.get("excerpt") or reader.get("title") or "").strip()
        return {
            "id": "reply",
            "role": "agent",
            "kind": "reply",
            "text": "",
            "summary": summary,
            "reader": reader,
        }
    text = str(body or "").strip()
    if not text:
        return None
    return {
        "id": "reply",
        "role": "agent",
        "kind": "reply",
        "text": text,
        "summary": text,
        "reader": None,
    }


def build_peer_thread(
    *,
    call_id: str,
    bot_id: int,
    run_id: int | None,
    session_id: str | None,
    call_status: str,
    run_status: str = "",
    request_json: Any = None,
    answer_json: Any = None,
    progress_json: Any = None,
    run_answer: str = "",
    to_status: str = "",
    has_from: bool = False,
    agent: Mapping[str, Any] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """纯组装。不访问数据库。``continuable`` 恒为 false。"""

    status = resolve_thread_status(
        call_status=call_status,
        run_status=run_status,
        to_status=to_status,
        has_from=has_from,
    )
    messages: list[dict[str, Any]] = []
    brief, source = dispatch_brief_text(request_json)
    if brief:
        item = {
            "id": "brief",
            "role": "bot",
            "kind": "brief",
            "text": brief,
            "brief_source": source,
        }
        if created_at:
            item["created_at"] = str(created_at)
        messages.append(item)
    notes = {
        str(note.get("phase") or ""): note
        for note in progress_notes_for_api(progress_json)
    }
    dispatch = notes.get("dispatch")
    if dispatch and str(dispatch.get("text") or "").strip():
        messages.append(
            {
                "id": "progress:dispatch",
                "role": "bot",
                "kind": "progress",
                "phase": "dispatch",
                "text": str(dispatch["text"]).strip(),
            }
        )
    if status in _SUCCESS_STATUSES:
        reply = _reply_message(answer_json, run_answer, request_json=request_json)
        if reply:
            messages.append(reply)
        complete = notes.get("complete")
        if complete and str(complete.get("text") or "").strip():
            text = str(complete["text"]).strip()
            if str(complete.get("kind") or "") == "readout":
                messages.append(
                    {
                        "id": "readout",
                        "role": "bot",
                        "kind": "readout",
                        "text": text,
                    }
                )
            else:
                messages.append(
                    {
                        "id": "progress:complete",
                        "role": "bot",
                        "kind": "progress",
                        "phase": "complete",
                        "text": text,
                    }
                )
    elif status == "failed":
        messages.append(
            {
                "id": "failed",
                "role": "system",
                "kind": "failed",
                "text": FAILED_THREAD_TEXT,
            }
        )
    public_agent = dict(agent or {})
    if not str(public_agent.get("name") or "").strip():
        public_agent = {
            "id": None,
            "kind": AGENT_KIND_MYFUND_EXPERT,
            "name": DEFAULT_AGENT_NAME,
            "icon": DEFAULT_AGENT_ICON_URL,
            "open_url": "",
        }
    return {
        "call_id": str(call_id or ""),
        "bot_id": int(bot_id),
        "run_id": int(run_id) if run_id else None,
        "session_id": str(session_id or ""),
        "readonly": True,
        "continuable": False,
        "status": status,
        "agent": public_agent,
        "messages": messages,
    }


def _delivery_rows(conn, call_id: str) -> list[dict[str, Any]]:
    if not table_columns(conn, "mybot_message_delivery"):
        return []
    if not table_columns(conn, "mybot_agent"):
        return []
    agent_cols = table_columns(conn, "mybot_agent") or set()
    extra = [
        "a.kind" if "kind" in agent_cols else "NULL AS kind",
        "a.owner_user_id" if "owner_user_id" in agent_cols else "NULL AS owner_user_id",
        "a.ref_bot_id" if "ref_bot_id" in agent_cols else "NULL AS ref_bot_id",
    ]
    rows = conn.execute(
        "SELECT d.message_id, d.direction, d.expert_call_id, d.status, d.created_at, "
        "a.id AS agent_id, a.display_name, a.icon_url, a.open_url, "
        + ", ".join(extra)
        + " FROM mybot_message_delivery d "
        "JOIN mybot_agent a ON a.id = d.agent_id "
        "WHERE d.expert_call_id = ? ORDER BY d.id",
        (call_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        kind = row["kind"] if "kind" in row.keys() else None
        out.append(
            {
                "message_id": int(row["message_id"]),
                "direction": str(row["direction"] or ""),
                "expert_call_id": str(row["expert_call_id"] or ""),
                "status": str(row["status"] or ""),
                "created_at": str(row["created_at"] or ""),
                "agent_id": int(row["agent_id"]),
                "kind": kind,
                "display_name": str(row["display_name"] or ""),
                "icon_url": str(row["icon_url"] or ""),
                "open_url": str(row["open_url"] or ""),
                "owner_user_id": _row_get(row, "owner_user_id"),
                "ref_bot_id": _row_get(row, "ref_bot_id"),
            }
        )
    return out


def _agent_public(row: Mapping[str, Any] | None, *, call_id: str, session_id: str) -> dict[str, Any]:
    if not row:
        return {
            "id": None,
            "kind": AGENT_KIND_MYFUND_EXPERT,
            "name": DEFAULT_AGENT_NAME,
            "icon": DEFAULT_AGENT_ICON_URL,
            "open_url": "",
        }
    payload = serialize_delivery(
        {
            "direction": "to",
            "agent_id": int(row["agent_id"]),
            "kind": row.get("kind"),
            "display_name": row.get("display_name"),
            "icon_url": row.get("icon_url"),
            "open_url": row.get("open_url"),
            "expert_call_id": call_id,
            "ref_bot_id": row.get("ref_bot_id"),
        },
        session_id=session_id,
    )
    return payload["agent"]


def _thread_from_expert_call(conn, *, call, user_id: int, bot_id: int, call_id: str):
    rows = _delivery_rows(conn, call_id)
    visible = [row for row in rows if _delivery_visible(row, int(user_id))]
    if rows and not visible:
        return None
    message_id = None
    if visible:
        message_id = int(visible[0]["message_id"])
    else:
        message_id = message_id_from_session(_row_get(call, "session_id"))
    run = None
    if message_id:
        run = conn.execute(
            "SELECT * FROM mybot_run WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(message_id), int(user_id), int(bot_id)),
        ).fetchone()
        if run is None and visible:
            return None
    by_dir = {row["direction"]: row for row in visible}
    to_row = by_dir.get("to")
    from_row = by_dir.get("from")
    agent_row = to_row or from_row
    if agent_row is None:
        catalog = resolve_delivery_agent(
            conn, user_id=int(user_id), bot_id=int(bot_id)
        )
        if catalog is not None:
            agent_row = {
                "agent_id": int(catalog["id"]),
                "kind": _row_get(catalog, "kind"),
                "display_name": str(_row_get(catalog, "display_name") or ""),
                "icon_url": str(_row_get(catalog, "icon_url") or ""),
                "open_url": str(_row_get(catalog, "open_url") or ""),
                "ref_bot_id": _row_get(catalog, "ref_bot_id"),
                "owner_user_id": _row_get(catalog, "owner_user_id"),
            }
            if not _delivery_visible(agent_row, int(user_id)):
                return None
    run_id = int(run["id"]) if run is not None else message_id
    session_id = str(_row_get(call, "session_id") or "") or (
        mybot_session_id(bot_id, run_id) if run_id else ""
    )
    agent = _agent_public(agent_row, call_id=call_id, session_id=session_id)
    created = _row_get(call, "created_at")
    return build_peer_thread(
        call_id=call_id,
        bot_id=int(bot_id),
        run_id=int(run_id) if run_id else None,
        session_id=session_id,
        call_status=str(_row_get(call, "status") or ""),
        run_status=str(_row_get(run, "status") or "") if run is not None else "",
        request_json=_row_get(call, "request_json"),
        answer_json=_row_get(call, "answer_json"),
        progress_json=_row_get(run, "progress_json") if run is not None else None,
        run_answer=str(_row_get(run, "answer") or "") if run is not None else "",
        to_status=str(to_row["status"]) if to_row else "",
        has_from=from_row is not None,
        agent=agent,
        created_at=str(created) if created else None,
    )


def load_peer_thread(*, user_id: int, bot_id: int, call_id: str) -> dict[str, Any] | None:
    """当前用户、当前 bot 名下的一条 ExpertCall；否则同一条 bot↔bot 往来。"""

    call_id = str(call_id or "").strip()
    if not call_id:
        return None
    ensure_expert_call_schema()
    ensure_mybot_delivery_schema()
    with get_conn() as conn:
        call = None
        if table_columns(conn, "expert_call"):
            call = conn.execute(
                "SELECT * FROM expert_call WHERE id = ? AND user_id = ? AND bot_id = ?",
                (call_id, int(user_id), int(bot_id)),
            ).fetchone()
        if call is not None:
            return _thread_from_expert_call(
                conn,
                call=call,
                user_id=int(user_id),
                bot_id=int(bot_id),
                call_id=call_id,
            )
    from .mybot_peer_message import load_bot_peer_thread

    return load_bot_peer_thread(
        user_id=int(user_id),
        bot_id=int(bot_id),
        call_id=call_id,
    )
