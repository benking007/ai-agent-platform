"""Regression for real master -> universe -> collection, using synthetic rows."""
from datetime import datetime

import pytest

from core.db_connection import get_connection
from kaipanla import full_market, universe
from kaipanla.service import TZ
from kaipanla.store import Store
from tests.test_kaipanla_full_market import transport_service

DAY = "2026-11-03"
NOW = datetime(2026, 11, 3, 18, tzinfo=TZ).timestamp()
FRESH = "2026-11-03 16:00:00"
STALE = "2026-10-16 16:00:00"


@pytest.fixture
def master_store(tmp_path, monkeypatch):
    # Explicitly small synthetic universe; production's 4000-row guard remains.
    monkeypatch.setattr(universe, "DEFAULT_MIN_A_LISTED_ROWS", 3)
    monkeypatch.setattr(universe.time, "time", lambda: NOW)
    monkeypatch.setenv("KAIPANLA_ENABLED", "1")
    store = Store(lambda: get_connection(str(tmp_path / "master-readiness.sqlite")))
    conn = store.connect()
    try:
        conn.execute("""CREATE TABLE a_stock_basic (
            ts_code TEXT PRIMARY KEY,name TEXT,enname TEXT,exchange TEXT,list_board TEXT,
            industry TEXT,list_status TEXT,list_date TEXT,delist_date TEXT,cached_at TEXT)""")
        conn.executemany("INSERT INTO a_stock_basic (ts_code,name,list_status,cached_at) VALUES (?,?,?,?)", [
            ("600570.SH", "Synthetic SH", "L", FRESH),
            ("302132.SZ", "Synthetic ChiNext", "L", FRESH),
            ("920001.BJ", "Synthetic BJ", "L", FRESH),
        ])
        conn.commit()
    finally:
        conn.close()
    return store


@pytest.mark.parametrize("status", ["L", "P"])
def test_302_identity_is_in_ready_inventory_and_collection_queue(master_store, status):
    conn = master_store.connect()
    conn.execute("UPDATE a_stock_basic SET list_status=? WHERE ts_code='302132.SZ'", (status,))
    conn.commit()
    conn.close()
    master = universe.load_a_share_universe(master_store, DAY, now=NOW)
    assert master["ready_for_collection"] is True
    assert master["reason_codes"] == [] and master["rejected_rows"] == 0
    assert master["candidate_count"] == 3 and master["certified"] is False
    included = next(row for row in master["stocks"] if row["ts_code"] == "302132.SZ")
    assert included["market"] == "SZ" and included["list_status"] == status
    service, calls = transport_service(master_store)
    result = full_market.collect_full_market(service, DAY, max_stocks=3, max_requests=9)
    assert result["status"] == "completed" and result["collection_complete"] is True
    assert result["analysis_ready"] is False
    assert {symbol for _, symbol in calls} == {"600570", "302132", "920001"}
    assert full_market.queue_status(master_store, DAY)["collection_complete"] is True


def test_302_support_does_not_bypass_freshness_or_rewrite_timestamp(master_store):
    conn = master_store.connect()
    conn.execute("UPDATE a_stock_basic SET cached_at=? WHERE ts_code='302132.SZ'", (STALE,))
    conn.commit()
    conn.close()
    master = universe.load_a_share_universe(master_store, DAY, now=NOW)
    assert master["reason_codes"] == ["stock_master_stale"]
    assert master["ready_for_collection"] is False
    service, calls = transport_service(master_store)
    blocked = full_market.collect_full_market(service, DAY)
    assert blocked["reason_code"] == "stock_master_not_ready"
    assert blocked["master_reason_codes"] == ["stock_master_stale"] and calls == []
    conn = master_store.connect()
    try:
        assert conn.execute("SELECT cached_at FROM a_stock_basic WHERE ts_code='302132.SZ'").fetchone()["cached_at"] == STALE
        # Simulate a genuine new observation, not a change made by the loader.
        conn.execute("UPDATE a_stock_basic SET cached_at=? WHERE ts_code='302132.SZ'", (FRESH,))
        conn.commit()
    finally:
        conn.close()
    refreshed = universe.load_a_share_universe(master_store, DAY, now=NOW)
    assert refreshed["ready_for_collection"] is True and refreshed["reason_codes"] == []
    assert refreshed["fingerprint"] == master["fingerprint"]


@pytest.mark.parametrize("invalid", ["302132.SH", "30213.SZ", "302132", "159001.SZ", "200001.SZ"])
def test_302_change_keeps_market_format_and_non_equity_guards(master_store, invalid):
    conn = master_store.connect()
    conn.execute("INSERT INTO a_stock_basic (ts_code,name,list_status,cached_at) VALUES (?,?,?,?)", (invalid, "Invalid synthetic security", "L", FRESH))
    conn.commit()
    conn.close()
    master = universe.load_a_share_universe(master_store, DAY, now=NOW)
    assert master["reason_codes"] == ["stock_master_identity_invalid"]
    assert master["ready_for_collection"] is False and master["candidate_count"] == 3
    assert master["rejected_rows"] == 1


def test_real_status_refresh_unblocks_stale_master_before_collection(master_store, monkeypatch):
    from crawl import crawl_a_stock_basic as crawler

    conn = master_store.connect()
    conn.executemany("INSERT INTO a_stock_basic (ts_code,name,list_status,cached_at) VALUES (?,?,?,?)", [
        ("601059.SH", "Synthetic former listed 1", "L", STALE),
        ("601198.SH", "Synthetic former listed 2", "L", STALE),
        ("000016.SZ", "Synthetic former listed 3", "L", STALE),
    ])
    conn.commit()
    path = conn._conn.execute("PRAGMA database_list").fetchone()[2]
    conn.close()
    before = universe.load_a_share_universe(master_store, DAY, now=NOW)
    assert before["reason_codes"] == ["stock_master_stale"]
    monkeypatch.setattr(crawler, "_now_cached_at", lambda: FRESH)
    calls = []
    by_status = {
        "L": ["600570.SH", "302132.SZ"],
        "D": ["601059.SH", "601198.SH"],
        "P": ["000016.SZ", "920001.BJ"],
    }

    def fetch(status):
        calls.append(status)
        return [{"ts_code": code, "name": f"Synthetic fresh {code}"} for code in by_status[status]]

    synced = crawler.run_refresh_statuses(path, apply_master=False, fetcher=fetch)
    assert synced["ok"] is True and synced["written"] == 6
    assert synced["mode"] == "refresh-statuses" and calls == ["L", "D", "P"]
    after = universe.load_a_share_universe(master_store, DAY, now=NOW)
    assert after["ready_for_collection"] is True and after["reason_codes"] == []
    assert {stock["ts_code"]: stock["list_status"] for stock in after["stocks"]} == {
        "600570.SH": "L", "302132.SZ": "L", "000016.SZ": "P", "920001.BJ": "P"}
    assert after["fingerprint"] != before["fingerprint"]
    service, requests = transport_service(master_store)
    collected = full_market.collect_full_market(service, DAY, max_stocks=4, max_requests=12)
    assert collected["collection_complete"] is True
    assert {symbol for _, symbol in requests} == {"600570", "302132", "000016", "920001"}
    assert collected["analysis_ready"] is False
