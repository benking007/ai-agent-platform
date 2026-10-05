#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""进程内 ThreadPoolExecutor：消费 pending 任务，同 scope 串行。"""

from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Optional

from core.job_errors import is_retryable_job_error
from jobs.job_manager import (
    JobContext,
    append_log,
    claim_next_pending,
    get_job,
    mark_done,
    mark_failed,
    requeue_for_retry,
    update_heartbeat,
)
from jobs.registry import resolve_handler

log = logging.getLogger("fin-data.jobs.worker")

_DEFAULT_WORKERS = 4
_POLL_INTERVAL = float(os.environ.get("FIN_DATA_JOB_POLL_INTERVAL", "1"))

_lock = threading.Lock()
_stop = threading.Event()
_wake = threading.Event()
_pool: Optional[ThreadPoolExecutor] = None
_poll_thread: Optional[threading.Thread] = None
_busy_scopes: set[str] = set()
_inflight: dict[int, Future] = {}
_started = False


def _max_workers() -> int:
    raw = os.environ.get("FIN_DATA_JOB_WORKERS", str(_DEFAULT_WORKERS))
    try:
        n = int(raw)
    except ValueError:
        n = _DEFAULT_WORKERS
    return max(1, min(n, 32))


def start_worker() -> None:
    """幂等启动 worker 池 + 轮询线程。"""
    global _pool, _poll_thread, _started
    with _lock:
        if _started and _pool is not None and _poll_thread is not None and _poll_thread.is_alive():
            return
        _stop.clear()
        workers = _max_workers()
        _pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fin-job")
        _poll_thread = threading.Thread(
            target=_poll_loop,
            name="fin-job-poller",
            daemon=True,
        )
        _poll_thread.start()
        _started = True
        log.info("job worker started workers=%s poll=%.2fs", workers, _POLL_INTERVAL)


def stop_worker(wait: bool = False) -> None:
    global _pool, _poll_thread, _started
    _stop.set()
    _wake.set()
    t = _poll_thread
    if t and t.is_alive():
        t.join(timeout=3)
    with _lock:
        pool = _pool
        _pool = None
        _poll_thread = None
        _started = False
        _busy_scopes.clear()
        _inflight.clear()
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=not wait)
    log.info("job worker stopped")


def wake_worker() -> None:
    _wake.set()


def worker_status() -> dict:
    with _lock:
        return {
            "started": _started,
            "workers": _max_workers(),
            "inflight": list(_inflight),
            "busy_scopes": sorted(_busy_scopes),
        }


def _poll_loop() -> None:
    while not _stop.is_set():
        dispatched = False
        try:
            dispatched = _try_dispatch()
        except Exception:
            log.exception("job poller dispatch error")
        if _stop.is_set():
            break
        if dispatched:
            continue
        _wake.wait(_POLL_INTERVAL)
        _wake.clear()


def _try_dispatch() -> bool:
    assert _pool is not None
    with _lock:
        if len(_inflight) >= _max_workers():
            return False
        busy = set(_busy_scopes)
    job = claim_next_pending(busy)
    if not job:
        return False
    job_id = int(job["id"])
    scope = job.get("scope") or ""
    with _lock:
        _busy_scopes.add(scope)
        fut = _pool.submit(_run_job, job)
        _inflight[job_id] = fut
        fut.add_done_callback(lambda f, jid=job_id, sc=scope: _on_done(jid, sc, f))
    return True


def _on_done(job_id: int, scope: str, fut: Future) -> None:
    with _lock:
        _inflight.pop(job_id, None)
        _busy_scopes.discard(scope)
    try:
        fut.result()
    except Exception:
        log.exception("job %s worker future crashed", job_id)
    _wake.set()


def _run_job(job: dict) -> None:
    job_id = int(job["id"])
    handler = resolve_handler(job)
    ctx = JobContext(job)
    if handler is None:
        mark_failed(job_id, f"未注册的任务 type={job.get('type')} scope={job.get('scope')}")
        return
    ctx.log(f"running handler={handler.__name__}")
    update_heartbeat(job_id)
    try:
        result = handler(ctx)
    except Exception as ex:  # noqa: BLE001
        _handle_failure(job_id, ex)
        return
    latest = get_job(job_id)
    if not latest:
        return
    status = latest.get("status")
    if status in ("paused", "cancelled"):
        append_log(job_id, "INFO", f"stopped by {status}")
        return
    if result in ("paused", "cancelled"):
        append_log(job_id, "INFO", f"handler yielded {result}")
        return
    mark_done(job_id)


def _handle_failure(job_id: int, ex: Exception) -> None:
    latest = get_job(job_id)
    params = (latest or {}).get("params") or {}
    if isinstance(params, dict) and params.get("handler") == "versioned_sync":
        try:
            from jobs.sync_runtime import record_worker_failure

            record_worker_failure(job_id, ex)
        except Exception:  # noqa: BLE001 - failure audit must not mask job failure
            log.exception("sync run failure audit failed job=%s", job_id)
    if latest and latest.get("status") in ("paused", "cancelled"):
        append_log(job_id, "WARN", f"abort after {latest['status']}: {ex}")
        return
    cursor = (latest or {}).get("last_cursor")
    cursor_hint = ""
    if isinstance(cursor, dict) and cursor:
        cursor_hint = (
            f" | cursor date={cursor.get('last_trade_date')} "
            f"sym={cursor.get('last_symbol')} upserted={cursor.get('upserted')}"
        )
        failed = cursor.get("failed") or []
        if failed:
            cursor_hint += f" failed_n={len(failed)} sample={failed[:5]}"
    msg = f"{ex.__class__.__name__}: {ex}{cursor_hint}"
    retry_count = int((latest or {}).get("retry_count") or 0)
    max_retry = int((latest or {}).get("max_retry") or 3)
    retryable = _retryable(ex)
    if retryable and retry_count < max_retry:
        delay = getattr(ex, "retry_after_seconds", None)
        delay_seconds = (
            int(delay) if isinstance(delay, (int, float)) and int(delay) > 0 else None
        )
        requeue_for_retry(job_id, msg, delay_seconds=delay_seconds)
        return
    mark_failed(job_id, msg)


def _retryable(ex: Exception) -> bool:
    return is_retryable_job_error(ex)
