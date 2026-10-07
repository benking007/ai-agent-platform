"""cron 连败/成功超时告警与通知回归测试。"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from routes import health_routes
from strategies import health_probe

FIN_DATA_ROOT = Path(__file__).resolve().parents[1]


def test_cron_health_alerts_after_three_consecutive_failures():
    now = datetime(2026, 9, 6, 12, tzinfo=health_routes.BEIJING_TZ)
    health = health_routes._cron_health_snapshot(
        "yp_topic",
        ["failed", "failed", "failed", "success"],
        "2026-09-06T11:30:00+08:00",
        now=now,
    )

    assert health["status"] == "alert"
    assert health["consecutive_failures"] == 3
    assert "连续失败 3 次" in health["reasons"][0]


def test_ths_flash_health_alerts_when_last_success_exceeds_one_hour():
    now = datetime(2026, 9, 6, 12, tzinfo=health_routes.BEIJING_TZ)
    health = health_routes._cron_health_snapshot(
        "ths_flash",
        ["success"],
        (now - timedelta(hours=2)).isoformat(),
        now=now,
    )

    assert health["status"] == "alert"
    assert health["consecutive_failures"] == 0
    assert health["policy"]["max_success_age_hours"] == 1
    assert "距上次成功 2.0 小时" in health["reasons"][0]


def test_cron_warning_waits_for_threshold():
    health = health_routes._cron_health_snapshot(
        "yp_topic", ["failed", "failed", "success"], None
    )
    warnings = health_routes._build_warnings(
        [],
        [
            {
                "source_id": "yp_topic",
                "enabled": True,
                "last_status": "failed",
                "last_error": "temporary",
                "health": health,
            }
        ],
        {},
    )

    assert health["status"] == "degraded"
    assert warnings == []


def test_query_cron_status_reads_consecutive_failures_from_logs():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE cron_tasks (
            id INTEGER PRIMARY KEY,
            source_id TEXT,
            label TEXT,
            cron_expr TEXT,
            enabled INTEGER
        );
        CREATE TABLE cron_logs (
            id INTEGER PRIMARY KEY,
            task_id INTEGER,
            started_at TEXT,
            finished_at TEXT,
            status TEXT,
            error_msg TEXT
        );
        INSERT INTO cron_tasks VALUES
          (1, 'ths_flash', '同花快讯主任务', '* * * * *', 1),
          (2, 'ths_flash', '同花快讯补偿任务', '* * * * *', 1);
        INSERT INTO cron_logs VALUES
          (1, 1, '2026-09-06T09:00:00+08:00', '2026-09-06T09:01:00+08:00', 'success', ''),
          (2, 1, '2026-09-06T09:10:00+08:00', '2026-09-06T09:11:00+08:00', 'failed', 'bad json'),
          (3, 1, '2026-09-06T09:20:00+08:00', '2026-09-06T09:21:00+08:00', 'failed', 'bad json'),
          (4, 2, '2026-09-06T09:30:00+08:00', '2026-09-06T09:31:00+08:00', 'failed', 'bad json');
        """
    )

    jobs = health_routes._query_cron_status(
        conn,
        now=datetime(2026, 9, 6, 9, 40, tzinfo=health_routes.BEIJING_TZ),
    )

    assert len(jobs) == 2
    assert all(job["health"]["status"] == "alert" for job in jobs)
    assert all(job["health"]["consecutive_failures"] == 3 for job in jobs)
    assert all(
        job["health"]["last_success_at"] == "2026-09-06T09:01:00+08:00"
        for job in jobs
    )
    conn.close()


def test_health_probe_dispatches_configured_channels(monkeypatch):
    calls = []
    monkeypatch.setenv(health_probe.CRON_ALERT_CHANNELS_ENV, "email,dingtalk")
    monkeypatch.setenv(health_probe.CRON_ALERT_EMAIL_ENV, "ops@example.com")
    monkeypatch.setattr(
        health_probe,
        "now_bj",
        lambda: datetime(2026, 9, 6, tzinfo=health_probe.BJ_TZ),
    )

    def fake_dispatch(title, content, **kwargs):
        calls.append({"title": title, "content": content, **kwargs})
        return {"ok": True}

    monkeypatch.setattr("strategies.redk.common.dispatch_markdown", fake_dispatch)
    result = health_probe.dispatch_cron_alerts(
        [
            {
                "task_id": 1,
                "source_id": "ths_flash",
                "last_run_at": "2026-09-06T11:53:00+08:00",
                "last_error": "exit code 1",
                "health": {
                    "last_success_at": "2026-09-06T10:00:00+08:00",
                    "reasons": ["连续失败 3 次（阈值 3）"],
                },
            }
        ]
    )

    assert result[0]["result"]["ok"] is True
    assert result[0]["status"] == "sent"
    assert calls[0]["channels"] == ["email", "dingtalk"]
    assert calls[0]["mail_to"] == "ops@example.com"
    assert calls[0]["event_key"] == "cron_health_ths_flash_2026-09-06"


def _cron_alert(source_id: str) -> dict:
    return {
        "task_id": 1,
        "source_id": source_id,
        "last_run_at": "2026-09-06T11:53:00+08:00",
        "last_error": "exit code 1",
        "health": {
            "last_success_at": "2026-09-06T10:00:00+08:00",
            "reasons": ["连续失败 3 次（阈值 3）"],
        },
    }


def test_dispatch_continues_after_one_formatter_fails(monkeypatch, caplog):
    monkeypatch.setattr(
        health_probe,
        "now_bj",
        lambda: datetime(2026, 9, 6, tzinfo=health_probe.BJ_TZ),
    )

    def fake_dispatch(title, content, **kwargs):
        if kwargs["event_key"].startswith("cron_health_bad_source_"):
            raise RuntimeError("formatter blew up")
        return {"ok": True, "event_key": kwargs["event_key"]}

    monkeypatch.setattr(health_probe, "_load_dispatch_markdown", lambda: fake_dispatch)
    with caplog.at_level("ERROR", logger="fin-data.health_probe"):
        result = health_probe.dispatch_cron_alerts(
            [_cron_alert("bad_source"), _cron_alert("ths_flash")]
        )

    assert [item["status"] for item in result] == ["failed", "sent"]
    assert result[0]["result"]["ok"] is False
    assert "RuntimeError" in result[0]["result"]["error"]
    assert result[1]["result"]["ok"] is True
    assert "bad_source" in caplog.text


def test_dispatch_marks_channel_failure_without_raising(monkeypatch):
    monkeypatch.setattr(
        health_probe,
        "_load_dispatch_markdown",
        lambda: (lambda *args, **kwargs: {"ok": False, "error": "dispatch_not_found"}),
    )
    result = health_probe.dispatch_cron_alerts(
        [_cron_alert("ths_flash"), _cron_alert("yp_topic")]
    )

    assert [item["source_id"] for item in result] == ["ths_flash", "yp_topic"]
    assert [item["status"] for item in result] == ["failed", "failed"]
    assert all(item["result"]["error"] == "dispatch_not_found" for item in result)


def test_dispatch_marks_failed_when_loader_breaks(monkeypatch, caplog):
    def boom():
        raise ModuleNotFoundError("No module named 'strategies.redk'")

    monkeypatch.setattr(health_probe, "_load_dispatch_markdown", boom)
    with caplog.at_level("ERROR", logger="fin-data.health_probe"):
        result = health_probe.dispatch_cron_alerts(
            [_cron_alert("ths_flash"), _cron_alert("yp_topic")]
        )

    assert [item["status"] for item in result] == ["failed", "failed"]
    assert all("ModuleNotFoundError" in item["result"]["error"] for item in result)
    assert "strategies.redk" in caplog.text


def _run_probe_import_snippet(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code, str(FIN_DATA_ROOT)],
        cwd=FIN_DATA_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_script_dir_shadows_strategies_package_until_probe_fixes_path():
    """cron 的 ``python strategies/health_probe.py`` 会让 strategies.py 挡住包。"""
    code = r"""
import importlib.util
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "strategies"))
sys.path.append(str(root))
try:
    import strategies.redk  # noqa: F401
except ModuleNotFoundError as exc:
    message = str(exc)
else:
    raise SystemExit("shadowed import unexpectedly succeeded")
if "strategies.redk" not in message or "not a package" not in message:
    raise SystemExit("unexpected error: " + message)

spec = importlib.util.spec_from_file_location(
    "health_probe_script", root / "strategies" / "health_probe.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
dispatch = module._load_dispatch_markdown()
if dispatch.__name__ != "dispatch_markdown":
    raise SystemExit("wrong callable " + repr(dispatch))
if "strategies.redk.common" not in (dispatch.__module__ or ""):
    raise SystemExit("wrong module " + repr(dispatch.__module__))
print("ok")
"""
    completed = _run_probe_import_snippet(code)
    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert "ok" in completed.stdout


def test_probe_loader_imports_redk_when_only_script_dir_is_first():
    code = r"""
import importlib.util
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "strategies"))
sys.path.append(str(root))
spec = importlib.util.spec_from_file_location(
    "health_probe_script", root / "strategies" / "health_probe.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
dispatch = module._load_dispatch_markdown()
if not callable(dispatch) or dispatch.__name__ != "dispatch_markdown":
    raise SystemExit("dispatch not loaded")
print("ok")
"""
    completed = _run_probe_import_snippet(code)
    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert "ok" in completed.stdout
