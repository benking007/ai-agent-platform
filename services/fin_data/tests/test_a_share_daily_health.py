"""A 股日频健康只看沪深京个股，并用交易日历数落后的开市日。"""

from __future__ import annotations

import os
import sys
from datetime import date as real_date
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db_connection import get_connection as open_connection  # noqa: E402
from core.symbol_utils import a_share_listed_equity_sql  # noqa: E402
from quality import quality_runner as qr  # noqa: E402
from routes import health_routes as hr  # noqa: E402


class _FrozenDate(real_date):
    @classmethod
    def today(cls):
        return real_date(2026, 10, 1)


def _install(path: Path) -> None:
    conn = open_connection(str(path))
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
          is_index INTEGER,
          list_status TEXT
        );
        INSERT INTO core_instruments
          (id, symbol, code, market, instrument_type, asset_type, governance_flag, is_index, list_status)
        VALUES
          (1, '600000.SH', '600000', 'SH', 'equity', 'EQUITY', 'active', 0, 'L'),
          (2, 'AAPL.US', 'AAPL', 'US', 'equity', 'EQUITY', 'active', 0, 'L'),
          (3, '510300.SH', '510300', 'SH', 'etf', 'ETF', 'active', 0, 'L'),
          (4, '00700.HK', '00700', 'HK', 'equity', 'EQUITY', 'active', 0, 'L');

        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          close REAL,
          vol REAL
        );
        INSERT INTO market_daily_kline (id, instrument_id, trade_date, close, vol) VALUES
          (1, 1, '2026-09-24', 10, 100),
          (2, 2, '2026-10-01', NULL, NULL),
          (3, 3, '2026-09-30', 4, 40),
          (4, 4, '2026-10-01', 300, 300);

        CREATE TABLE core_trade_calendar (
          market TEXT NOT NULL,
          trade_date TEXT NOT NULL,
          is_trade_day INTEGER NOT NULL
        );
        CREATE TABLE market_hk_kline_stats (
          trade_date TEXT
        );
        INSERT INTO market_hk_kline_stats (trade_date) VALUES ('2026-10-01');
        """
    )
    for day in ("2026-09-24", "2026-09-25", "2026-09-28", "2026-09-29", "2026-09-30"):
        conn.execute(
            "INSERT INTO core_trade_calendar (market, trade_date, is_trade_day) VALUES ('SH', ?, 1)",
            (day,),
        )
    conn.commit()
    conn.close()


def test_equity_max_ignores_later_us_and_etf_rows(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "health.db"
    _install(path)
    monkeypatch.setattr(hr, "_today_str", lambda: "2026-10-01")
    conn = open_connection(str(path))
    try:
        meta = hr._query_a_share_kline_meta(conn)
    finally:
        conn.close()
    assert meta["value"] == "2026-09-24"
    assert meta["latest_open_day"] == "2026-09-30"
    assert meta["lag_sessions"] == 4
    assert meta["calendar"] == "core_trade_calendar"
    status = hr.classify_a_share_daily_readiness(
        latest=meta["value"],
        latest_open=meta["latest_open_day"],
        lag_sessions=meta["lag_sessions"],
        natural_stale_days=1,
        threshold=3,
    )
    assert status == "stale"


def test_calendar_gap_uses_sessions_not_natural_days() -> None:
    assert (
        hr.classify_a_share_daily_readiness(
            latest="2026-09-30",
            latest_open="2026-09-30",
            lag_sessions=0,
            natural_stale_days=5,
            threshold=3,
        )
        == "ok"
    )
    assert (
        hr.classify_a_share_daily_readiness(
            latest="2026-09-30",
            latest_open=None,
            lag_sessions=None,
            natural_stale_days=1,
            threshold=3,
        )
        == "ok"
    )


def test_plain_health_sql_keeps_hk_and_drops_a_share_kline() -> None:
    sql = hr._plain_latest_sql(hr._plain_sources())
    assert "market_hk_kline_stats" in sql
    assert "market_daily_kline" not in sql
    assert a_share_listed_equity_sql("i") not in sql
    assert a_share_listed_equity_sql("i") in hr.a_share_equity_kline_max_sql()


def test_quality_freshness_and_completeness_stay_on_a_share_equity(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "quality.db"
    _install(path)

    def _connect():
        return open_connection(str(path))

    monkeypatch.setattr(qr, "get_connection", _connect)
    monkeypatch.setattr(qr, "date", _FrozenDate)
    fresh = qr._check_freshness({"threshold": 3, "rule": {}})
    assert fresh["details"]["max_trade_date"] == "2026-09-24"
    assert fresh["details"]["universe"] == "a_share_listed_equity"
    assert fresh["details"]["lag_days"] == 4
    assert fresh["result"] == "warn"

    complete = qr._check_completeness(
        {"threshold": 5, "rule": {"lookback_days": 5, "fields": ["close", "vol"]}}
    )
    assert complete["details"]["universe"] == "a_share_listed_equity"
    assert complete["details"]["rows"] == 1
    assert complete["details"]["null_or_zero_close"] == 0
    assert complete["result"] == "pass"
