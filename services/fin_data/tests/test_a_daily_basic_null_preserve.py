"""A 股 daily_basic 不能再用 NULL 盖掉 close / ps_ttm / turnover_rate_f / source。"""

from __future__ import annotations

from core.db_connection import _adapt_sql
from core.db_connection import get_connection as open_connection
from jobs import handlers
from sync.canonical_sink import write_canonical_rows


def _factory(path):
    return lambda: open_connection(str(path))


def _install(path) -> None:
    conn = open_connection(str(path))
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT NOT NULL UNIQUE,
          code TEXT NOT NULL,
          market TEXT NOT NULL,
          instrument_type TEXT,
          asset_type TEXT
        );
        INSERT INTO core_instruments VALUES
          (3511, '600519.SH', '600519', 'SH', 'equity', 'EQUITY');

        CREATE TABLE market_daily_basic (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          close REAL, pe REAL, pe_ttm REAL, pb REAL, ps REAL, ps_ttm REAL,
          dv_ratio REAL, dv_ttm REAL, total_share REAL, float_share REAL,
          free_share REAL, total_mv REAL, circ_mv REAL, turnover_rate REAL,
          turnover_rate_f REAL, volume_ratio REAL, source TEXT, fetched_at TEXT,
          ingest_run_id TEXT, raw_hash BLOB, quality_status TEXT,
          UNIQUE(instrument_id, trade_date)
        );
        """
    )
    conn.commit()
    conn.close()


def _full_record(**overrides):
    row = {
        "ts_code": "600519.SH",
        "trade_date": "20261008",
        "close": 1430.0,
        "turnover_rate": 0.31,
        "turnover_rate_f": 0.42,
        "volume_ratio": 0.9,
        "pe": 20.0,
        "pe_ttm": 21.0,
        "pb": 7.0,
        "ps": 8.0,
        "ps_ttm": 8.5,
        "dv_ratio": 1.5,
        "dv_ttm": 1.6,
        "total_share": 12.0,
        "float_share": 12.0,
        "free_share": 12.0,
        "total_mv": 18000.0,
        "circ_mv": 18000.0,
    }
    row.update(overrides)
    return row


def test_incremental_sql_keeps_null_from_wiping_mysql_and_sqlite():
    sql = handlers._daily_basic_upsert_sql()
    assert "ON CONFLICT(instrument_id,trade_date)" in sql
    for column in ("close", "ps_ttm", "turnover_rate_f", "source"):
        assert f"COALESCE(excluded.{column},`{column}`)" in sql
    assert "`ingest_run_id`" not in sql
    mysql = _adapt_sql(sql, for_mysql=True)
    assert "ON DUPLICATE KEY UPDATE" in mysql
    assert "excluded." not in mysql
    assert "COALESCE(VALUES(`close`),`close`)" in mysql
    assert "COALESCE(VALUES(ps_ttm),`ps_ttm`)" in mysql
    assert "COALESCE(VALUES(turnover_rate_f),`turnover_rate_f`)" in mysql
    assert "COALESCE(VALUES(`source`),`source`)" in mysql


def test_basic_row_carries_the_columns_incremental_used_to_drop():
    row = handlers._basic_row(_full_record(), 3511)
    assert row[0] == 3511
    assert row[1] == "2026-10-08"
    offset = 2
    for name in handlers._DAILY_BASIC_WRITE_COLUMNS:
        assert row[offset] == _full_record()[name]
        offset += 1
    assert row[-2] == "tushare"
    assert isinstance(row[-1], str) and len(row[-1]) == 26


def test_incremental_upsert_preserves_null_and_fills_a_new_day(tmp_path, monkeypatch):
    path = tmp_path / "basic.db"
    _install(path)
    monkeypatch.setattr(handlers, "get_connection", _factory(path))
    conn = open_connection(str(path))
    conn.execute(
        "INSERT INTO market_daily_basic "
        "(instrument_id, trade_date, close, pe_ttm, ps_ttm, turnover_rate_f, "
        " total_mv, source, ingest_run_id) "
        "VALUES (3511, '2026-10-08', 1430, 21, 8.5, 0.42, 18000, 'tushare', 'keep-me')"
    )
    conn.commit()
    conn.close()

    narrow = _full_record(
        close=None,
        ps_ttm=None,
        turnover_rate_f=None,
        pe_ttm=22.5,
        total_mv=18100,
    )
    assert handlers._upsert_daily_basic([handlers._basic_row(narrow, 3511)]) == 1

    fresh = _full_record(trade_date="20261009", close=1444, ps_ttm=8.8, turnover_rate_f=0.5)
    assert handlers._upsert_daily_basic([handlers._basic_row(fresh, 3511)]) == 1

    conn = open_connection(str(path))
    try:
        kept = conn.execute(
            "SELECT close, pe_ttm, ps_ttm, turnover_rate_f, total_mv, source, ingest_run_id "
            "FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert tuple(kept) == (1430.0, 22.5, 8.5, 0.42, 18100.0, "tushare", "keep-me")
        created = conn.execute(
            "SELECT close, ps_ttm, turnover_rate_f, source "
            "FROM market_daily_basic WHERE trade_date='2026-10-09'"
        ).fetchone()
        assert tuple(created) == (1444.0, 8.8, 0.5, "tushare")
    finally:
        conn.close()


def test_sink_partial_a_daily_basic_does_not_null_existing_business_columns(tmp_path):
    path = tmp_path / "sink.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        first = write_canonical_rows(
            "a_daily_basic",
            [_full_record()],
            conn=conn,
            ingest_run_id="run-full",
            fetched_at="2026-10-08 08:00:00.000000",
        )
        assert first.ok and first.written == 1
        second = write_canonical_rows(
            "a_daily_basic",
            [
                {
                    "ts_code": "600519.SH",
                    "trade_date": "20261008",
                    "pe_ttm": 23.0,
                    "pb": 7.2,
                    "turnover_rate": 0.33,
                    "total_mv": 18200.0,
                }
            ],
            conn=conn,
            ingest_run_id="run-partial",
            fetched_at="2026-10-08 09:00:00.000000",
        )
        assert second.ok and second.written == 1
        conn.commit()
        row = conn.execute(
            "SELECT close, ps_ttm, turnover_rate_f, pe_ttm, pb, source, ingest_run_id "
            "FROM market_daily_basic WHERE instrument_id=3511"
        ).fetchone()
        assert tuple(row)[:6] == (1430.0, 8.5, 0.42, 23.0, 7.2, "tushare")
        assert row["ingest_run_id"] == "run-partial"
    finally:
        conn.close()
