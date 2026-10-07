"""港股 ETF 名称回填、逐只日线和红 K / 完整性口径。"""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from core.db_connection import get_connection as open_connection
from core.hk_product_master import (
    apply_hk_etf_name_backfill,
    plan_hk_etf_name_backfill,
)
from core.symbol_utils import listed_equity_sql
from crawl import crawl_hk_kline_stats as hk_red
from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS
from jobs.sync_definitions import SYNC_DEFINITIONS
from sync.canonical_sink import write_canonical_rows
from sync.hk_etf_daily import (
    CRON_BUDGET_CEILING_S,
    CRON_EXPR,
    backfill_hk_etf_daily,
    estimate_hk_etf_daily_calls,
    fetch_hk_daily_window,
    load_listed_hk_etf_symbols,
    missing_etf_symbols,
    resolve_cron_budget,
    run_scheduled_hk_etf_daily,
    supplement_hk_daily_etfs,
)


def test_schedule_times_stay_put() -> None:
    by_key = {item.key: item.cron_expr for item in SYNC_DEFINITIONS}
    assert by_key["hk_daily"] == "20 20 * * 0-4"
    assert by_key["event_hk_etf_index"] == "45 16 * * 0-4"
    assert BUILTIN_CRON_TASKS["hk_kline_stats"]["cron_expr"] == "40 22 * * 0-4"
    task = BUILTIN_CRON_TASKS["hk_etf_daily"]
    assert task["cron_expr"] == CRON_EXPR == "20 21 * * 0-4"
    assert task["enabled"] == 1
    assert SOURCE_COMMANDS["hk_etf_daily"][-1] == "scripts/run_hk_etf_daily.py"
    assert resolve_cron_budget(None) == CRON_BUDGET_CEILING_S == 1500
    assert resolve_cron_budget(9000) == 1500
    assert resolve_cron_budget(400) == 400


def test_name_backfill_fills_blanks_and_is_idempotent(tmp_path) -> None:
    path = str(tmp_path / "names.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT,
          code TEXT,
          market TEXT,
          name TEXT,
          name_en TEXT,
          instrument_type TEXT
        );
        CREATE TABLE hk_etf_basic (
          ts_code TEXT,
          symbol TEXT,
          name TEXT,
          enname TEXT
        );
        INSERT INTO core_instruments VALUES
          (1, '02800.HK', '02800', 'HK', NULL, NULL, 'etf'),
          (2, '03033.HK', '03033', 'HK', '', 'CSOP HSI', 'etf'),
          (3, '00700.HK', '00700', 'HK', NULL, NULL, 'equity'),
          (4, '07200.HK', '07200', 'HK', '南方两倍', NULL, 'etf'),
          (5, '09999.HK', '09999', 'HK', NULL, NULL, 'etf');
        INSERT INTO hk_etf_basic VALUES
          ('02800', '02800.HK', NULL, 'TRACKER FUND'),
          ('03033', '03033.HK', '南方恒生', 'CSOP HSI ETF'),
          ('00700', '00700.HK', '腾讯', 'TENCENT'),
          ('07200', '07200.HK', NULL, 'FL2 CSOP HSI');
        """
    )
    conn.commit()
    core = [dict(row) for row in conn.execute("SELECT * FROM core_instruments")]
    mirror = [dict(row) for row in conn.execute("SELECT * FROM hk_etf_basic")]
    plan = plan_hk_etf_name_backfill(core, mirror)
    by_symbol = {item["symbol"]: item["fields"] for item in plan["updates"]}
    assert plan["deleted"] == 0
    assert by_symbol["02800.HK"] == {"name": "TRACKER FUND", "name_en": "TRACKER FUND"}
    assert by_symbol["03033.HK"] == {"name": "南方恒生"}
    assert by_symbol["07200.HK"] == {"name_en": "FL2 CSOP HSI"}
    assert "00700.HK" not in by_symbol
    assert "09999.HK" not in by_symbol
    assert plan["skipped_no_source"] == 1

    dry = apply_hk_etf_name_backfill(conn.cursor(), conn, plan, apply=False)
    assert dry == {"dry_run": True, "planned": 3, "updated": 0, "deleted": 0}
    assert conn.execute("SELECT COUNT(*) AS n FROM core_instruments").fetchone()["n"] == 5
    assert conn.execute("SELECT name FROM core_instruments WHERE id=1").fetchone()["name"] is None

    applied = apply_hk_etf_name_backfill(conn.cursor(), conn, plan, apply=True)
    assert applied["updated"] == 3
    assert applied["deleted"] == 0
    tracker = dict(conn.execute("SELECT * FROM core_instruments WHERE id=1").fetchone())
    assert tracker["name"] == "TRACKER FUND"
    assert tracker["instrument_type"] == "etf"
    named = dict(conn.execute("SELECT * FROM core_instruments WHERE id=2").fetchone())
    assert named["name"] == "南方恒生"
    assert named["name_en"] == "CSOP HSI"
    kept = dict(conn.execute("SELECT * FROM core_instruments WHERE id=4").fetchone())
    assert kept["name"] == "南方两倍"
    assert kept["name_en"] == "FL2 CSOP HSI"
    assert conn.execute("SELECT COUNT(*) AS n FROM core_instruments").fetchone()["n"] == 5

    again_core = [dict(row) for row in conn.execute("SELECT * FROM core_instruments")]
    again = plan_hk_etf_name_backfill(again_core, mirror)
    assert again["updates"] == []
    assert again["deleted"] == 0
    second = apply_hk_etf_name_backfill(conn.cursor(), conn, again, apply=True)
    assert second["updated"] == 0
    conn.close()


def test_batch_membership_and_call_estimate() -> None:
    missing = missing_etf_symbols(
        [{"ts_code": "00700.HK"}, {"ts_code": "2800.HK"}],
        ["02800.HK", "03033.HK", "00700"],
    )
    assert missing == ["03033.HK"]

    short = estimate_hk_etf_daily_calls(452, "20200101", "20261006")
    assert short["calls_per_code"] == 1
    assert short["api_calls"] == 452
    assert short["calendar_days"] < 5000
    assert short["sleep_s"] == 3.0
    assert short["calls_per_min"] == 20.0
    assert short["pacing_s"] == 1356.0
    assert short["client_bucket_s"] == 271.2
    assert short["elapsed_s"] == short["pacing_s"]
    assert short["batch_trade_date_calls"] == short["calendar_days"]
    assert "3600" in short["note"]
    assert "20" in short["note"]

    start = date(2020, 1, 1)
    end = start + timedelta(days=5000)
    long = estimate_hk_etf_daily_calls(
        2, start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    )
    assert long["calendar_days"] == 5001
    assert long["calls_per_code"] == 2
    assert long["api_calls"] == 4


def test_range_fetch_splits_a_truncated_window() -> None:
    def fetch(_api, **kwargs):
        if kwargs.get("trade_date"):
            return [
                {
                    "ts_code": kwargs["ts_code"],
                    "trade_date": kwargs["trade_date"],
                    "open": 1,
                    "high": 1,
                    "low": 1,
                    "close": 1,
                }
            ]
        return [
            {
                "ts_code": "02800.HK",
                "trade_date": "20261006",
                "open": 1,
                "high": 1,
                "low": 1,
                "close": 1,
            }
        ]

    rows, calls = fetch_hk_daily_window(
        "02800.HK",
        "20261006",
        "20261007",
        fetch_call=fetch,
        row_limit=1,
        sleeper=lambda _seconds: None,
        sleep_s=0.3,
    )
    assert calls == 3
    assert {row["trade_date"] for row in rows} == {"20261006", "20261007"}


def test_backfill_dry_run_does_not_call_upstream() -> None:
    fetch = Mock()
    report = backfill_hk_etf_daily(
        ["02800.HK", "02800"],
        "20261001",
        "20261006",
        dry_run=True,
        fetch_call=fetch,
    )
    fetch.assert_not_called()
    assert report["dry_run"] is True
    assert report["etf_count"] == 1
    assert report["api_calls"] == 1
    assert report["written"] == 0
    assert report["deleted"] == 0
    assert report["instrument_type"] == "etf"


def _daily_db(path: str) -> None:
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT NOT NULL,
          code TEXT NOT NULL,
          market TEXT NOT NULL,
          instrument_type TEXT,
          asset_type TEXT,
          governance_flag TEXT,
          is_index INTEGER NOT NULL DEFAULT 0,
          list_status TEXT
        );
        INSERT INTO core_instruments VALUES
          (1, '00700.HK', '00700', 'HK', 'equity', 'EQUITY', 'active', 0, 'L'),
          (2, '02800.HK', '02800', 'HK', 'etf', 'ETF', 'active', 0, 'L'),
          (3, '03010.HK', '03010', 'HK', 'etf', 'ETF', 'quarantine', 0, 'L');
        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL, vwap REAL,
          cached_at TEXT, source TEXT, fetched_at TEXT, ingest_run_id TEXT,
          raw_hash BLOB, quality_status TEXT,
          UNIQUE(instrument_id, trade_date)
        );
        INSERT INTO market_daily_kline (id, instrument_id, trade_date, close)
        VALUES (1, 1, '2026-10-06', 10);
        """
    )
    conn.commit()
    conn.close()


def test_supplement_fetches_missing_etf_only(tmp_path) -> None:
    path = str(tmp_path / "daily.db")
    _daily_db(path)
    fetch = Mock(
        return_value=[
            {
                "ts_code": "02800.HK",
                "trade_date": "20261006",
                "open": 20,
                "high": 21,
                "low": 19,
                "close": 20.5,
                "pre_close": 20,
                "change": 0.5,
                "pct_chg": 2.5,
                "vol": 100,
                "amount": 2000,
            }
        ]
    )
    written: list[dict] = []

    def write(rows: list[dict]) -> int:
        written.extend(rows)
        return len(rows)

    report = supplement_hk_daily_etfs(
        "2026-10-06",
        connection_factory=lambda: open_connection(path),
        fetch_call=fetch,
        write_rows=write,
        sleeper=lambda _seconds: None,
        limiter_wait=lambda: 0.0,
    )
    fetch.assert_called_once_with(
        "hk_daily", ts_code="02800.HK", trade_date="20261006"
    )
    assert report["etf_universe"] == 1
    assert report["already_present"] == 0
    assert report["api_calls"] == 1
    assert report["written"] == 1
    assert report["deleted"] == 0
    assert report["instrument_type"] == "etf"
    assert written[0]["ts_code"] == "02800.HK"
    assert "03010.HK" not in {row["ts_code"] for row in written}

    conn = open_connection(path)
    conn.execute(
        "INSERT INTO market_daily_kline (id, instrument_id, trade_date, close) "
        "VALUES (2, 2, '2026-10-06', 20.5)"
    )
    conn.commit()
    conn.close()
    fetch.reset_mock()
    second = supplement_hk_daily_etfs(
        "20261006",
        connection_factory=lambda: open_connection(path),
        fetch_call=fetch,
        write_rows=write,
        sleeper=lambda _seconds: None,
        limiter_wait=lambda: 0.0,
    )
    fetch.assert_not_called()
    assert second["api_calls"] == 0
    assert second["already_present"] == 1


def test_hk_daily_sink_keeps_etf_out_of_equity_count(tmp_path) -> None:
    path = str(tmp_path / "sink.db")
    _daily_db(path)
    conn = open_connection(path)
    try:
        symbols = load_listed_hk_etf_symbols(conn)
        assert symbols == ["02800.HK"]
        bar = {
            "ts_code": "02800.HK",
            "trade_date": "20261006",
            "open": 20,
            "high": 21,
            "low": 19,
            "close": 20.5,
            "pre_close": 20,
            "change": 0.5,
            "pct_chg": 2.5,
            "vol": 100,
            "amount": 2000,
        }
        result = write_canonical_rows(
            "hk_daily",
            [bar],
            conn=conn,
            ingest_run_id="hk-etf",
            fetched_at="2026-10-06 12:00:00.000000",
        )
        conn.commit()
        assert result.written == 1
        types = {
            row["symbol"]: row["instrument_type"]
            for row in conn.execute("SELECT symbol, instrument_type FROM core_instruments")
        }
        assert types["02800.HK"] == "etf"
        assert types["00700.HK"] == "equity"
        equity = conn.execute(
            "SELECT COUNT(DISTINCT t.instrument_id) AS c FROM market_daily_kline t "
            "JOIN core_instruments i ON i.id=t.instrument_id "
            f"WHERE {listed_equity_sql('i')}"
        ).fetchone()["c"]
        assert equity == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM market_daily_kline").fetchone()["c"] == 2
    finally:
        conn.close()


def test_red_k_ranking_drops_etf_bars() -> None:
    rows = []
    for code, close in (("00700.HK", 11.0), ("02800.HK", 30.0)):
        rows.append(
            {
                "ts_code": code,
                "trade_date": "20261006",
                "open": 10.0,
                "close": close - 1,
                "pct_chg": 1,
            }
        )
        rows.append(
            {
                "ts_code": code,
                "trade_date": "20261007",
                "open": close - 1,
                "close": close,
                "pct_chg": 1,
            }
        )
    kept = hk_red.keep_hk_listed_equity_bars(rows, {"00700.HK"})
    assert {row["ts_code"] for row in kept} == {"00700.HK"}
    ranked = hk_red.build_hk_red_stats(kept, target_key="20261007")
    assert [item["ts_code"] for item in ranked] == ["00700.HK"]
    assert hk_red.keep_hk_listed_equity_bars(rows, set()) == []


def test_holiday_skips_without_calling_tushare(tmp_path) -> None:
    path = str(tmp_path / "cal.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE core_trade_calendar (
            market TEXT, trade_date TEXT, is_trade_day INTEGER
        );
        INSERT INTO core_trade_calendar VALUES ('HK', '2026-10-06', 1);
        """
    )
    conn.commit()
    conn.close()
    fetch = Mock()
    report = run_scheduled_hk_etf_daily(
        today=date(2026, 10, 7),
        connection_factory=lambda: open_connection(path),
        fetch_call=fetch,
        limiter_wait=lambda: 0.0,
        sleeper=lambda _seconds: None,
    )
    fetch.assert_not_called()
    assert report["status"] == "skipped"
    assert report["stopped_reason"] == "non_trading_day"
    assert report["api_calls"] == 0
    assert report["lock"] is None


def test_zero_volume_is_skipped_and_positive_volume_goes_first(tmp_path) -> None:
    path = str(tmp_path / "vol.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY, symbol TEXT, code TEXT, market TEXT,
          instrument_type TEXT, governance_flag TEXT, is_index INTEGER,
          list_status TEXT
        );
        INSERT INTO core_instruments VALUES
          (1, '02800.HK', '02800', 'HK', 'etf', 'active', 0, 'L'),
          (2, '03033.HK', '03033', 'HK', 'etf', 'active', 0, 'L'),
          (3, '02828.HK', '02828', 'HK', 'etf', 'active', 0, 'L');
        CREATE TABLE market_daily_kline (
          instrument_id INTEGER, trade_date TEXT, close REAL
        );
        CREATE TABLE mirror_hk_daily (
          ts_code TEXT, trade_date TEXT, vol REAL
        );
        INSERT INTO mirror_hk_daily VALUES
          ('02800.HK', '2026-10-02', 12),
          ('03033.HK', '2026-10-02', 0),
          ('03033.HK', '2026-09-30', 8);
        """
    )
    conn.commit()
    conn.close()
    fetch = Mock(
        return_value=[
            {
                "ts_code": "02800.HK",
                "trade_date": "20261006",
                "open": 1, "high": 1, "low": 1, "close": 1, "vol": 3,
            }
        ]
    )
    report = supplement_hk_daily_etfs(
        "20261006",
        connection_factory=lambda: open_connection(path),
        fetch_call=fetch,
        write_rows=lambda rows: len(rows),
        sleeper=lambda _seconds: None,
        limiter_wait=lambda: 0.0,
        clock=lambda: 0.0,
        budget_seconds=1500,
    )
    assert [call.kwargs["ts_code"] for call in fetch.call_args_list] == [
        "02800.HK",
        "02828.HK",
    ]
    assert report["skipped_inactive"] == 1
    assert report["attempted"] == 2
    assert report["status"] == "ok"
    assert report["lock"] is None


def test_budget_stops_and_records_remaining(tmp_path) -> None:
    path = str(tmp_path / "budget.db")
    _daily_db(path)
    fetch = Mock()
    report = supplement_hk_daily_etfs(
        "20261006",
        connection_factory=lambda: open_connection(path),
        fetch_call=fetch,
        write_rows=lambda rows: len(rows),
        sleeper=lambda _seconds: None,
        limiter_wait=lambda: 0.0,
        clock=lambda: 0.0,
        budget_seconds=0,
    )
    fetch.assert_not_called()
    assert report["status"] == "budget"
    assert report["stopped_reason"] == "budget"
    assert report["attempted"] == 0
    assert report["not_attempted"] == 1
    assert report["still_missing"] == 1
    assert report["budget_seconds"] == 0
