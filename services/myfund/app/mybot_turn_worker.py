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
_LEASE_CHECK_SECONDS = 1
_LEASE_RENEW_SECONDS = 20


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


def _lease_check(ctrl, renew):
    from .agent_lease import LeaseLost
    try:
        return _heartbeat_state(ctrl, renew)
    except TurnConflict as exc:
        raise LeaseLost(str(exc)) from exc


async def _heartbeat(ctrl, parent):
    from .agent_lease import heartbeat_loop
    await heartbeat_loop(lambda renew: _lease_check(ctrl, renew), parent,
                         interval_sec=_LEASE_CHECK_SECONDS, renew_every_sec=_LEASE_RENEW_SECONDS,
                         label=f"work-turn-lease-{ctrl.run_id}")


def _load_work_turn(run_id):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
    if row is None:
        return None, None
    return dict(row), plan_for_run(row)


async def _release_cancelled_claim(uid, bid, run_id, lease):
    try:
        await asyncio.to_thread(release_slot, uid, bid, int(run_id),
            lease.get("owner") or lease["execution_owner"], lease["fencing_token"], phase="queued")
    except TurnConflict:
        pass


async def _claim_work_turn(uid, bid, run_id):
    from .agent_lease import claim_shielded
    return await claim_shielded(
        lambda: claim_turn(uid, bid, int(run_id)),
        on_cancelled_claim=lambda lease: _release_cancelled_claim(uid, bid, run_id, lease),
    )


class _WorkTurnLease:
    """WorkTurn V2 fence driven by the harness supervisor; plans stay in the controller."""

    def __init__(self, ctrl, uid, bid, run_id):
        from .mybot_stream import RunEventSink
        self.ctrl, self.uid, self.bid, self.run_id = ctrl, uid, bid, int(run_id)
        self.label = f"work-turn-lease-{int(run_id)}"
        self.interval_sec = _LEASE_CHECK_SECONDS
        self.renew_every_sec = _LEASE_RENEW_SECONDS
        self.sink = RunEventSink(int(run_id), controller=ctrl)
        self._token = None
        self._task = None

    def check(self, renew):
        return _lease_check(self.ctrl, renew)

    async def started(self):
        self._task = asyncio.current_task()
        _ACTIVE[self.run_id] = self._task
        self._token = bind_turn_controller(self.ctrl, user_id=self.uid, bot_id=self.bid, run_id=self.run_id)
        await self.sink.aopen(execution="local")
        publish_plan(await asyncio.to_thread(self.ctrl.snapshot))

    async def interrupted(self):
        try:
            await asyncio.to_thread(release_slot, self.uid, self.bid, self.run_id,
                                    self.ctrl.owner, self.ctrl.fencing_token, phase="queued")
        except TurnConflict:
            pass

    async def failed(self, exc):
        from .mybot import _finish_run
        await asyncio.to_thread(_finish_run, self.run_id, status="failed", error=str(exc))

    def is_conflict(self, exc):
        return isinstance(exc, TurnConflict)

    async def closed(self):
        try:
            await self.sink.aclose_from_row()
        finally:
            if self._token is not None:
                reset_turn_controller(self._token)
            if self._task is not None and _ACTIVE.get(self.run_id) is self._task:
                _ACTIVE.pop(self.run_id, None)
        await drain_queue(self.uid, self.bid)


async def execute_work_turn(run_id):
    """False means legacy; True means V2 owns all exits, including queueing."""
    from .mybot import _execute_mybot_run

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
    from .agent_lease import supervise_run
    supervised = _WorkTurnLease(ctrl, uid, bid, run_id)
    await supervise_run(supervised, lambda: _execute_mybot_run(int(run_id), supervised.sink))
    return True
