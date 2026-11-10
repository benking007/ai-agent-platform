"""同一 source_id 同时只跑一份；锁随子进程存活，子进程退出即释放。"""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest


@pytest.fixture
def cron(tmp_path, monkeypatch):
    from cron import cron_store

    monkeypatch.setenv(cron_store.CRON_LOCK_DIR_ENV, str(tmp_path / "locks"))
    db = str(tmp_path / "cron.db")
    return cron_store, db


def _task(cron_store, db, source_id, code, monkeypatch):
    monkeypatch.setitem(cron_store.SOURCE_COMMANDS, source_id, [sys.executable, "-c", code])
    return cron_store.create_task(source_id, "0 0 * * *", label=source_id, db_path=db)


def test_busy_source_is_skipped_without_starting_a_child(cron, tmp_path, monkeypatch):
    cron_store, db = cron
    marker = tmp_path / "ran"
    task = _task(cron_store, db, "lock_probe", f"open({str(marker)!r}, 'w').write('x')", monkeypatch)

    held = cron_store._acquire_source_lock("lock_probe")
    try:
        log = cron_store.get_log(cron_store.run_task_impl(task["id"], db_path=db), db_path=db)
    finally:
        os.close(held)
    assert log["status"] == cron_store.SKIPPED_STATUS
    assert log["finished_at"]
    assert "仍在运行" in log["error_msg"]
    assert not marker.exists()

    log = cron_store.get_log(cron_store.run_task_impl(task["id"], db_path=db), db_path=db)
    assert log["status"] == "success"
    assert marker.exists()


def test_run_now_while_scheduled_run_is_active_is_skipped(cron, tmp_path, monkeypatch):
    cron_store, db = cron
    started = tmp_path / "started"
    code = f"import time; open({str(started)!r}, 'w').write('x'); time.sleep(1.5)"
    task = _task(cron_store, db, "lock_overlap", code, monkeypatch)

    first: dict = {}
    worker = threading.Thread(target=lambda: first.update(log=cron_store.run_task_impl(task["id"], db_path=db)))
    worker.start()
    deadline = time.time() + 10
    while not started.exists() and time.time() < deadline:
        time.sleep(0.05)
    second = cron_store.get_log(cron_store.run_task_impl(task["id"], db_path=db), db_path=db)
    worker.join(timeout=10)

    assert second["status"] == cron_store.SKIPPED_STATUS
    assert cron_store.get_log(first["log"], db_path=db)["status"] == "success"


def test_lock_stays_with_the_child_after_the_parent_fd_closes(cron, tmp_path, monkeypatch):
    import subprocess

    cron_store, db = cron
    fd = cron_store._acquire_source_lock("orphan_probe")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"], pass_fds=(fd,))
    os.close(fd)
    try:
        with pytest.raises(cron_store._SourceLockBusy):
            cron_store._acquire_source_lock("orphan_probe")
    finally:
        child.wait(timeout=10)
    released = cron_store._acquire_source_lock("orphan_probe")
    assert released is not None
    os.close(released)


def test_unusable_lock_dir_runs_unlocked(cron, tmp_path, monkeypatch):
    cron_store, db = cron
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setenv(cron_store.CRON_LOCK_DIR_ENV, str(blocker / "locks"))
    task = _task(cron_store, db, "lock_dir_probe", "print('ok')", monkeypatch)
    log = cron_store.get_log(cron_store.run_task_impl(task["id"], db_path=db), db_path=db)
    assert log["status"] == "success"
