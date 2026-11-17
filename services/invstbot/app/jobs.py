# -*- coding: utf-8 -*-
"""自建后台 job runner：子进程 spawn_job + 进程内协程 spawn_coro_job。

目录：{MYFUND_JOB_DATA_DIR}/{job_id}/
  log.txt      追加日志
  status.json  running / done / failed + exit_code + 可选结构化业务终态
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .chat_job_recovery import (
    CHAT_JOB_HEARTBEAT_INTERVAL_SECONDS,
    CHAT_JOB_SHUTDOWN_DRAIN_TIMEOUT_SECONDS,
    CHAT_JOB_SHUTDOWN_ERROR,
    finalize_orphan_chat_jobs,
    refresh_chat_job_heartbeat,
    write_chat_job_terminal_status,
)

logger = logging.getLogger(__name__)

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_STOP_WAIT_SEC = 5.0

_JOBS: dict[str, JobHandle] = {}
_ACCEPTING_CHAT_JOBS = True


class JobError(Exception):
    """job_id 非法、命令为空、或同 id 任务仍在运行。"""


class JobOutcome(int):
    """兼容整数退出码的结构化终态；payload 会原子写入 status.json。"""

    payload: dict[str, Any]

    def __new__(
        cls, exit_code: int, payload: dict[str, Any] | None = None
    ) -> "JobOutcome":
        outcome = super().__new__(cls, int(exit_code))
        outcome.payload = dict(payload or {})
        return outcome

    @property
    def exit_code(self) -> int:
        return int(self)


@dataclass
class JobHandle:
    job_id: str
    log_path: Path
    status_path: Path
    proc: asyncio.subprocess.Process | None = field(default=None, repr=False)
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    stopping: bool = False
    # 协程任务可直接发布结构化运行事件，避免状态接口再从滚动日志反解析。
    events: list[dict[str, Any]] = field(default_factory=list, repr=False)
    status_extra: dict[str, Any] = field(default_factory=dict, repr=False)
    heartbeat_enabled: bool = False
    heartbeat_task: asyncio.Task[None] | None = field(default=None, repr=False)
    shutdown_error: str | None = None


CoroFactory = Callable[[JobHandle], Awaitable[int | JobOutcome]]


def _jobs_root() -> Path:
    return Path(config.MYFUND_JOB_DATA_DIR)


def _validate_job_id(job_id: str) -> str:
    value = (job_id or "").strip()
    if not value or not _JOB_ID_RE.fullmatch(value) or value in {".", ".."}:
        raise JobError(f"非法 job_id: {job_id!r}")
    return value


def _job_dir(job_id: str) -> Path:
    return _jobs_root() / _validate_job_id(job_id)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_status(
    job_id: str,
    status: str,
    exit_code: int | None,
    *,
    pid: int | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "status": status,
        "exit_code": exit_code,
        "log_path": str(job_dir / "log.txt"),
        "pid": pid,
        "updated_at": _now_iso(),
    }
    if extra:
        reserved = {"status", "exit_code", "log_path", "pid", "updated_at"}
        payload.update(
            {key: value for key, value in extra.items() if key not in reserved}
        )
    path = job_dir / "status.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _touch_status_heartbeat(handle: JobHandle) -> None:
    """Refresh the disk heartbeat without turning a terminal snapshot back to running."""

    existing = _read_status_file(handle.job_id)
    if not existing or str(existing.get("status") or "") != "running":
        return
    now = _now_iso()
    existing["heartbeat_ts"] = now
    existing["updated_at"] = now
    handle.status_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = handle.status_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(existing, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, handle.status_path)


async def _heartbeat_loop(handle: JobHandle) -> None:
    """Refresh DB and status.json independently of agent progress events."""

    while True:
        await asyncio.to_thread(refresh_chat_job_heartbeat, handle.job_id)
        _touch_status_heartbeat(handle)
        await asyncio.sleep(CHAT_JOB_HEARTBEAT_INTERVAL_SECONDS)


async def _cancel_heartbeat(handle: JobHandle) -> None:
    task = handle.heartbeat_task
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def chat_jobs_accepting() -> bool:
    return _ACCEPTING_CHAT_JOBS


def set_chat_jobs_accepting(accepting: bool) -> None:
    global _ACCEPTING_CHAT_JOBS
    _ACCEPTING_CHAT_JOBS = bool(accepting)


def has_live_job(job_id: str) -> bool:
    """Return whether the registry still owns a live process/coroutine handle."""

    handle = _JOBS.get(str(job_id))
    if handle is None:
        return False
    if handle.proc is not None and handle.proc.returncode is None:
        return True
    return handle.task is not None and not handle.task.done()


def publish_job_progress(handle: JobHandle, extra: dict[str, Any]) -> None:
    """Atomically expose structured progress in a running coroutine job."""

    reserved = {
        "status",
        "exit_code",
        "log_path",
        "pid",
        "updated_at",
        "events",
    }
    safe_extra = {key: value for key, value in extra.items() if key not in reserved}
    handle.status_extra.update(safe_extra)
    existing: dict[str, Any] = {}
    try:
        loaded = json.loads(handle.status_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded
    except (OSError, ValueError) as exc:
        logger.debug(
            "job progress could not reuse status path=%s: %s",
            handle.status_path,
            exc,
        )
    payload = {
        **existing,
        "status": "running",
        "exit_code": None,
        "log_path": str(handle.log_path),
        "pid": None,
        "updated_at": _now_iso(),
        **handle.status_extra,
    }
    handle.status_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = handle.status_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, handle.status_path)


def _append_log(log_path: Path, text: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(text)
        if not text.endswith("\n"):
            fh.write("\n")


def job_paths(job_id: str) -> tuple[Path, Path]:
    """返回 (log.txt, status.json)；非法 id 抛 JobError。"""
    job_dir = _job_dir(job_id)
    return job_dir / "log.txt", job_dir / "status.json"


def append_job_log(job_id: str, text: str) -> None:
    """向 data/jobs/{job_id}/log.txt 追加一行。"""
    log_path, _ = job_paths(job_id)
    _append_log(log_path, text)


def _read_status_file(job_id: str) -> dict[str, Any] | None:
    path = _job_dir(job_id) / "status.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _status_dict(
    status: str,
    exit_code: int | None,
    log_path: str | None,
    **extra: Any,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": status,
        "exit_code": exit_code,
        "log_path": log_path,
    }
    out.update(extra)
    return out


async def _supervise(handle: JobHandle, cmd: list[str]) -> None:
    log_f = None
    try:
        log_f = handle.log_path.open("ab", buffering=0)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=log_f,
            stderr=asyncio.subprocess.STDOUT,
        )
        handle.proc = proc
        _write_status(handle.job_id, "running", None, pid=proc.pid)
        exit_code = await proc.wait()
        if handle.stopping:
            _append_log(handle.log_path, f"[jobs] exit {exit_code}")
            write_chat_job_terminal_status(
                handle.job_id,
                "stopped",
                error="stopped",
            )
            return
        final = "done" if exit_code == 0 else "failed"
        _append_log(handle.log_path, f"[jobs] exit {exit_code}")
        _write_status(
            handle.job_id,
            final,
            exit_code,
            pid=proc.pid,
        )
    except Exception as exc:
        logger.exception("job %s spawn/wait failed", handle.job_id)
        _append_log(handle.log_path, f"[jobs] failed: {exc}")
        _write_status(handle.job_id, "failed", -1, extra={"error": str(exc)[:300]})
    finally:
        if log_f is not None:
            log_f.close()
        if _JOBS.get(handle.job_id) is handle:
            _JOBS.pop(handle.job_id, None)


def spawn_job(job_id: str, cmd: list[str]) -> JobHandle:
    """在当前事件循环里拉起子进程，立即返回 JobHandle。

    须在 running loop 中调用（``asyncio.get_running_loop()``）。
    stdout/stderr 追加写入 ``data/jobs/{job_id}/log.txt``。
    """
    from .service_role import require_execution
    require_execution()
    job_id = _validate_job_id(job_id)
    if not cmd or not str(cmd[0]).strip():
        raise JobError("cmd 不能为空")
    argv = [str(part) for part in cmd]

    existing = _JOBS.get(job_id)
    if existing is not None:
        proc = existing.proc
        if proc is not None and proc.returncode is None:
            raise JobError(f"job {job_id} 已在运行")
        if existing.task is not None and not existing.task.done():
            raise JobError(f"job {job_id} 已在运行")

    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    handle = JobHandle(
        job_id=job_id,
        log_path=job_dir / "log.txt",
        status_path=job_dir / "status.json",
    )
    _write_status(job_id, "running", None, extra={"cmd": argv, "started_at": _now_iso()})
    _append_log(handle.log_path, f"[jobs] start {' '.join(argv)}")
    loop = asyncio.get_running_loop()
    handle.task = loop.create_task(_supervise(handle, argv))
    _JOBS[job_id] = handle
    return handle


async def _supervise_coro(handle: JobHandle, factory: CoroFactory) -> None:
    try:
        _write_status(
            handle.job_id,
            "running",
            None,
            extra={"heartbeat_ts": _now_iso()} if handle.heartbeat_enabled else None,
        )
        if handle.heartbeat_enabled:
            handle.heartbeat_task = asyncio.create_task(_heartbeat_loop(handle))
        outcome = await factory(handle)
        # A cancellation-resistant factory may return after shutdown drain has
        # already forced a terminal failure. Never overwrite that status with done.
        if handle.shutdown_error:
            return
        if handle.stopping:
            _append_log(handle.log_path, "[jobs] stopped after cancellation")
            write_chat_job_terminal_status(
                handle.job_id,
                "stopped",
                error="cancelled",
            )
            return
        if isinstance(outcome, JobOutcome):
            exit_code = int(outcome.exit_code)
            terminal_payload = {**handle.status_extra, **outcome.payload}
        else:
            exit_code = outcome if isinstance(outcome, int) else 0
            terminal_payload = {}
        final = "done" if exit_code == 0 else "failed"
        _append_log(handle.log_path, f"[jobs] exit {exit_code}")
        _write_status(handle.job_id, final, exit_code, extra=terminal_payload)
    except asyncio.CancelledError:
        if handle.shutdown_error:
            _append_log(handle.log_path, "[jobs] cancelled by service shutdown")
        else:
            _append_log(handle.log_path, "[jobs] cancelled")
            write_chat_job_terminal_status(
                handle.job_id,
                "stopped",
                error="cancelled",
            )
        raise
    except Exception as exc:
        if handle.stopping:
            _append_log(handle.log_path, f"[jobs] stopped after error: {exc}")
            write_chat_job_terminal_status(
                handle.job_id,
                "stopped",
                error="cancelled",
            )
            return
        logger.exception("job %s coro failed", handle.job_id)
        _append_log(handle.log_path, f"[jobs] failed: {exc}")
        _write_status(
            handle.job_id,
            "failed",
            -1,
            extra={**handle.status_extra, "error": str(exc)[:300]},
        )
    finally:
        await _cancel_heartbeat(handle)
        if _JOBS.get(handle.job_id) is handle:
            _JOBS.pop(handle.job_id, None)


def spawn_coro_job(
    job_id: str,
    factory: CoroFactory,
    *,
    heartbeat: bool = False,
) -> JobHandle:
    """在当前事件循环里注册协程任务，立即返回 JobHandle。

    ``factory(handle)`` 可返回 exit_code，或带终态 payload 的 ``JobOutcome``。
    日志与 status.json 约定与 ``spawn_job`` 相同。
    """
    from .service_role import require_execution
    require_execution()
    if not _ACCEPTING_CHAT_JOBS:
        raise JobError("服务正在关闭，暂不接收新对话任务")
    job_id = _validate_job_id(job_id)
    existing = _JOBS.get(job_id)
    if existing is not None:
        proc = existing.proc
        if proc is not None and proc.returncode is None:
            raise JobError(f"job {job_id} 已在运行")
        if existing.task is not None and not existing.task.done():
            raise JobError(f"job {job_id} 已在运行")

    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    handle = JobHandle(
        job_id=job_id,
        log_path=job_dir / "log.txt",
        status_path=job_dir / "status.json",
        heartbeat_enabled=bool(heartbeat),
    )
    started_extra = {"mode": "coro", "started_at": _now_iso()}
    if handle.heartbeat_enabled:
        started_extra["heartbeat_ts"] = _now_iso()
    _write_status(
        job_id,
        "running",
        None,
        extra=started_extra,
    )
    _append_log(handle.log_path, "[jobs] start coro")
    loop = asyncio.get_running_loop()
    handle.task = loop.create_task(_supervise_coro(handle, factory))
    _JOBS[job_id] = handle
    return handle


async def drain_chat_jobs(
    timeout: float = CHAT_JOB_SHUTDOWN_DRAIN_TIMEOUT_SECONDS,
) -> dict[str, int]:
    """Stop submissions, cancel live coroutine jobs, and force a failed terminal state."""

    set_chat_jobs_accepting(False)
    handles = [
        handle
        for handle in list(_JOBS.values())
        if handle.heartbeat_enabled and has_live_job(handle.job_id)
    ]
    if not handles:
        return {"requested": 0, "completed": 0, "timed_out": 0}

    tasks: list[asyncio.Task[None]] = []
    for handle in handles:
        handle.shutdown_error = CHAT_JOB_SHUTDOWN_ERROR
        heartbeat_task = handle.heartbeat_task
        if heartbeat_task is not None and not heartbeat_task.done():
            heartbeat_task.cancel()
        if handle.task is not None and not handle.task.done():
            tasks.append(handle.task)
            handle.task.cancel()

    done: set[asyncio.Task[None]] = set()
    pending: set[asyncio.Task[None]] = set()
    if tasks:
        done, pending = await asyncio.wait(
            tasks,
            timeout=max(0.0, float(timeout)),
        )

    # One shared finalizer owns both DB and status.json writes for responsive and
    # cancellation-resistant tasks alike.
    await asyncio.to_thread(
        finalize_orphan_chat_jobs,
        CHAT_JOB_SHUTDOWN_ERROR,
        job_ids=[handle.job_id for handle in handles],
    )
    if pending:
        logger.warning("chat job shutdown drain timed out count=%s", len(pending))
    return {
        "requested": len(handles),
        "completed": len(done),
        "timed_out": len(pending),
    }


async def job_status(job_id: str) -> dict[str, Any]:
    """返回 ``{status, exit_code, log_path}``；未知 id 为 ``not_found``。"""
    try:
        job_id = _validate_job_id(job_id)
    except JobError:
        return _status_dict("not_found", None, None)

    handle = _JOBS.get(job_id)
    log_path = str(_job_dir(job_id) / "log.txt")
    if handle is not None:
        proc = handle.proc
        if proc is not None and proc.returncode is None:
            return _status_dict(
                "running",
                None,
                str(handle.log_path),
                pid=proc.pid,
                events=list(handle.events),
                **handle.status_extra,
            )
        if handle.task is not None and not handle.task.done():
            return _status_dict(
                "running",
                None,
                str(handle.log_path),
                events=list(handle.events),
                **handle.status_extra,
            )

    disk = _read_status_file(job_id)
    if disk is None:
        if not (_job_dir(job_id) / "log.txt").is_file():
            return _status_dict("not_found", None, None)
        return _status_dict("running", None, log_path)

    status = str(disk.get("status") or "running")
    if status not in {"running", "done", "failed", "stopped"}:
        status = "running"
    extra = {
        key: value
        for key, value in disk.items()
        if key not in {"status", "exit_code", "log_path", "pid"}
    }
    return _status_dict(
        status,
        disk.get("exit_code"),
        disk.get("log_path") or log_path,
        pid=disk.get("pid"),
        **extra,
    )


def job_tail(job_id: str, n: int = 200) -> str:
    """返回 log.txt 最后 n 行；不存在则空串。"""
    try:
        job_id = _validate_job_id(job_id)
    except JobError:
        return ""
    path = _job_dir(job_id) / "log.txt"
    if not path.is_file():
        return ""
    limit = max(0, int(n))
    if limit == 0:
        return ""
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        lines = deque(fh, maxlen=limit)
    return "".join(lines)


async def job_stop(job_id: str) -> bool:
    """停止运行中的子进程（SIGTERM/KILL）或取消协程任务。成功发出停止信号返回 True。"""
    try:
        job_id = _validate_job_id(job_id)
    except JobError:
        return False
    handle = _JOBS.get(job_id)
    if handle is None:
        return False
    handle.stopping = True
    for _ in range(10):
        if handle.proc is not None:
            break
        if handle.task is None or handle.task.done():
            break
        await asyncio.sleep(0.1)
    proc = handle.proc
    if proc is not None and proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=_STOP_WAIT_SEC)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
        return True
    task = handle.task
    if task is not None and not task.done():
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=_STOP_WAIT_SEC)
        except asyncio.TimeoutError:
            logger.warning("job %s stop timed out, marked orphan", job_id)
            write_chat_job_terminal_status(
                job_id,
                "stopped",
                error="orphan",
                extra={"orphan": True},
            )
        except asyncio.CancelledError:
            pass
        return True
    return False
