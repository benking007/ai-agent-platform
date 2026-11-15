# -*- coding: utf-8 -*-
"""Bot 定时到点唤醒。

调度器对带 bot_id 的到期任务调用 wake_scheduled_bot，不走自动化大管线。
唤醒只插入 mybot_run 并交给 execute_mybot_run。任务说明仍写入
``user_message``，供这一拍的模型提示。origin 为 schedule / wake 时，这段说明
不是用户发出的聊天，对话接口和近窗都不把它画成用户气泡。

投研类定时也由被唤醒的 bot 本地作答（可用行情等工具）。

守卫：
- bot 必须 enabled
- 用户级上游熔断开着时不唤醒
- 同一 bot 在窗口内的 wake/schedule 次数有上限，避免死循环烧费用
- 重复任务用 automation_run(trigger=schedule) 占住本拍，避免每拍重入
- 创建时间晚于本拍槽位时不补跑（槽位在任务存在前已经过去）

一次性任务（plan_type=once）：
- 不写终态 automation_run，失败或部分完成后在冷却时间过后可以再唤醒
- mybot_run 成功后 finalize_schedule_wake 删除 automation_task 行
- 删除失败则改为 enabled=0 且 status=completed，保证不会再触发
- 用户取消时同事务暂停一次性任务但保留记录；重复任务只结束本拍
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from fastapi import HTTPException

from .db import get_conn, table_columns
from .mybot_events import publish_run_started_from_row
from .mybot_schedules import _plan_type
from .scheduler import breaker_is_open
from .time_semantics import format_utc_storage, parse_timestamp, utc_now

logger = logging.getLogger(__name__)

WEBHOOK_ORIGIN = "webhook"
_WAKE_ORIGINS = ("wake", "schedule", WEBHOOK_ORIGIN)
# 这些 origin 的回合对应一条 automation_run(trigger=origin)，终态时收口。
_ROUTINE_RUN_ORIGINS = frozenset({"schedule", WEBHOOK_ORIGIN})
# peer / peer_reply 的 user_message 是 bot 之间的任务或回执，不是用户气泡。
# 原文仍留在库里给模型；列表接口抹掉，避免画成红气泡。
_HIDDEN_USER_ORIGINS = frozenset({"wake", "schedule", WEBHOOK_ORIGIN, "peer", "peer_reply"})
_ONCE_FAIL_COOLDOWN_SEC = 900


def visible_chat_user_text(origin: str | None, text: str | None) -> str:
    """对话里展示的用户句。定时、唤醒和 bot 往来不是用户发出的。"""
    if str(origin or "").strip().lower() in _HIDDEN_USER_ORIGINS:
        return ""
    return str(text or "")


def wake_origin_stays_local(origin: str | None) -> bool:
    """定时扫描、手动唤醒和 webhook 触发的回合：说明不是用户发出的聊天。"""
    return str(origin or "").strip().lower() in _WAKE_ORIGINS


def _window_sec() -> int:
    from . import config

    return max(30, int(getattr(config, "MYBOT_WAKE_WINDOW_SEC", 300) or 300))


def _window_max() -> int:
    from . import config

    return max(1, int(getattr(config, "MYBOT_WAKE_MAX_PER_WINDOW", 3) or 3))


def _clip(text: str, limit: int = 8000) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip()


def _wake_prompt(task) -> str:
    keys = task.keys() if hasattr(task, "keys") else []
    for field in ("prompt", "description", "name"):
        if field in keys:
            text = str(task[field] or "").strip()
            if text:
                return _clip(text)
    return "定时任务到点了，请按任务说明处理。"


def _recent_wake_count(conn, user_id: int, bot_id: int) -> int:
    if "origin" not in table_columns(conn, "mybot_run"):
        return 0
    cutoff = format_utc_storage(utc_now() - timedelta(seconds=_window_sec()))
    placeholders = ", ".join("?" for _ in _WAKE_ORIGINS)
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM mybot_run "
        f"WHERE user_id = ? AND bot_id = ? AND origin IN ({placeholders}) "
        "AND created_at >= ?",
        (int(user_id), int(bot_id), *_WAKE_ORIGINS, cutoff),
    ).fetchone()
    return int(row["n"] or 0)


def _latest_schedule_run(conn, user_id: int, bot_id: int, task_id: int):
    if "schedule_task_id" not in table_columns(conn, "mybot_run"):
        return None
    return conn.execute(
        "SELECT id, status, created_at FROM mybot_run "
        "WHERE user_id = ? AND bot_id = ? AND schedule_task_id = ? "
        "AND origin = 'schedule' ORDER BY id DESC LIMIT 1",
        (int(user_id), int(bot_id), int(task_id)),
    ).fetchone()


def _load_task(conn, user_id: int, bot_id: int, task_id: int):
    row = conn.execute(
        "SELECT * FROM automation_task "
        "WHERE id = ? AND user_id = ? AND bot_id = ?",
        (int(task_id), int(user_id), int(bot_id)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    return row


def _require_bot(conn, user_id: int, bot_id: int):
    from .mybot_delete import lock_owned_bot

    row = lock_owned_bot(conn, user_id, bot_id)
    if not bool(row["enabled"]):
        raise HTTPException(status_code=409, detail="bot 已停用")
    return row


def _stamp_schedule_run(
    conn, task, *, status: str, warning: str = "", trigger: str = "schedule"
) -> None:
    columns = ["task_id", "user_id", "task_name", "status", "trigger", "started_at"]
    now = format_utc_storage()
    values: list[Any] = [
        int(task["id"]),
        int(task["user_id"]),
        str(task["name"] or ""),
        status,
        trigger,
        now,
    ]
    run_columns = table_columns(conn, "automation_run")
    if "finished_at" in run_columns and status != "running":
        columns.append("finished_at")
        values.append(now)
    if warning and "warning" in run_columns:
        columns.append("warning")
        values.append(warning[:500])
    placeholders = ", ".join("?" for _ in columns)
    try:
        conn.execute(
            f"INSERT INTO automation_run ({', '.join(columns)}) "
            f"VALUES ({placeholders})",
            tuple(values),
        )
    except Exception:
        if status != "silent":
            raise
        logger.warning(
            "schedule stamp silent rejected task_id=%s; fallback success",
            task["id"],
            exc_info=True,
        )
        _stamp_schedule_run(conn, task, status="success", warning=warning, trigger=trigger)


def _should_skip_catchup(task) -> bool:
    """任务创建前的槽位不补跑，避免新建每天任务立刻唤醒。"""
    from .scheduler import next_run_for

    created = parse_timestamp(task["created_at"] if "created_at" in task.keys() else None)
    nxt = next_run_for(task, None, now=utc_now())
    if created is None or nxt is None:
        return False
    return nxt < created


def _guard_rate(conn, user_id: int, bot_id: int) -> None:
    if breaker_is_open(user_id):
        raise HTTPException(status_code=429, detail="唤醒暂时熔断，请稍后再试")
    if _recent_wake_count(conn, user_id, bot_id) >= _window_max():
        raise HTTPException(status_code=429, detail="唤醒过于频繁，请稍后再试")


def _insert_run(
    conn,
    *,
    user_id: int,
    bot_id: int,
    text: str,
    origin: str,
    task_id: int | None,
) -> int:
    from .mybot_run_lifecycle import queued_lease_until

    cols = table_columns(conn, "mybot_run")
    columns = ["user_id", "bot_id", "status", "user_message"]
    values: list[Any] = [int(user_id), int(bot_id), "running", text]
    if "execution_lease_until" in cols:
        columns.append("execution_lease_until")
        values.append(queued_lease_until())
    if "origin" in cols:
        columns.append("origin")
        values.append(origin)
    if task_id is not None and "schedule_task_id" in cols:
        columns.append("schedule_task_id")
        values.append(int(task_id))
    if "created_at" in cols:
        columns.append("created_at")
        values.append(format_utc_storage())
    placeholders = ", ".join("?" for _ in columns)
    cur = conn.execute(
        f"INSERT INTO mybot_run ({', '.join(columns)}) VALUES ({placeholders})",
        tuple(values),
    )
    run_id=int(cur.lastrowid)
    from .service_role import durable_admission_required,admit_new_run
    if durable_admission_required():
        admit_new_run(conn,user_id=user_id,bot_id=bot_id,run_id=run_id,text=text,origin=origin)
        conn.execute("UPDATE mybot_run SET status='queued' WHERE id=? AND execution_owner IS NULL",(run_id,))
    return run_id


def prepare_wake(
    *,
    user_id: int,
    bot_id: int,
    text: str | None = None,
    task_id: int | None = None,
    origin: str = "wake",
) -> dict[str, Any]:
    """落一条 running 的 mybot_run。调用方负责 spawn execute_mybot_run。"""
    from .db import ensure_mybot_p2_schema

    with get_conn() as conn:
        from .service_role import current_role
        if current_role()=="combined":
            ensure_mybot_p2_schema(conn)
        else:
            conn.execute("SELECT id,origin,schedule_task_id,execution_owner,execution_lease_until FROM mybot_run LIMIT 0")
    from .db import transaction_scope, _is_mysql_conn
    with transaction_scope() as conn:
        conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?" + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
                     (int(bot_id), int(user_id))).fetchone()
        _require_bot(conn, user_id, bot_id)
        _guard_rate(conn, user_id, bot_id)
        task = None
        if task_id is not None:
            task = _load_task(conn, user_id, bot_id, int(task_id))
            if str(task["status"] or "") not in {"active", "paused"} and not bool(task["enabled"]):
                raise HTTPException(status_code=409, detail="定时任务未启用")
            if not bool(task["enabled"]):
                raise HTTPException(status_code=409, detail="定时任务未启用")
        message = _clip(text or "")
        if task is not None and not message:
            message = _wake_prompt(task)
        if not message:
            raise HTTPException(status_code=400, detail="需要 text 或 task_id")
        if task is not None and origin in _ROUTINE_RUN_ORIGINS:
            pending = conn.execute(
                "SELECT id FROM mybot_run WHERE user_id=? AND bot_id=? AND schedule_task_id=? "
                "AND origin=? AND status IN ('running','queued','paused','waiting_user') LIMIT 1",
                (int(user_id), int(bot_id), int(task["id"]), origin),
            ).fetchone()
            if pending is not None:
                return {
                    "skipped": True,
                    "reason": "inflight",
                    "user_id": int(user_id),
                    "bot_id": int(bot_id),
                    "task_id": int(task["id"]),
                }
        if task is not None and origin == WEBHOOK_ORIGIN:
            _stamp_schedule_run(conn, task, status="running", trigger=WEBHOOK_ORIGIN)
        if task is not None and origin == "schedule":
            latest = _latest_schedule_run(conn, user_id, bot_id, int(task["id"]))
            if (
                latest is not None
                and str(latest["status"] or "") in {"failed", "partial"}
                and _plan_type(task) == "once"
            ):
                failed_at = parse_timestamp(latest["created_at"])
                if failed_at is not None and utc_now() - failed_at < timedelta(
                    seconds=_ONCE_FAIL_COOLDOWN_SEC
                ):
                    return {
                        "skipped": True,
                        "reason": "once_cooldown",
                        "user_id": int(user_id),
                        "bot_id": int(bot_id),
                        "task_id": int(task["id"]),
                    }
            if _plan_type(task) != "once" and _should_skip_catchup(task):
                _stamp_schedule_run(
                    conn, task, status="silent", warning="bot_wake_catchup"
                )
                return {
                    "skipped": True,
                    "reason": "catchup",
                    "user_id": int(user_id),
                    "bot_id": int(bot_id),
                    "task_id": int(task["id"]),
                }
            if _plan_type(task) != "once":
                _stamp_schedule_run(conn, task, status="running")
        run_id = _insert_run(
            conn,
            user_id=user_id,
            bot_id=bot_id,
            text=message,
            origin=origin,
            task_id=int(task["id"]) if task is not None else None,
        )
    publish_run_started_from_row(run_id)
    return {
        "skipped": False,
        "run_id": run_id,
        "bot_id": int(bot_id),
        "user_id": int(user_id),
        "status": "running",
        "task_id": int(task_id) if task_id is not None else None,
    }


def _spawn(run_id: int) -> None:
    from .background_tasks import spawn_background_task
    from .mybot import enqueue_mybot_run

    if not enqueue_mybot_run(
        int(run_id), name=f"mybot-wake-{int(run_id)}", spawner=spawn_background_task,
    ):
        raise HTTPException(status_code=503, detail="唤醒暂时无法启动")


async def wake_bot(
    *,
    user_id: int,
    bot_id: int,
    text: str | None = None,
    task_id: int | None = None,
    origin: str = "wake",
) -> dict[str, Any]:
    import asyncio

    prepared = await asyncio.to_thread(
        prepare_wake,
        user_id=int(user_id),
        bot_id=int(bot_id),
        text=text,
        task_id=task_id,
        origin=origin,
    )
    if prepared.get("run_id") and not prepared.get("skipped"):
        _spawn(int(prepared["run_id"]))
    return prepared


async def wake_scheduled_bot(*, user_id: int, bot_id: int, task_id: int) -> dict[str, Any]:
    """调度器入口。熔断、停用、限速都变成 skipped，不抛给 tick。"""
    try:
        return await wake_bot(
            user_id=int(user_id),
            bot_id=int(bot_id),
            task_id=int(task_id),
            origin="schedule",
        )
    except HTTPException as exc:
        reason = "rate_limit" if exc.status_code == 429 else "rejected"
        if exc.status_code == 409:
            reason = "bot_disabled"
        elif exc.status_code == 404:
            reason = "missing"
        logger.info(
            "bot schedule wake skipped user_id=%s bot_id=%s task_id=%s reason=%s",
            user_id,
            bot_id,
            task_id,
            reason,
        )
        return {
            "skipped": True,
            "reason": reason,
            "user_id": int(user_id),
            "status": "skipped",
        }


def _delete_one_shot(conn, task_id: int, user_id: int) -> None:
    for table, column in (
        ("automation_run", "task_id"),
        ("automation_confirm", "task_id"),
        ("automation_task_feedback", "task_id"),
        ("automation_task_version", "task_id"),
        ("strategy_binding", "automation_task_id"),
    ):
        try:
            if column not in table_columns(conn, table):
                continue
            conn.execute(
                f"DELETE FROM {table} WHERE {column} = ?",
                (int(task_id),),
            )
        except Exception:
            logger.info("one-shot child cleanup skipped table=%s", table, exc_info=True)
    conn.execute(
        "DELETE FROM automation_task WHERE id = ? AND user_id = ?",
        (int(task_id), int(user_id)),
    )


def _close_running_schedule_run(
    conn, task_id: int, status: str, trigger: str = "schedule"
) -> None:
    if "status" not in table_columns(conn, "automation_run"):
        return
    finished = format_utc_storage()
    conn.execute(
        "UPDATE automation_run SET status = ?, finished_at = ? "
        "WHERE task_id = ? AND `trigger` = ? AND status = 'running'",
        (status, finished, int(task_id), trigger),
    )


def prevent_cancelled_one_shot(conn, run_id: int) -> bool:
    """Apply once, inside the run's cancellation transaction and Bot/run locks.

    Do not call on duplicate ACK/finalizer retries: the user may have explicitly
    re-enabled or rescheduled this task after cancelling its previous run.
    """
    cols = table_columns(conn, "mybot_run")
    if not {"origin", "schedule_task_id"}.issubset(cols):
        return False  # Compatible with pre-schedule schemas/isolated fixtures.
    row = conn.execute(
        "SELECT user_id,bot_id,status,origin,schedule_task_id FROM mybot_run WHERE id=?",
        (int(run_id),),
    ).fetchone()
    if row is None or row["status"] != "cancelled" or row["schedule_task_id"] is None:
        return False
    if row["origin"] == WEBHOOK_ORIGIN:
        _close_running_schedule_run(conn, int(row["schedule_task_id"]), "failed", WEBHOOK_ORIGIN)
        return False
    if row["origin"] != "schedule":
        return False
    if "bot_id" not in table_columns(conn, "automation_task"):
        return False
    from .db import _is_mysql_conn
    task = conn.execute(
        "SELECT * FROM automation_task WHERE id=? AND user_id=? AND bot_id=?"
        + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
        (row["schedule_task_id"], row["user_id"], row["bot_id"]),
    ).fetchone()
    if task is None:
        return False
    _close_running_schedule_run(conn, int(task["id"]), "failed")
    if _plan_type(task) != "once":
        return False
    conn.execute(
        "UPDATE automation_task SET enabled=0,status='paused' WHERE id=? AND user_id=? AND bot_id=?",
        (task["id"], row["user_id"], row["bot_id"]),
    )
    return True


def finalize_schedule_wake(run_id: int, status: str) -> None:
    """mybot_run 终态后收口。一次性成功则删除任务行。"""
    if status == "cancelled":
        # Both cancellation protocols already close this slot/disable once in
        # the terminal transaction. A late callback must not alter a new plan.
        return
    notification = None
    with get_conn() as conn:
        cols = table_columns(conn, "mybot_run")
        if "schedule_task_id" not in cols:
            return
        row = conn.execute(
            "SELECT * FROM mybot_run WHERE id = ?",
            (int(run_id),),
        ).fetchone()
        if row is None or row["schedule_task_id"] is None:
            return
        task_id = int(row["schedule_task_id"])
        user_id = int(row["user_id"])
        task = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        if task is None:
            return
        if status == "succeeded" and "notify_channel" in task.keys():
            channel = str(task["notify_channel"] or "").strip().lower()
            if channel and channel != "mybot" and str(row["answer"] or "").strip():
                if "bot_id" in task.keys() and task["bot_id"] == row["bot_id"]:
                    from .mybot_messaging import explicit_delivery_pending_or_sent

                    if not explicit_delivery_pending_or_sent(conn, user_id, int(run_id), channel):
                        notification = (user_id, channel, str(task["name"] or ""), str(row["answer"]))
        run_status = "success" if status == "succeeded" else "failed"
        origin = str(row["origin"] or "schedule") if "origin" in row.keys() else "schedule"
        trigger = origin if origin in _ROUTINE_RUN_ORIGINS else "schedule"
        try:
            _close_running_schedule_run(conn, task_id, run_status, trigger)
        except Exception:
            logger.exception("close schedule run failed task_id=%s", task_id)
        if status == "succeeded" and _plan_type(task) == "once" and trigger == "schedule":
            try:
                _delete_one_shot(conn, task_id, user_id)
            except Exception:
                logger.exception("delete one-shot task failed task_id=%s", task_id)
                conn.execute(
                    "UPDATE automation_task SET enabled = 0, status = 'completed' "
                    "WHERE id = ? AND user_id = ?",
                    (task_id, user_id),
                )

    if notification:
        from .notify import send_notification
        from .workflow_notifications import append_notification_footer

        uid, channel, title, answer = notification
        try:
            send_notification(
                uid,
                "mybot_schedule_success",
                {"title": title, "task_name": title, "summary": answer, "body": append_notification_footer(answer)},
                task_notify_channel=channel,
                allow_cross_channel_fallback=False,
                idempotency_key=f"mybot_schedule:{int(run_id)}",
            )
        except Exception:
            logger.exception("bot schedule notification failed run_id=%s", run_id)
