"""南向资金发布窗口、港股新鲜度阈值、cron 失败摘要。不连生产库、不打上游。"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import date, timedelta


def _open_days() -> set[str]:
    # 2026-10-19 港股休市；2026-10-21 是「今天」，还没发布。
    return {
        "20261007",
        "20261008",
        "20261009",
        "20261012",
        "20261013",
        "20261014",
        "20261015",
        "20261016",
        "20261020",
        "20261021",
    }


def test_published_window_excludes_today_and_hk_holiday():
    from crawl.crawl_hsgt import HSGT_LOOKBACK_SESSIONS, published_hsgt_window

    assert HSGT_LOOKBACK_SESSIONS == 8
    start, end = published_hsgt_window(_open_days(), today=date(2026, 10, 21))
    assert (start, end) == ("20261008", "20261020")
    assert "20261019" not in {start, end}
    assert end < "20261021"

    short = published_hsgt_window(_open_days(), today=date(2026, 10, 21), sessions=2)
    assert short == ("20261016", "20261020")


def test_empty_daily_reason_only_when_calendar_expects_rows():
    from crawl.crawl_hsgt import empty_daily_reason

    holiday = empty_daily_reason(
        start_date="20261019",
        end_date="20261019",
        daily_fetched=0,
        daily_written=0,
        open_days=_open_days(),
        calendar="core_trade_calendar",
    )
    assert holiday is None

    missing = empty_daily_reason(
        start_date="20261016",
        end_date="20261020",
        daily_fetched=0,
        daily_written=0,
        open_days=_open_days(),
        calendar="core_trade_calendar",
    )
    assert missing is not None
    assert "入库 0 行" in missing
    assert "2 个开市日" in missing

    unknown = empty_daily_reason(
        start_date="20261020",
        end_date="20261020",
        daily_fetched=0,
        daily_written=0,
        open_days=set(),
        calendar="unavailable",
    )
    assert unknown is not None
    assert "日历不可用" in unknown

    written = empty_daily_reason(
        start_date="20261016",
        end_date="20261020",
        daily_fetched=1,
        daily_written=1,
        open_days=_open_days(),
        calendar="core_trade_calendar",
    )
    assert written is None


def _patch_crawl(monkeypatch, rows_for):
    from crawl import crawl_hsgt

    calls = []
    written = []

    def fake_fetch(api_name, *, start_date, end_date, hk_open_days=None):
        calls.append(
            {
                "api": api_name,
                "start": start_date,
                "end": end_date,
                "open_days": set(hk_open_days or []),
            }
        )
        return rows_for(api_name)

    def fake_persist(record_type, items, conn=None):
        written.append((record_type, list(items)))
        return len(items)

    monkeypatch.setattr(crawl_hsgt, "_today", lambda: date(2026, 10, 21))
    monkeypatch.setattr(
        crawl_hsgt,
        "load_hsgt_open_days",
        lambda: (_open_days(), "core_trade_calendar"),
    )
    monkeypatch.setattr(crawl_hsgt, "fetch_ggt", fake_fetch)
    monkeypatch.setattr(crawl_hsgt, "persist_hsgt_items", fake_persist)
    return calls, written


def test_default_crawl_uses_published_window_and_upsert_path(monkeypatch, capsys):
    from crawl import crawl_hsgt

    calls, written = _patch_crawl(
        monkeypatch,
        lambda api: [{"trade_date": "20261016", "net_amount": 1}]
        if api == "ggt_daily"
        else [],
    )

    assert crawl_hsgt.main([]) == 0
    assert crawl_hsgt.main([]) == 0

    assert [call["start"] for call in calls if call["api"] == "ggt_daily"] == [
        "20261008",
        "20261008",
    ]
    assert {call["end"] for call in calls} == {"20261020"}
    top10_calls = [call for call in calls if call["api"] == "ggt_top10"]
    assert top10_calls
    assert all("20261019" not in call["open_days"] for call in top10_calls)
    assert all(call["end"] < "20261021" for call in top10_calls)
    assert written[0][0] == "daily"
    assert written[0][1][0]["trade_date"] == "20261016"
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["ok"] is True
    assert payload["window_sessions"] == 8
    assert payload["calendar"] == "core_trade_calendar"


def test_zero_rows_on_open_window_exits_nonzero(monkeypatch, capsys):
    from crawl import crawl_hsgt

    _patch_crawl(monkeypatch, lambda _api: [])

    assert crawl_hsgt.main([]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("ggt_daily 入库 0 行")
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["ok"] is False
    assert payload["daily_fetched"] == 0
    assert "8 个开市日" in payload["error"]


def test_explicit_hk_holiday_with_zero_rows_succeeds(monkeypatch, capsys):
    from crawl import crawl_hsgt

    calls, _written = _patch_crawl(monkeypatch, lambda _api: [])

    assert crawl_hsgt.main(["--date", "20261019"]) == 0
    assert calls[0]["start"] == "20261019"
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["ok"] is True


def test_explicit_open_day_with_zero_rows_fails(monkeypatch, capsys):
    from crawl import crawl_hsgt

    _patch_crawl(monkeypatch, lambda _api: [])

    assert crawl_hsgt.main(["--date", "2026-10-20"]) == 1
    assert "20261020" in capsys.readouterr().out


def test_missing_calendar_does_not_guess_weekdays(monkeypatch, capsys):
    from crawl import crawl_hsgt

    monkeypatch.setattr(crawl_hsgt, "load_hsgt_open_days", lambda: (set(), "unavailable"))
    called = []
    monkeypatch.setattr(crawl_hsgt, "run_hsgt", lambda *args, **kwargs: called.append(args))

    assert crawl_hsgt.main([]) == 1
    assert called == []
    assert "拒绝按工作日猜测" in capsys.readouterr().out


def test_backfill_ends_on_latest_published_hk_session(monkeypatch):
    from crawl import crawl_hsgt

    calls, _written = _patch_crawl(
        monkeypatch,
        lambda api: [{"trade_date": "20261020"}] if api == "ggt_daily" else [],
    )

    assert crawl_hsgt.main(["--backfill", "1"]) == 0
    daily = next(call for call in calls if call["api"] == "ggt_daily")
    assert daily["end"] == "20261020"
    assert daily["start"] == "20260920"


def test_top10_requests_only_hk_open_days(monkeypatch):
    from crawl import crawl_hsgt

    calls = []
    monkeypatch.setattr(crawl_hsgt.time, "sleep", lambda *_args: None)
    monkeypatch.setattr(
        crawl_hsgt,
        "tushare_call",
        lambda _api, **kwargs: calls.append(kwargs["trade_date"]) or [],
    )

    rows = crawl_hsgt.fetch_ggt(
        "ggt_top10",
        start_date="20261015",
        end_date="20261020",
        hk_open_days={"20261016", "20261020"},
    )

    assert rows == []
    assert calls == ["20261016", "20261020"]


def test_hk_open_days_ignore_a_share_calendar(tmp_path, monkeypatch):
    from core.db_connection import get_connection
    from crawl import crawl_hsgt

    db = tmp_path / "cal.db"
    raw = sqlite3.connect(db)
    raw.executescript(
        """
        CREATE TABLE core_trade_calendar (
            market TEXT, trade_date TEXT, is_trade_day INTEGER
        );
        INSERT INTO core_trade_calendar VALUES ('HK', '2026-10-19', 0);
        INSERT INTO core_trade_calendar VALUES ('HK', '2026-10-20', 1);
        INSERT INTO core_trade_calendar VALUES ('SH', '2026-10-19', 1);
        CREATE TABLE tushare_trade_cal (
            cal_date TEXT, is_open INTEGER, exchange TEXT
        );
        INSERT INTO tushare_trade_cal VALUES ('20261019', 1, 'SSE');
        """
    )
    raw.commit()
    raw.close()
    monkeypatch.setattr(crawl_hsgt, "get_connection", lambda: get_connection(str(db)))

    opened, calendar = crawl_hsgt.load_hsgt_open_days()

    assert calendar == "core_trade_calendar"
    assert opened == {"20261020"}


def test_hk_open_days_fallback_filters_exchange(tmp_path, monkeypatch):
    from core.db_connection import get_connection
    from crawl import crawl_hsgt

    db = tmp_path / "fallback.db"
    raw = sqlite3.connect(db)
    raw.execute(
        "CREATE TABLE tushare_trade_cal (cal_date TEXT, is_open INTEGER, exchange TEXT)"
    )
    raw.executemany(
        "INSERT INTO tushare_trade_cal VALUES (?, ?, ?)",
        [
            ("20261019", 1, "SSE"),
            ("20261020", 1, "HKEX"),
            ("20261016", 1, None),
        ],
    )
    raw.commit()
    raw.close()
    monkeypatch.setattr(crawl_hsgt, "get_connection", lambda: get_connection(str(db)))

    opened, calendar = crawl_hsgt.load_hsgt_open_days()

    assert calendar == "tushare_trade_cal"
    assert opened == {"20261020"}


def _required_fresh_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE fundamental_financial_statement (ann_date TEXT);
        CREATE TABLE fina_dividend (ann_date TEXT);
        CREATE TABLE fina_repurchase (ann_date TEXT);
        CREATE TABLE fina_share_float (ann_date TEXT);
        CREATE TABLE flow_hsgt_flow (trade_date TEXT);
        CREATE TABLE flow_block_trade (trade_date TEXT);
        INSERT INTO fundamental_financial_statement VALUES ('2026-10-20');
        INSERT INTO fina_dividend VALUES ('2026-10-20');
        INSERT INTO fina_repurchase VALUES ('2026-10-20');
        INSERT INTO fina_share_float VALUES ('2026-10-20');
        """
    )


def test_hsgt_freshness_uses_hk_calendar_not_a_share(tmp_path):
    from crawl import crawl_local_freshness

    db = tmp_path / "fresh.db"
    conn = sqlite3.connect(db)
    _required_fresh_tables(conn)
    conn.execute("INSERT INTO flow_hsgt_flow VALUES ('2026-10-16')")
    conn.execute("INSERT INTO flow_block_trade VALUES ('2026-10-16')")
    conn.execute(
        """
        CREATE TABLE core_trade_calendar (
            market TEXT, trade_date TEXT, is_trade_day INTEGER
        )
        """
    )
    day = date(2026, 9, 1)
    while day <= date(2026, 10, 21):
        a_open = day.weekday() < 5
        hk_open = a_open and day != date(2026, 10, 19)
        conn.execute(
            "INSERT INTO core_trade_calendar VALUES (?, ?, ?)",
            ("SH", day.isoformat(), 1 if a_open else 0),
        )
        conn.execute(
            "INSERT INTO core_trade_calendar VALUES (?, ?, ?)",
            ("HK", day.isoformat(), 1 if hk_open else 0),
        )
        day += timedelta(days=1)
    conn.commit()

    result = crawl_local_freshness.inspect_freshness(db_path=str(db), today=date(2026, 10, 21))
    by_table = {item["table"]: item for item in result["checked"]}
    hsgt = by_table["flow_hsgt_flow"]
    block = by_table["flow_block_trade"]
    assert hsgt["calendar"] == "HK"
    assert hsgt["cutoff_basis"] == "trade_calendar"
    assert hsgt["cutoff"] == "2026-10-16"
    assert hsgt["status"] == "ok"
    assert block["calendar"] == "CN"
    assert block["cutoff"] == "2026-10-19"
    assert block["status"] == "stale"
    assert not any("flow_hsgt_flow" in issue for issue in result["issues"])

    conn.execute("UPDATE flow_hsgt_flow SET trade_date = '2026-10-14'")
    conn.commit()
    conn.close()
    stale = crawl_local_freshness.inspect_freshness(db_path=str(db), today=date(2026, 10, 21))
    hsgt = next(item for item in stale["checked"] if item["table"] == "flow_hsgt_flow")
    assert hsgt["status"] == "stale"
    assert hsgt["cutoff"] == "2026-10-16"
    assert any("flow_hsgt_flow" in issue for issue in stale["issues"])


def test_hsgt_freshness_hk_fallback_ignores_a_share_exchange(tmp_path):
    from crawl import crawl_local_freshness

    db = tmp_path / "fallback-fresh.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE fundamental_financial_statement (ann_date TEXT);
        CREATE TABLE fina_dividend (ann_date TEXT);
        CREATE TABLE fina_repurchase (ann_date TEXT);
        CREATE TABLE fina_share_float (ann_date TEXT);
        CREATE TABLE flow_hsgt_flow (trade_date TEXT);
        CREATE TABLE tushare_trade_cal (
            cal_date TEXT, is_open INTEGER, exchange TEXT
        );
        INSERT INTO fundamental_financial_statement VALUES ('2026-10-20');
        INSERT INTO fina_dividend VALUES ('2026-10-20');
        INSERT INTO fina_repurchase VALUES ('2026-10-20');
        INSERT INTO fina_share_float VALUES ('2026-10-20');
        INSERT INTO flow_hsgt_flow VALUES ('2026-10-15');
        INSERT INTO tushare_trade_cal VALUES
          ('20261021', 1, 'HKEX'),
          ('20261020', 1, 'HKEX'),
          ('20261019', 1, 'SSE'),
          ('20261016', 1, 'HKEX'),
          ('20261015', 1, 'HKEX');
        """
    )
    conn.commit()
    conn.close()

    result = crawl_local_freshness.inspect_freshness(db_path=str(db), today=date(2026, 10, 21))
    hsgt = next(item for item in result["checked"] if item["table"] == "flow_hsgt_flow")
    assert hsgt["cutoff_basis"] == "trade_calendar"
    assert hsgt["cutoff"] == "2026-10-16"
    assert hsgt["status"] == "stale"


def test_hsgt_daily_schedule_moves_to_weekday_morning():
    from jobs.sync_definitions import SYNC_DEFINITIONS
    from cron import cron_store

    task = cron_store.BUILTIN_CRON_TASKS["hsgt_daily"]
    assert task["cron_expr"] == "20 8 * * 0-4"
    assert task["enabled"] == 1
    assert "08:20" in task["label"]
    assert cron_store.SOURCE_COMMANDS["hsgt_daily"][-1] == "crawl/crawl_hsgt.py"
    event = next(item for item in SYNC_DEFINITIONS if item.key == "event_hsgt")
    assert event.cron_expr == "30 17 * * 0-4"


def test_builtin_seed_keeps_existing_hsgt_daily_row(tmp_path):
    from cron import cron_store

    db = str(tmp_path / "cron.db")
    cron_store.init_cron_tables(db)
    conn = cron_store.get_connection(db)
    try:
        conn.execute(
            "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("hsgt_daily", "南向资金增量入库（工作日 17:30）", "30 17 * * 0-4", 0, "t", "t"),
        )
        conn.commit()
        cron_store._ensure_builtin_cron_tasks(conn)
        conn.commit()
        rows = conn.execute(
            "SELECT label, cron_expr, enabled, updated_at FROM cron_tasks WHERE source_id = ?",
            ("hsgt_daily",),
        ).fetchall()
    finally:
        conn.close()

    assert len(rows) == 1
    row = rows[0]
    assert row["cron_expr"] == "30 17 * * 0-4"
    assert row["enabled"] == 0
    assert "17:30" in row["label"]
    assert row["updated_at"] == "t"


def test_builtin_seed_inserts_missing_hsgt_daily_with_new_window(tmp_path):
    from cron import cron_store

    db = str(tmp_path / "cron.db")
    cron_store.seed_builtin_cron_tasks(db)
    conn = cron_store.get_connection(db)
    try:
        row = conn.execute(
            "SELECT label, cron_expr, enabled FROM cron_tasks WHERE source_id = ?",
            ("hsgt_daily",),
        ).fetchone()
    finally:
        conn.close()

    assert row["cron_expr"] == "20 8 * * 0-4"
    assert row["enabled"] == 1
    assert "08:20" in row["label"]


def test_failed_cron_error_msg_includes_output_head(tmp_path, monkeypatch):
    from cron import cron_store

    db = str(tmp_path / "cron.db")
    task = cron_store.create_task("hsgt_daily", "20 8 * * 0-4", label="hsgt", db_path=db)
    reason = "ggt_daily 入库 0 行（fetched=0），港股日历有 8 个开市日"
    long_output = reason + " " + ("x" * 380)

    class _Result:
        returncode = 1
        stdout = long_output
        stderr = "traceback-tail"
        timed_out = False

    monkeypatch.setattr(cron_store, "run_task_command", lambda *_args, **_kwargs: _Result())
    log_id = cron_store.run_task_impl(task["id"], db_path=db)
    log = cron_store.get_log(log_id, db_path=db)

    assert log["status"] == "failed"
    assert log["error_msg"].startswith(f"exit code 1: {reason}")
    # 500 字输出低于保留预算：stderr 尾部不再被丢弃，也不需要截断标记
    assert "traceback-tail" in log["error_msg"]
    assert "…" not in log["error_msg"]
    assert "traceback-tail" in log["output"]
    # stderr 已分离落库，不再只能从合并视图里推断
    assert log["stderr_output"] == "traceback-tail"

    # 超长输出：首尾都保留，堆栈尾部与业务原因同时可见
    huge = reason + " " + ("y" * 20000) + " TAIL-MARKER"

    class _Huge:
        returncode = 1
        stdout = huge
        stderr = ""
        timed_out = False

    monkeypatch.setattr(cron_store, "run_task_command", lambda *_args, **_kwargs: _Huge())
    huge_id = cron_store.run_task_impl(task["id"], db_path=db)
    huge_log = cron_store.get_log(huge_id, db_path=db)
    assert huge_log["error_msg"].startswith(f"exit code 1: {reason}")
    assert "TAIL-MARKER" in huge_log["error_msg"]
    assert len(huge_log["error_msg"]) <= cron_store.ERROR_MSG_COLUMN_WIDTH

    class _Ok:
        returncode = 0
        stdout = '{"ok": true}'
        stderr = ""
        timed_out = False

    monkeypatch.setattr(cron_store, "run_task_command", lambda *_args, **_kwargs: _Ok())
    ok_id = cron_store.run_task_impl(task["id"], db_path=db)
    ok_log = cron_store.get_log(ok_id, db_path=db)
    assert ok_log["status"] == "success"
    assert ok_log["error_msg"] == ""


def test_timeout_error_msg_includes_output_summary(tmp_path, monkeypatch):
    from cron import cron_store

    db = str(tmp_path / "cron.db")
    task = cron_store.create_task("hsgt_daily", "20 8 * * 0-4", db_path=db)

    def explode(*_args, **_kwargs):
        return cron_store.TaskCommandResult(
            returncode=None,
            stdout="partial ggt_daily",
            stderr="",
            timed_out=True,
        )

    monkeypatch.setattr(cron_store, "run_task_command", explode)
    log_id = cron_store.run_task_impl(task["id"], db_path=db)
    log = cron_store.get_log(log_id, db_path=db)

    assert log["status"] == "failed"
    assert log["error_msg"] == "执行超时: partial ggt_daily"
    assert "partial ggt_daily" in log["output"]
