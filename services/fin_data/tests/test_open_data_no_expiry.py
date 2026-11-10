"""Open-platform readers serve the newest collected batch instead of expiring it."""
from datetime import datetime, timedelta, timezone

import pytest

from core import open_market_products as store
from core.db_connection import get_connection


@pytest.fixture
def market(tmp_path, monkeypatch):
    path = str(tmp_path / "market.db")
    monkeypatch.setattr(store, "get_connection", lambda: get_connection(db_path=path))
    store.initialize()
    return path


def _captured(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def test_snapshot_serves_newest_overlapping_batch_when_request_runs_past_it(market):
    store.save_snapshot("stock_names", "000001.SZ", "2020-01-01", "2026-11-08", [{"name": "old"}], captured_at=_captured(48))
    store.save_snapshot("stock_names", "000001.SZ", "2020-01-01", "2026-11-09", [{"name": "new"}], captured_at=_captured(24))
    assert store.snapshot("stock_names", "000001.SZ", "2020-01-01", "2026-11-10") == [{"name": "new"}]


def test_snapshot_prefers_full_coverage_over_newer_partial_batch(market):
    store.save_snapshot("stock_names", "000001.SZ", "2020-01-01", "2026-11-10", [{"name": "full"}], captured_at=_captured(48))
    store.save_snapshot("stock_names", "000001.SZ", "2026-01-01", "2026-11-09", [{"name": "partial"}], captured_at=_captured(1))
    assert store.snapshot("stock_names", "000001.SZ", "2026-03-01", "2026-11-10") == [{"name": "full"}]
    assert store.snapshot("stock_names", "000001.SZ", "2026-03-01", "2026-11-09") == [{"name": "partial"}]


def test_snapshot_still_refuses_a_window_it_never_collected(market):
    store.save_snapshot("stock_names", "000001.SZ", "2026-11-01", "2026-11-08", [{"name": "x"}])
    with pytest.raises(store.ProductUnavailable):
        store.snapshot("stock_names", "000001.SZ", "2026-11-09", "2026-11-10")
    with pytest.raises(store.ProductUnavailable):
        store.snapshot("stock_names", "000001.SZ", "2026-10-01", "2026-11-08")


def test_realtime_reader_serves_previous_session_tick_but_producer_still_checks_age():
    zone = timezone(timedelta(hours=8))
    current = datetime(2026, 11, 10, 10, 0, tzinfo=zone)
    master = {"symbol": "000001.SZ", "code": "000001", "name": "平安银行", "market": "SZ"}
    raw = {"ts_code": "000001.SZ", "trade_time": "2026-11-06 15:00:00", "close": 11, "pre_close": 10}
    with pytest.raises(store.ProductUnavailable):
        store.realtime_value("stock_realtime", master, raw, current, "2026-11-09", True)
    row = store.realtime_value("stock_realtime", master, raw, current, "2026-11-09", True, check_age=False)
    assert row["currentPrice"] == 11 and row["dataTime"] == "2026-11-06 15:00:00"
    future = {**raw, "trade_time": "2026-11-10 10:05:00"}
    with pytest.raises(store.ProductUnavailable):
        store.realtime_value("stock_realtime", master, future, current, "2026-11-09", True, check_age=False)
