# -*- coding: utf-8 -*-
"""``mybot_run.progress_json`` 的只读出站。

新回合不再写这一列；历史行里的 ``dispatch`` / ``complete`` 条目按原样露出。
"""
from __future__ import annotations

import json
from typing import Any

PHASE_DISPATCH = "dispatch"
PHASE_COMPLETE = "complete"
PHASES = (PHASE_DISPATCH, PHASE_COMPLETE)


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


def progress_notes_for_api(raw: Any) -> list[dict[str, Any]]:
    """出站：按 dispatch → complete 顺序，只带有正文的条目。"""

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
