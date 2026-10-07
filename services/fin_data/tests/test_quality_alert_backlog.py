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


def _check():
    return {"id": 1, "scope": "daily_kline", "check_type": "coverage", "name": "coverage"}


def _outcome():
    return {"result": "fail", "score": 1.0, "details": {"gap": 1}}


def _clear_alert_env(monkeypatch):
    for name in (
        "FIN_DATA_QUALITY_ALERT_TO",
        "QUALITY_ALERT_EMAIL",
        "IMHUB_SMTP_PASS",
        "EMAIL_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)


def _arm_alert_channel(monkeypatch):
    monkeypatch.setenv("FIN_DATA_QUALITY_ALERT_TO", "ops@example.com")
    monkeypatch.setenv("IMHUB_SMTP_PASS", "test-secret")


def test_new_quality_alert_does_not_replay_pending_backlog(monkeypatch):
    calls = []
    _arm_alert_channel(monkeypatch)
    monkeypatch.setattr(quality_runner, "has_alert_today", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        quality_runner,
        "insert_alert",
        lambda *args, **kwargs: calls.append(("insert", args, kwargs)) or 7,
    )
    monkeypatch.setattr(
        quality_runner,
        "_send_email",
        lambda *args, **kwargs: calls.append(("send", args[2])) or (True, ""),
    )
    monkeypatch.setattr(
        quality_runner,
        "mark_alert_sent",
        lambda *args, **kwargs: calls.append(("mark", args)),
    )

    result = quality_runner._maybe_alert(_check(), 11, _outcome())

    assert result["status"] == "sent"
    assert result["id"] == 7
    assert [item[0] for item in calls] == ["insert", "send", "mark"]
    assert calls[2][1] == (7, "sent")
    assert calls[1][1] == "ops@example.com"


def test_missing_recipient_marks_skipped_no_channel(monkeypatch, caplog):
    _clear_alert_env(monkeypatch)
    monkeypatch.setenv("IMHUB_SMTP_PASS", "test-secret")
    calls = []
    monkeypatch.setattr(quality_runner, "has_alert_today", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        quality_runner,
        "insert_alert",
        lambda *args, **kwargs: calls.append(kwargs.get("status")) or 4,
    )
    monkeypatch.setattr(
        quality_runner,
        "_send_email",
        lambda *args, **kwargs: calls.append("send") or (True, ""),
    )

    with caplog.at_level("WARNING", logger="fin-data.quality"):
        result = quality_runner._maybe_alert(_check(), 11, _outcome())

    assert result["status"] == "skipped_no_channel"
    assert result["emailed"] is False
    assert "FIN_DATA_QUALITY_ALERT_TO" in result["error"]
    assert calls == ["skipped_no_channel"]
    assert "skipped_no_channel" in caplog.text
    assert "strategies.redk" not in caplog.text


def test_missing_smtp_password_marks_skipped_no_channel(monkeypatch, caplog):
    _clear_alert_env(monkeypatch)
    monkeypatch.setenv("QUALITY_ALERT_EMAIL", "ops@example.com")
    calls = []
    monkeypatch.setattr(quality_runner, "has_alert_today", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        quality_runner,
        "insert_alert",
        lambda *args, **kwargs: calls.append(kwargs.get("status")) or 4,
    )
    monkeypatch.setattr(
        quality_runner,
        "_send_email",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not send")),
    )

    with caplog.at_level("WARNING", logger="fin-data.quality"):
        result = quality_runner._maybe_alert(_check(), 11, _outcome())

    assert result["status"] == "skipped_no_channel"
    assert "IMHUB_SMTP_PASS" in result["error"]
    assert calls == ["skipped_no_channel"]
    assert "IMHUB_SMTP_PASS" in caplog.text


def test_send_failure_marks_failed_with_error(monkeypatch, caplog):
    _arm_alert_channel(monkeypatch)
    calls = []
    monkeypatch.setattr(quality_runner, "has_alert_today", lambda *args, **kwargs: False)
    monkeypatch.setattr(quality_runner, "insert_alert", lambda *args, **kwargs: 9)
    monkeypatch.setattr(
        quality_runner,
        "_send_email",
        lambda *args, **kwargs: (False, "smtp refused"),
    )
    monkeypatch.setattr(
        quality_runner,
        "mark_alert_failure",
        lambda alert_id, error: calls.append((alert_id, error)),
    )
    monkeypatch.setattr(
        quality_runner,
        "mark_alert_sent",
        lambda *args, **kwargs: calls.append(("sent", args)),
    )

    with caplog.at_level("WARNING", logger="fin-data.quality"):
        result = quality_runner._maybe_alert(_check(), 11, _outcome())

    assert result["status"] == "failed"
    assert result["error"] == "smtp refused"
    assert result["emailed"] is False
    assert calls == [(9, "smtp refused")]
    assert "smtp refused" in caplog.text


def test_send_exception_marks_failed_with_error(monkeypatch):
    _arm_alert_channel(monkeypatch)
    calls = []
    monkeypatch.setattr(quality_runner, "has_alert_today", lambda *args, **kwargs: False)
    monkeypatch.setattr(quality_runner, "insert_alert", lambda *args, **kwargs: 9)

    def boom(*args, **kwargs):
        raise RuntimeError("socket timeout")

    monkeypatch.setattr(quality_runner, "_send_email", boom)
    monkeypatch.setattr(
        quality_runner,
        "mark_alert_failure",
        lambda alert_id, error: calls.append((alert_id, error)),
    )

    result = quality_runner._maybe_alert(_check(), 11, _outcome())

    assert result["status"] == "failed"
    assert "RuntimeError" in result["error"]
    assert "socket timeout" in result["error"]
    assert calls[0][0] == 9
    assert "socket timeout" in calls[0][1]


def test_mark_alert_failure_keeps_sent_at_null(monkeypatch):
    conn = _Conn(rowcount=1)
    monkeypatch.setattr(quality_store, "get_connection", lambda: conn)

    quality_store.mark_alert_failure(9, "smtp refused")

    assert conn.committed is True
    assert "status = %s" in conn.cur.sql
    assert "sent_at = NULL" in conn.cur.sql
    assert "send_error:" in conn.cur.sql
    assert conn.cur.args[0] == "failed"
    assert conn.cur.args[1] == "smtp refused"
    assert conn.cur.args[2] == 9


def test_relabel_pending_does_not_send_or_touch_sent_at(monkeypatch):
    conn = _Conn()
    monkeypatch.setattr(quality_store, "fit_alert_status", lambda status: status)
    monkeypatch.setattr(quality_store, "get_connection", lambda: conn)

    updated = quality_store.relabel_pending_no_channel()

    assert updated == 82
    assert "SET status = %s" in conn.cur.sql
    assert "sent_at" not in conn.cur.sql.lower()
    assert "DELETE" not in conn.cur.sql.upper()
    assert conn.cur.args == ("skipped_no_channel",)


def test_narrow_status_column_stores_short_name(monkeypatch):
    monkeypatch.setattr(quality_store, "alert_status_width", lambda: 16)

    assert quality_store.fit_alert_status("skipped_no_channel") == "skip_no_channel"
    assert quality_store.fit_alert_status("failed") == "failed"


def test_daily_check_expires_stale_pending_before_new_alerts(monkeypatch):
    order = []
    _arm_alert_channel(monkeypatch)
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


def test_daily_check_relabels_pending_when_channel_missing(monkeypatch):
    order = []
    _clear_alert_env(monkeypatch)
    monkeypatch.setattr(
        quality_runner,
        "relabel_pending_no_channel",
        lambda: order.append("relabel") or 82,
    )
    monkeypatch.setattr(
        quality_runner,
        "expire_stale_pending_alerts",
        lambda **kwargs: order.append("expire") or 0,
    )
    monkeypatch.setattr(quality_runner, "seed_default_checks", lambda: 0)
    monkeypatch.setattr(quality_runner, "list_checks", lambda **kwargs: [])
    monkeypatch.setattr(quality_runner, "build_report", lambda: {"alerts_pending": 0})

    report = quality_runner.run_daily_check()

    assert order == ["relabel"]
    assert report["relabeled_pending_alerts"] == 82
    assert report["expired_pending_alerts"] == 0
    assert "FIN_DATA_QUALITY_ALERT_TO" in report["channel_block"]


def test_daily_check_continues_when_expire_fails(monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("db down")

    _arm_alert_channel(monkeypatch)
    monkeypatch.setattr(quality_runner, "expire_stale_pending_alerts", boom)
    monkeypatch.setattr(quality_runner, "seed_default_checks", lambda: 0)
    monkeypatch.setattr(quality_runner, "list_checks", lambda **kwargs: [])
    monkeypatch.setattr(quality_runner, "build_report", lambda: {"alerts_pending": 82})

    report = quality_runner.run_daily_check()

    assert report["expired_pending_alerts"] == 0
    assert "db down" in report["expire_error"]
    assert report["alerts_pending"] == 82
