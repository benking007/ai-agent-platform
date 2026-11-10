"""Child exit codes map to partial / skipped_config, and neither reads as healthy."""
from __future__ import annotations

import subprocess
from datetime import datetime

import pytest

from cron import cron_store
from cron.exit_codes import EXIT_PARTIAL, EXIT_SKIPPED_CONFIG
from routes import health_routes


@pytest.mark.parametrize(
    "code,status",
    [(0, "success"), (EXIT_PARTIAL, "partial"), (EXIT_SKIPPED_CONFIG, "skipped_config"), (1, "failed")],
)
def test_child_exit_code_sets_log_status(tmp_path, monkeypatch, code, status):
    db = str(tmp_path / "cron.db")
    monkeypatch.setenv(cron_store.CRON_LOCK_DIR_ENV, str(tmp_path / "locks"))
    task = cron_store.create_task("hsgt_daily", "20 8 * * 0-4", db_path=db)
    monkeypatch.setattr(
        cron_store,
        "run_child",
        lambda *_a, **_k: subprocess.CompletedProcess([], code, '{"status": "x", "unfinished": 3}', ""),
    )
    log = cron_store.get_log(cron_store.run_task_impl(task["id"], db_path=db), db_path=db)
    assert log["status"] == status
    if status in ("partial", "skipped_config"):
        assert log["error_msg"].startswith(status)


def test_partial_and_skipped_config_runs_break_the_success_streak():
    now = datetime(2026, 11, 10, 12, tzinfo=health_routes.BEIJING_TZ)
    health = health_routes._cron_health_snapshot(
        "yp_topic", ["partial", "skipped_config", "failed", "success"], None, now=now
    )
    assert health["status"] == "alert" and health["consecutive_failures"] == 3
    assert health_routes._cron_health_snapshot("yp_topic", ["partial", "success"], None, now=now)["status"] == "degraded"
