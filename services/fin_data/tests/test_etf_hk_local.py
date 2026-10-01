"""ETF/HK local mirror and crawler persistence tests."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ETF_BASIC_DDL = """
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
"""

ETF_DAILY_DDL = """
CREATE TABLE etf_daily (
    ts_code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    pre_close REAL,
    change REAL,
    pct_chg REAL,
    vol REAL,
    amount REAL,
    cached_at TEXT,
    PRIMARY KEY (ts_code, trade_date)
);
"""

HK_BASIC_DDL = """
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


@pytest.fixture
def local_db(tmp_path):
    path = tmp_path / "local.db"
    conn = sqlite3.connect(path)
    conn.executescript(ETF_BASIC_DDL + ETF_DAILY_DDL + HK_BASIC_DDL)
    conn.commit()
    conn.close()
    return str(path)


def _mount(monkeypatch, module, db_path: str) -> TestClient:
    from core import db as db_module

    monkeypatch.setattr(
        module,
        "get_connection",
        lambda: db_module.get_connection(db_path),
        raising=False,
    )
    app = FastAPI()
    app.include_router(module.router)
    return TestClient(app)


def _insert(db_path: str, sql: str, params: tuple) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def test_etf_daily_local_hit_does_not_call_upstream(local_db, monkeypatch):
    _insert(
        local_db,
        "INSERT INTO etf_daily (ts_code, trade_date, close) VALUES (?, ?, ?)",
        ("510300.SH", "20260831", 4.21),
    )
    import routes.tushare_etf_routes as module

    monkeypatch.setattr(
        module, "_wrap", lambda *_a, **_k: pytest.fail("upstream called")
    )
    client = _mount(monkeypatch, module, local_db)
    response = client.get(
        "/api/v1/tushare/etf/daily",
        params={"ts_code": "510300.SH", "trade_date": "20260831"},
    )

    assert response.status_code == 200
    assert response.json()["source"] == "local"
    assert response.json()["items"][0]["close"] == 4.21


def test_etf_daily_local_miss_falls_back_upstream(local_db, monkeypatch):
    import routes.tushare_etf_routes as module

    captured = []

    def fake_wrap(api_name, **kwargs):
        kwargs = {
            key: value
            for key, value in kwargs.items()
            if value is not None and value != ""
        }
        captured.append((api_name, kwargs))
        return [{"ts_code": "510300.SH", "trade_date": "20260831", "close": 4.2}]

    monkeypatch.setattr(module, "_wrap", fake_wrap)
    client = _mount(monkeypatch, module, local_db)
    response = client.get(
        "/api/v1/tushare/etf/daily",
        params={"ts_code": "510300.SH", "trade_date": "20260831"},
    )

    assert response.status_code == 200
    assert "source" not in response.json()
    assert captured == [
        ("fund_daily", {"ts_code": "510300.SH", "trade_date": "20260831"})
    ]


def test_etf_basic_local_hit_does_not_call_upstream(local_db, monkeypatch):
    _insert(
        local_db,
        "INSERT INTO etf_basic (ts_code, name, status) VALUES (?, ?, ?)",
        ("510300.SH", "沪深300ETF", "L"),
    )
    import routes.tushare_etf_routes as module

    monkeypatch.setattr(
        module, "_wrap", lambda *_a, **_k: pytest.fail("upstream called")
    )
    module._etf_basic_cached.cache_clear()
    client = _mount(monkeypatch, module, local_db)
    response = client.get(
        "/api/v1/tushare/etf/basic",
        params={"ts_code": "510300.SH"},
    )

    assert response.status_code == 200
    assert response.json()["source"] == "local"
    assert response.json()["items"][0]["name"] == "沪深300ETF"


def test_etf_basic_local_miss_falls_back_upstream(local_db, monkeypatch):
    import routes.tushare_etf_routes as module

    captured = []

    def fake_wrap(api_name, **kwargs):
        kwargs = {
            key: value
            for key, value in kwargs.items()
            if value is not None and value != ""
        }
        captured.append((api_name, kwargs))
        return [{"ts_code": "510300.SH", "name": "沪深300ETF"}]

    monkeypatch.setattr(module, "_wrap", fake_wrap)
    module._etf_basic_cached.cache_clear()
    client = _mount(monkeypatch, module, local_db)
    response = client.get(
        "/api/v1/tushare/etf/basic",
        params={"ts_code": "510300.SH"},
    )

    assert response.status_code == 200
    assert "source" not in response.json()
    assert captured == [("etf_basic", {"ts_code": "510300.SH", "list_status": "L"})]


def test_hk_basic_local_hit_does_not_call_upstream(local_db, monkeypatch):
    _insert(
        local_db,
        "INSERT INTO hk_basic (ts_code, name, list_status) VALUES (?, ?, ?)",
        ("00700.HK", "腾讯控股", "L"),
    )
    import routes.tushare_hk_routes as module

    monkeypatch.setattr(
        module, "_wrap", lambda *_a, **_k: pytest.fail("upstream called")
    )
    client = _mount(monkeypatch, module, local_db)
    response = client.get(
        "/api/v1/tushare/hk/basic",
        params={"ts_code": "00700.HK"},
    )

    assert response.status_code == 200
    assert response.json()["source"] == "local"
    assert response.json()["items"][0]["name"] == "腾讯控股"


def _insert_hk(db_path: str, ts_code: str, name: str, list_status: str) -> None:
    _insert(
        db_path,
        "INSERT INTO hk_basic (ts_code, name, list_status, list_board) "
        "VALUES (?, ?, ?, ?)",
        (ts_code, name, list_status, "主板"),
    )


def _hk_client(local_db, monkeypatch, wrap):
    import routes.tushare_hk_routes as module

    monkeypatch.setattr(module, "_wrap", wrap)
    return _mount(monkeypatch, module, local_db)


@pytest.mark.parametrize("list_status", [None, "", "   "])
def test_hk_basic_omitted_list_status_returns_only_listed(
    local_db, monkeypatch, list_status
):
    _insert_hk(local_db, "00700.HK", "腾讯控股", "L")
    _insert_hk(local_db, "00001.HK", "长和", "D")
    _insert_hk(local_db, "00002.HK", "中电控股", "P")

    client = _hk_client(
        local_db, monkeypatch, lambda *_a, **_k: pytest.fail("upstream called")
    )
    params = {} if list_status is None else {"list_status": list_status}
    response = client.get("/api/v1/tushare/hk/basic", params=params)

    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "local"
    assert [item["ts_code"] for item in body["items"]] == ["00700.HK"]
    assert {item["list_status"] for item in body["items"]} == {"L"}


def test_hk_basic_explicit_delisted_returns_only_delisted(local_db, monkeypatch):
    _insert_hk(local_db, "00700.HK", "腾讯控股", "L")
    _insert_hk(local_db, "00001.HK", "长和", "D")
    _insert_hk(local_db, "00005.HK", "汇丰控股", "D")
    _insert_hk(local_db, "00002.HK", "中电控股", "P")

    client = _hk_client(
        local_db, monkeypatch, lambda *_a, **_k: pytest.fail("upstream called")
    )
    response = client.get(
        "/api/v1/tushare/hk/basic",
        params={"list_status": "D"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "local"
    assert [item["ts_code"] for item in body["items"]] == ["00001.HK", "00005.HK"]
    assert {item["list_status"] for item in body["items"]} == {"D"}


@pytest.mark.parametrize("list_status", [None, "", "   "])
def test_hk_basic_empty_status_filter_falls_back_upstream(
    local_db, monkeypatch, list_status
):
    """镜像里只有退市行时，默认 L 过滤为空，必须回退 Tushare，且不把空白状态原样上传。"""
    _insert_hk(local_db, "00001.HK", "长和", "D")
    captured = []

    def fake_wrap(api_name, **kwargs):
        kwargs = {
            key: value
            for key, value in kwargs.items()
            if value is not None and value != ""
        }
        captured.append((api_name, kwargs))
        return [{"ts_code": "00700.HK", "name": "腾讯控股", "list_status": "L"}]

    client = _hk_client(local_db, monkeypatch, fake_wrap)
    params = {} if list_status is None else {"list_status": list_status}
    response = client.get("/api/v1/tushare/hk/basic", params=params)

    assert response.status_code == 200
    body = response.json()
    assert "source" not in body
    assert body["items"][0]["ts_code"] == "00700.HK"
    assert captured == [("hk_basic", {})]


def test_hk_basic_explicit_status_miss_falls_back_upstream(local_db, monkeypatch):
    _insert_hk(local_db, "00700.HK", "腾讯控股", "L")
    captured = []

    def fake_wrap(api_name, **kwargs):
        kwargs = {
            key: value
            for key, value in kwargs.items()
            if value is not None and value != ""
        }
        captured.append((api_name, kwargs))
        return [{"ts_code": "00001.HK", "name": "长和", "list_status": "D"}]

    client = _hk_client(local_db, monkeypatch, fake_wrap)
    response = client.get(
        "/api/v1/tushare/hk/basic",
        params={"list_status": "D"},
    )

    assert response.status_code == 200
    assert "source" not in response.json()
    assert captured == [("hk_basic", {"list_status": "D"})]


def test_hk_basic_local_miss_falls_back_upstream(local_db, monkeypatch):
    import routes.tushare_hk_routes as module

    captured = []

    def fake_wrap(api_name, **kwargs):
        kwargs = {
            key: value
            for key, value in kwargs.items()
            if value is not None and value != ""
        }
        captured.append((api_name, kwargs))
        return [{"ts_code": "00700.HK", "name": "腾讯控股"}]

    monkeypatch.setattr(module, "_wrap", fake_wrap)
    client = _mount(monkeypatch, module, local_db)
    response = client.get(
        "/api/v1/tushare/hk/basic",
        params={"ts_code": "00700.HK"},
    )

    assert response.status_code == 200
    assert "source" not in response.json()
    assert captured == [("hk_basic", {"ts_code": "00700.HK"})]


def test_crawler_upserts_are_idempotent(local_db, monkeypatch):
    import crawl.crawl_etf as etf_crawl
    import crawl.crawl_hk_basic as hk_crawl
    from core import db as db_module

    monkeypatch.setattr(
        etf_crawl,
        "get_connection",
        lambda db_path=None: db_module.get_connection(db_path or local_db),
    )
    monkeypatch.setattr(
        hk_crawl,
        "get_connection",
        lambda db_path=None: db_module.get_connection(db_path or local_db),
    )

    basic = [{"ts_code": "510300.SH", "name": "旧名称", "list_status": "L"}]
    assert etf_crawl.persist_etf_basic(basic, db_path=local_db) == 1
    assert (
        etf_crawl.persist_etf_basic(
            [{"ts_code": "510300.SH", "name": "新名称", "list_status": "L"}],
            db_path=local_db,
        )
        == 1
    )

    daily = [{"ts_code": "510300.SH", "trade_date": "20260831", "close": 4.2}]
    assert etf_crawl.persist_etf_daily(daily, db_path=local_db) == 1
    assert (
        etf_crawl.persist_etf_daily(
            [{"ts_code": "510300.SH", "trade_date": "20260831", "close": 4.3}],
            db_path=local_db,
        )
        == 1
    )

    hk = [{"ts_code": "00700.HK", "name": "腾讯控股", "list_status": "L"}]
    assert hk_crawl.persist_hk_basic(hk, db_path=local_db) == 1
    assert hk_crawl.persist_hk_basic(hk, db_path=local_db) == 1

    conn = sqlite3.connect(local_db)
    assert conn.execute("SELECT COUNT(*) FROM etf_basic").fetchone()[0] == 1
    assert conn.execute("SELECT name FROM etf_basic").fetchone()[0] == "新名称"
    assert conn.execute("SELECT COUNT(*) FROM etf_daily").fetchone()[0] == 1
    assert conn.execute("SELECT close FROM etf_daily").fetchone()[0] == 4.3
    assert conn.execute("SELECT COUNT(*) FROM hk_basic").fetchone()[0] == 1
    conn.close()


def test_local_crawlers_are_registered_in_cron_store():
    from cron import cron_store

    assert "crawl/crawl_etf.py" in cron_store.SOURCE_COMMANDS["etf_daily"]
    assert "crawl/crawl_hk_basic.py" in cron_store.SOURCE_COMMANDS["hk_basic"]
    assert cron_store.BUILTIN_CRON_TASKS["etf_daily"]["cron_expr"] == "35 16 * * 0-4"
    assert cron_store.BUILTIN_CRON_TASKS["hk_basic"]["cron_expr"] == "20 16 * * *"


def test_etf_backfill_and_incremental_date_windows(local_db, monkeypatch):
    import crawl.crawl_etf as etf_crawl
    from core import db as db_module

    monkeypatch.setattr(
        etf_crawl,
        "get_connection",
        lambda db_path=None: db_module.get_connection(db_path or local_db),
    )
    calls = []

    def fake_tushare_call(api_name, **kwargs):
        calls.append((api_name, kwargs))
        if api_name == "etf_basic":
            return [{"ts_code": "510300.SH", "name": "沪深300ETF", "list_status": "L"}]
        return [
            {"ts_code": "510300.SH", "trade_date": kwargs.get("trade_date", kwargs.get("start_date")), "close": 4.2},
            {"ts_code": "510300.SH", "trade_date": "20260831", "close": 4.3},
        ]

    monkeypatch.setattr(etf_crawl, "_tushare_call", fake_tushare_call)
    # 生产限频 0.25s/交易日；单测打桩上游，跳过 sleep 以免回填 ~260 日卡住。
    monkeypatch.setattr(etf_crawl.time, "sleep", lambda *_a, **_k: None)
    backfill = etf_crawl.run_backfill(today="20260901", db_path=local_db, apply_master=False)
    assert backfill["start_date"] == "20250901"
    # fund_daily 必须按 trade_date 逐日（单日全市场），不再传日期范围
    assert calls[0] == ("etf_basic", {})
    assert all(name == "fund_daily" for name, _ in calls[1:])
    assert all("trade_date" in kwargs and "start_date" not in kwargs for _, kwargs in calls[1:])
    assert calls[-1][1]["trade_date"] == "20260901"

    calls.clear()
    incremental = etf_crawl.run_incremental(today="20260901", db_path=local_db, apply_master=False)
    assert incremental["latest_before"] == "20260901"
    # 回填已写入当天：增量从 latest+1 起补，start>end 不再打 fund_daily。
    assert incremental["start_date"] == "20260902"
    assert incremental["daily_fetched"] == 0
    assert calls == [("etf_basic", {})]

    calls.clear()
    catch_up = etf_crawl.run_incremental(today="20260902", db_path=local_db, apply_master=False)
    assert catch_up["latest_before"] == "20260901"
    assert catch_up["start_date"] == "20260902"
    assert calls[0] == ("etf_basic", {})
    assert all(
        name == "fund_daily" and "trade_date" in kwargs for name, kwargs in calls[1:]
    )
    assert calls[-1][1]["trade_date"] == "20260902"
