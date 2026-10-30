"""Durable MyBot execution leases; safe across workers and rolling restarts."""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta

from .db import get_conn
from .time_semantics import format_utc_storage, utc_now

logger = logging.getLogger(__name__)
RUN_LEASE_SECONDS = 300
RUN_HEARTBEAT_SECONDS = 30
RUN_SWEEP_SECONDS = 30
# Old-version workers do not renew leases. Only their very old, unleased rows
# are recoverable during a rolling deployment, never newly submitted work.
LEGACY_RUN_TIMEOUT_SECONDS = 24 * 60 * 60
RUN_INTERRUPTED_ERROR = "服务执行已中断，请重新发送消息。"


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
    with get_conn() as conn:
        changed = conn.execute(
            "UPDATE mybot_run SET execution_owner = ?, execution_lease_until = ? "
            "WHERE id = ? AND status = 'running' AND execution_owner IS NULL",
            (owner, queued_lease_until(), int(run_id)),
        ).rowcount
    return owner if changed == 1 else None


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


async def heartbeat_run(run_id: int, owner: str, parent: asyncio.Task) -> None:
    while True:
        await asyncio.sleep(RUN_HEARTBEAT_SECONDS)
        try:
            renewed = await asyncio.to_thread(renew_run, run_id, owner)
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
