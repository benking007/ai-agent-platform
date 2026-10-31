"""Version-pinned V2 workers; transport disconnects never cancel work."""
from __future__ import annotations

import asyncio
import logging

from .db import get_conn, table_columns, transaction_scope
from .mybot_turn_context import bind_turn_controller, reset_turn_controller, work_turn_enabled
from .mybot_turn_controller import TurnController
from .mybot_turn_store import (TurnConflict, claim_turn, ensure_turn, get_turn,
                               queue_candidates, release_slot, requeue_expired)

logger = logging.getLogger(__name__)
_ACTIVE: dict[int, asyncio.Task] = {}


def plan_for_run(row):
    """Read-only owned projection; rollback flags do not hide pinned turns."""
    if row is None:
        return None
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return None
        found = conn.execute("SELECT 1 FROM mybot_turn_state WHERE run_id=? AND user_id=? AND bot_id=?",
                             (int(row["id"]), int(row["user_id"]), int(row["bot_id"]))).fetchone()
    return get_turn(int(row["user_id"]), int(row["bot_id"]), int(row["id"])) if found else None


def publish_plan(plan):
    # Plans are authoritative in SQL and have an independent cursor. Do not let
    # a control callback reuse/overwrite an old answer-stream memory bucket.
    from .mybot_stream import _kick
    _kick(int(plan["run_id"]))


def interrupt_local(run_id):
    task = _ACTIVE.get(int(run_id))
    if task is not None and not task.done():
        task.cancel()


def prepare_new_turn(run_id):
    """Pin version on submission, never retroactively in a recovery worker."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
    if row is None or row["status"] != "running" or row["execution_owner"]:
        return
    if work_turn_enabled(row["bot_id"]) and plan_for_run(row) is None:
        from .mybot_turn_store import _owned
        with transaction_scope() as conn:
            current = _owned(conn, int(row["user_id"]), int(row["bot_id"]), int(run_id), locking=True)
            if current["status"] != "running" or current["execution_owner"]:
                return
            ensure_turn(int(row["user_id"]), int(row["bot_id"]), int(run_id),
                        text=str(row["user_message"] or ""), origin=str(row["origin"] or "message"))
            conn.execute("UPDATE mybot_run SET status='queued' WHERE id=? AND status='running' AND execution_owner IS NULL", (int(run_id),))


def _queue_heads(uid=None, bid=None):
    """SQL-only phase; callers dispatch returned heads on their event loop.

    A rollback may leave pinned V2 work even when new V2 submissions are off.
    Inspect the additive schema, not the rollout flag, without trying to create
    it on a runtime user's connection. Old databases can still serve legacy.
    """
    from .mybot_run_lifecycle import legacy_queue_candidates
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return []
    # Both versions share the same submission order on a Bot during rollout
    # and rollback. Only dispatch its oldest eligible head in this pass.
    heads = {}
    for row in [*queue_candidates(uid=uid, bid=bid), *legacy_queue_candidates(uid=uid, bid=bid)]:
        key = (int(row["user_id"]), int(row["bot_id"]))
        if key not in heads or int(row["run_id"]) < int(heads[key]["run_id"]):
            heads[key] = row
    return sorted(heads.values(), key=lambda item: int(item["run_id"]))


async def drain_queue(uid=None, bid=None):
    from .mybot import _prepare_run_enqueue, enqueue_mybot_run
    # Locks/connection waits cannot monopolize asyncio. Enqueue must remain on
    # this loop because it creates supervised asyncio tasks, not thread tasks.
    for row in await asyncio.to_thread(_queue_heads, uid, bid):
        await asyncio.to_thread(_prepare_run_enqueue, int(row["run_id"]))
        enqueue_mybot_run(int(row["run_id"]), name=f"mybot-turn-{row['run_id']}", _prepared=True)


def _recover_work_turns():
    from .mybot_events import publish_run_finished_for
    from .mybot_run_lifecycle import recover_expired_legacy_queue
    from .mybot_stream import invalidate_run_stream
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return
    recover_expired_legacy_queue()
    for row in requeue_expired():
        invalidate_run_stream(int(row["run_id"]))
        plan = get_turn(row["user_id"], row["bot_id"], row["run_id"])
        if plan["phase"] == "partial":
            publish_run_finished_for(run_id=row["run_id"], user_id=row["user_id"], bot_id=row["bot_id"], status="partial")


async def recover_and_drain():
    # Include every recovery lookup/write/notification SQL in the worker phase.
    # Do not move drain_queue itself into a thread: its enqueue is loop-owned.
    await asyncio.to_thread(_recover_work_turns)
    await drain_queue()


def _heartbeat_state(ctrl, renew=False):
    """One synchronous lease check, including snapshot and renewal SQL."""
    plan = ctrl.snapshot()
    if plan["phase"] not in {"planning", "running", "finalizing"}:
        return False
    if renew:
        ctrl.heartbeat()
    with get_conn() as conn:
        row = conn.execute("SELECT execution_owner,fencing_token FROM mybot_turn_state WHERE run_id=?",
                           (ctrl.run_id,)).fetchone()
    return bool(row and row["execution_owner"] == ctrl.owner
                and int(row["fencing_token"]) == ctrl.fencing_token)


async def _heartbeat(ctrl, parent):
    tick = 0
    while True:
        await asyncio.sleep(1)
        try:
            tick += 1
            active = await asyncio.to_thread(_heartbeat_state, ctrl, tick >= 20)
            if tick >= 20:
                tick = 0
            if not active:
                parent.cancel()
                return
        except TurnConflict:
            parent.cancel()
            return
        except Exception:
            logger.warning("work-turn heartbeat unavailable run_id=%s", ctrl.run_id, exc_info=True)


def _load_work_turn(run_id):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
    if row is None:
        return None, None
    return dict(row), plan_for_run(row)


async def _claim_work_turn(uid, bid, run_id):
    # Cancellation cannot stop a synchronous SQL statement already in a worker
    # thread. Keep ownership of its result so shutdown cannot strand a newly
    # acquired lease before the execution try/finally has started.
    task = asyncio.create_task(asyncio.to_thread(claim_turn, uid, bid, int(run_id)))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        lease = await task
        if lease is not None:
            try:
                await asyncio.to_thread(release_slot, uid, bid, int(run_id),
                    lease.get("owner") or lease["execution_owner"], lease["fencing_token"], phase="queued")
            except TurnConflict:
                pass
        raise


async def execute_work_turn(run_id):
    """False means legacy; True means V2 owns all exits, including queueing."""
    from .mybot import _execute_mybot_run, _finish_run
    from .mybot_stream import RunEventSink

    row, plan = await asyncio.to_thread(_load_work_turn, run_id)
    if row is None:
        return False
    if plan is None:
        return False
    uid, bid = int(row["user_id"]), int(row["bot_id"])
    from .mybot_run_lifecycle import legacy_queue_candidates
    legacy_heads = await asyncio.to_thread(legacy_queue_candidates, uid=uid, bid=bid, limit=1)
    if legacy_heads and int(legacy_heads[0]["run_id"]) < int(run_id):
        await drain_queue(uid, bid)
        return True
    lease = await _claim_work_turn(uid, bid, int(run_id))
    if lease is None:
        return True
    ctrl = TurnController.from_lease(uid, bid, int(run_id), lease, on_change=publish_plan)
    ctrl.information_time = str(row["created_at"] or "")
    parent = asyncio.current_task()
    _ACTIVE[int(run_id)] = parent
    token = bind_turn_controller(ctrl, user_id=uid, bot_id=bid, run_id=run_id)
    sink = RunEventSink(int(run_id), controller=ctrl)
    heartbeat = asyncio.create_task(_heartbeat(ctrl, parent), name=f"work-turn-lease-{run_id}")
    try:
        await sink.aopen(execution="local")
        publish_plan(await asyncio.to_thread(ctrl.snapshot))
        await _execute_mybot_run(int(run_id), sink)
    except asyncio.CancelledError:
        try:
            await asyncio.to_thread(release_slot, uid, bid, int(run_id), ctrl.owner, ctrl.fencing_token, phase="queued")
        except TurnConflict:
            pass
        raise
    except TurnConflict:
        pass
    except Exception as exc:
        logger.exception("work-turn execution failed run_id=%s", run_id)
        try:
            await asyncio.to_thread(_finish_run, int(run_id), status="failed", error=str(exc))
        except TurnConflict:
            pass
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        try:
            await sink.aclose_from_row()
        finally:
            reset_turn_controller(token)
            if _ACTIVE.get(int(run_id)) is parent:
                _ACTIVE.pop(int(run_id), None)
        await drain_queue(uid, bid)
    return True
