"""质量告警只投递新行，过期 pending 不发送、不删除。"""

from __future__ import annotations

from datetime import datetime

from quality import quality_runner, quality_store


class _Cursor:
    def __init__(self, rowcount: int = 82) -> None:
        self.rowcount = rowcount
        self.sql = ""
        self.args = ()

    def execute(self, sql, args) -> None:
        self.sql = sql
        self.args = args


class _Conn:
    def __init__(self, rowcount: int = 82) -> None:
        self.cur = _Cursor(rowcount)
        self.committed = False
        self.closed = False

    def cursor(self) -> _Cursor:
        return self.cur

    def commit(self) -> None:
        self.committed = True

    def close(self) -> None:
        self.closed = True


def test_expire_stale_pending_marks_old_rows_without_sending(monkeypatch):
    conn = _Conn()
    monkeypatch.setattr(quality_store, "get_connection", lambda: conn)
    now = datetime(2026, 10, 7, 2, 34)

    updated = quality_store.expire_stale_pending_alerts(max_age_hours=24, now=now)

    assert updated == 82
    assert conn.committed is True
    assert conn.closed is True
    assert "SET a.status = 'expired'" in conn.cur.sql
    assert "sent_at" not in conn.cur.sql.lower()
    assert "DELETE" not in conn.cur.sql.upper()
    assert conn.cur.args == (datetime(2026, 10, 6, 2, 34),)


def test_expire_disabled_when_max_age_is_not_positive(monkeypatch):
    def fail_connection():
        raise AssertionError("disabled expiry must not open the database")

    monkeypatch.setattr(quality_store, "get_connection", fail_connection)
    assert quality_store.expire_stale_pending_alerts(max_age_hours=0) == 0
    assert quality_store.expire_stale_pending_alerts(max_age_hours=-1) == 0


def test_new_quality_alert_does_not_replay_pending_backlog(monkeypatch):
    calls = []
    monkeypatch.setenv("FIN_DATA_QUALITY_ALERT_TO", "ops@example.com")
    monkeypatch.setattr(quality_runner, "has_alert_today", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        quality_runner,
        "insert_alert",
        lambda *args, **kwargs: calls.append(("insert", args, kwargs)) or 7,
    )
    monkeypatch.setattr(
        quality_runner,
        "_send_email",
        lambda *args, **kwargs: calls.append(("send", args[2])) or True,
    )
    monkeypatch.setattr(
        quality_runner,
        "mark_alert_sent",
        lambda *args, **kwargs: calls.append(("mark", args)),
    )

    result = quality_runner._maybe_alert(
        {"id": 1, "scope": "daily_kline", "check_type": "coverage", "name": "coverage"},
        11,
        {"result": "fail", "score": 1.0, "details": {"gap": 1}},
    )

    assert result["status"] == "sent"
    assert result["id"] == 7
    assert [item[0] for item in calls] == ["insert", "send", "mark"]
    assert calls[2][1] == (7, "sent")
    assert calls[1][1] == "ops@example.com"


def test_daily_check_expires_stale_pending_before_new_alerts(monkeypatch):
    order = []
    monkeypatch.setattr(quality_runner, "_quality_alert_max_age_hours", lambda: 24)
    monkeypatch.setattr(
        quality_runner,
        "expire_stale_pending_alerts",
        lambda **kwargs: order.append(("expire", kwargs["max_age_hours"])) or 82,
    )
    monkeypatch.setattr(
        quality_runner,
        "seed_default_checks",
        lambda: order.append("seed") or 0,
    )
    monkeypatch.setattr(quality_runner, "list_checks", lambda **kwargs: [])
    monkeypatch.setattr(quality_runner, "build_report", lambda: {"alerts_pending": 0})

    report = quality_runner.run_daily_check()

    assert order == [("expire", 24), "seed"]
    assert report["expired_pending_alerts"] == 82
    assert report["expire_error"] is None
    assert report["ran"] == []


def test_daily_check_continues_when_expire_fails(monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(quality_runner, "expire_stale_pending_alerts", boom)
    monkeypatch.setattr(quality_runner, "seed_default_checks", lambda: 0)
    monkeypatch.setattr(quality_runner, "list_checks", lambda **kwargs: [])
    monkeypatch.setattr(quality_runner, "build_report", lambda: {"alerts_pending": 82})

    report = quality_runner.run_daily_check()

    assert report["expired_pending_alerts"] == 0
    assert "db down" in report["expire_error"]
    assert report["alerts_pending"] == 82
