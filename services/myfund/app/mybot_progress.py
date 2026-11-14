# -*- coding: utf-8 -*-
"""``mybot_run.progress_json`` 的出站。

新回合只写 ``notice``（例如本轮因图片改用了平台模型）；历史行里的
``dispatch`` / ``complete`` 条目按原样露出。
"""
from __future__ import annotations

import json
from typing import Any

PHASE_DISPATCH = "dispatch"
PHASE_COMPLETE = "complete"
PHASE_NOTICE = "notice"
PHASES = (PHASE_NOTICE, PHASE_DISPATCH, PHASE_COMPLETE)


def parse_progress_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def record_run_notice(run_id: int, user_id: int, text: str, *, kind: str) -> None:
    """把一条本轮提示写进 ``progress_json.notice``，刷新后仍能看到。"""

    from .db import get_conn

    with get_conn() as conn:
        row = conn.execute(
            "SELECT progress_json FROM mybot_run WHERE id = ? AND user_id = ?",
            (int(run_id), int(user_id)),
        ).fetchone()
        if row is None:
            return
        payload = parse_progress_json(row["progress_json"])
        payload[PHASE_NOTICE] = {"text": str(text), "kind": str(kind)}
        conn.execute(
            "UPDATE mybot_run SET progress_json = ? WHERE id = ? AND user_id = ?",
            (json.dumps(payload, ensure_ascii=False), int(run_id), int(user_id)),
        )


def progress_notes_for_api(raw: Any) -> list[dict[str, Any]]:
    """出站：按 notice → dispatch → complete 顺序，只带有正文的条目。"""

    from .mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE, sanitize_public_response
    payload = parse_progress_json(raw)
    notes: list[dict[str, Any]] = []
    for phase in PHASES:
        item = payload.get(phase)
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        shown = sanitize_public_response(text)
        if shown.issue_categories and shown.text == NEUTRAL_UNAVAILABLE_RESPONSE:
            continue
        text = shown.text
        note = {
            "phase": phase,
            "text": text,
            "fallback": _as_flag(item.get("fallback")),
            "agent": str(item.get("agent") or "").strip(),
        }
        kind = str(item.get("kind") or "").strip()
        if kind:
            note["kind"] = kind
        notes.append(note)
    return notes


def _as_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(int(value))
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}
