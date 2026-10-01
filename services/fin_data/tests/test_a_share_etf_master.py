# -*- coding: utf-8 -*-
"""etf_basic → core_instruments 身份对齐。不连生产库，不删除，不降级缺席行。"""

from __future__ import annotations

import inspect
import sqlite3

from core.a_share_master import apply_a_etf_master_plan, plan_a_etf_master
from crawl.crawl_etf import run_incremental
from cron.cron_store import SOURCE_COMMANDS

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
  list_board TEXT,
  UNIQUE(symbol),
  UNIQUE(code, market)
);
CREATE TABLE etf_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  track_index TEXT,
  fund_type TEXT,
  list_date TEXT,
  delist_date TEXT,
  unit REAL,
  status TEXT,
  cached_at TEXT
);
CREATE TABLE etf_daily (
  ts_code TEXT NOT NULL,
  trade_date TEXT NOT NULL,
  open REAL, high REAL, low REAL, close REAL, pre_close REAL,
  change REAL, pct_chg REAL, vol REAL, amount REAL, cached_at TEXT,
  PRIMARY KEY (ts_code, trade_date)
);
"""


def test_upsert_listed_etf_and_keeps_satellite_fields_off_master():
    basic = [
        {
            "ts_code": "510300.SH",
            "name": "沪深300ETF",
            "track_index": "000300.SH",
            "fund_type": "股票型",
            "unit": 100,
            "list_status": "L",
            "list_date": "20120528",
        },
        {
            "ts_code": "159915.SZ",
            "name": "创业板ETF",
            "status": "D",
            "delist_date": "20240101",
        },
        {"ts_code": "000001.SH", "name": "上证指数", "list_status": "L"},
        {"ts_code": "00700.HK", "name": "盈富", "classify": "ETF", "list_status": "L"},
    ]
    core = [
        {
            "id": 1,
            "symbol": "510050.SH",
            "code": "510050",
            "market": "SH",
            "name": "上证50ETF",
            "instrument_type": "etf",
            "governance_flag": "active",
            "asset_type": "ETF",
            "is_index": 0,
            "list_status": "L",
        },
        {
            "id": 2,
            "symbol": "000001.SH",
            "code": "000001",
            "market": "SH",
            "name": "上证指数",
            "instrument_type": "index",
            "governance_flag": "active",
            "is_index": 1,
            "asset_type": "INDEX",
        },
        {
            "id": 3,
            "symbol": "600000.SH",
            "code": "600000",
            "market": "SH",
            "name": "误标股票",
            "instrument_type": "equity",
            "governance_flag": "active",
            "asset_type": "EQUITY",
            "is_index": 0,
        },
        {
            "id": 4,
            "symbol": "510500.SH",
            "code": "510500",
            "market": "SH",
            "name": "中证500",
            "instrument_type": "equity",
            "governance_flag": "unclassified",
            "asset_type": "EQUITY",
            "is_index": 0,
        },
    ]
    # 600000 / 510500 在 etf_basic 里才改成 ETF。缺席的 510050 保持不动。
    basic.append({"ts_code": "600000.SH", "name": "其实是ETF", "status": "L"})
    basic.append({"ts_code": "510500.SH", "name": "中证500ETF", "list_status": "L"})
    plan = plan_a_etf_master(basic, core)
    assert plan["reconcile_applied"] is False
    assert plan["reconcile_blocked"] == "upsert_only"
    assert plan["stats"]["deleted"] == 0
    assert plan["stats"]["core_only_demoted"] == 0
    assert plan["stats"]["inserted_symbols"] == ["510300.SH", "159915.SZ"]
    inserted = {row["symbol"]: row for row in plan["inserts"]}
    assert inserted["510300.SH"]["instrument_type"] == "etf"
    assert inserted["510300.SH"]["governance_flag"] == "active"
    assert inserted["510300.SH"]["exchange"] == "SSE"
    assert inserted["510300.SH"]["asset_type"] == "ETF"
    assert "track_index" not in inserted["510300.SH"]
    assert inserted["159915.SZ"]["list_status"] == "D"
    assert inserted["159915.SZ"]["governance_flag"] == "unclassified"
    assert inserted["159915.SZ"]["exchange"] == "SZSE"
    fields = {item["id"]: item["fields"] for item in plan["updates"]}
    assert fields[3]["instrument_type"] == "etf"
    assert fields[3].get("governance_flag", "active") == "active"
    assert fields[3]["name"] == "其实是ETF"
    assert fields[4]["instrument_type"] == "etf"
    assert fields[4]["governance_flag"] == "active"
    assert 1 not in fields  # 缺席 ETF 不降级
    assert 2 not in fields  # 指数不改
    assert all("track_index" not in item["fields"] for item in plan["updates"])
    assert "DELETE FROM" not in inspect.getsource(plan_a_etf_master).upper()
    assert "DELETE FROM" not in inspect.getsource(apply_a_etf_master_plan).upper()


def test_quarantine_stays_and_crawl_hook_respects_flag(tmp_path, monkeypatch):
    path = str(tmp_path / "etf.db")
    conn = sqlite3.connect(path)
    conn.executescript(CORE_DDL)
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,instrument_type,governance_flag,asset_type,is_index,list_status) "
        "VALUES (1,'510300.SH','510300','SH','旧名','etf','quarantine','ETF',0,'L'),"
        " (2,'159915.SZ','159915','SZ','仅主表','etf','active','ETF',0,'L'),"
        " (3,'00700.HK','00700','HK','腾讯','equity','active','EQUITY',0,'L')"
    )
    conn.commit()
    conn.close()

    import crawl.crawl_etf as etf_crawl

    monkeypatch.setattr(
        etf_crawl,
        "fetch_etf_basic",
        lambda: [{
            "ts_code": "510300.SH",
            "name": "沪深300ETF",
            "track_index": "000300.SH",
            "list_status": "L",
        }],
    )
    monkeypatch.setattr(etf_crawl, "fetch_etf_daily", lambda start, end: [])
    monkeypatch.setattr(etf_crawl, "latest_etf_trade_date", lambda db_path=None: "20260902")
    summary = run_incremental(today="20260901", db_path=path)
    assert summary["deleted"] == 0
    assert summary["reconcile_applied"] is False
    assert summary["master"]["name_updates"] == 1
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = {row["symbol"]: row for row in conn.execute("SELECT * FROM core_instruments")}
    assert rows["510300.SH"]["name"] == "沪深300ETF"
    assert rows["510300.SH"]["governance_flag"] == "quarantine"
    assert rows["159915.SZ"]["governance_flag"] == "active"
    assert rows["159915.SZ"]["name"] == "仅主表"
    assert rows["00700.HK"]["name"] == "腾讯"
    conn.close()

    skipped = run_incremental(today="20260901", db_path=path, apply_master=False)
    assert skipped["master"]["deleted"] == 0
    assert "inserted" not in skipped["master"]
    assert "--no-apply-master" not in SOURCE_COMMANDS["etf_daily"]
    assert SOURCE_COMMANDS["etf_daily"][-1] == "crawl/crawl_etf.py"
