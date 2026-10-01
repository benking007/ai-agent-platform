# -*- coding: utf-8 -*-
"""A 股 stock_basic → core_instruments。不连生产库，不删除行。"""

from __future__ import annotations

import inspect
import sqlite3

from core.a_share_master import (
    apply_a_equity_master_plan,
    plan_a_equity_master,
)
from crawl.crawl_a_stock_basic import run_a_stock_basic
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
  industry_l1 TEXT,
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
CREATE TABLE a_stock_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  enname TEXT,
  exchange TEXT,
  list_board TEXT,
  industry TEXT,
  list_status TEXT,
  list_date TEXT,
  delist_date TEXT,
  cached_at TEXT
);
"""


def _equity(row_id, code, market, name, **extra):
    item = {
        "id": row_id,
        "symbol": f"{code}.{market}",
        "code": code,
        "market": market,
        "exchange": {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}[market],
        "name": name,
        "list_status": "L",
        "instrument_type": "equity",
        "governance_flag": "active",
        "asset_type": "EQUITY",
        "is_index": 0,
    }
    item.update(extra)
    return item


def _seed(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(CORE_DDL)
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,exchange,name,list_status,instrument_type,governance_flag,asset_type,is_index) "
        "VALUES (:id,:symbol,:code,:market,:exchange,:name,:list_status,:instrument_type,:governance_flag,:asset_type,:is_index)",
        [
            _equity(1, "600000", "SH", "浦发银行(新)"),
            _equity(2, "000002", "SZ", "仅主表"),
            _equity(3, "000001", "SH", "上证指数", instrument_type="index", is_index=1, asset_type="INDEX"),
            _equity(4, "510300", "SH", "沪深300ETF", instrument_type="etf", asset_type="ETF"),
            _equity(5, "600519", "SH", "隔离", governance_flag="quarantine"),
            {
                "id": 6,
                "symbol": "00700.HK",
                "code": "00700",
                "market": "HK",
                "exchange": "HKEX",
                "name": "腾讯",
                "list_status": "L",
                "instrument_type": "equity",
                "governance_flag": "active",
                "asset_type": "EQUITY",
                "is_index": 0,
            },
        ],
    )
    conn.commit()
    conn.close()


def _listed(code, name, **extra):
    market = extra.pop("market_suffix", "SH")
    item = {
        "ts_code": f"{code}.{market}",
        "name": name,
        "list_status": "L",
        "exchange": extra.pop("exchange", "SSE"),
        "market": extra.pop("board", "主板"),
        "industry": extra.pop("industry", "银行"),
    }
    item.update(extra)
    return item


def test_listed_snapshot_inserts_and_keeps_core_only():
    basic = [
        _listed("600000", "浦发银行", enname="SPD"),
        _listed("688001", "新股", board="科创板", list_date="20260301"),
        {"ts_code": "600001.SH", "name": "退市不新增", "list_status": "D", "delist_date": "20200101"},
        {"ts_code": "000001.SH", "name": "不该覆盖指数", "list_status": "L", "market": "主板"},
        {"ts_code": "00700.HK", "name": "腾讯", "list_status": "L"},
    ]
    core = [
        _equity(1, "600000", "SH", "浦发银行(新)"),
        _equity(2, "000002", "SZ", "仅主表"),
        _equity(3, "000001", "SH", "上证指数", instrument_type="index", is_index=1, asset_type="INDEX"),
        _equity(4, "510300", "SH", "沪深300ETF", instrument_type="etf", asset_type="ETF"),
    ]
    plan = plan_a_equity_master(basic, core, statuses_covered=("L",), min_listed_rows=1)
    assert plan["reconcile_applied"] is False
    assert plan["reconcile_blocked"] == "not_complete_snapshot"
    assert plan["stats"]["deleted"] == 0
    assert plan["stats"]["inserted_symbols"] == ["688001.SH"]
    assert plan["stats"]["name_update_symbols"] == ["600000.SH"]
    assert plan["stats"]["core_only_symbols"] == ["000002.SZ"]
    assert plan["stats"]["core_only_demoted"] == 0
    assert plan["stats"]["index_preserved"] == 1
    assert plan["stats"]["etf_preserved"] == 1
    inserted = plan["inserts"][0]
    assert inserted["instrument_type"] == "equity"
    assert inserted["governance_flag"] == "active"
    assert inserted["exchange"] == "SSE"
    assert inserted["list_board"] == "科创板"
    assert "industry" not in inserted
    assert all("industry" not in item["fields"] for item in plan["updates"])
    assert plan["stats"]["skipped_unlisted"] == 1


def test_full_snapshot_demotes_only_above_floor_and_keeps_quarantine():
    basic = [
        _listed("600000", "浦发银行"),
        {"ts_code": "600001.SH", "name": "退市", "list_status": "D"},
        {"ts_code": "600002.SH", "name": "暂停", "list_status": "P"},
    ]
    core = [
        _equity(1, "600000", "SH", "浦发银行"),
        _equity(2, "000002", "SZ", "仅主表"),
        _equity(5, "600519", "SH", "隔离", governance_flag="quarantine"),
        _equity(4, "510300", "SH", "沪深300ETF", instrument_type="etf", asset_type="ETF"),
    ]
    blocked = plan_a_equity_master(basic, core, statuses_covered=("L", "D", "P"), min_listed_rows=4000)
    assert blocked["reconcile_blocked"] == "below_min_rows"
    assert blocked["stats"]["core_only_demoted"] == 0

    plan = plan_a_equity_master(basic, core, statuses_covered=("L", "D", "P"), min_listed_rows=1)
    assert plan["reconcile_applied"] is True
    actions = {row["symbol"]: row["action"] for row in plan["core_only"]}
    assert actions["000002.SZ"] == "demote"
    assert actions["600519.SH"] == "keep"
    assert "510300.SH" not in actions
    demoted = next(item for item in plan["updates"] if item["id"] == 2)
    assert demoted["fields"] == {"governance_flag": "unclassified"}


def test_incremental_crawl_does_not_demote_or_touch_other_markets(tmp_path):
    path = str(tmp_path / "a.db")
    _seed(path)

    def fetcher(status):
        assert status == "L"
        return [
            {
                "ts_code": "600000.SH",
                "name": "浦发银行",
                "enname": "SPD Bank",
                "exchange": "SSE",
                "market": "主板",
                "industry": "银行",
                "list_status": "L",
            },
            {
                "ts_code": "688001.SH",
                "name": "华兴源创",
                "exchange": "SSE",
                "market": "科创板",
                "industry": "半导体",
                "list_date": "20190722",
            },
        ]

    summary = run_a_stock_basic(db_path=path, fetcher=fetcher, min_listed_rows=1)
    assert summary["ok"] is True
    assert summary["deleted"] == 0
    assert summary["reconcile_applied"] is False
    assert summary["master"]["inserted_symbols"] == ["688001.SH"]
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = {row["symbol"]: row for row in conn.execute("SELECT * FROM core_instruments")}
    assert rows["600000.SH"]["name"] == "浦发银行"
    assert rows["600000.SH"]["name_en"] == "SPD Bank"
    assert rows["600000.SH"]["industry_l1"] is None
    assert rows["000002.SZ"]["governance_flag"] == "active"
    assert rows["000001.SH"]["name"] == "上证指数"
    assert rows["000001.SH"]["instrument_type"] == "index"
    assert rows["510300.SH"]["instrument_type"] == "etf"
    assert rows["00700.HK"]["name"] == "腾讯"
    assert rows["688001.SH"]["exchange"] == "SSE"
    assert rows["688001.SH"]["list_board"] == "科创板"
    assert rows["688001.SH"]["instrument_type"] == "equity"
    mirror = conn.execute("SELECT industry FROM a_stock_basic WHERE ts_code='600000.SH'").fetchone()
    assert mirror["industry"] == "银行"
    assert conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0] == 7
    conn.close()


def test_backfill_demotes_when_complete_and_empty_upstream_is_a_noop(tmp_path):
    path = str(tmp_path / "full.db")
    _seed(path)

    def fetcher(status):
        if status == "L":
            return [{"ts_code": "600000.SH", "name": "浦发银行", "list_status": "L", "exchange": "SSE"}]
        if status == "D":
            return [{"ts_code": "600001.SH", "name": "退市", "list_status": "D"}]
        return [{"ts_code": "600002.SH", "name": "暂停", "list_status": "P"}]

    summary = run_a_stock_basic(full=True, db_path=path, fetcher=fetcher, min_listed_rows=1, status_sleep_s=0)
    assert summary["reconcile_applied"] is True
    assert summary["statuses_covered"] == ["L", "D", "P"]
    assert summary["deleted"] == 0
    conn = sqlite3.connect(path)
    flag = conn.execute(
        "SELECT governance_flag FROM core_instruments WHERE symbol='000002.SZ'"
    ).fetchone()[0]
    quarantine = conn.execute(
        "SELECT governance_flag FROM core_instruments WHERE symbol='600519.SH'"
    ).fetchone()[0]
    missing = conn.execute(
        "SELECT COUNT(*) FROM core_instruments WHERE symbol='600001.SH'"
    ).fetchone()[0]
    assert flag == "unclassified"
    assert quarantine == "quarantine"
    assert missing == 0
    conn.close()

    empty = run_a_stock_basic(db_path=path, fetcher=lambda status: [], min_listed_rows=1)
    assert empty["ok"] is False
    assert empty["reconcile_blocked"] == "empty_upstream"
    assert empty["deleted"] == 0


def test_schedule_is_builtin_incremental_and_phase2a_stays_disabled_in_seed():
    command = SOURCE_COMMANDS["a_stock_basic"]
    assert command[-1] == "crawl/crawl_a_stock_basic.py"
    assert "--backfill" not in command
    task = BUILTIN_CRON_TASKS["a_stock_basic"]
    assert task["enabled"] == 1
    assert task["cron_expr"] == "10 16 * * 0-4"
    item = next(row for row in SYNC_DEFINITIONS if row.key == "event_a_stock_basic")
    assert validate_definition(item) == []
    assert item.version == 1
    assert item.cron_expr == "10 16 * * 0-4"
    assert item.params["apply_master"] == "listed_snapshot_no_demote"
    assert item.params["live_writer"] == "cron_tasks.a_stock_basic"
    assert item.params["write_targets"]["mirror"] == ["a_stock_basic"]
    assert item.params["write_targets"]["canonical"] == ["core_instruments"]
    assert "DELETE FROM" not in inspect.getsource(plan_a_equity_master).upper()
    assert "DELETE FROM" not in inspect.getsource(apply_a_equity_master_plan).upper()


def test_apply_only_empty_mirror_keeps_rows(tmp_path):
    from crawl.crawl_a_stock_basic import main

    path = str(tmp_path / "empty.db")
    raw = sqlite3.connect(path)
    raw.executescript(CORE_DDL)
    raw.execute(
        "INSERT INTO core_instruments (id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (1,'600000.SH','600000','SH','保持','equity','active',0)"
    )
    raw.commit()
    raw.close()
    assert main(["--apply-only", "--db-path", path, "--min-listed", "1"]) == 1
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT name, governance_flag FROM core_instruments").fetchone() == ("保持", "active")
    conn.close()
