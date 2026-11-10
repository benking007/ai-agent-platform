"""Run a task child in its own process group so a timeout kills every descendant.

``subprocess.run(timeout=...)`` only kills the direct child. Commands that wrap
the real worker (``bash -c``, ``python -c "subprocess.call(...)"``) leave the
worker running after the timeout. Here the child starts a new session and the
whole group gets SIGTERM, then SIGKILL after a short grace period.
"""
from __future__ import annotations

import os
import signal
import subprocess
from typing import Mapping, Optional, Sequence

TERMINATE_GRACE_SECONDS = 10


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def run_child(
    cmd: Sequence[str],
    *,
    cwd: Optional[str],
    timeout: float,
    env: Optional[Mapping[str, str]] = None,
    pass_fds: Sequence[int] = (),
    grace_seconds: float = TERMINATE_GRACE_SECONDS,
) -> subprocess.CompletedProcess:
    """Like ``subprocess.run(capture_output=True, text=True)``, group-killed on timeout.

    Raises ``subprocess.TimeoutExpired`` carrying whatever output was captured.
    """
    proc = subprocess.Popen(
        list(cmd),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        pass_fds=tuple(pass_fds),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _signal_group(proc.pid, signal.SIGTERM)
        try:
            stdout, stderr = proc.communicate(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            _signal_group(proc.pid, signal.SIGKILL)
            stdout, stderr = proc.communicate()
        # Descendants that ignored SIGTERM may outlive the leader.
        _signal_group(proc.pid, signal.SIGKILL)
        raise subprocess.TimeoutExpired(proc.args, timeout, output=stdout, stderr=stderr)
    except BaseException:
        _signal_group(proc.pid, signal.SIGKILL)
        proc.wait()
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
