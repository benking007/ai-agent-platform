# -*- coding: utf-8 -*-
"""工作流命中后，把短摘要写进任务所属 bot 的会话。

这是 notify 渠道 ``mybot`` 的投递，不是到点唤醒。只插入一条已完成的
``mybot_run``（``origin=workflow_notify``），不调用 ExpertCall，也不跑
``execute_mybot_run``。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

WORKFLOW_NOTIFY_ORIGIN = "workflow_notify"
_ANSWER_LIMIT = 8000


def deliver_mybot_workflow_summary(
    *,
    user_id: int,
    bot_id: int,
    task_id: int | None,
    title: str,
    body: str,
) -> dict[str, Any]:
    """写入 bot 会话。失败返回 ``ok=False``，由通知节点记成失败，不静默。"""
    summary = str(body or "").strip()
    if not summary:
        return {"ok": False, "reason": "empty_body", "error": "通知正文为空"}
    from .db import get_conn, table_columns
    from .time_semantics import format_utc_storage

    with get_conn() as conn:
        bot = conn.execute(
            "SELECT id, enabled FROM mybot WHERE id = ? AND user_id = ?",
            (int(bot_id), int(user_id)),
        ).fetchone()
        if bot is None:
            return {"ok": False, "reason": "bot_missing", "error": "bot 不存在"}
        if not bool(bot["enabled"]):
            return {"ok": False, "reason": "bot_disabled", "error": "bot 已停用"}
        cols = table_columns(conn, "mybot_run")
        columns = ["user_id", "bot_id", "status", "user_message", "answer"]
        values: list[Any] = [
            int(user_id),
            int(bot_id),
            "succeeded",
            "",
            summary[:_ANSWER_LIMIT],
        ]
        if "error" in cols:
            columns.append("error")
            values.append("")
        if "origin" in cols:
            columns.append("origin")
            values.append(WORKFLOW_NOTIFY_ORIGIN)
        if task_id is not None and "schedule_task_id" in cols:
            columns.append("schedule_task_id")
            values.append(int(task_id))
        stamp = format_utc_storage()
        if "created_at" in cols:
            columns.append("created_at")
            values.append(stamp)
        if "finished_at" in cols:
            columns.append("finished_at")
            values.append(stamp)
        placeholders = ", ".join("?" for _ in columns)
        cur = conn.execute(
            f"INSERT INTO mybot_run ({', '.join(columns)}) VALUES ({placeholders})",
            tuple(values),
        )
        run_id = int(cur.lastrowid)
    _publish_finished(
        run_id=run_id,
        user_id=int(user_id),
        bot_id=int(bot_id),
        title=title,
    )
    return {"ok": True, "run_id": run_id, "channel": "mybot"}


def _publish_finished(*, run_id: int, user_id: int, bot_id: int, title: str) -> None:
    try:
        from .mybot_events import publish_run_finished

        publish_run_finished(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            status="succeeded",
            title=str(title or "")[:80],
        )
    except Exception:  # noqa: BLE001 - 会话已写入，订阅失败不撤回摘要
        logger.exception("mybot workflow notify event failed run_id=%s", run_id)
