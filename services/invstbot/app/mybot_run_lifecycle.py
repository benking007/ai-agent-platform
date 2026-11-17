"""Shared MyBot run lifecycle constants.

Every run executes as a WorkTurn (``mybot_turn_worker``) under the harness
lease supervisor (``agent_lease.supervise_run``); the former ``mybot_run`` row
lease is gone.  Runs persisted without a WorkTurn row are adopted or
finalized by ``mybot_turn_worker.adopt_unpinned_runs``.
"""
from __future__ import annotations

from datetime import timedelta

from .time_semantics import format_utc_storage, utc_now

RUN_LEASE_SECONDS = 300
RUN_SWEEP_SECONDS = 30
RUN_INTERRUPTED_ERROR = "服务执行已中断，请重新发送消息。"
RUN_CANCELLED_ERROR = "用户停止本轮工作"
QUEUE_EXPIRED_ERROR = "排队已超过24小时，请重新发送消息。"


def queued_lease_until() -> str:
    """Submission-time reservation written to ``mybot_run.execution_lease_until``."""
    return format_utc_storage(utc_now() + timedelta(seconds=RUN_LEASE_SECONDS))
