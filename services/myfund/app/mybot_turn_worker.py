"""Version-pinned V2 workers; transport disconnects never cancel work."""
from __future__ import annotations

import asyncio
import logging

from .db import get_conn, table_columns, transaction_scope
from .mybot_turn_context import bind_turn_controller, reset_turn_controller
from .mybot_turn_controller import TurnController
from .mybot_harness_binding import is_legacy_run, legacy_run_predicate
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


def prepare_new_turn(run_id, *, allow_new_runtime=False):
    """Pin an unowned live run to a WorkTurn; every MyBot run executes as one."""
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return
        row = conn.execute("SELECT * FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
        if row is not None and not is_legacy_run(conn, run_id):
            return
    if row is None or row["status"] not in {"running", "queued"} or row["execution_owner"]:
        return
    if plan_for_run(row) is None:
        from .mybot_turn_store import _owned
        with transaction_scope() as conn:
            current = _owned(conn, int(row["user_id"]), int(row["bot_id"]), int(run_id), locking=True)
            if not is_legacy_run(conn, run_id, locking=True):
                return
            if current["status"] not in {"running", "queued"} or current["execution_owner"]:
                return
            if allow_new_runtime:
                from .service_role import admit_new_run
                admit_new_run(conn,user_id=int(row["user_id"]),bot_id=int(row["bot_id"]),run_id=int(run_id),
                              text=str(row["user_message"] or ""),origin=str(row["origin"] or "message"))
            else:
                ensure_turn(int(row["user_id"]), int(row["bot_id"]), int(run_id),
                            text=str(row["user_message"] or ""), origin=str(row["origin"] or "message"))
            conn.execute("UPDATE mybot_run SET status='queued' WHERE id=? AND status IN ('running','queued') AND execution_owner IS NULL", (int(run_id),))


def adopt_unpinned_runs() -> int:
    """Bring runs persisted without a WorkTurn row under V2.

    Unowned rows (queued before the upgrade, or a fresh submission whose
    enqueue has not pinned it yet) are pinned and join the V2 queue unless
    they are older than a WorkTurn may live. Rows owned by a pre-upgrade
    worker cannot be resumed; once that lease expires they are interrupted.
    """
    from datetime import timedelta

    from . import config
    from .mybot_run_lifecycle import QUEUE_EXPIRED_ERROR, RUN_INTERRUPTED_ERROR
    from .time_semantics import format_utc_storage, parse_timestamp, utc_now
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return 0
        rows = [dict(row) for row in conn.execute(
            "SELECT id,user_id,bot_id,execution_owner,created_at FROM mybot_run r WHERE status IN ('running','queued') "
            "AND NOT EXISTS (SELECT 1 FROM mybot_turn_state t WHERE t.run_id=r.id) AND "
            + legacy_run_predicate(conn, "r.id") + " ORDER BY id").fetchall()]
    now = format_utc_storage()
    cutoff = utc_now() - timedelta(seconds=config.MYBOT_WORK_TURN_EXPIRES_SECONDS)
    handled = 0
    for row in rows:
        run_id = int(row["id"])
        if row["execution_owner"]:
            handled += _fail_unpinned(row, RUN_INTERRUPTED_ERROR, now,
                                      "execution_owner=? AND (execution_lease_until IS NULL OR execution_lease_until < ?)",
                                      (row["execution_owner"], now))
            continue
        created = parse_timestamp(row["created_at"])
        if created is not None and created < cutoff:
            handled += _fail_unpinned(row, QUEUE_EXPIRED_ERROR, now, "execution_owner IS NULL", ())
            continue
        try:
            prepare_new_turn(run_id)
            handled += 1
        except Exception:
            logger.warning("work-turn adoption failed run_id=%s", run_id, exc_info=True)
    return handled


def _fail_unpinned(row, error, now, guard, guard_values) -> int:
    run_id = int(row["id"])
    from .mybot_turn_store import _owned
    with transaction_scope() as conn:
        _owned(conn, int(row["user_id"]), int(row["bot_id"]), run_id, locking=True)
        if not is_legacy_run(conn, run_id, locking=True):
            return 0
        changed = conn.execute(
            "UPDATE mybot_run SET status='failed',error=?,finished_at=?,execution_owner=NULL,execution_lease_until=NULL "
            "WHERE id=? AND status IN ('running','queued') AND " + guard + " "
            "AND NOT EXISTS (SELECT 1 FROM mybot_turn_state t WHERE t.run_id=mybot_run.id)",
            (error, now, run_id, *guard_values)).rowcount
    if changed != 1:
        return 0
    from .mybot_events import publish_run_finished_for
    from .mybot_stream import invalidate_run_stream
    from .mybot_wake import finalize_schedule_wake
    invalidate_run_stream(run_id)
    finalize_schedule_wake(run_id, "failed")
    publish_run_finished_for(run_id=run_id, user_id=int(row["user_id"]), bot_id=int(row["bot_id"]), status="failed")
    return 1


def _queue_heads(uid=None, bid=None):
    """SQL-only phase; callers dispatch returned heads on their event loop."""
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return []
    # Only dispatch each Bot's oldest eligible head in this pass.
    heads = {}
    for row in queue_candidates(uid=uid, bid=bid):
        key = (int(row["user_id"]), int(row["bot_id"]))
        if key not in heads or int(row["run_id"]) < int(heads[key]["run_id"]):
            heads[key] = row
    return sorted(heads.values(), key=lambda item: int(item["run_id"]))


async def drain_queue(uid=None, bid=None):
    from .service_role import current_role
    if current_role() not in {"combined","control"}:return
    from .mybot import _prepare_run_enqueue, enqueue_mybot_run
    # Locks/connection waits cannot monopolize asyncio. Enqueue must remain on
    # this loop because it creates supervised asyncio tasks, not thread tasks.
    for row in await asyncio.to_thread(_queue_heads, uid, bid):
        await asyncio.to_thread(_prepare_run_enqueue, int(row["run_id"]))
        enqueue_mybot_run(int(row["run_id"]), name=f"mybot-turn-{row['run_id']}", _prepared=True)


def _recover_work_turns():
    from .mybot_events import publish_run_finished_for
    from .mybot_stream import invalidate_run_stream
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return
    adopt_unpinned_runs()
    for row in requeue_expired():
        invalidate_run_stream(int(row["run_id"]))
        plan = get_turn(row["user_id"], row["bot_id"], row["run_id"])
        if plan["phase"] == "partial":
            publish_run_finished_for(run_id=row["run_id"], user_id=row["user_id"], bot_id=row["bot_id"], status="partial")


async def recover_and_drain():
    from .service_role import require_control_consumer
    require_control_consumer()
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
        if row is not None and not is_legacy_run(conn, run_id):
            return None, None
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
    """Own every exit of one run, including queueing; False if nothing to run."""
    from .service_role import require_control_consumer
    require_control_consumer()
    from .mybot import _execute_mybot_run

    row, plan = await asyncio.to_thread(_load_work_turn, run_id)
    if row is None:
        return False
    if plan is None:
        await asyncio.to_thread(prepare_new_turn, int(run_id))
        row, plan = await asyncio.to_thread(_load_work_turn, run_id)
        if row is None or plan is None:
            return False
    uid, bid = int(row["user_id"]), int(row["bot_id"])
    lease = await _claim_work_turn(uid, bid, int(run_id))
    if lease is None:
        return True
    ctrl = TurnController.from_lease(uid, bid, int(run_id), lease, on_change=publish_plan)
    ctrl.information_time = str(row["created_at"] or "")
    from .agent_lease import supervise_run
    supervised = _WorkTurnLease(ctrl, uid, bid, run_id)
    await supervise_run(supervised, lambda: _execute_mybot_run(int(run_id), supervised.sink))
    return True
