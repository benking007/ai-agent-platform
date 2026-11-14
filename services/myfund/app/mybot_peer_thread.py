# -*- coding: utf-8 -*-
"""Pill 内 bot↔bot 只读对话流。

复用 ``mybot_message_delivery``，不建新表。失败只出「投递未完成」，不补假 from。

``continuable`` 固定 false：本轮不在对话流里继续追问。
以后若放开，保持本接口的消息顺序，另加写路径，不要改 pill 文案。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from .answer_cards import build_answer_cards, report_title_from_request_meta
from .mybot_delivery import (
    AGENT_KIND_PEER_BOT,
    DEFAULT_PEER_AGENT_NAME,
    FAILED_ENVELOPE_STATUSES,
    IN_FLIGHT_STATUSES,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    ensure_mybot_delivery_schema,
)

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
    if status in _SUCCESS_STATUSES:
        reply = _reply_message(answer_json, run_answer, request_json=request_json)
        if reply:
            messages.append(reply)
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
            "kind": AGENT_KIND_PEER_BOT,
            "name": DEFAULT_PEER_AGENT_NAME,
            "icon": "",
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


def load_peer_thread(*, user_id: int, bot_id: int, call_id: str) -> dict[str, Any] | None:
    """当前用户、当前 bot 名下的一条 bot↔bot 往来。"""

    call_id = str(call_id or "").strip()
    if not call_id:
        return None
    ensure_mybot_delivery_schema()
    from .mybot_peer_message import load_bot_peer_thread

    return load_bot_peer_thread(
        user_id=int(user_id),
        bot_id=int(bot_id),
        call_id=call_id,
    )
