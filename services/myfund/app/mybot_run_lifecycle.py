"""Durable MyBot execution leases; safe across workers and rolling restarts."""
from __future__ import annotations

import asyncio
import logging
import uuid
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import timedelta

from .db import get_conn, table_columns, transaction_scope, _is_mysql_conn
from .time_semantics import format_utc_storage, utc_now

logger = logging.getLogger(__name__)
RUN_LEASE_SECONDS = 300
RUN_HEARTBEAT_SECONDS = 30
RUN_CANCEL_CHECK_SECONDS = 1
RUN_SWEEP_SECONDS = 30
# Old-version workers do not renew leases. Only their very old, unleased rows
# are recoverable during a rolling deployment, never newly submitted work.
LEGACY_RUN_TIMEOUT_SECONDS = 24 * 60 * 60
RUN_INTERRUPTED_ERROR = "服务执行已中断，请重新发送消息。"
LEGACY_QUEUE_EXPIRED_ERROR = "排队已超过24小时，请重新发送消息。"
RUN_CANCELLED_ERROR = "用户停止本轮工作"
_LEGACY_EXECUTION = ContextVar("mybot_legacy_execution", default=None)
_ACTIVE_LEGACY: dict[int, tuple[str, asyncio.Task]] = {}


def bind_legacy_execution(run_id: int, owner: str):
    return _LEGACY_EXECUTION.set((int(run_id), str(owner)))


def reset_legacy_execution(token):
    _LEGACY_EXECUTION.reset(token)


@contextmanager
def detached_legacy_execution():
    """Independent runs/summaries must not inherit a finished parent lease."""
    token = _LEGACY_EXECUTION.set(None)
    try:
        yield
    finally:
        _LEGACY_EXECUTION.reset(token)


def legacy_execution_owner(run_id: int):
    binding = _LEGACY_EXECUTION.get()
    return binding[1] if binding and binding[0] == int(run_id) else None


def assert_legacy_execution_active(run_id=None, *, locking=False):
    """No-op outside V1 execution; fail closed before the next model/tool I/O."""
    binding = _LEGACY_EXECUTION.get()
    if not binding or (run_id is not None and binding[0] != int(run_id)):
        return
    with get_conn() as conn:
        suffix = " FOR UPDATE" if locking and _is_mysql_conn(conn) else ""
        if locking:
            owned = conn.execute("SELECT user_id,bot_id FROM mybot_run WHERE id=?", (binding[0],)).fetchone()
            if owned is not None:
                conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?" + suffix,
                             (owned["bot_id"], owned["user_id"])).fetchone()
        row = conn.execute("SELECT status,execution_owner FROM mybot_run WHERE id=?" + suffix, (binding[0],)).fetchone()
    if row is None or row["status"] != "running" or row["execution_owner"] != binding[1]:
        # BaseException intentionally escapes model/tool retry and error wrappers.
        raise asyncio.CancelledError("MyBot execution lease was revoked")


def register_legacy_task(run_id, owner, task):
    _ACTIVE_LEGACY[int(run_id)] = (owner, task)


def unregister_legacy_task(run_id, owner):
    current = _ACTIVE_LEGACY.get(int(run_id))
    if current and current[0] == owner:
        _ACTIVE_LEGACY.pop(int(run_id), None)


def interrupt_legacy_run(run_id):
    current = _ACTIVE_LEGACY.get(int(run_id))
    if current and not current[1].done():
        current[1].cancel()


class LegacyCancelNotFound(Exception):
    pass


class LegacyCancelRequiresPlan(Exception):
    pass


def cancel_legacy_run(uid: int, bid: int, rid: int):
    """One owned V1 run, idempotent; V2 must use its versioned control API."""
    with transaction_scope() as conn:
        suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
        bot = conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?" + suffix, (bid, uid)).fetchone()
        row = conn.execute("SELECT * FROM mybot_run WHERE id=? AND user_id=? AND bot_id=?" + suffix,
                           (rid, uid, bid)).fetchone() if bot is not None else None
        if row is None:
            raise LegacyCancelNotFound("运行不存在")
        if table_columns(conn, "mybot_turn_state") and conn.execute(
                "SELECT run_id FROM mybot_turn_state WHERE run_id=?", (rid,)).fetchone():
            raise LegacyCancelRequiresPlan("该回合需要使用带计划版本的控制操作")
        if row["status"] not in {"running", "queued"}:
            return dict(row), False
        # Only already-published answer deltas are retained. Never take draft
        # text from the caller or promote private thinking to a public answer.
        answer = str(row["answer"] or "")
        if not answer:
            from .mybot_stream import load_run_stream
            events, _ = load_run_stream(rid)
            for event in events:
                if event.get("kind") == "answer_reset":
                    answer = ""
                elif event.get("kind") == "answer_delta":
                    answer = (answer + str(event.get("text") or ""))[:200_000]
        conn.execute("UPDATE mybot_run SET status='cancelled',answer=?,error=?,finished_at=?,execution_owner=NULL,execution_lease_until=NULL WHERE id=? AND user_id=? AND bot_id=? AND status IN ('running','queued')",
                     (answer, RUN_CANCELLED_ERROR, format_utc_storage(), rid, uid, bid))
        from .mybot_wake import prevent_cancelled_one_shot
        prevent_cancelled_one_shot(conn, rid)
        return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone()), True


def _legacy_queue_cutoff() -> str:
    return format_utc_storage(utc_now() - timedelta(seconds=LEGACY_RUN_TIMEOUT_SECONDS))


def queued_lease_until() -> str:
    return format_utc_storage(utc_now() + timedelta(seconds=RUN_LEASE_SECONDS))


def reserve_queued_run(run_id: int) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE mybot_run SET execution_lease_until = ? "
            "WHERE id = ? AND status = 'running' AND execution_owner IS NULL",
            (queued_lease_until(), int(run_id)),
        )


def claim_run(run_id: int) -> str | None:
    owner = uuid.uuid4().hex
    with transaction_scope() as conn:
        row = conn.execute("SELECT user_id,bot_id FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
        if row is None:
            return None
        if table_columns(conn, "mybot_turn_state"):
            # Serialize legacy claims with the V2 per-Bot slot on a rolling
            # rollout; never run two coordinators for the same Bot concurrently.
            conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?" + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
                         (row["bot_id"], row["user_id"])).fetchone()
            busy = conn.execute("SELECT run_id FROM mybot_turn_state WHERE user_id=? AND bot_id=? AND phase IN ('planning','running','finalizing') AND lease_until > ? LIMIT 1" + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
                                (row["user_id"], row["bot_id"], format_utc_storage())).fetchone()
            earlier = conn.execute("SELECT run_id FROM mybot_turn_state WHERE user_id=? AND bot_id=? AND phase='queued' AND run_id<? AND expires_at>? LIMIT 1" + (" FOR UPDATE" if _is_mysql_conn(conn) else ""),
                                   (row["user_id"], row["bot_id"], int(run_id), format_utc_storage())).fetchone()
            if busy or earlier:
                # A rollback can submit V1 while a pinned V2 still owns this
                # Bot. Persist the wait instead of losing the sole dispatch or
                # letting its five-minute execution reservation look orphaned.
                conn.execute("UPDATE mybot_run SET status='queued',execution_lease_until=NULL WHERE id=? AND status='running' AND execution_owner IS NULL AND NOT EXISTS (SELECT 1 FROM mybot_turn_state t WHERE t.run_id=mybot_run.id)",
                             (int(run_id),))
                return None
        changed = conn.execute(
            "UPDATE mybot_run SET status='running', execution_owner = ?, execution_lease_until = ? "
            "WHERE id = ? AND execution_owner IS NULL AND "
            "(status = 'running' OR (status='queued' AND created_at>?))",
            (owner, queued_lease_until(), int(run_id), _legacy_queue_cutoff()),
        ).rowcount
    return owner if changed == 1 else None


def legacy_queue_candidates(uid=None, bid=None, limit=50):
    """One durable V1 queue head per Bot, including after feature rollback."""
    clauses = ["r.status='queued'", "r.execution_owner IS NULL", "r.created_at>?", "b.enabled=1",
               "NOT EXISTS (SELECT 1 FROM mybot_run older WHERE older.user_id=r.user_id AND older.bot_id=r.bot_id AND older.status='queued' AND older.execution_owner IS NULL AND older.id<r.id AND older.created_at>? AND NOT EXISTS (SELECT 1 FROM mybot_turn_state pinned WHERE pinned.run_id=older.id))",
               "NOT EXISTS (SELECT 1 FROM mybot_turn_state pinned WHERE pinned.run_id=r.id)",
               "NOT EXISTS (SELECT 1 FROM mybot_turn_state active WHERE active.user_id=r.user_id AND active.bot_id=r.bot_id AND active.phase IN ('planning','running','finalizing') AND active.lease_until>?)"]
    values = [_legacy_queue_cutoff(), _legacy_queue_cutoff(), format_utc_storage()]
    if uid is not None:
        clauses.append("r.user_id=?"); values.append(int(uid))
    if bid is not None:
        clauses.append("r.bot_id=?"); values.append(int(bid))
    values.append(max(1, min(200, int(limit))))
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return []  # This queue exists only alongside the additive V2 schema.
        return [dict(row) for row in conn.execute(
            "SELECT r.id AS run_id,r.user_id,r.bot_id FROM mybot_run r JOIN mybot b ON b.id=r.bot_id AND b.user_id=r.user_id WHERE "
            + " AND ".join(clauses) + " ORDER BY r.id LIMIT ?", tuple(values)).fetchall()]


def recover_expired_legacy_queue() -> int:
    """Waiting does not renew the fixed created-at plus 24-hour lifetime."""
    cutoff, now = _legacy_queue_cutoff(), format_utc_storage()
    expired = ("status='queued' AND execution_owner IS NULL AND created_at<=? "
               "AND NOT EXISTS (SELECT 1 FROM mybot_turn_state t WHERE t.run_id=mybot_run.id)")
    with get_conn() as conn:
        if not table_columns(conn, "mybot_turn_state"):
            return 0
        rows = conn.execute("SELECT id,user_id,bot_id FROM mybot_run WHERE " + expired, (cutoff,)).fetchall()
    recovered = 0
    for row in rows:
        with get_conn() as conn:
            changed = conn.execute(
                "UPDATE mybot_run SET status='failed',error=?,finished_at=?,execution_lease_until=NULL WHERE id=? AND " + expired,
                (LEGACY_QUEUE_EXPIRED_ERROR, now, int(row["id"]), cutoff)).rowcount
        if changed != 1:
            continue
        recovered += 1
        from .mybot_events import publish_run_finished_for
        from .mybot_stream import invalidate_run_stream
        from .mybot_wake import finalize_schedule_wake
        invalidate_run_stream(int(row["id"]))
        finalize_schedule_wake(int(row["id"]), "failed")
        publish_run_finished_for(run_id=int(row["id"]), user_id=int(row["user_id"]),
                                 bot_id=int(row["bot_id"]), status="failed")
    return recovered


def renew_run(run_id: int, owner: str) -> bool:
    with get_conn() as conn:
        changed = conn.execute(
            "UPDATE mybot_run SET execution_lease_until = ? "
            "WHERE id = ? AND execution_owner = ? AND status = 'running'",
            (queued_lease_until(), int(run_id), owner),
        ).rowcount
        if changed == 0:
            # MySQL reports changed rows, not matched rows. A renewal in the
            # same DATETIME second may be a no-op without losing ownership.
            return conn.execute(
                "SELECT id FROM mybot_run WHERE id = ? AND execution_owner = ? AND status = 'running'",
                (int(run_id), owner),
            ).fetchone() is not None
    return changed == 1


def _legacy_run_is_owned(run_id, owner):
    with get_conn() as conn:
        row = conn.execute("SELECT status,execution_owner FROM mybot_run WHERE id=?", (int(run_id),)).fetchone()
    return row is not None and row["status"] == "running" and row["execution_owner"] == owner


async def heartbeat_run(run_id: int, owner: str, parent: asyncio.Task) -> None:
    since_renew = 0
    while True:
        await asyncio.sleep(RUN_CANCEL_CHECK_SECONDS)
        try:
            since_renew += RUN_CANCEL_CHECK_SECONDS
            if since_renew >= RUN_HEARTBEAT_SECONDS:
                renewed = await asyncio.to_thread(renew_run, run_id, owner)
                since_renew = 0
            else:
                renewed = await asyncio.to_thread(_legacy_run_is_owned, run_id, owner)
        except Exception:
            logger.warning("mybot lease renew failed run_id=%s", run_id, exc_info=True)
            continue
        if not renewed:
            parent.cancel()
            return


def recover_orphaned_runs() -> int:
    """Only expired leases are orphaned; live leases in other workers are safe.

    Compare-and-set repeats the expiry predicate after selecting candidates, so
    a heartbeat racing the sweep cannot be overwritten by a stale snapshot.
    """
    now = format_utc_storage()
    legacy_cutoff = format_utc_storage(utc_now() - timedelta(seconds=LEGACY_RUN_TIMEOUT_SECONDS))
    expired = (
        "status = 'running' AND ((execution_lease_until IS NOT NULL AND execution_lease_until < ?) "
        "OR (execution_lease_until IS NULL AND created_at < ?))"
    )
    with get_conn() as conn:
        # V2 owns its recovery protocol/checkpoints; it is never downgraded to
        # the legacy "resend your message" failure on a lease timeout.
        if table_columns(conn, "mybot_turn_state"):
            expired += " AND NOT EXISTS (SELECT 1 FROM mybot_turn_state t WHERE t.run_id=mybot_run.id)"
        rows = conn.execute(
            "SELECT id, user_id, bot_id FROM mybot_run WHERE " + expired,
            (now, legacy_cutoff),
        ).fetchall()
    recovered = 0
    for row in rows:
        with get_conn() as conn:
            changed = conn.execute(
                "UPDATE mybot_run SET status = 'failed', error = ?, finished_at = ?, "
                "execution_owner = NULL, execution_lease_until = NULL WHERE id = ? AND " + expired,
                (RUN_INTERRUPTED_ERROR, now, int(row["id"]), now, legacy_cutoff),
            ).rowcount
        if changed != 1:
            continue
        recovered += 1
        from .mybot_wake import finalize_schedule_wake
        from .mybot_events import publish_run_finished_for
        from .mybot_stream import invalidate_run_stream

        invalidate_run_stream(int(row["id"]))
        finalize_schedule_wake(int(row["id"]), "failed")
        publish_run_finished_for(
            run_id=int(row["id"]), user_id=int(row["user_id"]),
            bot_id=int(row["bot_id"]), status="failed",
        )
    return recovered
