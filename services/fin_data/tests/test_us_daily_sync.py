"""US canonical daily adapter tests; all providers and database I/O are local."""

from __future__ import annotations

import sqlite3

import pytest

from core.db_connection import get_connection as open_connection
from sync import us_daily
from sync.canonical_sink import SHADOW_WRITE_AUDIT_DDL
from sync.watermark import build_watermark_key


def _install_test_db(monkeypatch, tmp_path, *, with_watermark: bool = True) -> str:
    path = str(tmp_path / "us-daily.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE market_daily_kline (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id INTEGER NOT NULL,
            trade_date TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            pre_close REAL,
            change REAL,
            pct_chg REAL,
            vol REAL,
            amount REAL,
            vwap REAL,
            cached_at TEXT,
            source TEXT,
            fetched_at TEXT,
            ingest_run_id TEXT,
            raw_hash BLOB,
            quality_status TEXT,
            UNIQUE(instrument_id, trade_date)
        );
        CREATE TABLE mirror_us_daily (
            ts_code TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            close REAL,
            open REAL,
            high REAL,
            low REAL,
            pre_close REAL,
            pct_change REAL,
            vol REAL,
            amount REAL,
            vwap REAL,
            source TEXT,
            fetched_at TEXT,
            as_of TEXT,
            cached_at TEXT,
            PRIMARY KEY(ts_code, trade_date)
        );
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    if with_watermark:
        conn.execute(
            """
            CREATE TABLE watermark (
                target TEXT NOT NULL,
                source TEXT NOT NULL,
                watermark_key TEXT NOT NULL,
                watermark_value TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(target, source, watermark_key)
            )
            """
        )
    conn.commit()
    conn.close()
    monkeypatch.setattr(us_daily, "require_mysql_production", lambda _name: None)
    monkeypatch.setattr(us_daily, "get_connection", lambda: open_connection(path))
    return path


def _bar(trade_date: str, close: float = 101.0) -> dict:
    return {
        "trade_date": trade_date,
        "open": close - 1,
        "high": close + 1,
        "low": close - 2,
        "close": close,
        "pre_close": close - 1,
        "vol": 1000,
    }


def test_us_adapter_uses_tushare_yahoo_google_fallback_order():
    calls = []

    def tushare(*_args):
        calls.append("tushare")
        raise ConnectionError("down")

    def yahoo(*_args):
        calls.append("yahoo")
        return []

    def google(*_args):
        calls.append("google")
        return [_bar("2026-09-01")]

    result = us_daily.fetch_us_daily(
        "AAPL.US",
        "2026-09-01",
        "2026-09-01",
        providers={"tushare": tushare, "yahoo": yahoo, "google": google},
    )

    assert calls == ["tushare", "yahoo", "google"]
    assert result.source == "google"
    assert result.rows[0]["ts_code"] == "AAPL.US"


def test_http_retries_only_network_errors_with_fixed_timeout(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

    class Session:
        def __init__(self):
            self.calls = 0

        def get(self, _url, *, params, timeout):
            assert params == {"x": 1}
            assert timeout == (5, 15)
            self.calls += 1
            if self.calls < 3:
                raise us_daily.requests.exceptions.ConnectionError("network")
            return Response()

    session = Session()
    monkeypatch.setattr(us_daily.time, "sleep", lambda _seconds: None)
    response = us_daily._get_with_network_retry(
        session, "https://example.test", params={"x": 1}
    )

    assert isinstance(response, Response)
    assert session.calls == 3


def test_sync_dual_writes_canonical_and_mirror_with_metadata(monkeypatch, tmp_path):
    path = _install_test_db(monkeypatch, tmp_path)
    result = us_daily.sync_us_daily(
        "AAPL.US",
        7,
        start_date="2026-09-01",
        end_date="2026-09-01",
        providers={"tushare": lambda *_args: [_bar("2026-09-01")]},
    )

    with sqlite3.connect(path) as conn:
        canonical = conn.execute(
            "SELECT instrument_id, trade_date, close FROM market_daily_kline"
        ).fetchone()
        mirror = conn.execute(
            "SELECT ts_code, trade_date, close, source, fetched_at, as_of "
            "FROM mirror_us_daily"
        ).fetchone()
        watermark = conn.execute(
            "SELECT source, watermark_key, watermark_value FROM watermark"
        ).fetchone()

    assert canonical == (7, "2026-09-01", 101.0)
    assert mirror[:4] == ("AAPL", "20260901", 101.0, "tushare")
    assert mirror[4]
    assert mirror[5] == "2026-09-01"
    assert watermark == (
        "tushare",
        "us_daily::US::AAPL::tushare",
        "2026-09-01",
    )
    assert result.canonical_written == result.mirror_written == 1
    assert result.watermark_advanced is True


def test_missing_watermark_table_falls_back_to_global_max(monkeypatch, tmp_path):
    path = _install_test_db(monkeypatch, tmp_path, with_watermark=False)
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO market_daily_kline (instrument_id,trade_date,close) "
            "VALUES (99,'2026-09-01',10)"
        )

    starts = []

    def provider(_symbol, start_date, _end_date):
        starts.append(start_date)
        return [_bar("2026-09-02")]

    result = us_daily.sync_us_daily(
        "AAPL.US",
        7,
        fallback_start="2026-08-01",
        end_date="2026-09-02",
        providers={"tushare": provider},
    )

    assert starts == ["2026-09-02"]
    assert result.watermark_advanced is False
    with sqlite3.connect(path) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM market_daily_kline").fetchone()[0] == 2
        )
        assert conn.execute("SELECT COUNT(*) FROM mirror_us_daily").fetchone()[0] == 1


def test_failed_or_empty_batch_does_not_advance_watermark(monkeypatch, tmp_path):
    path = _install_test_db(monkeypatch, tmp_path)
    key = build_watermark_key("us_daily", "US", "AAPL", "tushare")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO watermark (target,source,watermark_key,watermark_value) "
            "VALUES (?,?,?,?)",
            ("market_daily_kline", "tushare", key, "2026-09-01"),
        )

    providers = {
        "tushare": lambda *_args: [],
        "yahoo": lambda *_args: (_ for _ in ()).throw(RuntimeError("rate limited")),
        "google": lambda *_args: [],
    }
    with pytest.raises(us_daily.USFetchError, match="all sources failed"):
        us_daily.sync_us_daily(
            "AAPL.US",
            7,
            start_date="2026-09-02",
            end_date="2026-09-02",
            providers=providers,
        )

    with sqlite3.connect(path) as conn:
        value = conn.execute(
            "SELECT watermark_value FROM watermark WHERE watermark_key=?", (key,)
        ).fetchone()[0]
        assert value == "2026-09-01"
        assert (
            conn.execute("SELECT COUNT(*) FROM market_daily_kline").fetchone()[0] == 0
        )
        assert conn.execute("SELECT COUNT(*) FROM mirror_us_daily").fetchone()[0] == 0


def test_sync_is_idempotent(monkeypatch, tmp_path):
    path = _install_test_db(monkeypatch, tmp_path)
    kwargs = {
        "start_date": "2026-09-01",
        "end_date": "2026-09-01",
        "providers": {"tushare": lambda *_args: [_bar("2026-09-01")]},
    }

    first = us_daily.sync_us_daily("AAPL.US", 7, **kwargs)
    second = us_daily.sync_us_daily("AAPL.US", 7, **kwargs)

    assert first.last_complete_date == second.last_complete_date == "2026-09-01"
    with sqlite3.connect(path) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM market_daily_kline").fetchone()[0] == 1
        )
        assert conn.execute("SELECT COUNT(*) FROM mirror_us_daily").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM watermark").fetchone()[0] == 1
