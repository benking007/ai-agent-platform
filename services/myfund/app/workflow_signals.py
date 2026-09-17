"""Persistent watch interval claims, cooldown CAS and fired signal history."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import datetime

from .db import _is_mysql_conn, get_conn
from .watch_hours import SHANGHAI
from .watch_messages import format_direct_watch_message, format_watch_message
from .workflow_sentinels import evaluate_sentinels, signal_key, workflow_graph

logger = logging.getLogger(__name__)


def _ensure_state(conn, task_id, node_id, key):
    if _is_mysql_conn(conn):
        # INSERT IGNORE holds a shared duplicate-key lock; upgrading that lock
        # in concurrent UPDATEs can deadlock. Upsert takes the write lock first.
        conn.execute(
            "INSERT INTO signal_state (task_id, node_id, signal_key, fire_count) VALUES (?, ?, ?, 0) "
            "ON DUPLICATE KEY UPDATE task_id = VALUES(task_id)",
            (task_id, node_id, key),
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO signal_state (task_id, node_id, signal_key, fire_count) VALUES (?, ?, ?, 0)",
            (task_id, node_id, key),
        )


def claim_poll(task_id: int, node: dict, now: float) -> bool:
    from .scheduler import parse_interval

    interval = parse_interval(f"{node['data']['intervalSec']}s")
    seconds = (
        interval.total_seconds() if interval else float(node["data"]["intervalSec"])
    )
    key = signal_key(node)
    with get_conn() as conn:
        _ensure_state(conn, task_id, node["id"], key)
        cur = conn.execute(
            "UPDATE signal_state SET last_checked_at = ? "
            "WHERE task_id = ? AND node_id = ? AND signal_key = ? "
            "AND (last_checked_at IS NULL OR last_checked_at <= ?)",
            (now, task_id, node["id"], key, now - seconds),
        )
        return cur.rowcount == 1


def claim_signal(
    task_id: int, node: dict, reason: str, now: float | None = None
) -> int | None:
    """Atomic conditional update: only the winner writes history and may act."""
    now = time.time() if now is None else now
    key = signal_key(node)
    daily_limit = node["data"].get("dailyLimit")
    sql = (
        "UPDATE signal_state SET last_fired_at = ?, last_reason = ?, fire_count = fire_count + 1 "
        "WHERE task_id = ? AND node_id = ? AND signal_key = ? "
        "AND (last_fired_at IS NULL OR last_fired_at <= ?)"
    )
    params = (
        now,
        reason,
        task_id,
        node["id"],
        key,
        now - node["data"].get("cooldownSec", 1800),
    )
    if daily_limit:
        day_start = (
            datetime.fromtimestamp(now, SHANGHAI)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        # A condition edit changes signal_key, but shares this watch's daily quota.
        daily_count_sql = (
            "SELECT COUNT(*) AS n FROM signal_history "
            "WHERE task_id = ? AND node_id = ? AND fired_at >= ?"
        )
        daily_params = (task_id, node["id"], day_start)
        sql += f" AND ({daily_count_sql}) < ?"
        params += (*daily_params, daily_limit)
    with get_conn() as conn:
        _ensure_state(conn, task_id, node["id"], key)
        cur = conn.execute(sql, params)
        if cur.rowcount != 1:
            if daily_limit:
                daily_count = conn.execute(daily_count_sql, daily_params).fetchone()[
                    "n"
                ]
                if daily_count >= daily_limit:
                    logger.info(
                        "workflow watch daily limit reached task_id=%s node_id=%s daily_count=%s",
                        task_id,
                        node["id"],
                        daily_count,
                    )
            return None
        cur = conn.execute(
            "INSERT INTO signal_history (task_id, node_id, signal_key, fired_at, reason, action) VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, node["id"], key, now, reason, node["data"]["action"]),
        )
        return int(cur.lastrowid)


def list_signals(task_id: int, limit: int, offset: int) -> dict:
    with get_conn() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM signal_history WHERE task_id = ?", (task_id,)
        ).fetchone()["n"]
        rows = conn.execute(
            "SELECT * FROM signal_history WHERE task_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (task_id, limit, offset),
        ).fetchall()
        states = conn.execute(
            "SELECT * FROM signal_state WHERE task_id = ?", (task_id,)
        ).fetchall()
    return {
        "signals": [dict(r) for r in rows],
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "states": [dict(r) for r in states],
    }


def _watch_tasks() -> list[dict]:
    with get_conn() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM automation_task WHERE enabled = 1 AND status = 'active'"
            ).fetchall()
            if workflow_graph(dict(row).get("definition"))
        ]


def _poll_task(task: dict, cancel_event=None) -> list[tuple[dict, int, dict]]:
    from .automation_runner import is_task_running
    from .workflow_runner import parse_workflow

    if is_task_running(int(task["id"])):
        return []
    definition = task["definition"]
    if isinstance(definition, str):
        definition = json.loads(definition)
    parse_workflow(definition)
    graph = workflow_graph(definition)
    fired = []
    for node in graph["nodes"]:
        if node["type"] != "watch" or not claim_poll(task["id"], node, time.time()):
            continue
        # Poll and triggered runs use the same single-source activation contract.
        verdict = evaluate_sentinels(
            definition,
            task["id"],
            cancel_event=cancel_event,
            eligible={node["id"]},
            task_name=task["name"],
            user_id=int(task["user_id"]) if task.get("user_id") is not None else None,
        )
        result = next(r for r in verdict["results"] if r["nodeId"] == node["id"])
        if not result["ok"] or not result["hit"]:
            continue
        history_id = claim_signal(task["id"], node, result["reason"])
        if history_id is not None:
            fired.append((node, history_id, result))
    return fired


def _notify_watch(task: dict, node: dict, history_id: int, verdict: dict) -> dict:
    from .notify import send_notification

    graph = workflow_graph(task["definition"])
    body = format_direct_watch_message(node["data"]["scriptKey"], verdict.get("data"))
    if body is None:
        body = format_watch_message(task["name"], node["data"], verdict["detail"])
    logger.info("workflow watch hit task_id=%s: %s", task["id"], verdict["reason"])
    # Resolve reachable notify channels, without invoking the LLM summarizer.
    reachable, stack = set(), [node["id"]]
    while stack:
        current = stack.pop()
        if current in reachable:
            continue
        reachable.add(current)
        stack.extend(e["target"] for e in graph["edges"] if e["source"] == current)
    channels = {
        n["data"].get("channel")
        for n in graph["nodes"]
        if n["id"] in reachable and n["type"] == "notify"
    }
    channels = channels or {task.get("notify_channel")}
    results = []
    for channel in sorted(channels, key=str):
        results.append(
            send_notification(
                int(task["user_id"]),
                "workflow_watch",
                {"title": task["name"], "body": body},
                task_notify_channel=channel,
                idempotency_key=f"watch-{history_id}-{channel}",
            )
        )
    return {"notifications": results}


async def poll_watches(*, semaphore=None, user_semaphores=None) -> None:
    from .automation_runner import run_automation_task_async

    tasks = await asyncio.to_thread(_watch_tasks)

    async def poll_one(task):
        cancel_event = threading.Event()
        try:
            fired = await asyncio.to_thread(_poll_task, task, cancel_event)
            for node, history_id, verdict in fired:
                try:
                    if node["data"]["action"] == "trigger_run":
                        result = await run_automation_task_async(
                            int(task["id"]), "watch", watch_node_id=node["id"]
                        )
                    else:
                        result = await asyncio.to_thread(
                            _notify_watch, task, node, history_id, verdict
                        )
                except Exception as exc:  # noqa: BLE001 - persist failed delivery in signal history
                    result = {"error": str(exc)}
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE signal_history SET result = ? WHERE id = ?",
                        (
                            json.dumps(result, ensure_ascii=False, default=str),
                            history_id,
                        ),
                    )
        except asyncio.CancelledError:
            cancel_event.set()
            raise
        except Exception:
            logger.exception("workflow watch poll failed task_id=%s", task["id"])

    async def bounded(task):
        if semaphore is not None and user_semaphores is not None:
            async with user_semaphores[int(task["user_id"])], semaphore:
                await poll_one(task)
        else:
            await poll_one(task)

    await asyncio.gather(*(bounded(task) for task in tasks))
