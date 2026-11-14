# -*- coding: utf-8 -*-
"""Durable-run lifecycle owned by the harness (harness H3).

A persisted run is executed under exactly one lease: claim it, keep it alive
with a heartbeat, cancel the run task when the lease is lost, and finalize on
every exit path.  MyBot has two lease *stores* (the legacy ``mybot_run`` row
lease and the WorkTurn V2 ``mybot_turn_state`` fence); both now run through
:func:`supervise_run`, so cancellation, heartbeat and finalization semantics
live in one place.  Plan/task acceptance stays in the WorkTurn strategy.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class LeaseLost(Exception):
    """The store reports that another owner or fence now holds the run."""


async def claim_shielded(
    claim: Callable[[], T | None],
    *,
    on_cancelled_claim: Callable[[T], Awaitable[None]],
) -> T | None:
    """Run a blocking claim in a thread without ever stranding its result.

    Cancellation cannot stop a SQL statement already running in a worker
    thread.  If the awaiting task is cancelled, wait for the claim to commit
    and hand any acquired lease to ``on_cancelled_claim`` before re-raising.
    """
    task = asyncio.create_task(asyncio.to_thread(claim))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        lease = await task
        if lease is not None:
            await on_cancelled_claim(lease)
        raise


async def heartbeat_loop(
    check: Callable[[bool], bool],
    parent: asyncio.Task,
    *,
    interval_sec: float,
    renew_every_sec: float,
    label: str,
) -> None:
    """Poll lease ownership; renew periodically; cancel ``parent`` on loss.

    ``check(renew)`` runs in a thread.  It returns False or raises
    :class:`LeaseLost` when ownership is gone; any other error is transient.
    """
    since_renew = 0.0
    while True:
        await asyncio.sleep(interval_sec)
        since_renew += interval_sec
        renew = since_renew >= renew_every_sec
        try:
            active = await asyncio.to_thread(check, renew)
        except LeaseLost:
            parent.cancel()
            return
        except Exception:
            logger.warning("run lease check failed %s", label, exc_info=True)
            continue
        if renew:
            since_renew = 0.0
        if not active:
            parent.cancel()
            return


class SupervisedLease(Protocol):
    """One claimed lease plus the store-specific exit hooks."""

    run_id: int
    label: str
    interval_sec: float
    renew_every_sec: float

    def check(self, renew: bool) -> bool: ...

    async def started(self) -> None: ...

    async def interrupted(self) -> None: ...

    async def failed(self, exc: BaseException) -> None: ...

    async def closed(self) -> None: ...

    def is_conflict(self, exc: BaseException) -> bool: ...


async def supervise_run(
    lease: SupervisedLease,
    body: Callable[[], Awaitable[Any]],
) -> None:
    """Execute ``body`` while ``lease`` is held; own every exit path.

    - lease lost / task cancelled → ``interrupted`` then re-raise
    - store fence conflict → swallowed (a newer owner finalizes)
    - any other error → ``failed``
    - always → heartbeat stopped, then ``closed``
    """
    parent = asyncio.current_task()
    if parent is None:
        raise RuntimeError("supervise_run must be awaited inside a task")
    heartbeat = asyncio.create_task(
        heartbeat_loop(
            lease.check, parent,
            interval_sec=lease.interval_sec,
            renew_every_sec=lease.renew_every_sec,
            label=lease.label,
        ),
        name=lease.label,
    )
    try:
        await lease.started()
        await body()
    except asyncio.CancelledError:
        try:
            await lease.interrupted()
        except Exception:
            logger.exception("run interruption finalize failed %s", lease.label)
        raise
    except Exception as exc:
        if lease.is_conflict(exc):
            return
        logger.exception("run failed %s", lease.label)
        try:
            await lease.failed(exc)
        except Exception as finalize_exc:
            if not lease.is_conflict(finalize_exc):
                raise
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        await lease.closed()
