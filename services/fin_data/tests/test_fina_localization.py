"""本地财务三大表/事件镜像：路由读穿与抓取幂等测试。"""

from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

LOCAL_SCHEMA = """
CREATE TABLE fundamental_financial_statement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL,
    report_type TEXT NOT NULL,
    end_date TEXT NOT NULL,
    ann_date TEXT,
    statement_type TEXT NOT NULL,
    comp_type TEXT,
    basic_eps REAL,
    diluted_eps REAL,
    revenue REAL,
    total_revenue REAL,
    operate_profit REAL,
    n_income REAL,
    net_income REAL,
    net_income_attr REAL,
    total_assets REAL,
    total_liab REAL,
    total_hldr_eqy_exc_min_int REAL,
    n_cashflow_act REAL,
    n_cashflow_inv_act REAL,
    n_cash_flows_fnc_act REAL,
    items_json TEXT,
    cached_at TEXT,
    UNIQUE (instrument_id, report_type, end_date, statement_type)
);
CREATE TABLE fina_dividend (
    ts_code TEXT NOT NULL,
    end_date TEXT NOT NULL,
    ann_date TEXT NOT NULL,
    record_date TEXT,
    ex_date TEXT,
    imp_ann_date TEXT,
    pay_date TEXT,
    div_proc TEXT,
    cash_div REAL,
    cash_div_tax REAL,
    stk_div REAL,
    div_listdate TEXT,
    base_share REAL,
    raw_json TEXT,
    collected_at TEXT,
    PRIMARY KEY (ts_code, end_date, ann_date)
);
CREATE TABLE fina_repurchase (
    ts_code TEXT NOT NULL,
    ann_date TEXT NOT NULL,
    end_date TEXT,
    exp_date TEXT,
    proc TEXT,
    progress TEXT,
    vol REAL,
    amount REAL,
    price REAL,
    high_limit REAL,
    low_limit REAL,
    completion_date TEXT,
    raw_json TEXT,
    collected_at TEXT,
    PRIMARY KEY (ts_code, ann_date)
);
CREATE TABLE fina_share_float (
    ts_code TEXT NOT NULL,
    float_date TEXT NOT NULL,
    ann_date TEXT,
    float_share REAL,
    float_ratio REAL,
    holder_name TEXT,
    share_type TEXT,
    raw_json TEXT,
    collected_at TEXT,
    PRIMARY KEY (ts_code, float_date)
);
"""


@pytest.fixture
def local_db(tmp_path):
    path = tmp_path / "fina-local.db"
    conn = sqlite3.connect(path)
    conn.executescript(LOCAL_SCHEMA)
    conn.commit()
    conn.close()
    return str(path)


def _client(router) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _insert(db_path: str, sql: str, params: tuple) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(sql, params)
    conn.commit()
    conn.close()


def _patch_local_connection(monkeypatch, db_path: str) -> None:
    from core import db as db_module
    from routes import tushare_fina_routes as routes

    monkeypatch.setattr(
        routes,
        "_local_get_connection",
        lambda: db_module.get_connection(db_path),
        raising=False,
    )


def test_income_local_hit_skips_upstream(local_db, monkeypatch):
    from routes import tushare_fina_routes as routes

    raw = {
        "ts_code": "600519.SH",
        "ann_date": "20260420",
        "end_date": "20251231",
        "report_type": "1",
        "revenue": 170000000000.0,
        "n_income": 85000000000.0,
    }
    _insert(
        local_db,
        """
        INSERT INTO fundamental_financial_statement
          (instrument_id, report_type, end_date, ann_date, statement_type,
           revenue, n_income, items_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            600519,
            "1",
            "2025-12-31",
            "2026-04-20",
            "income",
            raw["revenue"],
            raw["n_income"],
            json.dumps(raw),
        ),
    )
    _patch_local_connection(monkeypatch, local_db)
    monkeypatch.setattr(
        routes, "_wrap", lambda *_a, **_k: pytest.fail("local hit called upstream")
    )

    response = _client(routes.router).get(
        "/api/v1/tushare/fina/income",
        params={"ts_code": "600519.SH", "period": "20251231"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "local"
    assert body["items"][0]["revenue"] == raw["revenue"]


def test_income_local_miss_falls_back_to_tushare(local_db, monkeypatch):
    from routes import tushare_fina_routes as routes

    _patch_local_connection(monkeypatch, local_db)
    captured = []

    def fake_wrap(api_name, **kwargs):
        captured.append((api_name, kwargs))
        return [{"ts_code": "600519.SH", "end_date": "20251231", "revenue": 1.0}]

    monkeypatch.setattr(routes, "_wrap", fake_wrap)
    response = _client(routes.router).get(
        "/api/v1/tushare/fina/income",
        params={"ts_code": "600519.SH", "period": "20251231"},
    )

    assert response.status_code == 200
    assert "source" not in response.json()
    assert captured[0][0] == "income"
    assert captured[0][1]["ts_code"] == "600519.SH"
    assert captured[0][1]["period"] == "20251231"


def test_dividend_local_hit_and_historical_miss_fallback(local_db, monkeypatch):
    from routes import tushare_fina_routes as routes

    raw = {
        "ts_code": "600519.SH",
        "end_date": "20251231",
        "ann_date": "20260420",
        "ex_date": "20260620",
        "cash_div_tax": 26.91,
    }
    _insert(
        local_db,
        """
        INSERT INTO fina_dividend
          (ts_code, end_date, ann_date, ex_date, cash_div_tax, raw_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("600519.SH", "2025-12-31", "2026-04-20", "2026-06-20", 26.91, json.dumps(raw)),
    )
    _patch_local_connection(monkeypatch, local_db)
    monkeypatch.setattr(
        routes,
        "_wrap",
        lambda *_a, **_k: pytest.fail("local dividend hit called upstream"),
    )

    hit = _client(routes.router).get(
        "/api/v1/tushare/fina/dividend", params={"ts_code": "600519.SH"}
    )
    assert hit.status_code == 200
    assert hit.json()["source"] == "local"
    assert hit.json()["items"][0]["cash_div_tax"] == 26.91

    calls = []

    def fallback(api_name, **kwargs):
        calls.append((api_name, kwargs))
        return [raw]

    monkeypatch.setattr(routes, "_wrap", fallback)
    miss = _client(routes.router).get(
        "/api/v1/tushare/fina/dividend", params={"ann_date": "20260421"}
    )
    assert miss.status_code == 200
    assert "source" not in miss.json()
    assert calls[0][0] == "dividend"
    assert calls[0][1]["ann_date"] == "20260421"


def test_fina_crawlers_upsert_idempotently(local_db):
    from crawl import crawl_fina_event, crawl_financial_statement

    statement = {
        "ts_code": "600519.SH",
        "ann_date": "20260420",
        "end_date": "20251231",
        "report_type": "1",
        "revenue": 170.0,
        "n_income": 85.0,
    }
    assert (
        crawl_financial_statement.persist_statement_items(
            "income", [statement], db_path=local_db
        )
        == 1
    )
    statement["revenue"] = 171.0
    assert (
        crawl_financial_statement.persist_statement_items(
            "income", [statement], db_path=local_db
        )
        == 1
    )

    event_rows = {
        "dividend": [
            {
                "ts_code": "600519.SH",
                "end_date": "20251231",
                "ann_date": "20260420",
                "cash_div_tax": 26.91,
            }
        ],
        "repurchase": [
            {
                "ts_code": "601318.SH",
                "ann_date": "20260420",
                "amount": 1000.0,
                "proc": "实施中",
            }
        ],
        "share_float": [
            {
                "ts_code": "300750.SZ",
                "float_date": "20260520",
                "ann_date": "20260415",
                "float_share": 500.0,
            }
        ],
    }
    for event_type, rows in event_rows.items():
        assert (
            crawl_fina_event.persist_event_items(event_type, rows, db_path=local_db)
            == 1
        )
        assert (
            crawl_fina_event.persist_event_items(event_type, rows, db_path=local_db)
            == 1
        )

    conn = sqlite3.connect(local_db)
    assert (
        conn.execute("SELECT COUNT(*) FROM fundamental_financial_statement").fetchone()[
            0
        ]
        == 1
    )
    assert (
        conn.execute("SELECT revenue FROM fundamental_financial_statement").fetchone()[
            0
        ]
        == 171.0
    )
    assert conn.execute("SELECT COUNT(*) FROM fina_dividend").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM fina_repurchase").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM fina_share_float").fetchone()[0] == 1
    conn.close()


def test_fina_crawlers_and_freshness_are_registered_in_cron_store():
    from cron import cron_store

    # 按 ann_date 逐日拉，不走需要更高权限的 period 全市场接口。
    # APScheduler 0=周一，0-4 才是周一至周五。
    assert "crawl/crawl_financial_statement.py" in cron_store.SOURCE_COMMANDS[
        "financial_statement_daily"
    ]
    assert (
        cron_store.BUILTIN_CRON_TASKS["financial_statement_daily"]["cron_expr"]
        == "10 18 * * 0-4"
    )
    assert "crawl/crawl_fina_event.py" in cron_store.SOURCE_COMMANDS["fina_event_daily"]
    assert (
        "crawl/crawl_local_freshness.py"
        in cron_store.SOURCE_COMMANDS["local_freshness"]
    )
    assert (
        cron_store.BUILTIN_CRON_TASKS["fina_event_daily"]["cron_expr"]
        == "25 17 * * 0-4"
    )
    assert cron_store.BUILTIN_CRON_TASKS["local_freshness"]["cron_expr"] == "5 9 * * *"


def test_local_freshness_checks_required_tables_and_skips_optional_tables(local_db):
    from crawl import crawl_local_freshness

    conn = sqlite3.connect(local_db)
    conn.execute(
        "INSERT INTO fundamental_financial_statement "
        "(instrument_id, report_type, end_date, ann_date, statement_type) "
        "VALUES (?, ?, ?, ?, ?)",
        (600519, "1", "2025-12-31", "2026-09-01", "income"),
    )
    conn.execute(
        "INSERT INTO fina_dividend (ts_code, end_date, ann_date) VALUES (?, ?, ?)",
        ("600519.SH", "2025-12-31", "2026-09-01"),
    )
    conn.execute(
        "INSERT INTO fina_repurchase (ts_code, ann_date) VALUES (?, ?)",
        ("601318.SH", "2026-09-01"),
    )
    conn.execute(
        "INSERT INTO fina_share_float (ts_code, float_date, ann_date) VALUES (?, ?, ?)",
        ("300750.SZ", "2026-09-15", "2026-09-01"),
    )
    conn.commit()
    conn.close()

    result = crawl_local_freshness.inspect_freshness(
        db_path=local_db, today=date(2026, 9, 1)
    )
    assert result["ok"] is True
    assert {item["table"] for item in result["skipped"]} == {
        "etf_daily",
        "flow_hsgt_flow",
        "flow_block_trade",
        "rate_shibor",
    }

    conn = sqlite3.connect(local_db)
    conn.execute(
        "UPDATE fundamental_financial_statement SET ann_date = ?",
        ("2026-08-01",),
    )
    conn.commit()
    conn.close()
    stale = crawl_local_freshness.inspect_freshness(
        db_path=local_db, today=date(2026, 9, 1)
    )
    assert stale["ok"] is False
    assert any("fundamental_financial_statement" in issue for issue in stale["issues"])


def test_event_crawler_rejects_backfill():
    from crawl import crawl_fina_event

    with pytest.raises(SystemExit) as exc_info:
        crawl_fina_event.main(["--backfill"])
    assert exc_info.value.code == 2
