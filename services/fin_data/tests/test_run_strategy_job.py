"""Strategy jobs left cron_tasks; the crontab runner keeps one instance per job."""
from __future__ import annotations

import fcntl
import json
import sys

from cron import cron_store
from cron.task_decisions import MIGRATED_STRATEGY_SOURCES
from scripts import run_strategy_job as runner


def test_migrated_jobs_are_runner_jobs_not_cron_commands():
    assert set(runner.STRATEGY_COMMANDS) == MIGRATED_STRATEGY_SOURCES
    assert not MIGRATED_STRATEGY_SOURCES & set(cron_store.SOURCE_COMMANDS)


def test_runner_reports_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(runner.LOCK_DIR_ENV, str(tmp_path))
    monkeypatch.setitem(runner.STRATEGY_COMMANDS, "reversal_pick_v2", [sys.executable, "-c", "print('hi'); raise SystemExit(2)"])
    assert runner.run("reversal_pick_v2") == 2
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "hi" and json.loads(out[-1])["status"] == "failed"


def test_second_start_skips_while_the_first_holds_the_lock(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(runner.LOCK_DIR_ENV, str(tmp_path))
    with open(tmp_path / "strategy-reversal_pick_v2.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert runner.run("reversal_pick_v2") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "skipped"
