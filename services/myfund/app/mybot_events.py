# -*- coding: utf-8 -*-
"""用户级 mybot 订阅。一条连接覆盖该用户全部 bot。

P0 是进程内 pub/sub，按 user_id 扇出。多 worker 以后可以换成 Redis，
事件字段和按 user 扇出的接口不变。

只发轻事件：``run_started`` / ``run_finished``，以及用来报高水位的 ``ping``。
对话正文和 token 仍走 ``GET /api/mybots/{bot_id}/runs/{run_id}/stream``。
``run_finished`` 可以带定时任务名 ``title``，不带 answer / user_message。
触发点在 mybot_run 提交成功之后，不挂在 schedule job 行上。
``run_finished`` 广播成功后，另有 Web Push 旁路（见 mybot_push），不经本 SSE 重推。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections import deque
from typing import Any, AsyncIterator

from fastapi import Request
from fastapi.responses import StreamingResponse

from .mybot_stream import encode_sse

logger = logging.getLogger(__name__)

_RING = 256
_FINISHED_CAP = 1024
_PING_SEC = 15.0

_hub: "UserEventHub | None" = None
_sql_hub: "SqlUserEventHub | None" = None


class _Bus:
    __slots__ = ("next_id", "events", "inflight", "finished", "finished_order", "waiters")

    def __init__(self) -> None:
        self.next_id = 0
        self.events: deque[dict[str, Any]] = deque(maxlen=_RING)
        self.inflight: dict[int, dict[str, Any]] = {}
        self.finished: set[int] = set()
        self.finished_order: deque[int] = deque()
        self.waiters: list[tuple[asyncio.AbstractEventLoop | None, asyncio.Event]] = []


def _gap(bus: _Bus, after: int) -> bool:
    """``after`` 之后是否已经丢过事件。``after<=0`` 是新连接，不算缺口。

    ``after`` 大于本进程高水位时，多半是进程重启后序号从头计。当成缺口，
    让客户端把游标收回来，否则新事件的 seq 会永远小于 after。
    """

    if after <= 0:
        return False
    if after > bus.next_id:
        return True
    if not bus.events:
        return after < bus.next_id
    oldest = int(bus.events[0]["seq"])
    return oldest > after + 1


class UserEventHub:
    """按 user_id 扇出的进程内总线。同一 run 的 started/finished 各发一次。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buses: dict[int, _Bus] = {}

    def _bus(self, user_id: int) -> _Bus:
        return self._buses.setdefault(int(user_id), _Bus())

    def subscriber_count(self, user_id: int) -> int:
        with self._lock:
            bus = self._buses.get(int(user_id))
            if bus is None:
                return 0
            return len(bus.waiters)

    def add_waiter(self, user_id: int, waiter: asyncio.Event) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._lock:
            self._bus(user_id).waiters.append((loop, waiter))

    def remove_waiter(self, user_id: int, waiter: asyncio.Event) -> None:
        with self._lock:
            bus = self._buses.get(int(user_id))
            if bus is None:
                return
            bus.waiters = [item for item in bus.waiters if item[1] is not waiter]

    def history(self, user_id: int) -> list[dict[str, Any]]:
        with self._lock:
            bus = self._buses.get(int(user_id))
            if bus is None:
                return []
            return [dict(item) for item in bus.events]

    def peek(self, user_id: int, after: int) -> tuple[bool, int]:
        """返回 (是否缺口, 当前高水位 seq)。不订阅。"""

        with self._lock:
            bus = self._bus(int(user_id))
            return _gap(bus, int(after or 0)), int(bus.next_id)

    def open_batch(self, user_id: int, after: int) -> tuple[list[dict[str, Any]], int, bool]:
        """连接打开时要补的事件、高水位、是否缺口。

        新连接只补仍在跑的 run，避免把历史终态重放成未读。
        续传补 ``seq > after``。缺口时再把仍在跑的 run 前置，方便客户端重建 busy。
        """

        with self._lock:
            bus = self._bus(int(user_id))
            latest = int(bus.next_id)
            cursor = int(after or 0)
            gap = _gap(bus, cursor)
            inflight = [dict(item) for item in bus.inflight.values()]
            inflight.sort(key=lambda item: int(item["seq"]))
            if cursor <= 0 or cursor > latest:
                return inflight, latest, cursor > latest
            replay = [dict(item) for item in bus.events if int(item["seq"]) > cursor]
            replay_started = {
                int(item["run_id"])
                for item in replay
                if item.get("kind") == "run_started"
            }
            # 仍在跑、但 started 已经滑出本次回放（游标跳过，或环形缓冲裁掉）的 run
            # 补在前面。回放里已有的 started 不再重复，终态事件原样保留。
            # 缺口与正常续传用同一份批次：客户端先按 gap 清 busy，再靠这批重建。
            head = [
                item
                for item in inflight
                if int(item["run_id"]) not in replay_started
            ]
            return head + replay, latest, gap

    def events_after(self, user_id: int, after: int) -> list[dict[str, Any]]:
        with self._lock:
            bus = self._buses.get(int(user_id))
            if bus is None:
                return []
            cursor = int(after or 0)
            return [dict(item) for item in bus.events if int(item["seq"]) > cursor]

    def publish(
        self,
        user_id: int,
        kind: str,
        *,
        bot_id: int,
        run_id: int,
        source: str = "",
        created_at: str = "",
        status: str = "",
        title: str = "",
    ) -> dict[str, Any] | None:
        uid = int(user_id)
        rid = int(run_id)
        with self._lock:
            bus = self._bus(uid)
            if kind == "run_started":
                existing = bus.inflight.get(rid)
                if existing is not None:
                    return dict(existing)
            elif kind == "run_finished":
                if rid in bus.finished:
                    return None
            else:
                return None
            bus.next_id += 1
            event: dict[str, Any] = {
                "seq": bus.next_id,
                "kind": kind,
                "bot_id": int(bot_id),
                "run_id": rid,
            }
            if kind == "run_started":
                event["source"] = source or "message"
                event["created_at"] = created_at or ""
                event["status"] = "running"
                bus.inflight[rid] = event
            else:
                event["status"] = status or "failed"
                label = _short_label(title)
                if label:
                    event["title"] = label
                bus.inflight.pop(rid, None)
                if rid not in bus.finished:
                    bus.finished.add(rid)
                    bus.finished_order.append(rid)
                    while len(bus.finished_order) > _FINISHED_CAP:
                        dropped = bus.finished_order.popleft()
                        bus.finished.discard(dropped)
            bus.events.append(event)
            waiters = list(bus.waiters)
            snapshot = dict(event)
        for loop, waiter in waiters:
            if loop is None:
                waiter.set()
            elif not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(waiter.set)
                except RuntimeError:
                    pass  # subscriber loop closed concurrently
        return snapshot


def get_hub() -> UserEventHub:
    global _hub,_sql_hub
    from .mybot_user_event_store import enabled
    if enabled():
        if _sql_hub is None:_sql_hub=SqlUserEventHub()
        return _sql_hub
    if _hub is None:
        _hub = UserEventHub()
    return _hub


class SqlUserEventHub(UserEventHub):
    """Local wake-ups plus durable SQL cursors, shared by API replicas."""
    def publish(self,user_id,kind,**kwargs):
        from .mybot_user_event_store import publish
        # Finalization may already have atomically persisted this event. The
        # post-commit callback still schedules the existing idempotent pushes.
        return publish(user_id,kind,_return_existing=True,**kwargs)

    def history(self,user_id):
        from .mybot_user_event_store import history
        return history(user_id)

    def peek(self,user_id,after):
        from .mybot_user_event_store import latest
        cursor=latest(user_id)
        return int(after)>cursor,cursor

    def open_batch(self,user_id,after):
        from .mybot_user_event_store import open_batch
        return open_batch(user_id,after)

    def events_after(self,user_id,after):
        from .mybot_user_event_store import history
        return history(user_id,after)


def reset_user_event_hub() -> UserEventHub:
    """测试隔离。进行中的 SSE 仍拿着旧 hub。"""

    global _hub
    _hub = UserEventHub()
    return _hub


def publish_run_started(
    *,
    user_id: int,
    bot_id: int,
    run_id: int,
    source: str,
    created_at: str,
) -> dict[str, Any] | None:
    return get_hub().publish(
        user_id,
        "run_started",
        bot_id=bot_id,
        run_id=run_id,
        source=source or "message",
        created_at=created_at or "",
        status="running",
    )


def publish_run_finished(
    *,
    user_id: int,
    bot_id: int,
    run_id: int,
    status: str,
    title: str = "",
) -> dict[str, Any] | None:
    return get_hub().publish(
        user_id,
        "run_finished",
        bot_id=bot_id,
        run_id=run_id,
        status=status or "failed",
        title=title,
    )


def _short_label(value: Any, limit: int = 80) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def schedule_title_for_run(run_id: int) -> str:
    """关联定时任务的名称。没有任务、或读取失败时返回空。

    不读 answer / user_message，避免把对话正文放进用户级订阅。
    """

    try:
        from .db import get_conn, table_columns

        with get_conn() as conn:
            run_cols = table_columns(conn, "mybot_run") or set()
            if "schedule_task_id" not in run_cols:
                return ""
            row = conn.execute(
                "SELECT schedule_task_id FROM mybot_run WHERE id = ?",
                (int(run_id),),
            ).fetchone()
            if row is None or row["schedule_task_id"] is None:
                return ""
            task_id = int(row["schedule_task_id"])
            if task_id <= 0:
                return ""
            task_cols = table_columns(conn, "automation_task") or set()
            if "name" not in task_cols:
                return ""
            task = conn.execute(
                "SELECT name FROM automation_task WHERE id = ?",
                (task_id,),
            ).fetchone()
        if task is None:
            return ""
        return _short_label(task["name"])
    except Exception:  # noqa: BLE001 - 标题缺失时终态事件仍要发出
        logger.exception("mybot schedule title lookup failed run_id=%s", run_id)
        return ""


def _cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def backfill_running_runs(user_id: int) -> None:
    """连接时把库里仍在跑的 run 补进总线。重启后内存扇出是空的，靠这一下对齐 busy。"""

    try:
        from .db import get_conn, table_columns

        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            if "status" not in cols or "user_id" not in cols:
                return
            origin_expr = "origin" if "origin" in cols else "''"
            created_expr = "created_at" if "created_at" in cols else "''"
            rows = conn.execute(
                "SELECT id, bot_id, "
                f"{origin_expr} AS origin, {created_expr} AS created_at "
                "FROM mybot_run WHERE user_id = ? AND status IN ('running', 'queued')",
                (int(user_id),),
            ).fetchall()
        for row in rows:
            publish_run_started(
                user_id=int(user_id),
                bot_id=int(row["bot_id"]),
                run_id=int(row["id"]),
                source=_cell(row["origin"]).strip() or "message",
                created_at=_cell(row["created_at"]),
            )
    except Exception:  # noqa: BLE001 - 补拉失败时仍保持已有内存事件
        logger.exception("mybot running-run backfill failed user_id=%s", user_id)


def publish_run_started_from_row(run_id: int) -> None:
    """插入事务提交之后再读行。读失败或已经不是进行中都不挡主路径。"""

    try:
        from .db import get_conn, table_columns

        with get_conn() as conn:
            cols = table_columns(conn, "mybot_run") or set()
            origin_expr = "origin" if "origin" in cols else "''"
            created_expr = "created_at" if "created_at" in cols else "''"
            row = conn.execute(
                "SELECT id, user_id, bot_id, status, "
                f"{origin_expr} AS origin, {created_expr} AS created_at "
                "FROM mybot_run WHERE id = ?",
                (int(run_id),),
            ).fetchone()
        if row is None:
            return
        status = _cell(row["status"])
        if status not in {"running", "queued"}:
            return
        publish_run_started(
            user_id=int(row["user_id"]),
            bot_id=int(row["bot_id"]),
            run_id=int(row["id"]),
            source=_cell(row["origin"]).strip() or "message",
            created_at=_cell(row["created_at"]),
        )
    except Exception:  # noqa: BLE001 - 订阅失败不得挡住 run
        logger.exception("mybot run_started notify failed run_id=%s", run_id)


def publish_run_finished_for(
    *,
    run_id: int,
    user_id: int,
    bot_id: int,
    status: str,
) -> None:
    event = None
    try:
        event = publish_run_finished(
            user_id=int(user_id),
            bot_id=int(bot_id),
            run_id=int(run_id),
            status=str(status or ""),
            title=schedule_title_for_run(int(run_id)),
        )
    except Exception:  # noqa: BLE001 - 订阅失败不得挡住终态落库
        logger.exception("mybot run_finished notify failed run_id=%s", run_id)
        return
    if not event:
        return
    try:
        from .mybot_push import schedule_run_finished_push

        schedule_run_finished_push(
            run_id=int(run_id),
            user_id=int(user_id),
            bot_id=int(bot_id),
            status=str(status or ""),
            title=str(event.get("title") or ""),
        )
    except Exception:  # noqa: BLE001 - 推送失败不得挡住终态落库
        logger.exception("mybot web push schedule failed run_id=%s", run_id)
    try:
        from .invstbot_device_push import schedule_run_finished_device_push

        schedule_run_finished_device_push(
            run_id=int(run_id),
            user_id=int(user_id),
            bot_id=int(bot_id),
            status=str(status or ""),
            title=str(event.get("title") or ""),
        )
    except Exception:  # noqa: BLE001 - 推送失败不得挡住终态落库
        logger.exception("invstbot device push schedule failed run_id=%s", run_id)


def parse_after(request: Request) -> int:
    raw = request.headers.get("last-event-id") or request.query_params.get("after") or "0"
    try:
        return max(0, int(str(raw).strip() or "0"))
    except (TypeError, ValueError):
        return 0


def user_events_response(request: Request, user: dict) -> StreamingResponse:
    uid = int(user["id"])
    after = parse_after(request)
    # 响应头要带上库里仍在跑的 run，不能等生成器才补，否则重启后 cursor 会是 0。
    backfill_running_runs(uid)
    gap, cursor = get_hub().peek(uid, after)
    return StreamingResponse(
        iter_user_sse(uid, after),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Mybot-Events-Gap": "1" if gap else "0",
            "X-Mybot-Events-Cursor": str(cursor),
        },
    )


async def iter_user_sse(
    user_id: int,
    after: int = 0,
    *,
    ping_sec: float = _PING_SEC,
) -> AsyncIterator[str]:
    """先补开局事件，再用一条带高水位 seq 的 ping 让客户端续传，之后注释行保活。"""

    from .runtime_shutdown import is_shutting_down, register_shutdown_waiter

    if is_shutting_down():
        return
    hub = get_hub()
    uid = int(user_id)
    await asyncio.to_thread(backfill_running_runs, uid)
    if is_shutting_down():
        return
    waiter = asyncio.Event()
    hub.add_waiter(uid, waiter)
    unregister_shutdown = register_shutdown_waiter(waiter)
    try:
        batch, cursor, _gap_flag = await asyncio.to_thread(hub.open_batch,uid,max(0,int(after or 0)))
        emitted = 0
        for event in batch:
            if is_shutting_down():
                return
            yield encode_sse(event)
            emitted = max(emitted, int(event.get("seq") or 0))
        # 水位只用本进程高水位。客户端 after 超前（进程重启）时不能写回去，
        # 否则后续 seq 更小的新事件会被跳过，订阅卡死。
        last = max(emitted, int(cursor or 0))
        yield encode_sse({"seq": int(cursor or 0), "kind": "ping", "bot_id": 0})
        while not is_shutting_down():
            waiter.clear()
            pending = await asyncio.to_thread(hub.events_after,uid,last)
            if not pending:
                try:
                    await asyncio.wait_for(waiter.wait(), timeout=min(1.0,ping_sec) if isinstance(hub,SqlUserEventHub) else ping_sec)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                pending = await asyncio.to_thread(hub.events_after,uid,last)
            for event in pending:
                if is_shutting_down():
                    return
                seq = int(event.get("seq") or 0)
                if seq <= last:
                    continue
                yield encode_sse(event)
                last = seq
    finally:
        unregister_shutdown()
        hub.remove_waiter(uid, waiter)
