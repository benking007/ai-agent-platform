# -*- coding: utf-8 -*-
"""港股 ETF / 指数入库。不连生产库，不改 A 股 etf_basic。"""

from __future__ import annotations

import sqlite3

from core.db_connection import get_connection as open_connection
from core.hk_product_master import (
    explicit_product_kind,
    index_global_hk_seed_rows,
    index_probe_kept,
    normalize_hk_etf_row,
    normalize_hk_index_row,
    plan_hk_master,
    split_hk_basic_products,
)
from crawl.crawl_hk_etf_index import (
    IndexMarketRejected,
    UpstreamFieldsRejected,
    fetch_hk_basic_with_fallback,
    run_hk_etf_index,
)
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

MIRROR_DDL = """
CREATE TABLE hk_etf_basic (
  ts_code TEXT PRIMARY KEY,
  symbol TEXT,
  name TEXT,
  enname TEXT,
  fullname TEXT,
  classify TEXT,
  exchange TEXT,
  exchange_source TEXT,
  list_status TEXT,
  list_status_source TEXT,
  list_date TEXT,
  delist_date TEXT,
  curr_type TEXT,
  instrument_type TEXT,
  classify_gap TEXT,
  source_api TEXT,
  accepted INTEGER NOT NULL DEFAULT 0,
  ingest_batch TEXT,
  ingest_complete INTEGER NOT NULL DEFAULT 0,
  cached_at TEXT
);
CREATE TABLE hk_index_basic (
  symbol TEXT PRIMARY KEY,
  ts_code TEXT,
  name TEXT,
  fullname TEXT,
  market_raw TEXT,
  publisher TEXT,
  category TEXT,
  exchange TEXT,
  exchange_source TEXT,
  list_status TEXT,
  list_status_source TEXT,
  list_date TEXT,
  delist_date TEXT,
  instrument_type TEXT,
  classify_gap TEXT,
  source_api TEXT,
  coverage TEXT,
  accepted INTEGER NOT NULL DEFAULT 0,
  ingest_batch TEXT,
  ingest_complete INTEGER NOT NULL DEFAULT 0,
  cached_at TEXT
);
"""


def test_etf_requires_explicit_token_and_keeps_hkex_from_listing_endpoint():
    assert explicit_product_kind({"name": "盈富基金", "market": "主板"}) is None
    assert normalize_hk_etf_row({"ts_code": "02800.HK", "name": "盈富基金", "market": "主板"}) is None
    assert normalize_hk_etf_row(
        {"ts_code": "00011.HK", "name": "恒生银行", "enname": "HANG SENG BANK"}
    ) is None
    assert normalize_hk_etf_row(
        {"ts_code": "02800.HK", "name": "盈富基金ETF", "market": "主板"}
    ) is None

    tracker = normalize_hk_etf_row(
        {
            "ts_code": "2800.HK",
            "name": "盈富基金",
            "enname": "TRACKER FUND",
            "classify": "ETF",
            "list_status": "L",
            "list_date": "19991112",
            "curr_type": "HKD",
        }
    )
    assert tracker["symbol"] == "02800.HK"
    assert tracker["code"] == "02800"
    assert tracker["instrument_type"] == "etf"
    assert tracker["asset_type"] == "ETF"
    assert tracker["is_index"] == 0
    assert tracker["exchange"] == "HKEX"
    assert tracker["exchange_source"] == "hk_basic_endpoint"
    assert tracker["governance_flag"] == "active"
    assert tracker["accepted"] == 1
    assert tracker["list_date_iso"] == "1999-11-12"

    leaked = normalize_hk_etf_row(
        {"ts_code": "600519", "name": "茅台", "classify": "ETF", "list_status": "L"}
    )
    assert leaked["accepted"] == 0
    assert leaked["symbol"] == "600519.HK"
    assert leaked["governance_flag"] == "quarantine"
    assert leaked["classify_gap"] == "non_hk_etf_code"

    assert normalize_hk_etf_row({"ts_code": "510300.SH", "name": "沪深300ETF", "classify": "ETF"})[
        "symbol"
    ] is None


def test_index_seed_stays_unclassified_and_a_share_rows_drop():
    seeds = index_global_hk_seed_rows()
    assert [row["symbol"] for row in seeds] == ["HSI.HK", "HKTECH.HK", "HKAH.HK"]
    hsi = seeds[0]
    assert hsi["instrument_type"] == "index"
    assert hsi["is_index"] == 1
    assert hsi["exchange"] is None
    assert hsi["governance_flag"] == "unclassified"
    assert hsi["classify_gap"] == "index_global_doc_seed"
    assert hsi["coverage"] == "doc_seed"
    assert hsi["accepted"] == 1

    assert normalize_hk_index_row(
        {"ts_code": "000001.SH", "name": "上证指数", "market": "HK"}
    ) is None
    assert normalize_hk_index_row(
        {"ts_code": "399300.SZ", "name": "沪深300", "market": "SZSE"}
    ) is None
    assert normalize_hk_index_row(
        {"ts_code": "HSTECH", "name": "恒生科技", "market": "OTH"}
    ) is None

    listed = normalize_hk_index_row(
        {"ts_code": "HSI.HI", "name": "恒生指数", "market": "HK", "list_date": "19641124"}
    )
    assert listed["symbol"] == "HSI.HK"
    assert listed["exchange"] is None
    assert listed["governance_flag"] == "unclassified"
    assert listed["coverage"] == "full_list"
    assert listed["classify_gap"] is None

    venue = normalize_hk_index_row(
        {
            "ts_code": "HSCEI.HI",
            "name": "国企指数",
            "market": "HKEX",
            "list_status": "L",
        }
    )
    assert venue["exchange"] == "HKEX"
    assert venue["exchange_source"] == "upstream"
    assert venue["governance_flag"] == "active"

    numeric = normalize_hk_index_row({"ts_code": "00001.HI", "name": "数字指数", "market": "HK"})
    assert numeric["accepted"] == 0
    assert numeric["symbol"] == "00001.HK"
    assert numeric["ambiguous_numeric"] is True

    ignored, state = index_probe_kept(
        [
            {"ts_code": "000001.SH", "name": "上证", "market": "SSE"},
            {"ts_code": "399001.SZ", "name": "深成", "market": "SZSE"},
        ]
    )
    assert state == "filter_ignored"
    assert ignored == []


def test_plan_promotes_explicit_etf_and_does_not_touch_equities():
    etf = [
        normalize_hk_etf_row(
            {"ts_code": "02800.HK", "name": "盈富基金", "classify": "ETF", "list_status": "L"}
        ),
        normalize_hk_etf_row(
            {"ts_code": "03033.HK", "name": "南方恒生", "classify": "etf", "list_status": "P"}
        ),
    ]
    index = index_global_hk_seed_rows() + [
        normalize_hk_index_row(
            {"ts_code": "HSCEI.HI", "name": "国企指数", "market": "HKEX", "list_status": "L"}
        )
    ]
    core = [
        {
            "id": 1,
            "symbol": "00700.HK",
            "code": "00700",
            "market": "HK",
            "exchange": "HKEX",
            "name": "腾讯",
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
            "asset_type": "EQUITY",
        },
        {
            "id": 2,
            "symbol": "02800.HK",
            "code": "02800",
            "market": "HK",
            "exchange": "HKEX",
            "name": None,
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
            "asset_type": "EQUITY",
        },
        {
            "id": 3,
            "symbol": "09999.HK",
            "code": "09999",
            "market": "HK",
            "exchange": "HKEX",
            "name": "旧ETF",
            "instrument_type": "etf",
            "governance_flag": "active",
            "is_index": 0,
            "asset_type": "ETF",
        },
        {
            "id": 4,
            "symbol": "600519.HK",
            "code": "600519",
            "market": "HK",
            "exchange": "HKEX",
            "name": "茅台",
            "instrument_type": "etf",
            "governance_flag": "active",
            "is_index": 0,
        },
        {
            "id": 5,
            "symbol": "00001.HK",
            "code": "00001",
            "market": "HK",
            "exchange": "HKEX",
            "name": "长和",
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
        },
        {
            "id": 6,
            "symbol": "AAPL.US",
            "code": "AAPL",
            "market": "US",
            "exchange": "NASDAQ",
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
        },
    ]
    held = plan_hk_master(
        etf,
        index,
        core,
        etf_ingest_complete=False,
        index_ingest_complete=False,
        etf_block_reason="no_explicit_type",
        min_etf_rows=1,
        min_index_rows=1,
    )
    assert held["etf_reconcile_applied"] is False
    assert held["index_reconcile_applied"] is False
    assert held["stats"]["deleted"] == 0
    by_id = {item["id"]: item["fields"] for item in held["updates"]}
    assert 1 not in by_id
    assert by_id[2]["instrument_type"] == "etf"
    assert by_id[2].get("governance_flag", "active") == "active"
    assert by_id[2].get("is_index", 0) == 0
    assert by_id[2]["name"] == "盈富基金"
    assert 3 not in by_id
    assert by_id[4]["governance_flag"] == "quarantine"
    assert by_id[4]["instrument_type"] == "other"
    assert 5 not in by_id
    assert 6 not in by_id
    inserted = {item["symbol"]: item for item in held["inserts"]}
    assert inserted["03033.HK"]["instrument_type"] == "etf"
    assert inserted["03033.HK"]["list_status"] == "P"
    assert inserted["03033.HK"]["governance_flag"] == "active"
    assert inserted["HSI.HK"]["exchange"] is None
    assert inserted["HSI.HK"]["governance_flag"] == "unclassified"
    assert inserted["HSI.HK"]["is_index"] == 1
    assert inserted["HSCEI.HK"]["exchange"] == "HKEX"
    assert inserted["HSCEI.HK"]["governance_flag"] == "active"
    assert "00700.HK" not in inserted

    full = plan_hk_master(
        etf,
        index,
        core,
        etf_ingest_complete=True,
        index_ingest_complete=True,
        min_etf_rows=1,
        min_index_rows=1,
    )
    full_by_id = {item["id"]: item["fields"] for item in full["updates"]}
    assert full["etf_reconcile_applied"] is True
    assert full["index_reconcile_applied"] is True
    assert full_by_id[3]["instrument_type"] == "other"
    assert full_by_id[3]["governance_flag"] == "unclassified"
    assert full["stats"]["deleted"] == 0
    assert 1 not in full_by_id

    blocked = plan_hk_master(
        etf,
        index,
        core,
        etf_ingest_complete=True,
        index_ingest_complete=True,
        min_etf_rows=30,
        min_index_rows=8,
    )
    assert blocked["etf_reconcile_blocked"] == "below_min_rows"
    assert blocked["index_reconcile_blocked"] == "below_min_rows"
    assert 3 not in {item["id"] for item in blocked["updates"]}


def test_numeric_index_does_not_overwrite_equity_and_paused_status_sticks():
    numeric = normalize_hk_index_row({"ts_code": "00001.HI", "name": "冲突", "market": "HK"})
    paused = normalize_hk_etf_row({"ts_code": "02800.HK", "name": "盈富", "market": "ETF"})
    core = [
        {
            "id": 5,
            "symbol": "00001.HK",
            "code": "00001",
            "market": "HK",
            "exchange": "HKEX",
            "name": "长和",
            "instrument_type": "equity",
            "governance_flag": "active",
            "is_index": 0,
            "list_status": "L",
        },
        {
            "id": 2,
            "symbol": "02800.HK",
            "code": "02800",
            "market": "HK",
            "exchange": "HKEX",
            "name": "盈富",
            "instrument_type": "etf",
            "governance_flag": "active",
            "is_index": 0,
            "list_status": "P",
        },
    ]
    plan = plan_hk_master(
        [paused] if paused else [],
        [numeric] if numeric else [],
        core,
        etf_ingest_complete=True,
        index_ingest_complete=False,
        min_etf_rows=1,
        min_index_rows=1,
    )
    by_id = {item["id"]: item["fields"] for item in plan["updates"]}
    assert 5 not in by_id
    assert plan["stats"]["equity_collision"] == 0
    assert by_id.get(2, {}).get("list_status", "P") == "P"
    assert plan["stats"]["deleted"] == 0


def test_split_ignores_board_and_equity_names():
    etf, index, explicit = split_hk_basic_products(
        [
            {"ts_code": "00700.HK", "name": "腾讯控股", "market": "主板"},
            {"ts_code": "00011.HK", "name": "恒生银行", "market": "主板"},
            {"ts_code": "02800.HK", "name": "盈富基金", "market": "ETF", "list_status": "L"},
            {"ts_code": "HSI", "name": "恒生指数", "classify": "INDEX"},
        ]
    )
    assert explicit is True
    assert [row["symbol"] for row in etf] == ["02800.HK"]
    assert index[0]["symbol"] == "HSI.HK"
    assert index[0]["source_api"] == "hk_basic"
    assert index[0]["exchange"] == "HKEX"


def test_extended_field_rejection_falls_back_without_guessing_names():
    calls = []

    def fetch(status, fields):
        calls.append(fields)
        if "classify" in fields:
            raise UpstreamFieldsRejected("unknown field")
        if status != "L":
            return []
        return [
            {"ts_code": "02800.HK", "name": "盈富基金ETF", "market": "主板"},
            {"ts_code": "00700.HK", "name": "腾讯", "market": "主板"},
        ]

    rows, status = fetch_hk_basic_with_fallback(fetch)
    assert status == "complete"
    assert len(rows) == 2
    etf, index, explicit = split_hk_basic_products(rows)
    assert explicit is False
    assert etf == []
    assert index == []
    assert any("classify" in item for item in calls)
    assert any("classify" not in item for item in calls)


def _seed(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(CORE_DDL + MIRROR_DDL)
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,instrument_type,governance_flag,is_index,asset_type) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (1, "00700.HK", "00700", "HK", "HKEX", "腾讯", "equity", "active", 0, "EQUITY"),
            (2, "02800.HK", "02800", "HK", "HKEX", None, "equity", "active", 0, "EQUITY"),
            (3, "09999.HK", "09999", "HK", "HKEX", "旧ETF", "etf", "active", 0, "ETF"),
            (4, "600519.HK", "600519", "HK", "HKEX", "茅台", "etf", "active", 0, None),
            (5, "OLDX.HK", "OLDX", "HK", "HKEX", "旧指数", "index", "active", 1, "INDEX"),
        ],
    )
    conn.commit()
    conn.close()


def _read(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    core = {row["symbol"]: dict(row) for row in conn.execute("SELECT * FROM core_instruments")}
    etf = {row["ts_code"]: dict(row) for row in conn.execute("SELECT * FROM hk_etf_basic")}
    index = {row["symbol"]: dict(row) for row in conn.execute("SELECT * FROM hk_index_basic")}
    count = conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0]
    conn.close()
    return core, etf, index, count


def test_run_writes_mirrors_and_does_not_delete(tmp_path):
    path = str(tmp_path / "hk.db")
    _seed(path)

    def hk_fetch(status, fields):
        if status != "L":
            return []
        return [
            {"ts_code": "00700.HK", "name": "腾讯", "market": "主板", "list_status": "L"},
            {
                "ts_code": "02800.HK",
                "name": "盈富基金",
                "classify": "ETF",
                "list_status": "L",
                "list_date": "19991112",
            },
            {"ts_code": "03033.HK", "name": "南方恒生", "classify": "ETF", "list_status": "L"},
        ]

    def index_fetch(market, fields):
        if market != "HK":
            return []
        return [
            {"ts_code": "000300.SH", "name": "沪深300", "market": "SSE"},
            {"ts_code": "HSI.HI", "name": "恒生指数", "market": "HK"},
            {"ts_code": "HSCEI.HI", "name": "国企指数", "market": "HKEX", "list_status": "L"},
        ]

    summary = run_hk_etf_index(
        db_path=path,
        hk_fetcher=hk_fetch,
        index_fetcher=index_fetch,
        min_etf_rows=2,
        min_index_rows=1,
    )
    assert summary["ok"] is True
    assert summary["status"] == "complete"
    assert summary["published_etf"] is True
    assert summary["published_index"] is True
    assert summary["etf_reconcile_applied"] is True
    assert summary["index_reconcile_applied"] is True
    assert summary["deleted"] == 0
    assert summary["master"]["deleted"] == 0

    core, etf, index, count = _read(path)
    assert count == 10  # 5 原有 + 03033 + HSI/HKTECH/HKAH + HSCEI
    assert core["00700.HK"]["instrument_type"] == "equity"
    assert core["00700.HK"]["governance_flag"] == "active"
    assert core["00700.HK"]["name"] == "腾讯"
    assert core["02800.HK"]["instrument_type"] == "etf"
    assert core["02800.HK"]["governance_flag"] == "active"
    assert core["02800.HK"]["exchange"] == "HKEX"
    assert core["02800.HK"]["is_index"] == 0
    assert core["02800.HK"]["list_date"] == "1999-11-12"
    assert core["03033.HK"]["instrument_type"] == "etf"
    assert core["09999.HK"]["governance_flag"] == "unclassified"
    assert core["09999.HK"]["instrument_type"] == "other"
    assert core["600519.HK"]["governance_flag"] == "quarantine"
    assert core["OLDX.HK"]["governance_flag"] == "unclassified"
    assert core["OLDX.HK"]["instrument_type"] == "other"
    assert core["HSI.HK"]["instrument_type"] == "index"
    assert core["HSI.HK"]["exchange"] is None
    assert core["HSI.HK"]["governance_flag"] == "unclassified"
    assert core["HSI.HK"]["is_index"] == 1
    assert core["HSCEI.HK"]["governance_flag"] == "active"
    assert core["HSCEI.HK"]["exchange"] == "HKEX"
    assert etf["02800"]["ingest_complete"] == 1
    assert etf["02800"]["source_api"] == "hk_basic"
    assert "00700" not in etf
    assert index["HSI.HK"]["coverage"] == "full_list"
    assert index["HSI.HK"]["ingest_complete"] == 1
    assert index["HKTECH.HK"]["coverage"] == "doc_seed"
    assert index["HKTECH.HK"]["ingest_complete"] == 0

    again = run_hk_etf_index(
        db_path=path,
        hk_fetcher=hk_fetch,
        index_fetcher=index_fetch,
        min_etf_rows=2,
        min_index_rows=1,
    )
    assert again["ok"] is True
    core2, _, _, count2 = _read(path)
    assert count2 == count
    assert core2["00700.HK"]["governance_flag"] == "active"
    assert core2["HSI.HK"]["governance_flag"] == "unclassified"
    assert core2["02800.HK"]["instrument_type"] == "etf"


def test_empty_upstream_does_not_touch_core(tmp_path):
    path = str(tmp_path / "empty.db")
    _seed(path)

    def empty_hk(status, fields):
        return []

    def rejected_index(market, fields):
        raise IndexMarketRejected("down")

    summary = run_hk_etf_index(
        db_path=path,
        hk_fetcher=empty_hk,
        index_fetcher=rejected_index,
        min_etf_rows=1,
        min_index_rows=1,
    )
    assert summary["ok"] is False
    assert summary["status"] == "empty"
    assert summary["etf_reconcile_blocked"] == "empty_upstream"
    core, etf, index, count = _read(path)
    assert count == 5
    assert etf == {}
    assert index == {}
    assert core["600519.HK"]["governance_flag"] == "active"
    assert core["00700.HK"]["name"] == "腾讯"
    assert "HSI.HK" not in core


def test_incomplete_list_does_not_demote_missing_etf(tmp_path):
    path = str(tmp_path / "partial.db")
    _seed(path)

    def hk_fetch(status, fields):
        if status == "D":
            raise RuntimeError("rate limit")
        if status != "L":
            return []
        return [
            {"ts_code": "02800.HK", "name": "盈富基金", "classify": "ETF", "list_status": "L"},
        ]

    def index_fetch(market, fields):
        raise IndexMarketRejected("no")

    summary = run_hk_etf_index(
        db_path=path,
        hk_fetcher=hk_fetch,
        index_fetcher=index_fetch,
        min_etf_rows=1,
        min_index_rows=1,
    )
    assert summary["ok"] is False
    assert summary["status"] == "incomplete"
    assert summary["index_reconcile_applied"] is False
    assert summary["index_status"] == "probe_rejected"
    core, _, _, count = _read(path)
    assert count == 8  # +03033 没有；+ HSI/HKTECH/HKAH 种子。09999 还在
    assert core["09999.HK"]["governance_flag"] == "active"
    assert core["09999.HK"]["instrument_type"] == "etf"
    assert core["02800.HK"]["instrument_type"] == "etf"
    assert core["600519.HK"]["governance_flag"] == "quarantine"
    assert core["00700.HK"]["governance_flag"] == "active"
    assert core["HSI.HK"]["governance_flag"] == "unclassified"
    assert summary["deleted"] == 0


def test_sync_definition_is_registered_and_not_builtin_enabled():
    item = next(row for row in SYNC_DEFINITIONS if row.key == "event_hk_etf_index")
    assert validate_definition(item) == []
    assert item.market == "HK"
    assert item.cron_expr == "45 16 * * 0-4"
    assert item.params["adapter"] == "legacy_crawl"
    assert item.params["source_id"] == "hk_etf_index"
    assert item.params["write_targets"]["mirror"] == ["hk_etf_basic"]
    assert item.params["write_targets"]["canonical"] == ["core_instruments"]
    assert "tushare.etf_basic" not in item.params["api"]
    assert "hkex.list_of_securities" in item.params["api"]
    assert "tushare.hk_basic" not in item.params["api"]
    assert item.params["mode"] == "hkex_list_of_securities"
    assert "crawl/crawl_hk_etf_index.py" in SOURCE_COMMANDS["hk_etf_index"]
    assert "--hkex-list" in SOURCE_COMMANDS["hk_etf_index"]
    assert "--backfill" not in SOURCE_COMMANDS["hk_etf_index"]
    assert "hk_etf_index" not in BUILTIN_CRON_TASKS


def test_apply_only_replays_published_rows(tmp_path):
    path = str(tmp_path / "replay.db")
    _seed(path)

    def hk_fetch(status, fields):
        if status != "L":
            return []
        return [
            {"ts_code": "02800.HK", "name": "盈富基金", "classify": "ETF", "list_status": "L"},
            {"ts_code": "03033.HK", "name": "南方恒生", "classify": "ETF", "list_status": "L"},
        ]

    def index_fetch(market, fields):
        if market != "HKEX":
            return []
        return [{"ts_code": "HSCEI.HI", "name": "国企指数", "market": "HKEX", "list_status": "L"}]

    first = run_hk_etf_index(
        db_path=path,
        hk_fetcher=hk_fetch,
        index_fetcher=index_fetch,
        min_etf_rows=2,
        min_index_rows=1,
    )
    assert first["ok"] is True
    replay = run_hk_etf_index(db_path=path, apply_only=True, min_etf_rows=2, min_index_rows=1)
    assert replay["ok"] is True
    assert replay["mode"] == "apply-only"
    assert replay["deleted"] == 0
    core, _, _, count = _read(path)
    assert count >= 5
    assert core["02800.HK"]["instrument_type"] == "etf"
    assert core["00700.HK"]["instrument_type"] == "equity"
    conn = open_connection(path)
    try:
        conn.execute("SELECT COUNT(*) FROM hk_etf_basic").fetchone()
    finally:
        conn.close()
