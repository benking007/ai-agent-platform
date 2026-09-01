"""本地化南向资金、大宗交易、利率路由与写入幂等测试。"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client(router):
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_hsgt_daily_local_hit_skips_upstream(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_hk_routes as routes

    local = [{"trade_date": "20260430", "buy_amount": 250.0, "net_amount": 50.0}]
    monkeypatch.setattr(routes, "_query_hsgt_local", lambda *args, **kwargs: local)
    monkeypatch.setattr(
        tcp,
        "call",
        lambda *_args, **_kwargs: pytest.fail("local 命中时不应调用 Tushare"),
    )

    response = _client(routes.router).get(
        "/api/v1/tushare/hk/ggt/daily", params={"trade_date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": local, "source": "local"}


def test_hsgt_top10_local_hit_skips_upstream(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_hk_routes as routes

    local = [{"ts_code": "00700.HK", "trade_date": "20260430", "rank": 1}]
    monkeypatch.setattr(routes, "_query_hsgt_local", lambda *args, **kwargs: local)
    monkeypatch.setattr(
        tcp,
        "call",
        lambda *_args, **_kwargs: pytest.fail("local 命中时不应调用 Tushare"),
    )

    response = _client(routes.router).get(
        "/api/v1/tushare/hk/ggt/top10", params={"ts_code": "00700.HK"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": local, "source": "local"}


def test_hsgt_top10_local_miss_falls_back_and_persists(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_hk_routes as routes

    captured = []
    upstream = [{"ts_code": "00700.HK", "trade_date": "20260430", "amount": 500.0}]
    monkeypatch.setattr(routes, "_query_hsgt_local", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        routes,
        "_persist_hsgt_local",
        lambda record_type, rows: captured.append((record_type, rows)),
    )
    monkeypatch.setattr(tcp, "call", lambda *_args, **_kwargs: upstream)

    response = _client(routes.router).get(
        "/api/v1/tushare/hk/ggt/top10", params={"trade_date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": upstream}
    assert captured == [("top10", upstream)]


def test_hsgt_daily_local_miss_falls_back_and_persists(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_hk_routes as routes

    captured = []
    upstream = [{"trade_date": "20260430", "net_amount": 50.0}]
    monkeypatch.setattr(routes, "_query_hsgt_local", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        routes,
        "_persist_hsgt_local",
        lambda record_type, rows: captured.append((record_type, rows)),
    )
    monkeypatch.setattr(tcp, "call", lambda *_args, **_kwargs: upstream)

    response = _client(routes.router).get(
        "/api/v1/tushare/hk/ggt/daily", params={"trade_date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": upstream}
    assert captured == [("daily", upstream)]


def test_block_trade_local_hit_skips_upstream(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_flow_routes as routes

    local = [{"ts_code": "600519.SH", "trade_date": "20260430", "price": 1380.0}]
    monkeypatch.setattr(routes, "_query_block_trade_local", lambda **kwargs: local)
    monkeypatch.setattr(
        tcp,
        "call",
        lambda *_args, **_kwargs: pytest.fail("local 命中时不应调用 Tushare"),
    )

    response = _client(routes.router).get(
        "/api/v1/tushare/flow/block-trade", params={"trade_date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": local, "source": "local"}


def test_block_trade_local_miss_falls_back_and_persists(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_flow_routes as routes

    captured = []
    upstream = [{"ts_code": "600519.SH", "trade_date": "20260430", "amount": 69.0}]
    monkeypatch.setattr(routes, "_query_block_trade_local", lambda **kwargs: [])
    monkeypatch.setattr(
        routes,
        "_persist_block_trade_local",
        lambda rows: captured.append(rows),
    )
    monkeypatch.setattr(tcp, "call", lambda *_args, **_kwargs: upstream)

    response = _client(routes.router).get(
        "/api/v1/tushare/flow/block-trade", params={"trade_date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": upstream}
    assert captured == [upstream]


def test_shibor_local_hit_skips_upstream(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_rate_routes as routes

    local = [{"date": "20260430", "on": 1.85, "1w": 1.92}]
    monkeypatch.setattr(routes, "_query_rate_local", lambda *args, **kwargs: local)
    monkeypatch.setattr(
        tcp,
        "call",
        lambda *_args, **_kwargs: pytest.fail("local 命中时不应调用 Tushare"),
    )

    response = _client(routes.router).get(
        "/api/v1/tushare/rate/shibor", params={"date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": local, "source": "local"}


def test_shibor_local_miss_falls_back_and_persists(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_rate_routes as routes

    captured = []
    upstream = [{"date": "20260430", "on": 1.85, "1y": 2.45}]
    monkeypatch.setattr(routes, "_query_rate_local", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        routes,
        "_persist_rate_local",
        lambda rate_type, rows: captured.append((rate_type, rows)),
    )
    monkeypatch.setattr(tcp, "call", lambda *_args, **_kwargs: upstream)

    response = _client(routes.router).get(
        "/api/v1/tushare/rate/shibor", params={"date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": upstream}
    assert captured == [("shibor", upstream)]


def test_lpr_local_hit_skips_upstream(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_rate_routes as routes

    local = [{"date": "20260420", "1y": 3.1, "5y": 3.6}]
    monkeypatch.setattr(routes, "_query_rate_local", lambda *args, **kwargs: local)
    monkeypatch.setattr(
        tcp,
        "call",
        lambda *_args, **_kwargs: pytest.fail("local 命中时不应调用 Tushare"),
    )

    response = _client(routes.router).get(
        "/api/v1/tushare/rate/lpr", params={"date": "20260420"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": local, "source": "local"}


def test_lpr_local_miss_falls_back_and_persists(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_rate_routes as routes

    captured = []
    upstream = [{"date": "20260420", "1y": 3.1, "5y": 3.6}]
    monkeypatch.setattr(routes, "_query_rate_local", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        routes,
        "_persist_rate_local",
        lambda rate_type, rows: captured.append((rate_type, rows)),
    )
    monkeypatch.setattr(tcp, "call", lambda *_args, **_kwargs: upstream)

    response = _client(routes.router).get(
        "/api/v1/tushare/rate/lpr", params={"date": "20260420"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": upstream}
    assert captured == [("lpr", upstream)]


def test_yc_cb_local_hit_skips_upstream(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_rate_routes as routes

    local = [{
        "ts_code": "1001.CB",
        "trade_date": "20260430",
        "curve_term": 10.0,
        "yield": 2.65,
    }]
    monkeypatch.setattr(routes, "_query_rate_local", lambda *args, **kwargs: local)
    monkeypatch.setattr(
        tcp,
        "call",
        lambda *_args, **_kwargs: pytest.fail("local 命中时不应调用 Tushare"),
    )

    response = _client(routes.router).get(
        "/api/v1/tushare/rate/yc-cb", params={"trade_date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": local, "source": "local"}


def test_yc_cb_local_miss_falls_back_and_persists(monkeypatch):
    import clients.tushare_client_pool as tcp
    from routes import tushare_rate_routes as routes

    captured = []
    upstream = [{
        "ts_code": "1001.CB",
        "trade_date": "20260430",
        "curve_term": 10.0,
        "yield": 2.65,
    }]
    monkeypatch.setattr(routes, "_query_rate_local", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        routes,
        "_persist_rate_local",
        lambda rate_type, rows: captured.append((rate_type, rows)),
    )
    monkeypatch.setattr(tcp, "call", lambda *_args, **_kwargs: upstream)

    response = _client(routes.router).get(
        "/api/v1/tushare/rate/yc-cb", params={"trade_date": "20260430"}
    )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "items": upstream}
    assert captured == [("yc_cb", upstream)]


def _create_storage_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE flow_hsgt_flow (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market TEXT NOT NULL DEFAULT 'HK',
            trade_date TEXT NOT NULL,
            direction TEXT NOT NULL DEFAULT 'south',
            net_buy REAL,
            buy REAL,
            sell REAL,
            record_type TEXT NOT NULL,
            type TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT,
            close REAL,
            close_pct REAL,
            amount REAL,
            net_amount REAL,
            buy_amount REAL,
            sell_amount REAL,
            volume REAL,
            net_volume REAL,
            buy_volume REAL,
            sell_volume REAL,
            market_type TEXT NOT NULL DEFAULT '',
            rank INTEGER,
            sh_amount REAL,
            sh_net_amount REAL,
            sh_buy REAL,
            sh_sell REAL,
            sz_amount REAL,
            sz_net_amount REAL,
            sz_buy REAL,
            sz_sell REAL,
            raw_json TEXT,
            source TEXT,
            collected_at TEXT,
            UNIQUE(record_type, trade_date, type, code, market_type)
        );
        CREATE TABLE flow_block_trade (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id INTEGER,
            trade_date TEXT NOT NULL,
            ts_code TEXT NOT NULL,
            seq INTEGER NOT NULL DEFAULT 0,
            name TEXT,
            price REAL,
            vol REAL,
            amount REAL,
            buy_rate REAL,
            sell_rate REAL,
            buyer TEXT,
            seller TEXT,
            pre_close REAL,
            pct_change REAL,
            premium REAL,
            raw_json TEXT,
            source TEXT,
            collected_at TEXT,
            UNIQUE(ts_code, trade_date, seq)
        );
        CREATE TABLE rate_shibor (
            date TEXT NOT NULL,
            rate_type TEXT NOT NULL,
            `on` REAL,
            "1w" REAL,
            "2w" REAL,
            "1m" REAL,
            "3m" REAL,
            "6m" REAL,
            "9m" REAL,
            "1y" REAL,
            raw_json TEXT,
            source TEXT,
            collected_at TEXT,
            PRIMARY KEY(date, rate_type)
        );
        CREATE TABLE rate_lpr (
            date TEXT PRIMARY KEY,
            "1y" REAL,
            "5y" REAL,
            raw_json TEXT,
            source TEXT,
            collected_at TEXT
        );
        CREATE TABLE rate_yc (
            date TEXT PRIMARY KEY,
            ts_code TEXT NOT NULL,
            curve_type TEXT NOT NULL,
            m1 REAL,
            m3 REAL,
            m6 REAL,
            y1 REAL,
            y2 REAL,
            y3 REAL,
            y5 REAL,
            y7 REAL,
            y10 REAL,
            y20 REAL,
            y30 REAL,
            raw_json TEXT,
            source TEXT,
            collected_at TEXT
        );
        """
    )


def test_block_trade_seq_assignment_avoids_explicit_collisions():
    from crawl import crawl_block_trade

    conn = sqlite3.connect(":memory:")
    _create_storage_schema(conn)
    try:
        items = [
            {"ts_code": "600519.SH", "trade_date": "20260430", "seq": 1},
            {"ts_code": "600519.SH", "trade_date": "20260430", "price": 1380.0},
        ]
        assert crawl_block_trade.persist_block_trade_items(items, conn=conn) == 2
        seqs = [row[0] for row in conn.execute(
            "SELECT seq FROM flow_block_trade ORDER BY seq"
        ).fetchall()]
        assert seqs == [1, 2]
    finally:
        conn.close()


def test_crawl_upserts_are_idempotent():
    from crawl import crawl_block_trade, crawl_hsgt, crawl_rate

    conn = sqlite3.connect(":memory:")
    _create_storage_schema(conn)
    try:
        daily = [{"trade_date": "20260430", "buy_amount": 250.0, "net_amount": 50.0}]
        top10 = [{
            "ts_code": "00700.HK",
            "trade_date": "20260430",
            "name": "腾讯控股",
            "rank": 1,
            "amount": 500.0,
            "net_amount": 150.0,
            "market_type": "2",
        }]
        block = [{
            "ts_code": "600519.SH",
            "trade_date": "20260430",
            "price": 1380.0,
            "vol": 50000.0,
            "amount": 69.0,
            "buyer": "机构专用",
            "seller": "中信证券",
        }]
        shibor = [{"date": "20260430", "on": 1.85, "1y": 2.45}]
        lpr = [{"date": "20260420", "1y": 3.10, "5y": 3.60}]
        yc = [{
            "ts_code": "1001.CB",
            "trade_date": "20260430",
            "curve_type": "0",
            "curve_term": 10.0,
            "yield": 2.65,
        }]

        assert crawl_hsgt.persist_hsgt_items("daily", daily, conn=conn) == 1
        assert crawl_hsgt.persist_hsgt_items("top10", top10, conn=conn) == 1
        assert crawl_block_trade.persist_block_trade_items(block, conn=conn) == 1
        assert crawl_rate.persist_rate_items("shibor", shibor, conn=conn) == 1
        assert crawl_rate.persist_rate_items("lpr", lpr, conn=conn) == 1
        assert crawl_rate.persist_rate_items("yc_cb", yc, conn=conn) == 1

        assert crawl_hsgt.persist_hsgt_items("daily", daily, conn=conn) == 1
        assert crawl_hsgt.persist_hsgt_items("top10", top10, conn=conn) == 1
        assert crawl_block_trade.persist_block_trade_items(block, conn=conn) == 1
        assert crawl_rate.persist_rate_items("shibor", shibor, conn=conn) == 1
        assert crawl_rate.persist_rate_items("lpr", lpr, conn=conn) == 1
        assert crawl_rate.persist_rate_items("yc_cb", yc, conn=conn) == 1

        assert conn.execute("SELECT COUNT(*) FROM flow_hsgt_flow").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM flow_block_trade").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM rate_shibor").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM rate_lpr").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM rate_yc").fetchone()[0] == 1
    finally:
        conn.close()


def test_local_query_helpers_round_trip(monkeypatch):
    from crawl import crawl_block_trade, crawl_hsgt, crawl_rate

    class KeepOpen:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def close(self):
            pass

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _create_storage_schema(conn)
    try:
        crawl_hsgt.persist_hsgt_items(
            "top10",
            [{
                "ts_code": "00700.HK",
                "trade_date": "20260430",
                "name": "腾讯控股",
                "rank": 1,
                "amount": 500.0,
                "net_amount": 150.0,
                "market_type": "2",
            }],
            conn=conn,
        )
        crawl_hsgt.persist_hsgt_items(
            "daily",
            [{
                "trade_date": "20260430",
                "buy_amount": 250.0,
                "sell_amount": 200.0,
            }],
            conn=conn,
        )
        crawl_block_trade.persist_block_trade_items(
            [{"ts_code": "600519.SH", "trade_date": "20260430", "price": 1380.0}],
            conn=conn,
        )
        crawl_rate.persist_rate_items(
            "shibor", [{"date": "20260430", "on": 1.85}], conn=conn
        )
        crawl_rate.persist_rate_items(
            "yc_cb",
            [{
                "ts_code": "1001.CB",
                "trade_date": "20260430",
                "curve_type": "0",
                "curve_term": 10.0,
                "yield": 2.65,
            }],
            conn=conn,
        )

        monkeypatch.setattr(crawl_hsgt, "get_connection", lambda: KeepOpen(conn))
        monkeypatch.setattr(crawl_block_trade, "get_connection", lambda: KeepOpen(conn))
        monkeypatch.setattr(crawl_rate, "get_connection", lambda: KeepOpen(conn))

        hsgt = crawl_hsgt.query_hsgt_local("top10", trade_date="20260430")
        hsgt_daily = crawl_hsgt.query_hsgt_local("daily", trade_date="20260430")
        block = crawl_block_trade.query_block_trade_local(trade_date="20260430")
        shibor = crawl_rate.query_rate_local("shibor", date="20260430")
        yc = crawl_rate.query_rate_local("yc_cb", trade_date="20260430", curve_term=10.0)

        assert hsgt[0]["ts_code"] == "00700.HK"
        assert hsgt_daily[0]["net_amount"] == 50.0
        assert hsgt_daily[0]["total_amount"] == 450.0
        assert block[0]["price"] == 1380.0
        assert shibor[0]["on"] == 1.85
        assert yc[0]["curve_term"] == 10.0
        assert yc[0]["yield"] == 2.65
    finally:
        conn.close()


def test_local_crawl_cron_tasks_are_registered():
    from cron import cron_store

    assert cron_store.SOURCE_COMMANDS["hsgt_daily"][-1] == "crawl/crawl_hsgt.py"
    assert cron_store.SOURCE_COMMANDS["block_trade_daily"][-1] == "crawl/crawl_block_trade.py"
    assert cron_store.SOURCE_COMMANDS["rate_daily"][-1] == "crawl/crawl_rate.py"
    assert cron_store.BUILTIN_CRON_TASKS["hsgt_daily"]["cron_expr"] == "30 17 * * 0-4"
    assert cron_store.BUILTIN_CRON_TASKS["block_trade_daily"]["cron_expr"] == "40 17 * * 0-4"
    assert cron_store.BUILTIN_CRON_TASKS["rate_daily"]["cron_expr"] == "45 17 * * 0-4"


@pytest.mark.parametrize(
    ("module_name", "cutoff"),
    [
        ("crawl_hsgt", "17:30"),
        ("crawl_block_trade", "17:40"),
        ("crawl_rate", "17:45"),
    ],
)
def test_crawlers_normalize_completed_date(monkeypatch, module_name, cutoff):
    from core import trade_date

    module = __import__(f"crawl.{module_name}", fromlist=[module_name])

    seen_cutoffs = []

    def fake_last_completed_date(*, cutoff):
        seen_cutoffs.append(cutoff)
        return "2026-08-31"

    monkeypatch.setattr(
        trade_date,
        "last_completed_trade_date",
        fake_last_completed_date,
    )

    assert module._latest_completed_date() == "20260831"
    assert seen_cutoffs == [cutoff]
