# -*- coding: utf-8 -*-
"""Bot Management：按 bot 列出 ExpertCall（含 peer_bot / myfund_expert）。"""
from __future__ import annotations

import re
from typing import Any

from .db import get_conn, table_columns
from .expert import ensure_expert_call_schema
from .mybot_delivery import load_deliveries_for_messages
from .mybot_peer_thread import dispatch_brief_text, resolve_thread_status

_LIST_DEFAULT = 30
_LIST_MAX = 100
_RUN_KEY_RE = re.compile(r"^mybot:(\d+):(\d+)$")


def _run_id_from_key(bot_id: int, idempotency_key: str) -> int | None:
    text = str(idempotency_key or "").strip()
    match = _RUN_KEY_RE.match(text)
    if not match:
        return None
    try:
        key_bot = int(match.group(1))
        run_id = int(match.group(2))
    except (TypeError, ValueError):
        return None
    if key_bot != int(bot_id):
        return None
    return run_id


def _title_for_call(request_json: Any, user_message: str) -> str:
    msg = str(user_message or "").strip()
    if msg:
        return msg
    brief, _ = dispatch_brief_text(request_json)
    brief = str(brief or "").strip()
    if brief:
        first = brief.splitlines()[0].strip()
        return first[:120] if first else brief[:120]
    return "专家分析"


def _ui_bucket(thread_status: str) -> str:
    status = str(thread_status or "").strip().lower()
    if status in {"in_progress", "partial"}:
        return "in_progress"
    return "completed"


def _item_status_label(ui_bucket: str, thread_status: str) -> str:
    if ui_bucket == "in_progress":
        return "正在工作"
    if str(thread_status or "").strip().lower() == "failed":
        return "未完成"
    return "已完成"


def _fetch_calls(
    conn,
    *,
    user_id: int,
    bot_id: int,
    limit: int,
    cursor: str | None,
) -> list:
    ensure_expert_call_schema()
    if not table_columns(conn, "expert_call"):
        return []
    params: list[Any] = [int(user_id), int(bot_id)]
    cursor_clause = ""
    if cursor:
        cursor_clause = " AND (created_at < (SELECT created_at FROM expert_call WHERE id = ? AND user_id = ? AND bot_id = ?) OR (created_at = (SELECT created_at FROM expert_call WHERE id = ? AND user_id = ? AND bot_id = ?) AND id < ?))"
        params.extend([cursor, user_id, bot_id, cursor, user_id, bot_id, cursor])
    params.append(int(limit) + 1)
    return conn.execute(
        "SELECT * FROM expert_call WHERE user_id = ? AND bot_id = ?"
        + cursor_clause
        + " ORDER BY created_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()


def _runs_by_id(conn, user_id: int, bot_id: int, run_ids: list[int]) -> dict[int, Any]:
    if not run_ids:
        return {}
    placeholders = ",".join("?" for _ in run_ids)
    rows = conn.execute(
        f"SELECT id, user_message, status FROM mybot_run "
        f"WHERE user_id = ? AND bot_id = ? AND id IN ({placeholders})",
        (int(user_id), int(bot_id), *[int(item) for item in run_ids]),
    ).fetchall()
    return {int(row["id"]): row for row in rows}


def _serialize_item(
    call_row,
    *,
    run_row,
    to_status: str,
    has_from: bool,
) -> dict[str, Any]:
    call_id = str(call_row["id"] or "")
    run_status = str(run_row["status"] or "") if run_row is not None else ""
    thread_status = resolve_thread_status(
        call_status=str(call_row["status"] or ""),
        run_status=run_status,
        to_status=to_status,
        has_from=has_from,
    )
    ui_bucket = _ui_bucket(thread_status)
    title = _title_for_call(
        call_row["request_json"],
        str(run_row["user_message"] or "") if run_row is not None else "",
    )
    return {
        "call_id": call_id,
        "title": title,
        "status": thread_status,
        "ui_status": ui_bucket,
        "status_label": _item_status_label(ui_bucket, thread_status),
        "created_at": call_row["created_at"],
    }


def list_expert_calls(
    *,
    user_id: int,
    bot_id: int,
    limit: int = _LIST_DEFAULT,
    cursor: str | None = None,
) -> dict[str, Any]:
    try:
        page_size = int(limit)
    except (TypeError, ValueError):
        page_size = _LIST_DEFAULT
    page_size = max(1, min(page_size, _LIST_MAX))
    cursor_id = str(cursor or "").strip() or None

    with get_conn() as conn:
        rows = _fetch_calls(
            conn,
            user_id=int(user_id),
            bot_id=int(bot_id),
            limit=page_size,
            cursor=cursor_id,
        )

    has_more = len(rows) > page_size
    if has_more:
        rows = rows[:page_size]

    run_ids: list[int] = []
    for row in rows:
        run_id = _run_id_from_key(bot_id, str(row["idempotency_key"] or ""))
        if run_id is not None:
            run_ids.append(run_id)

    with get_conn() as conn:
        runs = _runs_by_id(conn, int(user_id), int(bot_id), run_ids)
    deliveries = load_deliveries_for_messages(run_ids, viewer_user_id=int(user_id))

    items: list[dict[str, Any]] = []
    for row in rows:
        run_id = _run_id_from_key(bot_id, str(row["idempotency_key"] or ""))
        run_row = runs.get(run_id) if run_id is not None else None
        bundled = deliveries.get(run_id, []) if run_id is not None else []
        to_status = ""
        has_from = False
        for delivery in bundled:
            direction = str(delivery.get("direction") or "")
            if direction == "to" and not to_status:
                to_status = str(delivery.get("status") or "")
            if direction == "from":
                has_from = True
        items.append(
            _serialize_item(
                row,
                run_row=run_row,
                to_status=to_status,
                has_from=has_from,
            )
        )

    next_cursor = items[-1]["call_id"] if has_more and items else None
    return {"items": items, "has_more": has_more, "next_cursor": next_cursor}


def expert_call_stats(*, user_id: int, bot_id: int) -> dict[str, int]:
    with get_conn() as conn:
        if not table_columns(conn, "expert_call"):
            return {"in_progress": 0, "completed": 0}
        rows = conn.execute(
            "SELECT * FROM expert_call WHERE user_id = ? AND bot_id = ?",
            (int(user_id), int(bot_id)),
        ).fetchall()

    run_ids: list[int] = []
    for row in rows:
        run_id = _run_id_from_key(bot_id, str(row["idempotency_key"] or ""))
        if run_id is not None:
            run_ids.append(run_id)

    with get_conn() as conn:
        runs = _runs_by_id(conn, int(user_id), int(bot_id), run_ids)
    deliveries = load_deliveries_for_messages(run_ids, viewer_user_id=int(user_id))

    in_progress = 0
    completed = 0
    for row in rows:
        run_id = _run_id_from_key(bot_id, str(row["idempotency_key"] or ""))
        run_row = runs.get(run_id) if run_id is not None else None
        bundled = deliveries.get(run_id, []) if run_id is not None else []
        to_status = ""
        has_from = False
        for delivery in bundled:
            direction = str(delivery.get("direction") or "")
            if direction == "to" and not to_status:
                to_status = str(delivery.get("status") or "")
            if direction == "from":
                has_from = True
        thread_status = resolve_thread_status(
            call_status=str(row["status"] or ""),
            run_status=str(run_row["status"] or "") if run_row is not None else "",
            to_status=to_status,
            has_from=has_from,
        )
        if _ui_bucket(thread_status) == "in_progress":
            in_progress += 1
        else:
            completed += 1
    return {"in_progress": in_progress, "completed": completed}
