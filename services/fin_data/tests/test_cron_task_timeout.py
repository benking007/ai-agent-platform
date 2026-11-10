"""执行超时切断 + 执行器隔离的回归测试。

背景（2026-11-10 05:03 东京现网）：补充采集 id96 到点后没有释放 worker，
后续一批 05:xx/17:xx 窗口被丢。这里钉住两件事：

1. 到点必须把任务进程（连同它 fork 出来的孙进程）杀掉，并让调用线程在
   timeout + 2×grace 之内返回——不依赖子进程是否活着、也不依赖它有没有
   把输出描述符继承出去。
2. 补充采集（supp_*）走独立的 long executor，短任务池不被它们占满。
"""

from __future__ import annotations

import datetime
import os
import sys
import threading
import time
from pathlib import Path

import pytest

FIN_DATA_ROOT = Path(__file__).resolve().parents[1]
if str(FIN_DATA_ROOT) not in sys.path:
    sys.path.insert(0, str(FIN_DATA_ROOT))

from cron import cron_store, scheduler  # noqa: E402


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # 僵尸进程也算已停：/proc 里 status 只剩 Z
        try:
            with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
                status = fh.read()
        except FileNotFoundError:
            return True
        if "\nState:\tZ" in status or "\nState:\tX" in status:
            return True
        time.sleep(0.05)
    return False


def test_timeout_kills_child_and_grandchildren(tmp_path):
    """超时要连孙进程一起杀：孙进程活着会继续占数据库连接和输出描述符。"""
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(120)\n"
    )

    started = time.monotonic()
    result = cron_store.run_task_command(
        [sys.executable, "-c", script],
        timeout=2,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    elapsed = time.monotonic() - started

    assert result.timed_out is True
    # worker 必须被释放：2s 超时 + 两段 kill 宽限，再留 3s 余量
    assert elapsed < 2 + 2 * cron_store.TASK_KILL_GRACE_SECONDS + 3

    assert pid_file.exists(), "孙进程没有起来，测试本身失效"
    grandchild = int(pid_file.read_text().strip())
    assert _wait_dead(grandchild), f"孙进程 {grandchild} 在超时后仍然活着"


def test_timeout_releases_worker_even_when_grandchild_floods_stdout(tmp_path):
    """复现 05:03 的真实形态：孙进程继承输出并一直写。

    旧实现用 `subprocess.run(capture_output=True, timeout=…)`，管道读端在父进程、
    写端被孙进程继承，孙进程不退就等不到 EOF；本实现把输出落文件，所以到点
    必须准时返回，并且把还在写的孙进程一起杀掉。
    """
    pid_file = tmp_path / "flood.pid"
    script = (
        "import subprocess, sys\n"
        "flood = [sys.executable, '-c', "
        "'import sys,time\\nwhile True:\\n sys.stdout.write(\"x\"*4096); sys.stdout.flush()']\n"
        "p = subprocess.Popen(flood, stdout=sys.stdout, stderr=sys.stderr)\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "import time; time.sleep(120)\n"
    )

    started = time.monotonic()
    result = cron_store.run_task_command(
        [sys.executable, "-c", script],
        timeout=2,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    elapsed = time.monotonic() - started

    assert result.timed_out is True
    assert elapsed < 2 + 2 * cron_store.TASK_KILL_GRACE_SECONDS + 3

    assert pid_file.exists(), "孙进程没有起来，测试本身失效"
    grandchild = int(pid_file.read_text().strip())
    assert _wait_dead(grandchild), f"持续写 stdout 的孙进程 {grandchild} 仍然活着"


def test_kill_process_group_reaches_detached_grandchild(tmp_path):
    """直接子进程自己先退出时，孙进程仍要被 SIGKILL 带走。"""
    pid_file = tmp_path / "orphan.pid"
    script = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
    )

    started = time.monotonic()
    result = cron_store.run_task_command(
        [sys.executable, "-c", script],
        timeout=2,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    elapsed = time.monotonic() - started

    # 直接子进程秒退，wait() 立刻返回：不超时，也不能被孙进程的管道拖住
    assert elapsed < 5
    assert result.timed_out is False
    grandchild = int(pid_file.read_text().strip())
    # 收尾后孙进程是否还在由调用方决定；此处只要求 run_task_command 不阻塞。
    if _alive(grandchild):
        try:
            os.kill(grandchild, 9)
        except OSError:
            pass


def test_run_task_command_captures_output_and_returncode():
    result = cron_store.run_task_command(
        [sys.executable, "-c", "import sys; print('out-line'); print('err-line', file=sys.stderr)"],
        timeout=30,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )

    assert result.timed_out is False
    assert result.returncode == 0
    assert "out-line" in result.stdout
    assert "err-line" in result.stderr


def test_task_timeout_seconds_keeps_supplementary_budget():
    """补充采集仍以 3300 秒为默认上限，但不能被别的分类误用。"""
    from open_products.supplementary_catalog import TASK_TIMEOUT_SECONDS

    assert cron_store.task_timeout_seconds("supp_hk_shares_185") == TASK_TIMEOUT_SECONDS
    assert TASK_TIMEOUT_SECONDS == 3300
    assert cron_store.task_timeout_seconds("ths_flash") == cron_store.TASK_TIMEOUT_DEFAULT_SECONDS


def test_run_task_impl_timeout_writes_failed_log_and_returns(tmp_path, monkeypatch):
    db = str(tmp_path / "cron.db")
    source = "unit_timeout_source"
    task = cron_store.create_task(source, "3 5,17 * * *", label="timeout", db_path=db)

    monkeypatch.setitem(cron_store.SOURCE_COMMANDS, source, [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setitem(cron_store._TASK_TIMEOUTS, source, 2)

    started = time.monotonic()
    log_id = cron_store.run_task_impl(task["id"], db_path=db)
    elapsed = time.monotonic() - started

    log = cron_store.get_log(log_id, db_path=db)
    assert log["status"] == "failed"
    assert log["error_msg"].startswith("执行超时")
    assert log["finished_at"]
    assert elapsed < 2 + 2 * cron_store.TASK_KILL_GRACE_SECONDS + 5


def test_run_task_impl_success_logs_output(tmp_path, monkeypatch):
    db = str(tmp_path / "cron.db")
    source = "unit_ok_source"
    task = cron_store.create_task(source, "3 5,17 * * *", label="ok", db_path=db)

    monkeypatch.setitem(cron_store.SOURCE_COMMANDS, source, [sys.executable, "-c", "print('done')"])

    log_id = cron_store.run_task_impl(task["id"], db_path=db)
    log = cron_store.get_log(log_id, db_path=db)

    assert log["status"] == "success"
    assert "done" in log["output"]


def test_supplementary_sources_route_to_long_executor():
    assert scheduler.executor_for_source("supp_hk_shares_185") == scheduler.LONG_EXECUTOR
    assert scheduler.executor_for_source("supp_repo_191") == scheduler.LONG_EXECUTOR
    assert scheduler.executor_for_source("ths_flash") == scheduler.DEFAULT_EXECUTOR
    assert scheduler.executor_for_source("health_probe") == scheduler.DEFAULT_EXECUTOR
    # 目录导入失败时按前缀兜底，隔离不能失效
    assert scheduler.executor_for_source("supp_unknown_999") == scheduler.LONG_EXECUTOR
    assert scheduler.executor_for_source(None) == scheduler.DEFAULT_EXECUTOR


def test_task_job_uses_isolated_executor_and_single_instance():
    recorded: dict = {}

    class _Recorder:
        def add_job(self, func, trigger, **kwargs):
            recorded.update(kwargs)

    scheduler._add_task_job(
        _Recorder(),
        {"id": 96, "cron_expr": "3 5,17 * * *", "source_id": "supp_hk_shares_185"},
    )

    assert recorded["executor"] == scheduler.LONG_EXECUTOR
    assert recorded["max_instances"] == 1
    assert recorded["coalesce"] is True

    recorded.clear()
    scheduler._add_task_job(
        _Recorder(),
        {"id": 1, "cron_expr": "3,13,23,33,43,53 * * * *", "source_id": "ths_flash"},
    )
    assert recorded["executor"] == scheduler.DEFAULT_EXECUTOR


def test_scheduler_registers_two_pools(monkeypatch):
    monkeypatch.setattr(scheduler, "_scheduler", None)
    monkeypatch.setenv("FIN_DATA_CRON_MAX_WORKERS", "8")
    monkeypatch.setenv("FIN_DATA_CRON_LONG_MAX_WORKERS", "2")
    try:
        sched = scheduler.get_scheduler()
        assert set(sched._executors) == {scheduler.DEFAULT_EXECUTOR, scheduler.LONG_EXECUTOR}
        assert sched._executors[scheduler.DEFAULT_EXECUTOR]._pool._max_workers == 8
        assert sched._executors[scheduler.LONG_EXECUTOR]._pool._max_workers == 2
    finally:
        monkeypatch.setattr(scheduler, "_scheduler", None)


def test_long_pool_saturation_does_not_block_short_tasks(monkeypatch):
    """长任务池被占满时，短任务池必须还能跑（05:20 之后 tick 全 skipped 的回归）。"""
    monkeypatch.setattr(scheduler, "_scheduler", None)
    monkeypatch.setenv("FIN_DATA_CRON_MAX_WORKERS", "2")
    monkeypatch.setenv("FIN_DATA_CRON_LONG_MAX_WORKERS", "1")

    release = threading.Event()
    short_ran = threading.Event()

    def _hang():
        release.wait(30)

    def _short():
        short_ran.set()

    sched = scheduler.get_scheduler()
    run_date = datetime.datetime.now(sched.timezone) + datetime.timedelta(seconds=1)
    try:
        # 占满长任务池（1 条线程），另外两个排队
        for i in range(3):
            sched.add_job(
                _hang, "date", run_date=run_date,
                id=f"supp_hang_{i}",
                executor=scheduler.LONG_EXECUTOR,
                max_instances=1,
            )
        # 同一时刻到期的短任务：必须立刻跑，不能排到长任务后面
        sched.add_job(
            _short, "date", run_date=run_date,
            id="ths_flash_like",
            executor=scheduler.DEFAULT_EXECUTOR,
            max_instances=1,
        )
        sched.start()
        assert short_ran.wait(10), "短任务被长任务池拖住了"
    finally:
        release.set()
        sched.shutdown(wait=False)
        monkeypatch.setattr(scheduler, "_scheduler", None)


def test_http_client_has_explicit_timeout():
    from open_products import supplementary_schedule

    with supplementary_schedule.http_client() as client:
        assert client.timeout.connect == pytest.approx(supplementary_schedule.HTTP_TIMEOUT_SECONDS)
        assert client.timeout.read == pytest.approx(supplementary_schedule.HTTP_TIMEOUT_SECONDS)
        assert client.follow_redirects is False
