from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from cron.child_process import run_child


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            return stat.read().split()[2] != "Z"
    except OSError:
        return True


def test_timeout_kills_the_wrapped_grandchild(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    wrapper = (
        "import subprocess, sys; "
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(pid_file)!r}, 'w').write(str(p.pid)); "
        "sys.exit(p.wait())"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        run_child([sys.executable, "-c", wrapper], cwd=str(tmp_path), timeout=1.5, grace_seconds=2)
    grandchild = int(pid_file.read_text())
    deadline = time.time() + 5
    while _alive(grandchild) and time.time() < deadline:
        time.sleep(0.05)
    assert not _alive(grandchild)


def test_timeout_escalates_to_sigkill_when_sigterm_is_ignored(tmp_path):
    script = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('started', flush=True); time.sleep(60)"
    started = time.time()
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        run_child([sys.executable, "-c", script], cwd=str(tmp_path), timeout=1, grace_seconds=0.5)
    assert time.time() - started < 10
    assert "started" in (caught.value.output or "")


def test_normal_exit_returns_output_and_code(tmp_path):
    result = run_child(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"],
        cwd=str(tmp_path),
        timeout=10,
    )
    assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (3, "out", "err")
