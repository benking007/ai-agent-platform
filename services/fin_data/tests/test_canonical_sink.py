"""Phase 1-5 canonical sink and mirror-first write-through tests."""

from __future__ import annotations

import pytest

from core.db_connection import get_connection as open_connection
from data_mirror import _cache, _cron
from data_mirror._schema import A_DAILY_COLS, SW_SECTOR_DAILY_COLS
from sync.canonical_sink import (
    SHADOW_WRITE_AUDIT_DDL,
    replay_audit,
    write_canonical_rows,
)


def _factory(path):
    return lambda: open_connection(path)


def _install_db(tmp_path):
    path = str(tmp_path / "canonical-sink.db")
    conn = open_connection(path)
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
          (1,'000001.SZ','000001','SZ',NULL,'EQUITY'),
          (2,'00700.HK','00700','HK',NULL,'EQUITY'),
          (3,'AAPL.US','AAPL','US',NULL,'EQUITY'),
          (4,'510300.SH','510300','SH',NULL,'ETF'),
          (5,'801010.SI','801010','SI',NULL,'SW_INDEX');

        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL, vwap REAL,
          cached_at TEXT, source TEXT, fetched_at TEXT, ingest_run_id TEXT,
          raw_hash BLOB, quality_status TEXT,
          UNIQUE(instrument_id,trade_date)
        );
        CREATE TABLE market_daily_basic (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          close REAL, pe REAL, pe_ttm REAL, pb REAL, ps REAL, ps_ttm REAL,
          dv_ratio REAL, dv_ttm REAL, total_share REAL, float_share REAL,
          free_share REAL, total_mv REAL, circ_mv REAL, turnover_rate REAL,
          turnover_rate_f REAL, volume_ratio REAL, source TEXT, fetched_at TEXT,
          ingest_run_id TEXT, raw_hash BLOB, quality_status TEXT,
          UNIQUE(instrument_id,trade_date)
        );
        CREATE TABLE market_adj_factor (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          adj_factor REAL, source TEXT, fetched_at TEXT, ingest_run_id TEXT,
          raw_hash BLOB, quality_status TEXT,
          UNIQUE(instrument_id,trade_date)
        );
        CREATE TABLE fundamental_fina_indicator (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          end_date TEXT NOT NULL,
          ann_date TEXT, roe REAL, roa REAL, roe_dt REAL, roe_waa REAL,
          grossprofit_margin REAL, netprofit_margin REAL, ebit_of_gr REAL,
          npta REAL, debt_to_assets REAL, current_ratio REAL, quick_ratio REAL,
          debt_to_eqt REAL, inventory_turnover REAL, ar_turnover REAL,
          assets_turn REAL, ca_turn REAL, cashflow_ratio REAL, ocfps REAL,
          cfps REAL, fcff REAL, yoy_netprofit REAL, yoy_revenue REAL,
          netprofit_yoy REAL, or_yoy REAL, op_yoy REAL, equity_yoy REAL,
          basic_eps REAL, dt_eps REAL, bps REAL, q_roe REAL, cached_at TEXT,
          source TEXT, fetched_at TEXT, ingest_run_id TEXT, raw_hash BLOB,
          quality_status TEXT,
          UNIQUE(instrument_id,end_date)
        );
        CREATE TABLE mirror_a_daily (
          ts_code TEXT NOT NULL, trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL,
          cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(ts_code,trade_date)
        );
        CREATE TABLE mirror_sw_sector_daily (
          ts_code TEXT NOT NULL, trade_date TEXT NOT NULL, name TEXT,
          open REAL, low REAL, high REAL, close REAL, change REAL,
          pct_change REAL, vol REAL, amount REAL, pe REAL, pb REAL,
          float_mv REAL, total_mv REAL, cached_at TEXT DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(ts_code,trade_date)
        );
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    conn.commit()
    conn.close()
    return path


def _bar(ts_code="000001.SZ"):
    return {
        "ts_code": ts_code,
        "trade_date": "20260903",
        "open": 10.0,
        "high": 11.0,
        "low": 9.5,
        "close": 10.5,
        "pre_close": 10.0,
        "change": 0.5,
        "pct_chg": 5.0,
        "vol": 1000.0,
        "amount": 10000.0,
    }


def test_sink_is_idempotent_and_persists_full_lineage_and_extra_basic_columns(tmp_path):
    path = _install_db(tmp_path)
    factory = _factory(path)
    conn = factory()
    try:
        inputs = (
            ("a_daily", [_bar()], "run-a"),
            ("hk_daily", [_bar("00700.HK")], "run-hk"),
            ("us_daily", [dict(_bar("AAPL"), pct_change=5.0)], "run-us"),
            ("etf_daily", [_bar("510300.SH")], "run-etf"),
            (
                "a_daily_basic",
                [
                    {
                        "ts_code": "000001.SZ",
                        "trade_date": "20260903",
                        "close": 10.5,
                        "turnover_rate": 1.1,
                        "turnover_rate_f": 1.2,
                        "volume_ratio": 0.9,
                        "pe": 8.0,
                        "pe_ttm": 8.5,
                        "pb": 1.0,
                        "ps": 2.0,
                        "ps_ttm": 2.1,
                        "dv_ratio": 1.5,
                        "dv_ttm": 1.6,
                        "total_share": 100.0,
                        "float_share": 80.0,
                        "free_share": 70.0,
                        "total_mv": 1000.0,
                        "circ_mv": 800.0,
                    }
                ],
                "run-basic",
            ),
            (
                "adj_factor",
                [
                    {
                        "ts_code": "000001.SZ",
                        "trade_date": "20260903",
                        "adj_factor": 1.25,
                    }
                ],
                "run-adj",
            ),
            (
                "a_fina_indicator",
                [
                    {
                        "ts_code": "000001.SZ",
                        "end_date": "20260630",
                        "ann_date": "20260830",
                        "roe": 12.0,
                        "grossprofit_margin": 30.0,
                        "eps": 0.5,
                        "eqt_yoy": 8.0,
                    }
                ],
                "run-fina",
            ),
            (
                "us_fina_indicator",
                [
                    {
                        "ts_code": "AAPL",
                        "end_date": "20260630",
                        "roe_avg": 12.0,
                        "roe": 9.0,
                    }
                ],
                "run-us-fina",
            ),
        )
        for source, rows, run_id in inputs:
            first = write_canonical_rows(
                source,
                rows,
                conn=conn,
                ingest_run_id=run_id,
                fetched_at="2026-09-03 13:01:02.123456",
                quality_status="VERIFIED",
            )
            second = write_canonical_rows(
                source,
                rows,
                conn=conn,
                ingest_run_id=run_id,
                fetched_at="2026-09-03 13:01:02.123456",
                quality_status="VERIFIED",
            )
            assert first.ok and second.ok
            assert first.written == second.written == len(rows)
        conn.commit()

        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 4
        )
        lineage = conn.execute(
            "SELECT source,fetched_at,ingest_run_id,LENGTH(raw_hash) AS hash_len,quality_status "
            "FROM market_daily_kline WHERE instrument_id=1"
        ).fetchone()
        assert tuple(lineage) == (
            "tushare",
            "2026-09-03 13:01:02.123456",
            "run-a",
            32,
            "VERIFIED",
        )
        basic = conn.execute(
            "SELECT close,turnover_rate_f,ps_ttm,dv_ttm,total_share,float_share,free_share "
            "FROM market_daily_basic"
        ).fetchone()
        assert tuple(basic) == (10.5, 1.2, 2.1, 1.6, 100.0, 80.0, 70.0)
        fina = conn.execute(
            "SELECT ann_date,roe,grossprofit_margin,basic_eps,equity_yoy,source,"
            "LENGTH(raw_hash) AS hash_len FROM fundamental_fina_indicator "
            "WHERE instrument_id=1"
        ).fetchone()
        assert tuple(fina) == ("2026-08-30", 12.0, 30.0, 0.5, 8.0, "tushare", 32)
        us_fina = conn.execute(
            "SELECT roe,source,LENGTH(raw_hash) AS hash_len "
            "FROM fundamental_fina_indicator WHERE instrument_id=3"
        ).fetchone()
        assert tuple(us_fina) == (12.0, "tushare", 32)
    finally:
        conn.close()


def test_a_share_canonical_failure_does_not_commit_mirror(monkeypatch, tmp_path):
    path = _install_db(tmp_path)
    factory = _factory(path)
    conn = factory()
    conn.executescript(
        """
        CREATE TRIGGER reject_kline BEFORE INSERT ON market_daily_kline
        BEGIN
          SELECT RAISE(ABORT, 'canonical unavailable');
        END;
        """
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(_cache, "get_connection", factory)

    with pytest.raises(_cache.AShareCanonicalWriteError) as caught:
        _cache._upsert_mirror_result("mirror_a_daily", A_DAILY_COLS, [_bar()])
    assert caught.value.canonical_status == "failed"
    assert caught.value.audit_id

    conn = factory()
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_a_daily").fetchone()["n"]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 0
        )
        audit = conn.execute(
            "SELECT id,status,payload_json FROM shadow_write_audit"
        ).fetchone()
        assert audit["status"] == "FAILED"
        assert "000001.SZ" in audit["payload_json"]
        conn.execute("DROP TRIGGER reject_kline")
        conn.commit()
        audit_id = int(audit["id"])
    finally:
        conn.close()

    replayed = replay_audit(audit_id, connection_factory=factory)
    assert replayed.ok and replayed.written == 1
    conn = factory()
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_a_daily").fetchone()["n"]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 1
        )
        status = conn.execute(
            "SELECT status FROM shadow_write_audit WHERE id=%s", (audit_id,)
        ).fetchone()["status"]
        assert status == "REPLAYED"
    finally:
        conn.close()


def test_a_share_partial_keeps_mapped_market_rows(monkeypatch, tmp_path):
    path = _install_db(tmp_path)
    factory = _factory(path)
    monkeypatch.setattr(_cache, "get_connection", factory)

    result = _cache._upsert_mirror_result(
        "mirror_a_daily",
        A_DAILY_COLS,
        [_bar(), _bar("999999.SZ")],
    )
    assert result.canonical_status == "partial"
    assert result.mirror_written == 2
    assert result.canonical_written == 1

    conn = factory()
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_a_daily").fetchone()["n"]
            == 2
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 1
        )
        audit = conn.execute(
            "SELECT status FROM shadow_write_audit"
        ).fetchone()
        assert audit["status"] == "PARTIAL"
    finally:
        conn.close()


def test_cron_a_share_canonical_failure_is_fail_status(monkeypatch, tmp_path):
    path = _install_db(tmp_path)
    factory = _factory(path)
    conn = factory()
    conn.executescript(
        """
        CREATE TRIGGER reject_kline BEFORE INSERT ON market_daily_kline
        BEGIN
          SELECT RAISE(ABORT, 'canonical unavailable');
        END;
        """
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(_cache, "get_connection", factory)
    monkeypatch.setattr(_cron, "_df_to_records", lambda rows: rows)
    monkeypatch.setattr(_cron, "_tushare_call", lambda *_args, **_kwargs: [_bar()])

    result = _cron.pull_one_day_detailed("a_daily", "20260903")
    assert str(result["status"]).startswith("fail:")
    assert result["canonical_status"] == "failed"
    assert result["mirror_written"] == 0
    assert result["canonical_written"] == 0

    conn = factory()
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_a_daily").fetchone()["n"]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 0
        )
    finally:
        conn.close()


def test_cron_dual_writes_supported_source_and_audits_sw_skip(monkeypatch, tmp_path):
    path = _install_db(tmp_path)
    factory = _factory(path)
    monkeypatch.setattr(_cache, "get_connection", factory)
    monkeypatch.setattr(_cron, "_df_to_records", lambda rows: rows)

    monkeypatch.setattr(_cron, "_tushare_call", lambda *_args, **_kwargs: [_bar()])
    rows, status = _cron._pull_one_day("a_daily", "20260903")
    assert rows == 1
    assert status == "ok"

    sw_row = {
        "ts_code": "801010.SI",
        "trade_date": "20260903",
        "name": "农林牧渔",
        "open": 1.0,
        "low": 0.9,
        "high": 1.1,
        "close": 1.0,
        "change": 0.0,
        "pct_change": 0.0,
        "vol": 1.0,
        "amount": 1.0,
        "pe": 10.0,
        "pb": 1.0,
        "float_mv": 1.0,
        "total_mv": 1.0,
    }
    assert set(sw_row) == set(SW_SECTOR_DAILY_COLS)
    monkeypatch.setattr(_cron, "_tushare_call", lambda *_args, **_kwargs: [sw_row])
    rows, status = _cron._pull_one_day("sw_sector_daily", "20260903")
    assert rows == 1
    assert status == "ok"

    conn = factory()
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_sw_sector_daily").fetchone()["n"]
            == 1
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 2
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_basic").fetchone()["n"]
            == 1
        )
    finally:
        conn.close()


def test_coarse_instrument_type_respects_fine_type_and_quarantine(tmp_path):
    path = _install_db(tmp_path)
    conn = open_connection(path)
    conn.execute("ALTER TABLE core_instruments ADD COLUMN governance_flag TEXT")
    conn.execute("UPDATE core_instruments SET instrument_type='etf' WHERE symbol='510300.SH'")
    conn.execute(
        "UPDATE core_instruments SET instrument_type='index' WHERE symbol='801010.SI'"
    )
    conn.execute(
        "UPDATE core_instruments SET instrument_type='equity' WHERE symbol='000001.SZ'"
    )
    conn.execute(
        "UPDATE core_instruments SET instrument_type='QUARANTINE', governance_flag='quarantine' "
        "WHERE symbol='AAPL.US'"
    )
    conn.commit()
    try:
        etf = write_canonical_rows(
            "etf_daily",
            [_bar("510300.SH")],
            conn=conn,
            ingest_run_id="run-etf-type",
            fetched_at="2026-09-03 13:01:02.123456",
        )
        sw = write_canonical_rows(
            "sw_sector_daily_kline",
            [_bar("801010.SI")],
            conn=conn,
            ingest_run_id="run-sw-type",
            fetched_at="2026-09-03 13:01:02.123456",
        )
        blocked = write_canonical_rows(
            "etf_daily",
            [_bar("000001.SZ")],
            conn=conn,
            ingest_run_id="run-etf-equity",
            fetched_at="2026-09-03 13:01:02.123456",
        )
        quarantined = write_canonical_rows(
            "us_daily",
            [_bar("AAPL")],
            conn=conn,
            ingest_run_id="run-us-q",
            fetched_at="2026-09-03 13:01:02.123456",
        )
        assert etf.ok and etf.written == 1
        assert sw.ok and sw.written == 1
        assert blocked.written == 0 and blocked.skipped == 1
        assert quarantined.written == 0 and quarantined.skipped == 1
    finally:
        conn.close()
