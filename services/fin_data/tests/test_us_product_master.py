# -*- coding: utf-8 -*-
"""美股 us_basic 入库、主表回写和对账。不连生产库。"""

from __future__ import annotations

import sqlite3

from core.db_connection import get_connection as open_connection
from core.us_product_master import normalize_us_basic_row, plan_us_master
from crawl.crawl_us_basic import UpstreamFieldsRejected, paginate_us_basic, run_us_basic
from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS
from jobs.sync_definitions import SYNC_DEFINITIONS, validate_definition

CORE_DDL = """
CREATE TABLE core_instruments (
  id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL,
  code TEXT NOT NULL,
  market TEXT NOT NULL,
  exchange TEXT,
  name TEXT,
  name_en TEXT,
  list_status TEXT,
  list_date TEXT,
  delist_date TEXT,
  currency TEXT,
  is_index INTEGER NOT NULL DEFAULT 0,
  source_priority TEXT,
  instrument_type TEXT,
  governance_flag TEXT NOT NULL DEFAULT 'active',
  asset_type TEXT,
  UNIQUE(symbol),
  UNIQUE(code, market)
);
"""

US_BASIC_DDL = """
CREATE TABLE us_basic (
  ts_code TEXT PRIMARY KEY,
  symbol TEXT,
  name TEXT,
  enname TEXT,
  classify TEXT,
  exchange TEXT,
  exchange_source TEXT,
  list_status TEXT,
  list_status_source TEXT,
  list_date TEXT,
  delist_date TEXT,
  instrument_type TEXT,
  classify_gap TEXT,
  accepted INTEGER NOT NULL DEFAULT 0,
  ingest_batch TEXT,
  ingest_complete INTEGER NOT NULL DEFAULT 0,
  cached_at TEXT
);
"""


def test_classify_equity_etf_index_and_gaps():
    apple = normalize_us_basic_row(
        {"ts_code": "AAPL", "name": "苹果", "classify": "EQ", "list_date": "19801212"}
    )
    assert apple["symbol"] == "AAPL.US"
    assert apple["instrument_type"] == "equity"
    assert apple["exchange"] is None
    assert apple["governance_flag"] == "unclassified"
    assert apple["list_status"] == "L"
    assert apple["list_status_source"] == "derived_delist"
    assert apple["list_date_iso"] == "1980-12-12"

    brk = normalize_us_basic_row({"ts_code": "BRK.B", "enname": "Berkshire", "classify": "EQT"})
    assert brk["symbol"] == "BRK.B.US"
    assert brk["instrument_type"] == "equity"

    nyse = normalize_us_basic_row(
        {
            "ts_code": "IBM",
            "name": "IBM",
            "classify": "ADR",
            "exchange": "NYS",
            "list_status": "L",
        }
    )
    assert nyse["exchange"] == "NYSE"
    assert nyse["governance_flag"] == "active"
    assert nyse["list_status_source"] == "upstream"

    etf = normalize_us_basic_row(
        {"ts_code": "SPY", "name": "标普500ETF", "classify": "ETF", "exchange": "ARCA"}
    )
    assert etf["instrument_type"] == "etf"
    assert etf["asset_type"] == "ETF"
    assert etf["exchange"] == "NYSEARCA"
    assert etf["is_index"] == 0
    assert etf["governance_flag"] == "active"

    index = normalize_us_basic_row(
        {"ts_code": "IXIC", "name": "纳指", "classify": "INDEX", "exchange": "NAS"}
    )
    assert index["instrument_type"] == "index"
    assert index["is_index"] == 1
    assert index["exchange"] == "NASDAQ"
    assert index["governance_flag"] == "active"

    otc = normalize_us_basic_row(
        {"ts_code": "PINK1", "name": "粉单", "classify": "EQ", "exchange": "OTC"}
    )
    assert otc["exchange"] == "OTC"
    assert otc["governance_flag"] == "unclassified"

    unknown = normalize_us_basic_row({"ts_code": "ZZZ", "name": "未知", "classify": "WARRANT"})
    assert unknown["instrument_type"] == "other"
    assert unknown["classify_gap"] == "unknown_classify:WARRANT"
    assert unknown["governance_flag"] == "unclassified"

    dead = normalize_us_basic_row(
        {"ts_code": "DEAD", "name": "退市", "classify": "EQ", "delist_date": "20200102"}
    )
    assert dead["list_status"] == "D"
    assert dead["list_status_source"] == "derived_delist"

    digit = normalize_us_basic_row({"ts_code": "600519", "name": "茅台", "classify": "EQ"})
    assert digit["accepted"] == 0
    assert digit["digit_code"] is True
    assert digit["governance_flag"] == "quarantine"


def test_plan_promotes_real_venue_and_clears_blanket_nasdaq():
    basic = [
        normalize_us_basic_row({"ts_code": "AAPL", "name": "苹果", "classify": "EQ"}),
        normalize_us_basic_row(
            {"ts_code": "IBM", "name": "IBM", "classify": "EQ", "exchange": "NYSE", "list_status": "L"}
        ),
        normalize_us_basic_row({"ts_code": "600519", "name": "茅台", "classify": "EQ"}),
        normalize_us_basic_row(
            {"ts_code": "SPY", "name": "标普", "classify": "ETF", "exchange": "NYS", "list_status": "P"}
        ),
    ]
    core = [
        {
            "id": 1,
            "symbol": "AAPL.US",
            "code": "AAPL",
            "market": "US",
            "exchange": "NASDAQ",
            "name": None,
            "instrument_type": "other",
            "governance_flag": "unclassified",
            "is_index": 0,
            "asset_type": None,
        },
        {
            "id": 2,
            "symbol": "IBM.US",
            "code": "IBM",
            "market": "US",
            "exchange": "NASDAQ",
            "name": None,
            "instrument_type": "other",
            "governance_flag": "unclassified",
            "is_index": 0,
        },
        {
            "id": 3,
            "symbol": "600519.US",
            "code": "600519",
            "market": "US",
            "exchange": "NASDAQ",
            "name": None,
            "instrument_type": "other",
            "governance_flag": "unclassified",
            "is_index": 0,
        },
        {
            "id": 4,
            "symbol": "00700.HK",
            "code": "00700",
            "market": "HK",
            "exchange": "HKEX",
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
        },
        {
            "id": 5,
            "symbol": "OLD.US",
            "code": "OLD",
            "market": "US",
            "exchange": "NASDAQ",
            "name": "旧代码",
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
        },
        {
            "id": 6,
            "symbol": "MSFT",
            "code": "MSFT",
            "market": "US",
            "exchange": "NYSE",
            "name": "微软",
            "instrument_type": "other",
            "governance_flag": "unclassified",
            "is_index": 0,
        },
    ]
    held = plan_us_master(basic, core, ingest_complete=False, min_authoritative_rows=1)
    assert held["reconcile_applied"] is False
    assert held["stats"]["deleted"] == 0
    by_id = {item["id"]: item["fields"] for item in held["updates"]}
    assert by_id[1]["instrument_type"] == "equity"
    assert by_id[1].get("governance_flag", "unclassified") == "unclassified"
    assert by_id[1]["exchange"] is None
    assert by_id[1]["name"] == "苹果"
    assert by_id[2]["exchange"] == "NYSE"
    assert by_id[2]["governance_flag"] == "active"
    assert by_id[3]["governance_flag"] == "quarantine"
    assert by_id[3]["exchange"] is None
    assert 4 not in by_id
    assert 5 not in by_id
    assert by_id[6]["symbol"] == "MSFT.US"
    assert all(item.get("market", "US") == "US" for item in held["inserts"])
    assert held["inserts"][0]["symbol"] == "SPY.US"
    assert held["inserts"][0]["exchange"] == "NYSE"
    assert held["inserts"][0]["instrument_type"] == "etf"
    assert held["inserts"][0]["governance_flag"] == "active"
    assert "NASDAQ" not in {item.get("exchange") for item in held["inserts"]}

    full = plan_us_master(basic, core, ingest_complete=True, min_authoritative_rows=1)
    full_by_id = {item["id"]: item["fields"] for item in full["updates"]}
    assert full["reconcile_applied"] is True
    assert full_by_id[5]["governance_flag"] == "unclassified"
    assert full_by_id[5]["instrument_type"] == "other"
    assert full_by_id[5]["exchange"] is None
    assert full["stats"]["deleted"] == 0

    blocked = plan_us_master(basic, core, ingest_complete=True, min_authoritative_rows=1000)
    assert blocked["reconcile_applied"] is False
    assert blocked["reconcile_blocked"] == "below_min_rows"
    assert 5 not in {item["id"] for item in blocked["updates"]}


def test_derived_listed_status_does_not_overwrite_paused():
    basic = [normalize_us_basic_row({"ts_code": "IBM", "name": "IBM", "classify": "EQ"})]
    core = [
        {
            "id": 2,
            "symbol": "IBM.US",
            "code": "IBM",
            "market": "US",
            "exchange": "NYSE",
            "name": "IBM",
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
            "list_status": "P",
        }
    ]
    plan = plan_us_master(basic, core, ingest_complete=False, min_authoritative_rows=1)
    fields = plan["updates"][0]["fields"] if plan["updates"] else {}
    assert fields.get("list_status", "P") == "P"


def test_plan_keeps_non_nasdaq_venue_when_upstream_is_silent():
    basic = [normalize_us_basic_row({"ts_code": "IBM", "name": "IBM", "classify": "EQ"})]
    core = [
        {
            "id": 2,
            "symbol": "IBM.US",
            "code": "IBM",
            "market": "US",
            "exchange": "NYSE",
            "name": "IBM",
            "instrument_type": "equity",
            "governance_flag": "unclassified",
            "is_index": 0,
            "list_status": "L",
        }
    ]
    plan = plan_us_master(basic, core, ingest_complete=True, min_authoritative_rows=1)
    fields = plan["updates"][0]["fields"]
    assert "exchange" not in fields
    assert fields["governance_flag"] == "active"


def test_second_plan_is_quiet_after_blanket_nasdaq_is_cleared():
    basic = [normalize_us_basic_row({"ts_code": "AAPL", "name": "苹果", "classify": "EQ"})]
    core = [
        {
            "id": 1,
            "symbol": "AAPL.US",
            "code": "AAPL",
            "market": "US",
            "exchange": "NASDAQ",
            "name": "苹果",
            "instrument_type": "other",
            "governance_flag": "unclassified",
            "is_index": 0,
            "list_status": None,
            "currency": None,
        }
    ]
    first = plan_us_master(basic, core, ingest_complete=True, min_authoritative_rows=1)
    updated = dict(core[0])
    updated.update(first["updates"][0]["fields"])
    second = plan_us_master(basic, [updated], ingest_complete=True, min_authoritative_rows=1)
    assert second["updates"] == []
    assert second["inserts"] == []


def test_paginate_completes_detects_repeat_and_retries_fields():
    def short(offset, limit, fields):
        if offset == 0:
            return [{"ts_code": "AAPL"}, {"ts_code": "MSFT"}]
        if offset == 2:
            return [{"ts_code": "NVDA"}]
        return []

    rows, status = paginate_us_basic(short, page_size=2)
    assert status == "complete"
    assert [row["ts_code"] for row in rows] == ["AAPL", "MSFT", "NVDA"]

    def stuck(offset, limit, fields):
        return [{"ts_code": "AAPL"}, {"ts_code": "MSFT"}]

    rows, status = paginate_us_basic(stuck, page_size=2, max_pages=5)
    assert status == "incomplete"
    assert len(rows) == 2

    calls = []

    def reject_extended(offset, limit, fields):
        calls.append(fields)
        if "exchange" in fields:
            raise UpstreamFieldsRejected("unknown field exchange")
        return [{"ts_code": "AAPL", "name": "苹果"}]

    rows, status = paginate_us_basic(reject_extended, page_size=10)
    assert status == "complete"
    assert rows[0]["ts_code"] == "AAPL"
    assert any("exchange" in item for item in calls)
    assert any("exchange" not in item for item in calls)


def _seed(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(CORE_DDL + US_BASIC_DDL)
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,instrument_type,governance_flag,is_index) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (1, "AAPL.US", "AAPL", "US", "NASDAQ", None, "other", "unclassified", 0),
            (2, "600519.US", "600519", "US", "NASDAQ", None, "other", "unclassified", 0),
            (3, "OLD.US", "OLD", "US", "NASDAQ", "旧", "equity", "active", 0),
            (4, "00700.HK", "00700", "HK", "HKEX", "腾讯", "equity", "active", 0),
            (5, "MSFT", "MSFT", "US", "NYSE", "微软", "other", "unclassified", 0),
        ],
    )
    conn.commit()
    conn.close()


def _read(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    core = {
        row["symbol"]: dict(row)
        for row in conn.execute("SELECT * FROM core_instruments")
    }
    basic = {
        row["ts_code"]: dict(row)
        for row in conn.execute("SELECT * FROM us_basic")
    }
    count = conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0]
    conn.close()
    return core, basic, count


def _fetcher(page):
    def fetch(offset, limit, fields):
        if offset:
            return []
        return page

    return fetch


def test_run_persists_and_reconciles_without_deleting(tmp_path):
    path = str(tmp_path / "us.db")
    _seed(path)
    page = [
        {"ts_code": "AAPL", "name": "苹果", "classify": "EQ", "list_date": "19801212"},
        {"ts_code": "MSFT", "name": "微软", "classify": "EQ", "exchange": "NASDAQ", "list_status": "L"},
        {"ts_code": "SPY", "name": "标普ETF", "classify": "ETF", "exchange": "ARCA", "list_status": "L"},
        {"ts_code": "IXIC", "name": "纳指", "classify": "INDEX", "exchange": "NAS"},
        {"ts_code": "600519", "name": "茅台", "classify": "EQ"},
        {"ts_code": "BRK.B", "enname": "Berkshire", "classify": "PF"},
    ]
    summary = run_us_basic(
        db_path=path,
        fetcher=_fetcher(page),
        min_rows=1,
        publish_floor=1,
        page_size=100,
    )
    assert summary["ok"] is True
    assert summary["status"] == "complete"
    assert summary["published"] is True
    assert summary["reconcile_applied"] is True
    assert summary["deleted"] == 0
    assert summary["master"]["deleted"] == 0

    core, basic, count = _read(path)
    assert count == 8  # 5 原有 + SPY + IXIC + BRK.B；600519 已存在，不新增
    apple = core["AAPL.US"]
    assert apple["name"] == "苹果"
    assert apple["exchange"] is None
    assert apple["instrument_type"] == "equity"
    assert apple["governance_flag"] == "unclassified"
    assert apple["list_date"] == "1980-12-12"
    assert core["MSFT.US"]["exchange"] == "NASDAQ"
    assert core["MSFT.US"]["governance_flag"] == "active"
    assert "MSFT" not in core
    assert core["SPY.US"]["instrument_type"] == "etf"
    assert core["SPY.US"]["exchange"] == "NYSEARCA"
    assert core["SPY.US"]["governance_flag"] == "active"
    assert core["IXIC.US"]["instrument_type"] == "index"
    assert core["IXIC.US"]["is_index"] == 1
    assert core["BRK.B.US"]["instrument_type"] == "equity"
    assert core["600519.US"]["governance_flag"] == "quarantine"
    assert core["600519.US"]["exchange"] is None
    assert core["OLD.US"]["governance_flag"] == "unclassified"
    assert core["OLD.US"]["exchange"] is None
    assert core["00700.HK"]["name"] == "腾讯"
    assert core["00700.HK"]["governance_flag"] == "active"
    assert basic["AAPL"]["ingest_complete"] == 1
    assert basic["600519"]["accepted"] == 0
    assert basic["600519"]["ingest_complete"] == 0

    again = run_us_basic(
        db_path=path,
        fetcher=_fetcher(page),
        min_rows=1,
        publish_floor=1,
        page_size=100,
    )
    assert again["ok"] is True
    core2, _, count2 = _read(path)
    assert count2 == count
    assert core2["AAPL.US"]["governance_flag"] == "unclassified"
    assert core2["00700.HK"]["exchange"] == "HKEX"


def test_empty_upstream_does_not_touch_core(tmp_path):
    path = str(tmp_path / "empty.db")
    _seed(path)
    summary = run_us_basic(
        db_path=path,
        fetcher=lambda offset, limit, fields: [],
        min_rows=1,
        page_size=10,
    )
    assert summary["ok"] is False
    assert summary["status"] == "empty"
    assert summary["reconcile_blocked"] == "empty_upstream"
    core, _, count = _read(path)
    assert count == 5
    assert core["600519.US"]["governance_flag"] == "unclassified"
    assert core["600519.US"]["exchange"] == "NASDAQ"
    assert core["OLD.US"]["governance_flag"] == "active"


def test_incomplete_snapshot_does_not_demote_missing_ticker(tmp_path):
    path = str(tmp_path / "partial.db")
    _seed(path)

    def stuck(offset, limit, fields):
        return [
            {"ts_code": "AAPL", "name": "苹果", "classify": "EQ"},
            {"ts_code": "MSFT", "name": "微软", "classify": "EQ"},
        ][:limit]

    summary = run_us_basic(
        db_path=path,
        fetcher=stuck,
        min_rows=1,
        page_size=2,
    )
    assert summary["ok"] is False
    assert summary["status"] == "incomplete"
    assert summary["reconcile_applied"] is False
    core, _, count = _read(path)
    assert count == 5
    assert core["OLD.US"]["governance_flag"] == "active"
    assert core["OLD.US"]["exchange"] == "NASDAQ"
    assert core["600519.US"]["governance_flag"] == "quarantine"
    assert core["AAPL.US"]["name"] == "苹果"
    assert core["00700.HK"]["governance_flag"] == "active"


def test_fill_payload_does_not_invent_nasdaq():
    from scripts.fill_hk_us_basic import row_to_payload

    item = row_to_payload("AAPL", {"name": "苹果", "classify": "EQ"}, "US")
    assert item is not None
    assert item[0] == "AAPL.US"
    assert item[3] is None
    assert item[13] == "equity"
    assert item[14] == "unclassified"
    assert row_to_payload("600519", {"name": "茅台", "classify": "EQ"}, "US") is None


def test_sync_definition_is_registered_and_not_builtin_enabled():
    item = next(row for row in SYNC_DEFINITIONS if row.key == "event_us_basic")
    assert validate_definition(item) == []
    assert item.market == "US"
    assert item.cron_expr == "0 6 * * 1-5"
    assert item.params["adapter"] == "legacy_crawl"
    assert item.params["source_id"] == "us_basic"
    assert item.params["mode"] == "paginated_full"
    assert item.params["write_targets"]["mirror"] == ["us_basic"]
    assert item.params["write_targets"]["canonical"] == ["core_instruments"]
    assert "crawl/crawl_us_basic.py" in SOURCE_COMMANDS["us_basic"]
    assert "--backfill" in SOURCE_COMMANDS["us_basic"]
    assert "us_basic" not in BUILTIN_CRON_TASKS


def test_daily_universe_skips_quarantine_when_column_exists(tmp_path):
    from sync.daily_kline_backfill import load_instruments

    path = str(tmp_path / "universe.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT,
          code TEXT,
          market TEXT,
          list_status TEXT,
          is_index INTEGER,
          list_date TEXT,
          delist_date TEXT,
          governance_flag TEXT
        );
        INSERT INTO core_instruments VALUES
          (1,'AAPL.US','AAPL','US','L',0,NULL,NULL,'unclassified'),
          (2,'600519.US','600519','US','L',0,NULL,NULL,'quarantine');
        """
    )
    conn.commit()
    conn.close()
    rows = load_instruments(market="US", connection_factory=lambda: open_connection(path))
    assert [row.symbol for row in rows] == ["AAPL.US"]
