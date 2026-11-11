"""2026-10 长期失败 cron 的回归：不连生产库、不请求上游。"""

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_cleanup():
    path = ROOT / "scripts" / "cleanup_tables.py"
    spec = importlib.util.spec_from_file_location("cleanup_tables_under_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _DictCursor:
    def __init__(self, total: int, old: int, batch: int):
        self.total = total
        self.remaining = old
        self.batch = batch
        self.sql: list[str] = []
        self.rowcount = 0
        self._kind = ""

    def execute(self, sql, _params=None):
        self.sql.append(sql)
        if sql.startswith("SELECT COUNT"):
            self._kind = "old" if "WHERE" in sql else "total"
            self.rowcount = 0
            return
        if sql.startswith("DELETE"):
            deleted = min(self.batch, self.remaining)
            self.remaining -= deleted
            self.rowcount = deleted
            self._kind = "delete"
            return
        if sql.startswith("OPTIMIZE"):
            self.rowcount = 0
            return
        raise AssertionError(sql)

    def fetchone(self):
        if self._kind == "total":
            return {"n": self.total}
        if self._kind == "old":
            return {"COUNT(*)": self.remaining + self.rowcount}
        raise AssertionError(self._kind)

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _Conn:
    def __init__(self, cursor):
        self.cursor_obj = cursor
        self.commits = 0

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commits += 1


def test_cleanup_dict_cursor_counts_and_batches(monkeypatch, capsys):
    mod = _load_cleanup()
    monkeypatch.setattr(mod, "BATCH_PAUSE_SECONDS", 0)
    cur = _DictCursor(total=10, old=5, batch=2)
    conn = _Conn(cur)

    result = mod.cleanup_one_table(
        conn,
        "cron_logs",
        {"column": "started_at", "type": "iso_str", "retention_days": 30},
        True,
        optimize=False,
        batch_size=2,
    )

    assert result["ok"] is True
    assert result["rows_total"] == 10
    assert result["rows_to_delete"] == 5
    assert result["deleted"] == 5
    assert conn.commits == 3
    assert all("LIMIT 2" in sql for sql in cur.sql if sql.startswith("DELETE"))
    out = capsys.readouterr().out
    assert "[delete]" in out
    assert "would-delete" not in out
    assert result["retention_days"] == 30


def test_cleanup_dry_run_does_not_delete(capsys):
    mod = _load_cleanup()
    cur = _DictCursor(total=4, old=2, batch=2)
    result = mod.cleanup_one_table(
        _Conn(cur),
        "ths_flash",
        {"column": "create_time", "type": "unix_seconds", "retention_days": 30},
        False,
    )
    assert result["ok"] is True
    assert result["deleted"] == 0
    assert result["rows_to_delete"] == 2
    assert not any(sql.startswith("DELETE") for sql in cur.sql)
    out = capsys.readouterr().out
    assert "[would-delete]" in out
    assert "[delete]" not in out


def test_cleanup_config_deletes_nothing(capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("cleanup_tables_config_test", ROOT / "scripts" / "cleanup_tables.py")
    cleanup_tables = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cleanup_tables)
    cfg = json.loads((ROOT / "config" / "cleanup_config.json").read_text(encoding="utf-8"))
    assert cfg["tables"] == {}
    assert "永久保留" in cfg["_retention_policy"]
    assert cleanup_tables.main(["--apply"]) == 0
    assert "数据全部保留" in capsys.readouterr().out


def test_share_float_uses_ann_date_windows_not_deep_offset(tmp_path, monkeypatch):
    from crawl import crawl_fina_event

    db = tmp_path / "events.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE fina_dividend (ts_code TEXT, end_date TEXT, ann_date TEXT, "
        "PRIMARY KEY (ts_code, end_date, ann_date))"
    )
    conn.execute(
        "CREATE TABLE fina_repurchase (ts_code TEXT, ann_date TEXT, PRIMARY KEY (ts_code, ann_date))"
    )
    conn.execute(
        "CREATE TABLE fina_share_float (ts_code TEXT, float_date TEXT, ann_date TEXT, "
        "PRIMARY KEY (ts_code, float_date))"
    )
    conn.execute(
        "INSERT INTO fina_share_float (ts_code, float_date, ann_date) VALUES (?, ?, ?)",
        ("300750.SZ", "2026-06-01", "2026-03-12"),
    )
    conn.commit()
    conn.close()

    calls = []

    def fake_call(api, **kwargs):
        calls.append((api, dict(kwargs)))
        return []

    monkeypatch.setattr(crawl_fina_event, "_tushare_call", fake_call)
    summary = crawl_fina_event.run_incremental(
        "20260316", db_path=str(db), max_days=None
    )
    share_calls = [kwargs for api, kwargs in calls if api == "share_float"]
    assert [item["ann_date"] for item in share_calls] == [
        "20260313",
        "20260314",
        "20260315",
        "20260316",
    ]
    assert all("start_date" not in item and "end_date" not in item for item in share_calls)
    assert all(int(item.get("offset") or 0) < 100_000 for _api, item in calls)
    assert summary["events"]["share_float"]["latest_ann_date_before"] == "20260312"
    assert summary["events"]["share_float"]["capped"] is False


def test_share_float_default_cap_is_fourteen_days(tmp_path, monkeypatch):
    from crawl import crawl_fina_event

    db = tmp_path / "events.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE fina_dividend (ts_code TEXT, end_date TEXT, ann_date TEXT)"
    )
    conn.execute("CREATE TABLE fina_repurchase (ts_code TEXT, ann_date TEXT)")
    conn.execute(
        "CREATE TABLE fina_share_float (ts_code TEXT, float_date TEXT, ann_date TEXT)"
    )
    conn.execute(
        "INSERT INTO fina_share_float (ts_code, float_date, ann_date) VALUES (?, ?, ?)",
        ("300750.SZ", "2026-06-01", "2026-03-12"),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(crawl_fina_event, "_tushare_call", lambda *_a, **_k: [])

    summary = crawl_fina_event.run_incremental("20260430", db_path=str(db), dry_run=True)
    event = summary["events"]["share_float"]
    assert event["planned_days"] == crawl_fina_event.SHARE_FLOAT_CATCHUP_DAYS
    assert event["start_date"] == "20260313"
    assert event["capped"] is True
    assert event["remaining_days"] > event["planned_days"]
    assert event["fetched"] == 0


def test_event_pages_refuse_offset_at_tushare_limit(monkeypatch):
    from crawl import crawl_fina_event

    offsets = []

    def fake_page(_event_type, **kwargs):
        offsets.append(int(kwargs.get("offset") or 0))
        return [{"ts_code": "X"}] * int(kwargs["page_size"])

    monkeypatch.setattr(crawl_fina_event, "fetch_event_page", fake_page)
    with pytest.raises(RuntimeError, match="100000"):
        crawl_fina_event.fetch_event_pages(
            "share_float", ann_date="20260313", page_size=5000
        )
    assert offsets
    assert max(offsets) < 100_000


def test_financial_statement_since_dry_run_does_not_call_upstream(monkeypatch):
    from crawl import crawl_financial_statement

    def explode(*_args, **_kwargs):
        raise AssertionError("dry-run must not call tushare")

    monkeypatch.setattr(crawl_financial_statement, "_tushare_call", explode)
    summary = crawl_financial_statement.run_ann_date_window(
        "20260902", "20260904", dry_run=True
    )
    assert summary["dry_run"] is True
    assert summary["days"] == 3
    assert summary["apis"]["income"]["written"] == 0


def test_yp_topic_missing_target_date_is_skip(monkeypatch, capsys):
    import crawl.crawl_yp_topic as mod

    monkeypatch.setattr(mod, "_trade_day_state", lambda _date: "open")
    monkeypatch.setattr(
        mod,
        "_fetch_json",
        lambda *_args, **_kwargs: {
            "stRsp": {"vThemeData": [{"effectiveTime": 20260901, "sPlateCode": "OLD"}]}
        },
    )

    assert mod.main(["--date", "2026-09-02"]) == 0
    out = capsys.readouterr().out
    assert "跳过" in out
    assert "无目标日期数据" in out


def test_yp_topic_closed_day_skips_without_fetch(monkeypatch):
    import crawl.crawl_yp_topic as mod

    monkeypatch.setattr(mod, "_trade_day_state", lambda _date: "closed")

    def explode(*_args, **_kwargs):
        raise AssertionError("holiday must not fetch")

    monkeypatch.setattr(mod, "crawl_one_date", explode)
    assert mod.main(["--date", "2026-10-01"]) == 0


def test_yp_topic_cron_is_weekday_not_all_day():
    from cron import cron_store

    expr = cron_store.BUILTIN_CRON_TASKS["yp_topic"]["cron_expr"]
    assert expr == "20 15,18,21 * * 0-4"
    assert "1-5" not in expr


def test_freshness_uses_trade_calendar_and_keeps_real_staleness(tmp_path):
    from crawl import crawl_local_freshness

    db = tmp_path / "fresh.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE fundamental_financial_statement (
            instrument_id INTEGER, report_type TEXT, end_date TEXT,
            ann_date TEXT, statement_type TEXT
        );
        CREATE TABLE fina_dividend (ts_code TEXT, end_date TEXT, ann_date TEXT);
        CREATE TABLE fina_repurchase (ts_code TEXT, ann_date TEXT);
        CREATE TABLE fina_share_float (ts_code TEXT, float_date TEXT, ann_date TEXT);
        CREATE TABLE core_trade_calendar (
            market TEXT, trade_date TEXT, is_trade_day INTEGER
        );
        INSERT INTO fundamental_financial_statement
          (instrument_id, report_type, end_date, ann_date, statement_type)
          VALUES (1, '1', '2026-06-30', '2026-09-01', 'income');
        INSERT INTO fina_dividend (ts_code, end_date, ann_date)
          VALUES ('600519.SH', '2026-06-30', '2026-09-30');
        INSERT INTO fina_repurchase (ts_code, ann_date) VALUES ('601318.SH', '2026-09-30');
        INSERT INTO fina_share_float (ts_code, float_date, ann_date)
          VALUES ('300750.SZ', '2026-06-01', '2026-03-12');
        """
    )
    # 国庆周：10-01..10-07 休市，最近开市日是 09-30/29/28。
    day = date(2026, 9, 1)
    while day <= date(2026, 10, 7):
        open_day = day <= date(2026, 9, 30) and day.weekday() < 5
        for market in ("SH", "SZ"):
            conn.execute(
                "INSERT INTO core_trade_calendar (market, trade_date, is_trade_day) VALUES (?, ?, ?)",
                (market, day.isoformat(), 1 if open_day else 0),
            )
        day += timedelta(days=1)
    conn.commit()
    conn.close()

    result = crawl_local_freshness.inspect_freshness(
        db_path=str(db), today=date(2026, 10, 7)
    )
    by_table = {item["table"]: item for item in result["checked"] if item.get("status") != "skipped"}
    dividend = by_table["fina_dividend"]
    assert dividend["cutoff_basis"] == "trade_calendar"
    assert dividend["status"] == "ok"
    assert dividend["cutoff"] == "2026-09-28"
    assert by_table["fina_share_float"]["status"] == "stale"
    assert by_table["fundamental_financial_statement"]["status"] == "stale"
    assert result["ok"] is False
    assert any("fina_share_float" in issue for issue in result["issues"])
    assert any("fundamental_financial_statement" in issue for issue in result["issues"])
    assert not any("fina_dividend" in issue for issue in result["issues"])


def test_abandon_stale_running_logs(tmp_path):
    from cron import cron_store

    db = str(tmp_path / "cron.db")
    task = cron_store.create_task(
        "yp_topic", "20 15,18,21 * * 0-4", label="优品题材", db_path=db
    )
    now = datetime(2026, 10, 7, 12, 0, tzinfo=timezone(timedelta(hours=8)))
    recent = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO cron_logs (task_id, started_at, status) VALUES (?, ?, 'running')",
        (task["id"], "2026-09-03T10:00:00+08:00"),
    )
    conn.execute(
        "INSERT INTO cron_logs (task_id, started_at, status) VALUES (?, ?, 'running')",
        (task["id"], recent),
    )
    conn.execute(
        "INSERT INTO cron_logs (task_id, started_at, finished_at, status) VALUES (?, ?, ?, 'success')",
        (task["id"], "2026-09-01T10:00:00+08:00", "2026-09-01T10:01:00+08:00"),
    )
    conn.commit()
    conn.close()

    abandoned = cron_store.abandon_stale_running_logs(max_age_hours=6, db_path=db, now=now)
    assert abandoned == 1
    logs = {row["started_at"]: row for row in cron_store.list_logs(limit=10, db_path=db)}
    assert logs["2026-09-03T10:00:00+08:00"]["status"] == "abandoned"
    assert "abandoned" in logs["2026-09-03T10:00:00+08:00"]["error_msg"]
    assert logs[recent]["status"] == "running"
    assert logs["2026-09-01T10:00:00+08:00"]["status"] == "success"


def test_symbol_regex_accepts_shenwan_index():
    from quality.quality_runner import SYMBOL_RE

    assert re.search(SYMBOL_RE, "801010.SI")
    assert re.search(SYMBOL_RE, "600519.SH")
    assert not re.search(SYMBOL_RE, "NOT_A_SYMBOL")


def test_ifund_open_sync_uses_mysql_backend_when_db_type_is_mysql(monkeypatch):
    from unittest.mock import MagicMock
    from scripts import run_ifund_open_sync as sync_mod

    env = {
        "DB_TYPE": "mysql",
        "DB_HOST": "10.0.0.10",
        "DB_PORT": "3306",
        "DB_USER": "ifund_rw",
        "DB_PASSWORD": "secret",
        "IFUND_DB_NAME": "ifund",
    }
    assert sync_mod._resolve_db_backend(env) == "mysql"

    fake_conn = MagicMock()
    fake_cur = MagicMock()
    fake_cur.fetchone.return_value = {"n": 42}
    fake_conn.cursor.return_value.__enter__.return_value = fake_cur
    connect_calls = []

    def fake_connect(**kwargs):
        connect_calls.append(kwargs)
        return fake_conn

    import pymysql
    monkeypatch.setattr(pymysql, "connect", fake_connect)
    count_base = sync_mod._refresh_mysql("base", env)
    assert count_base == 42
    assert connect_calls[-1]["host"] == "10.0.0.10"
    assert connect_calls[-1]["database"] == "ifund"
    executed_sql = [c.args[0] for c in fake_cur.execute.call_args_list]
    assert any("UPDATE `open_fund_base_watermark` SET `observed_at`=%s" in s for s in executed_sql)


def test_openapi_cron_commands_do_not_hardcode_test_paths_or_single_stocks():
    from cron import cron_store

    openapi_keys = (
        "rt_a_stock_feed",
        "rt_index_feed",
        "rt_industry_feed",
        "rt_cls_concept_feed",
        "rt_stock_moneyflow",
        "rt_sz_etf_iopv",
        "eod_market_cross_section",
        "eod_daily_screens",
        "eod_cb_and_tail_daily",
        "gov_margin_targets_esg",
        "text_news_rolling",
        "text_chain_and_proposals",
        "macro_economy_curves",
        "ifund_base_sync",
        "ifund_extended_products",
        "open_market_prune_daily",
        "compat_diagnostics_prune",
    )
    for key in openapi_keys:
        assert key in cron_store.BUILTIN_CRON_TASKS
        cmd_str = " ".join(cron_store.SOURCE_COMMANDS[key])
        assert "/home/ubuntu" not in cmd_str
        assert "600519" not in cmd_str
    assert "valuation-latest" in " ".join(cron_store.SOURCE_COMMANDS["eod_cb_and_tail_daily"])
    assert "hk_margin_worker" in " ".join(cron_store.SOURCE_COMMANDS["gov_margin_targets_esg"])
    assert "yield-curve" in " ".join(cron_store.SOURCE_COMMANDS["macro_economy_curves"])


def test_preopen_call_auction_realtime_value_accepts_today_session_and_zero_close():
    from core import open_market_products as store

    current = datetime(2026, 11, 9, 9, 18, 0, tzinfo=timezone(timedelta(hours=8)))
    last_session = "2026-11-06"
    intraday = False
    master = {"symbol": "000563.SZ", "code": "000563", "name": "陕国投Ａ", "market": "SZ"}
    raw = {
        "ts_code": "000563.SZ",
        "trade_time": "2026-11-09 09:17:45",
        "pre_close": 2.86,
        "open": 0.0,
        "high": 0.0,
        "low": 0.0,
        "close": 0.0,
        "vol": 0,
        "amount": 0.0,
    }
    row = store.realtime_value("stock_realtime", master, raw, current, last_session, intraday)
    assert row["currentPrice"] == 2.86
    assert row["closePriceYDay"] == 2.86
    assert row["changeRatio"] == 0.0

