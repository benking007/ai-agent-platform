# -*- coding: utf-8 -*-
"""港股股票 hk_basic → core_instruments 对账。ETF/指数见 test_hk_product_master.py。不连生产库，不删除行。"""

from __future__ import annotations

import inspect
import sqlite3

from core.hk_product_master import (
    INDEX_SEED_CODES,
    apply_hk_equity_master_plan,
    plan_hk_equity_master,
)
from crawl.crawl_hk_basic import run_hk_basic
from cron.cron_store import BUILTIN_CRON_TASKS, SOURCE_COMMANDS
from jobs.sync_definitions import SYNC_DEFINITIONS, validate_definition

# 2026-10-01 生产对账里的代码。测试用缩小快照覆盖同一类差异。
MIRROR_ONLY = (
    "02041",
    "03228",
    "03231",
    "03757",
    "06727",
    "06731",
    "06802",
    "09607",
    "09856",
    "09976",
)
CORE_ONLY = ("00195", "01143", "08603")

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
  industry_l2 TEXT,
  industry_l3 TEXT,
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
CREATE TABLE hk_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  enname TEXT,
  list_date TEXT,
  delist_date TEXT,
  list_status TEXT,
  list_board TEXT,
  market TEXT,
  cached_at TEXT
);
"""


def _equity(row_id: int, code: str, name: str, **extra) -> dict:
    item = {
        "id": row_id,
        "symbol": f"{code}.HK",
        "code": code,
        "market": "HK",
        "exchange": "HKEX",
        "name": name,
        "name_en": None,
        "list_status": "L",
        "list_date": "2020-01-02",
        "delist_date": None,
        "currency": "HKD",
        "is_index": 0,
        "instrument_type": "equity",
        "governance_flag": "active",
        "asset_type": "EQUITY",
        "list_board": None,
    }
    item.update(extra)
    return item


def _listed(code: str, name: str, **extra) -> dict:
    item = {
        "ts_code": f"{code}.HK",
        "name": name,
        "enname": extra.pop("enname", None),
        "list_status": "L",
        "list_date": "20200102",
    }
    item.update(extra)
    return item


def _core_fixture() -> list[dict]:
    rows = [
        _equity(1, "00700", "腾讯控股(新)", name_en="Tencent Old"),
        _equity(2, "00005", "汇丰控股", name_en="HSBC"),
        _equity(3, "00999", "示例(五百)", name_en=None),
    ]
    for offset, code in enumerate(CORE_ONLY, start=10):
        rows.append(_equity(offset, code, f"仅主表{code}"))
    rows.extend(
        [
            {
                "id": 20,
                "symbol": "HSI.HK",
                "code": "HSI",
                "market": "HK",
                "name": "恒生指数",
                "instrument_type": "index",
                "governance_flag": "active",
                "is_index": 1,
                "asset_type": "INDEX",
                "list_status": "L",
            },
            {
                "id": 21,
                "symbol": "HKTECH.HK",
                "code": "HKTECH",
                "market": "HK",
                "name": "恒生科技",
                "instrument_type": "index",
                "governance_flag": "active",
                "is_index": 1,
                "asset_type": "INDEX",
                "list_status": "L",
            },
            {
                "id": 22,
                "symbol": "HKAH.HK",
                "code": "HKAH",
                "market": "HK",
                "name": "恒生沪深港通AH",
                "instrument_type": "equity",
                "governance_flag": "active",
                "is_index": 0,
                "asset_type": "EQUITY",
                "list_status": "L",
            },
            {
                "id": 30,
                "symbol": "02800.HK",
                "code": "02800",
                "market": "HK",
                "name": "盈富基金",
                "instrument_type": "etf",
                "governance_flag": "active",
                "is_index": 0,
                "asset_type": "ETF",
                "list_status": "L",
            },
            {
                "id": 40,
                "symbol": "600000.SH",
                "code": "600000",
                "market": "SH",
                "name": "浦发银行",
                "instrument_type": "equity",
                "governance_flag": "active",
                "is_index": 0,
            },
            _equity(50, "08666", "隔离股", governance_flag="quarantine"),
        ]
    )
    return rows


def _mirror_fixture() -> list[dict]:
    rows = [
        _listed("00700", "腾讯控股", enname="Tencent"),
        _listed("00005", "汇丰控股", enname="HSBC"),
        _listed("00999", "示例生物"),
        _listed("2041", "未补零"),  # 应归一成 02041，且与显式 02041 去重由计划完成
    ]
    for code in MIRROR_ONLY:
        rows.append(_listed(code, f"上市{code}", list_date="20260301"))
    rows.append(
        {
            "ts_code": "09999.HK",
            "name": "退市不新增",
            "list_status": "D",
            "delist_date": "20240101",
        }
    )
    return rows


def test_plan_inserts_missing_listed_and_updates_name_drift():
    plan = plan_hk_equity_master(_mirror_fixture(), _core_fixture(), statuses_covered=("L",))
    inserted = {row["symbol"] for row in plan["inserts"]}
    assert inserted == {f"{code}.HK" for code in MIRROR_ONLY}
    assert all(row["market"] == "HK" and row["instrument_type"] == "equity" for row in plan["inserts"])
    assert all(row["is_index"] == 0 and row["exchange"] == "HKEX" for row in plan["inserts"])
    assert all("industry_l1" not in row for row in plan["inserts"])
    assert "09999.HK" not in inserted

    updates = {item["id"]: item["fields"] for item in plan["updates"]}
    assert updates[1]["name"] == "腾讯控股"
    assert updates[1]["name_en"] == "Tencent"
    assert "list_status" not in updates[1]
    assert "list_date" not in updates[1]
    assert updates[3]["name"] == "示例生物"
    assert 2 not in updates
    assert plan["stats"]["name_updates"] == 2
    assert plan["stats"]["status_updates"] == 0
    assert plan["stats"]["deleted"] == 0
    assert plan["reconcile_applied"] is False
    assert plan["reconcile_blocked"] == "not_complete_snapshot"
    assert {row["symbol"] for row in plan["core_only"]} >= {f"{code}.HK" for code in CORE_ONLY}
    assert all(row["action"] == "keep" for row in plan["core_only"])
    assert set(INDEX_SEED_CODES) <= {"HSI", "HKTECH", "HKAH"}
    assert plan["stats"]["index_preserved"] == 3
    assert plan["stats"]["etf_preserved"] == 1
    assert "600000.SH" not in plan["stats"]["core_only_symbols"]


def test_blank_mirror_fields_do_not_clear_core():
    plan = plan_hk_equity_master(
        [{"ts_code": "00700.HK", "name": " ", "enname": None, "list_status": "L"}],
        [_equity(1, "00700", "腾讯控股", name_en="Tencent")],
        statuses_covered=("L",),
    )
    assert plan["updates"] == []
    assert plan["inserts"] == []


def test_listed_snapshot_leaves_index_etf_and_core_only_alone():
    plan = plan_hk_equity_master(_mirror_fixture(), _core_fixture(), min_listed_rows=1)
    ids = {item["id"] for item in plan["updates"]}
    assert 20 not in ids and 21 not in ids and 22 not in ids and 30 not in ids
    assert 40 not in ids
    kept = {row["symbol"] for row in plan["core_only"] if row["action"] == "keep"}
    assert {f"{code}.HK" for code in CORE_ONLY} <= kept
    assert "02800.HK" not in plan["stats"]["core_only_symbols"]
    assert "HSI.HK" not in plan["stats"]["core_only_symbols"]


def test_complete_snapshot_updates_delisted_and_demotes_only_stale_equity():
    basic = [
        _listed("00700", "腾讯控股"),
        {"ts_code": "00195.HK", "name": "已退市", "list_status": "D", "delist_date": "20220101"},
        _listed("01143", "仍暂停", list_status="P"),
    ]
    core = [
        _equity(1, "00700", "腾讯控股"),
        _equity(2, "00195", "旧名"),
        _equity(3, "01143", "旧名"),
        _equity(4, "08603", "疑似过期"),
        _equity(5, "08666", "隔离", governance_flag="quarantine"),
        {
            "id": 20,
            "symbol": "HSI.HK",
            "code": "HSI",
            "market": "HK",
            "name": "恒生指数",
            "instrument_type": "index",
            "is_index": 1,
            "governance_flag": "active",
        },
        {
            "id": 30,
            "symbol": "02800.HK",
            "code": "02800",
            "market": "HK",
            "name": "盈富基金",
            "instrument_type": "etf",
            "asset_type": "ETF",
            "is_index": 0,
            "governance_flag": "active",
        },
    ]
    blocked = plan_hk_equity_master(
        basic,
        core,
        statuses_covered=("L", "D", "P"),
        min_listed_rows=100,
    )
    assert blocked["reconcile_applied"] is False
    assert blocked["reconcile_blocked"] == "below_min_rows"
    assert all(row["action"] == "keep" for row in blocked["core_only"])

    plan = plan_hk_equity_master(
        basic,
        core,
        statuses_covered=("L", "D", "P"),
        min_listed_rows=1,
    )
    updates = {item["id"]: item["fields"] for item in plan["updates"]}
    assert updates[2]["list_status"] == "D"
    assert updates[2]["name"] == "已退市"
    assert "governance_flag" not in updates[2]
    assert updates[3]["list_status"] == "P"
    assert updates[4] == {"governance_flag": "unclassified"}
    assert 5 not in updates
    assert 20 not in updates and 30 not in updates
    assert plan["stats"]["deleted"] == 0
    assert plan["reconcile_applied"] is True
    actions = {row["symbol"]: row["action"] for row in plan["core_only"]}
    assert actions["08603.HK"] == "demote"
    assert actions["08666.HK"] == "keep"
    assert "HSI.HK" not in actions and "02800.HK" not in actions


def test_apply_does_not_delete_and_second_pass_is_idle(tmp_path):
    path = str(tmp_path / "hk.db")
    conn = sqlite3.connect(path)
    conn.executescript(CORE_DDL)
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,name_en,list_status,list_date,industry_l1,"
        "instrument_type,governance_flag,is_index,asset_type) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            1,
            "00700.HK",
            "00700",
            "HK",
            "腾讯控股(新)",
            "Tencent Old",
            "L",
            "2020-01-02",
            "不要发明",
            "equity",
            "active",
            0,
            "EQUITY",
        ),
    )
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (20,'HSI.HK','HSI','HK','恒生指数','index','active',1)"
    )
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (40,'600000.SH','600000','SH','浦发银行','equity','active',0)"
    )
    conn.execute(
        "INSERT INTO hk_basic (ts_code,name,enname,list_status,list_date) "
        "VALUES ('00700.HK','腾讯控股','Tencent','L','20200102')"
    )
    conn.execute(
        "INSERT INTO hk_basic (ts_code,name,list_status,list_date) "
        "VALUES ('02041.HK','缺失上市','L','20260301')"
    )
    conn.commit()
    conn.close()

    summary = run_hk_basic(db_path=path, apply_only=True, min_listed_rows=1)
    assert summary["ok"] is True
    assert summary["deleted"] == 0
    assert summary["master"]["deleted"] == 0
    assert summary["master"]["inserted"] == 1
    assert summary["reconcile_applied"] is False

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = {row["symbol"]: dict(row) for row in conn.execute("SELECT * FROM core_instruments")}
    count = conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0]
    conn.close()
    assert count == 4
    assert rows["00700.HK"]["name"] == "腾讯控股"
    assert rows["00700.HK"]["name_en"] == "Tencent"
    assert rows["00700.HK"]["industry_l1"] == "不要发明"
    assert rows["02041.HK"]["list_status"] == "L"
    assert rows["02041.HK"]["instrument_type"] == "equity"
    assert rows["02041.HK"]["governance_flag"] == "active"
    assert rows["HSI.HK"]["name"] == "恒生指数"
    assert rows["600000.SH"]["name"] == "浦发银行"

    again = run_hk_basic(db_path=path, apply_only=True, min_listed_rows=1)
    assert again["master"]["inserted"] == 0
    assert again["master"]["name_updates"] == 0
    assert again["master"]["updated"] == 0
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0] == 4
    conn.close()


def test_apply_guard_rejects_index_update_and_industry_column(tmp_path):
    from core.db import get_connection

    path = str(tmp_path / "guard.db")
    raw = sqlite3.connect(path)
    raw.executescript(CORE_DDL)
    raw.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (20,'HSI.HK','HSI','HK','恒生指数','index','active',1)"
    )
    raw.commit()
    raw.close()
    conn = get_connection(path)
    try:
        cur = conn.cursor()
        stats = apply_hk_equity_master_plan(
            cur,
            conn,
            {
                "updates": [{"id": 20, "fields": {"name": "被改掉"}}],
                "inserts": [],
                "stats": {"deleted": 99},
            },
        )
        assert stats["deleted"] == 0
        cur.execute("SELECT name FROM core_instruments WHERE id=20")
        assert cur.fetchone()["name"] == "恒生指数"
        try:
            apply_hk_equity_master_plan(
                cur,
                conn,
                {"updates": [{"id": 20, "fields": {"industry_l1": "伪造"}}], "inserts": []},
            )
        except ValueError as exc:
            assert "industry_l1" in str(exc)
        else:
            raise AssertionError("industry column should be rejected")
    finally:
        conn.close()


def test_incremental_apply_does_not_demote_and_backfill_can(tmp_path):
    path = str(tmp_path / "crawl.db")
    raw = sqlite3.connect(path)
    raw.executescript(CORE_DDL)
    raw.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,list_status,instrument_type,governance_flag,is_index) "
        "VALUES (4,'08603.HK','08603','HK','疑似过期','L','equity','active',0)"
    )
    raw.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (20,'HSI.HK','HSI','HK','恒生指数','index','active',1)"
    )
    raw.commit()
    raw.close()

    calls: list[str] = []

    def listed_only(status: str):
        calls.append(status)
        return [{"ts_code": "02041.HK", "name": "新上市", "list_date": "20260301"}]

    summary = run_hk_basic(
        db_path=path,
        fetcher=listed_only,
        status_sleep_s=0,
        min_listed_rows=1,
    )
    assert calls == ["L"]
    assert summary["deleted"] == 0
    assert summary["reconcile_applied"] is False
    assert summary["master"]["inserted_symbols"] == ["02041.HK"]
    assert summary["master"]["core_only_symbols"] == ["08603.HK"]
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    stale = conn.execute("SELECT governance_flag, name FROM core_instruments WHERE code='08603'").fetchone()
    index = conn.execute("SELECT name FROM core_instruments WHERE code='HSI'").fetchone()
    assert stale["governance_flag"] == "active"
    assert index["name"] == "恒生指数"
    conn.close()

    calls.clear()

    def complete(status: str):
        calls.append(status)
        if status == "L":
            return [{"ts_code": "02041.HK", "name": "新上市", "list_status": "L"}]
        if status == "D":
            return [{"ts_code": "00195.HK", "name": "退市", "list_status": "D"}]
        return []

    summary = run_hk_basic(
        full=True,
        db_path=path,
        fetcher=complete,
        status_sleep_s=0,
        min_listed_rows=1,
    )
    assert calls == ["L", "D", "P"]
    assert summary["reconcile_applied"] is True
    assert summary["deleted"] == 0
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    stale = conn.execute(
        "SELECT governance_flag FROM core_instruments WHERE code='08603'"
    ).fetchone()
    index = conn.execute("SELECT name, instrument_type FROM core_instruments WHERE code='HSI'").fetchone()
    count = conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0]
    assert stale["governance_flag"] == "unclassified"
    assert index["name"] == "恒生指数"
    assert index["instrument_type"] == "index"
    assert count == 3  # 原 2 行 + 02041；00195 只在 D 里且主表没有，不插入
    conn.close()

    untouched = run_hk_basic(
        db_path=path,
        apply_master=False,
        fetcher=lambda status: [{"ts_code": "09999.HK", "name": "只写镜像", "list_status": "L"}],
        min_listed_rows=1,
    )
    assert untouched["master"]["deleted"] == 0
    assert "inserted" not in untouched["master"]
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0] == 3
    assert conn.execute("SELECT name FROM hk_basic WHERE ts_code='09999.HK'").fetchone()[0] == "只写镜像"
    conn.close()


def test_apply_only_empty_mirror_exits_nonzero_and_keeps_rows(tmp_path):
    from crawl.crawl_hk_basic import main

    path = str(tmp_path / "empty-mirror.db")
    raw = sqlite3.connect(path)
    raw.executescript(CORE_DDL)
    raw.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (4,'08603.HK','08603','HK','保持','equity','active',0)"
    )
    raw.commit()
    raw.close()
    code = main(["--apply-only", "--db-path", path, "--min-listed", "1"])
    assert code == 1
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT name, governance_flag FROM core_instruments").fetchone() == (
        "保持",
        "active",
    )
    conn.close()


def test_empty_upstream_does_not_touch_core(tmp_path):
    path = str(tmp_path / "empty.db")
    raw = sqlite3.connect(path)
    raw.executescript(CORE_DDL)
    raw.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,instrument_type,governance_flag,is_index) "
        "VALUES (4,'08603.HK','08603','HK','疑似过期','equity','active',0)"
    )
    raw.commit()
    raw.close()
    summary = run_hk_basic(
        db_path=path,
        fetcher=lambda status: [],
        min_listed_rows=1,
    )
    assert summary["ok"] is False
    assert summary["deleted"] == 0
    assert summary["reconcile_blocked"] == "empty_upstream"
    conn = sqlite3.connect(path)
    row = conn.execute("SELECT name, governance_flag FROM core_instruments").fetchone()
    assert row == ("疑似过期", "active")
    conn.close()


def test_schedule_is_not_enabled_by_this_change():
    command = SOURCE_COMMANDS["hk_basic"]
    assert command[-1] == "crawl/crawl_hk_basic.py"
    assert "--backfill" not in command
    assert "--apply-master" not in command
    assert BUILTIN_CRON_TASKS["hk_basic"]["enabled"] == 0
    assert BUILTIN_CRON_TASKS["hk_basic"]["cron_expr"] == "20 16 * * *"
    assert "hk_product_master" not in BUILTIN_CRON_TASKS
    assert "us_basic" not in BUILTIN_CRON_TASKS
    item = next(row for row in SYNC_DEFINITIONS if row.key == "event_hk_basic")
    assert validate_definition(item) == []
    assert item.version == 1
    assert item.cron_expr == "20 16 * * *"
    assert item.params["apply_master"] == "listed_snapshot_no_demote"
    assert item.params["write_targets"]["mirror"] == ["hk_basic"]
    assert item.params["write_targets"]["canonical"] == ["core_instruments"]
    assert "DELETE FROM" not in inspect.getsource(apply_hk_equity_master_plan).upper()
    assert "DELETE FROM" not in inspect.getsource(plan_hk_equity_master).upper()


def test_fill_script_hk_path_updates_name_without_demotion(tmp_path):
    from core.db import get_connection
    from scripts.fill_hk_us_basic import _apply_hk_master

    path = str(tmp_path / "fill.db")
    raw = sqlite3.connect(path)
    raw.executescript(CORE_DDL)
    raw.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,name,list_status,instrument_type,governance_flag,is_index) "
        "VALUES (1,'00700.HK','00700','HK','腾讯控股(新)','L','equity','active',0),"
        " (4,'08603.HK','08603','HK','仅主表','L','equity','active',0)"
    )
    raw.commit()
    raw.close()
    conn = get_connection(path)
    try:
        cur = conn.cursor()
        stats = _apply_hk_master(
            cur,
            conn,
            [{"ts_code": "00700.HK", "name": "腾讯控股", "list_status": "L"}],
            False,
        )
    finally:
        conn.close()
    assert stats["deleted"] == 0
    assert stats["reconcile_applied"] is False
    assert stats["name_updates"] == 1
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = {row["code"]: row["name"] for row in conn.execute("SELECT code, name, governance_flag FROM core_instruments")}
    flags = {
        row["code"]: row["governance_flag"]
        for row in conn.execute("SELECT code, governance_flag FROM core_instruments")
    }
    conn.close()
    assert rows["00700"] == "腾讯控股"
    assert rows["08603"] == "仅主表"
    assert flags["08603"] == "active"
