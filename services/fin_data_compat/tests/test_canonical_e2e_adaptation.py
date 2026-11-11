"""End-to-end OpenAPI contract verification against real SQLite canonical/legacy tables.

Verifies that the Compat gateway (`api.invstbot.com`) serves the OpenAPI catalog
endpoints directly from existing `fin-data` (`core_*`, `market_*`, `mirror_*`,
`fundamental_*`, `etf_daily`, `flow_block_trade`, `fina_dividend`, `fina_repurchase`,
`text_announcement`, `cn_macro_monthly`) and `iFund` (`funds`, `fund_nav`,
`fund_holdings`, `fund_manager_tenure`, `fund_basic_ext`, `fund_div_split`,
`open_fund_base_watermark`) SQLite databases without requiring redundant
`open_market_record` snapshots.
"""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sys
import time

from fastapi.testclient import TestClient
import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
FINDATA_ROOT = REPO_ROOT / "services" / "fin_data"
if str(FINDATA_ROOT) not in sys.path:
    sys.path.insert(0, str(FINDATA_ROOT))

from compat.config import Settings
from compat.main import create_app


@pytest.fixture
def canonical_stack(tmp_path, monkeypatch):
    """Spin up an in-process fin-data open_service + compat gateway backed by real SQLite tables."""
    import core.db_connection as db_conn
    import core.open_market_products as omp
    import core.open_platform_bootstrap as bootstrap
    import data_mirror._read_source as read_source
    from data_mirror._schema import (
        MIRROR_A_DAILY_BASIC_DDL,
        MIRROR_A_DAILY_DDL,
        MIRROR_ADJ_FACTOR_DDL,
        MIRROR_HK_DAILY_DDL,
        MIRROR_HK_FINA_INDICATOR_DDL,
        MIRROR_SW_SECTOR_DAILY_DDL,
        MIRROR_US_DAILY_DDL,
        MIRROR_US_FINA_INDICATOR_DDL,
    )
    import open_service
    from routes import (
        open_calendar_routes,
        open_data_routes,
        open_economy_routes,
        open_financial_routes,
        open_fund_market_routes,
        open_fundamental_routes,
        open_readiness_routes,
        open_search_routes,
        open_text_product_routes,
        tushare_hk_routes,
        tushare_us_routes,
    )

    findata_db = str(tmp_path / "findata.sqlite3")
    monkeypatch.setenv("DB_TYPE", "sqlite")
    monkeypatch.setenv("DB_SQLITE_PATH", findata_db)
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("TUSHARE_TOKEN_FILE", raising=False)
    monkeypatch.delenv("FIN_DATA_TUSHARE_TOKEN_FILE", raising=False)
    import clients.tushare_client_pool as tcp
    tcp.reset_for_test()
    monkeypatch.setattr(tcp, "_read_env_token", lambda: "")
    monkeypatch.setattr(db_conn, "DB_SQLITE_PATH", findata_db)
    monkeypatch.setattr(db_conn, "is_mysql", lambda: False)

    factory = lambda db_path=None, **kw: db_conn.get_connection(db_path=db_path or findata_db, **kw)
    for mod in (
        omp,
        read_source,
        open_data_routes,
        open_calendar_routes,
        open_search_routes,
        open_fund_market_routes,
        open_financial_routes,
        open_fundamental_routes,
        open_economy_routes,
        open_text_product_routes,
        open_readiness_routes,
        tushare_hk_routes,
        tushare_us_routes,
    ):
        if hasattr(mod, "get_connection"):
            monkeypatch.setattr(mod, "get_connection", factory)

    # 1. Run base + open platform schema migration on fin-data SQLite
    migrate_path = FINDATA_ROOT / "scripts" / "migrate_open_platform.py"
    import importlib.util
    spec = importlib.util.spec_from_file_location("migrate_open_platform", migrate_path)
    migrate_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migrate_mod)

    with closing(factory()) as conn:
        migrate_mod.migrate(conn, False, base_schema=True)
        for ddl in (
            MIRROR_A_DAILY_DDL,
            MIRROR_A_DAILY_BASIC_DDL,
            MIRROR_ADJ_FACTOR_DDL,
            MIRROR_HK_DAILY_DDL,
            MIRROR_HK_FINA_INDICATOR_DDL,
            MIRROR_SW_SECTOR_DAILY_DDL,
            MIRROR_US_DAILY_DDL,
            MIRROR_US_FINA_INDICATOR_DDL,
        ):
            conn.executescript(ddl)

        # Seed canonical core_instruments (A-share, HK-share, US-share, CN-index, SW-index, ETF)
        conn.executescript(
            """
            INSERT INTO core_instruments (id, symbol, code, market, exchange, name, name_en, list_status, list_date, currency, asset_type, list_board, instrument_type, governance_flag, is_index)
            VALUES
              (1, '000001.SZ', '000001', 'SZ', 'SZSE', '平安银行', 'PING AN BANK', 'L', '1991-04-03', 'CNY', 'EQUITY', '主板', 'equity', 'active', 0),
              (2, '00700.HK', '00700', 'HK', 'HKEX', '腾讯控股', 'TENCENT', 'L', '2004-06-16', 'HKD', 'EQUITY', '主板', 'equity', 'active', 0),
              (3, '000300.SH', '000300', 'SH', 'SSE', '沪深300', 'CSI 300', 'L', '2005-04-08', 'CNY', 'INDEX', NULL, 'index', 'active', 1),
              (4, '801780.SI', '801780', 'SI', 'SW', '银行', 'BANKING', 'L', '2021-01-01', 'CNY', 'SW_INDEX', NULL, 'index', 'active', 1),
              (5, '510300.SH', '510300', 'SH', 'SSE', '沪深300ETF', 'CSI 300 ETF', 'L', '2012-05-28', 'CNY', 'ETF', NULL, 'etf', 'active', 0),
              (6, 'AAPL.US', 'AAPL', 'US', 'NAS', '苹果', 'Apple Inc.', 'L', '1980-12-12', 'USD', 'EQUITY', 'NAS', 'equity', 'active', 0),
              (7, 'BRK.B.US', 'BRK.B', 'US', 'NYS', '伯克希尔B', 'Berkshire Hathaway B', 'L', '1996-05-09', 'USD', 'EQUITY', 'NYS', 'equity', 'active', 0);

            INSERT INTO core_trade_calendar (market, trade_date, is_trade_day, holiday_name)
            VALUES
              ('SH', '2026-01-05', 1, NULL),
              ('SH', '2026-01-06', 1, NULL),
              ('HK', '2026-01-05', 1, NULL),
              ('HK', '2026-01-06', 1, NULL),
              ('US', '2026-01-05', 1, NULL),
              ('US', '2026-01-06', 1, NULL);

            INSERT INTO core_industry_classification (id, code, name, level, standard)
            VALUES (1, '480000', '银行', 1, 'SW2021');

            -- Seed canonical market_daily_kline (no open_market_record snapshots!)
            INSERT INTO market_daily_kline (instrument_id, trade_date, open, high, low, close, pre_close, change, pct_chg, vol, amount)
            VALUES
              (1, '2026-01-05', 10.0, 10.5, 9.8, 10.2, 10.0, 0.2, 2.0, 1000.0, 1020.0),
              (1, '2026-01-06', 10.2, 10.8, 10.1, 10.5, 10.2, 0.3, 2.94, 1200.0, 1260.0),
              (2, '2026-01-05', 400.0, 410.0, 395.0, 405.0, 398.0, 7.0, 1.76, 500000.0, 202500.0),
              (2, '2026-01-06', 405.0, 415.0, 402.0, 412.0, 405.0, 7.0, 1.73, 600000.0, 247200.0),
              (3, '2026-01-05', 3900.0, 3950.0, 3880.0, 3920.0, 3890.0, 30.0, 0.77, 80000.0, 313600.0),
              (3, '2026-01-06', 3920.0, 3980.0, 3910.0, 3960.0, 3920.0, 40.0, 1.02, 85000.0, 336600.0),
              (4, '2026-01-05', 3500.0, 3550.0, 3480.0, 3520.0, 3490.0, 30.0, 0.86, 20000.0, 70400.0),
              (4, '2026-01-06', 3520.0, 3580.0, 3510.0, 3560.0, 3520.0, 40.0, 1.14, 22000.0, 78320.0),
              (5, '2026-01-05', 4.0, 4.1, 3.95, 4.05, 4.0, 0.05, 1.25, 5000.0, 2025.0),
              (5, '2026-01-06', 4.05, 4.15, 4.02, 4.10, 4.05, 0.05, 1.23, 6000.0, 2460.0),
              (6, '2026-01-05', 220.0, 225.0, 218.0, 224.0, 220.0, 4.0, 1.82, 45000000.0, 10080000000.0),
              (6, '2026-01-06', 224.0, 230.0, 223.0, 228.5, 224.0, 4.5, 2.01, 48000000.0, 10968000000.0),
              (7, '2026-01-05', 450.0, 455.0, 448.0, 453.0, 450.0, 3.0, 0.67, 3000000.0, 1359000000.0);

            -- Seed canonical market_adj_factor
            INSERT INTO market_adj_factor (instrument_id, trade_date, adj_factor)
            VALUES
              (1, '2026-01-05', 100.0),
              (1, '2026-01-06', 100.0),
              (2, '2026-01-05', 1.0),
              (2, '2026-01-06', 1.0),
              (5, '2026-01-05', 1.5),
              (5, '2026-01-06', 1.5),
              (6, '2026-01-05', 1.0),
              (6, '2026-01-06', 1.0);

            -- Seed canonical market_daily_basic
            INSERT INTO market_daily_basic (instrument_id, trade_date, close, turnover_rate, turnover_rate_f, volume_ratio, pe, pe_ttm, pb, ps, ps_ttm, total_share, float_share, free_share, total_mv, circ_mv)
            VALUES
              (1, '2026-01-05', 10.2, 0.85, 1.42, 1.1, 4.5, 4.6, 0.52, 1.2, 1.25, 1940591.8, 1940554.7, 860111.3, 19794036.0, 19793658.0),
              (1, '2026-01-06', 10.5, 0.95, 1.58, 1.2, 4.6, 4.7, 0.54, 1.22, 1.28, 1940591.8, 1940554.7, 860111.3, 20376214.0, 20375824.0);

            -- Seed native corporate action / block trade / announcement / macro tables
            CREATE TABLE IF NOT EXISTS flow_block_trade (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts_code TEXT,
              trade_date TEXT,
              price REAL,
              vol REAL,
              amount REAL,
              buyer TEXT,
              seller TEXT,
              source TEXT,
              raw_json TEXT
            );
            INSERT INTO flow_block_trade (ts_code, trade_date, price, vol, amount, buyer, seller, source)
            VALUES ('000001.SZ', '2026-01-05', 10.15, 50.0, 507.5, '机构专用', '中信证券总部', 'tushare');

            INSERT INTO text_announcement (id, instrument_id, ann_id, title, publish_date, url)
            VALUES (101, 1, 'ANN-2026-001', '平安银行2025年度业绩快报公告', '2026-01-05', 'finalpage/2026-01-05/101.pdf');

            CREATE TABLE IF NOT EXISTS cn_macro_monthly (
              indicator TEXT,
              obs_date TEXT,
              value REAL,
              unit TEXT,
              source TEXT
            );
            INSERT INTO cn_macro_monthly VALUES ('pmi', '2025-12-01', 50.1, '%', 'tushare');

            INSERT INTO mirror_us_fina_indicator (ts_code, end_date, security_name_abbr, report_type, ind_type, date_type, currency, notice_date, operate_income, gross_profit, parent_holder_netprofit, basic_eps, diluted_eps, gross_profit_ratio, net_profit_ratio, roe_avg, roa)
            VALUES ('AAPL', '20251231', '苹果', '2025/FY', 'Q4', '年报', 'USD', '20260130', 391035000000.0, 180683000000.0, 93736000000.0, 6.11, 6.08, 46.21, 23.97, 157.41, 25.68);

            INSERT INTO mirror_hk_fina_indicator (ts_code, end_date, name, report_type, std_report_date, operate_income, operate_income_yoy, gross_profit, gross_profit_ratio, holder_profit, holder_profit_yoy, basic_eps, diluted_eps, bps, per_netcash_operate)
            VALUES ('00700.HK', '20251231', '腾讯控股', 'Q4', '20251231', 660257000000.0, 8.4, 349246000000.0, 52.89, 194073000000.0, 68.4, 20.938, 20.491, 105.6, 28.5);

            CREATE TABLE IF NOT EXISTS flow_hsgt_flow (
              market TEXT,
              trade_date TEXT,
              direction TEXT,
              net_buy REAL,
              buy REAL,
              sell REAL,
              record_type TEXT,
              type TEXT,
              code TEXT,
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
              market_type TEXT,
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
              collected_at TEXT
            );
            INSERT INTO flow_hsgt_flow (market, trade_date, direction, record_type, type, code, name, close, close_pct, amount, net_amount, market_type, rank, sh_amount, sh_net_amount, sh_buy, sh_sell, source)
            VALUES ('HK', '2026-01-05', 'southbound', 'top10', 'southbound', '00700.HK', '腾讯控股', 405.0, 1.76, 5200000000.0, 1500000000.0, '2', 1, 3200000000.0, 1000000000.0, 2100000000.0, 1100000000.0, 'tushare');

            INSERT INTO flow_hsgt_flow (market, trade_date, direction, record_type, type, code, amount, net_amount, buy_amount, sell_amount, volume, net_volume, buy_volume, sell_volume, market_type, source)
            VALUES
              ('HK', '2026-01-05', 'southbound', 'daily', 'southbound', 'GGT_DAILY', 450.0, 50.0, 250.0, 200.0, 120.0, 10.0, 65.0, 55.0, 'ALL', 'tushare'),
              ('HK', '2026-01-06', 'southbound', 'daily', 'southbound', 'GGT_DAILY', 510.0, 70.0, 290.0, 220.0, 140.0, 20.0, 80.0, 60.0, 'ALL', 'tushare');
            """
        )
        conn.commit()

        # Verify open_market_record is completely empty!
        count = conn.execute("SELECT COUNT(*) AS n FROM open_market_record").fetchone()["n"]
        assert count == 0

    findata_token = "f" * 40
    findata_app = open_service.create_app(token=findata_token)
    findata_client = TestClient(findata_app)

    runtime_file = tmp_path / "runtime.json"
    now = time.time()
    runtime_file.write_text(
        json.dumps(
            {
                "generated_at": now,
                "status": "ready",
                "products": {
                    f"api-{n:03d}": {"status": "ready", "valid_until": now + 3600, "row_count": 10}
                    for n in range(1, 301)
                },
            }
        )
    )

    def dispatch(request: httpx.Request) -> httpx.Response:
        url = request.url
        host = url.host
        path_with_query = url.path + (f"?{url.query.decode()}" if url.query else "")
        if host == "findata.local":
            res = findata_client.request(
                request.method,
                path_with_query,
                headers=dict(request.headers),
                content=request.content,
            )
            return httpx.Response(res.status_code, headers=dict(res.headers), content=res.content)
        if host == "ifund.local":
            if url.path == "/api/auth/token/exchange":
                return httpx.Response(200, json={"access_token": "ifund-jwt-token"})
            if url.path == "/api/health":
                return httpx.Response(200, json={"status": "ok"})
            if url.path == "/api/open-data/v1/_ready":
                return httpx.Response(
                    200,
                    json={"service": "ifund-open-data", "schemaVersion": 6, "status": "ready", "ready": True},
                )
            if url.path == "/api/open-data/v1/fund/basic-info":
                return httpx.Response(
                    200,
                    json={
                        "source": "ifund",
                        "page": 1,
                        "page_size": 100,
                        "total": 1,
                        "items": [
                            {
                                "code": "110011",
                                "name": "易方达中小盘混合",
                                "type": "混合型-偏股",
                                "establish_date": "2008-06-19",
                                "fund_category": "契约型开放式",
                                "status": "L",
                                "management": "易方达基金",
                                "custodian": "中国银行",
                            }
                        ],
                    },
                )
            if url.path == "/api/open-data/v1/fund/nav":
                return httpx.Response(
                    200,
                    json={
                        "source": "ifund",
                        "page": 1,
                        "page_size": 100,
                        "total": 1,
                        "items": [
                            {
                                "fund_code": "110011",
                                "fund_name": "易方达中小盘混合",
                                "trade_date": "2026-01-05",
                                "nav": 4.512,
                                "acc_nav": 5.812,
                                "adj_nav": 6.912,
                            }
                        ],
                    },
                )
        if host == "sso.local":
            return httpx.Response(
                200,
                json={"service": "data-platform-sso", "issuer": "https://sso.local", "status": "ready"},
            )
        if host == "chart.local":
            return httpx.Response(200, json={"service": "fin-data-chart", "status": "ready"})
        return httpx.Response(404, json={"error": "not_found"})

    settings = Settings(
        database=str(tmp_path / "platform.sqlite3"),
        findata_url="http://findata.local",
        findata_token=findata_token,
        ifund_url="http://ifund.local",
        ifund_pat="ifd_test_pat_token",
        sso_origin="https://sso.local",
        sso_api_origin="http://sso.local",
        client_secret="s" * 40,
        chart_url="http://chart.local",
        chart_token="c" * 40,
        ops_token="o" * 40,
        runtime_status_file=str(runtime_file),
        requests_per_minute=1000,
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(dispatch))
    compat_app = create_app(settings, http_client=http_client)
    with TestClient(compat_app) as client:
        store = compat_app.state.store
        session_token = store.create_session({"issuer": "https://sso.local", "sub": "u1", "username": "tester"})
        user_id = store.session(session_token)["user"]["id"]
        api_key = store.create_key(user_id, "e2e-key")["api_key"]
        yield client, {"apiKey": api_key}, settings


def test_ops_readiness_and_open_data_ready_with_canonical_tables(canonical_stack):
    client, _headers, settings = canonical_stack
    res = client.get("/ops/readiness", headers={"Authorization": "Bearer " + settings.ops_token})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "ready"
    assert body["data_status"] == "complete"
    assert body["data_api_expected"] == 296
    assert body["data_api_not_ready"] == 0


def test_a_share_quotes_valuation_and_adjusted_read_canonical_without_snapshots(canonical_stack):
    client, headers, _ = canonical_stack
    # 1. Unadjusted daily quotes from market_daily_kline
    r1 = client.post(
        "/api/compat/v1/stock/unadjusted-quotes",
        json={"stockCode": "000001.SZ", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    data1 = r1.json()["data"]
    assert len(data1) == 2
    assert data1[0]["closePrice"] == 10.2
    assert data1[0]["volume"] == 100000.0  # 1000 hands * 100

    # 2. Forward-adjusted daily quotes from market_daily_kline + market_adj_factor
    r2 = client.post(
        "/api/compat/v1/stock/adjusted-quotes",
        json={"stockCode": "000001", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    assert len(r2.json()["data"]) == 2

    # 3. Valuation series & latest valuation from market_daily_basic
    r3 = client.post(
        "/api/compat/v1/stock/val-indicators",
        json={"stockCode": "000001", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert r3.status_code == 200, r3.text
    assert r3.json()["data"][0]["pe"] == 4.6

    r4 = client.get("/api/compat/v1/stock/finance/valuation", params={"stockCode": "000001"}, headers=headers)
    assert r4.status_code == 200, r4.text
    assert r4.json()["data"]["f2250"] == "4.7"


def test_market_products_index_industry_hk_and_block_trade_from_canonical(canonical_stack):
    client, headers, _ = canonical_stack
    # Index daily from market_daily_kline
    idx = client.post(
        "/api/compat/v1/index/quotes",
        json={"indexCode": "000300.SH", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert idx.status_code == 200, idx.text
    assert idx.json()["totalCount"] == 2
    assert idx.json()["data"][0]["closePrice"] == 3920.0

    # Industry daily from market_daily_kline (SW_INDEX) + core_industry_classification
    ind = client.post(
        "/api/compat/v1/industry/quote",
        json={"industryCode": "480000", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert ind.status_code == 200, ind.text
    assert ind.json()["totalCount"] == 2
    assert ind.json()["data"][0]["closePrice"] == 3520.0

    # HK adjusted quotes from market_daily_kline + market_adj_factor
    hk = client.get(
        "/api/compat/v1/hk-stock/adjusted-quotes",
        params={"stockCode": "00700.HK", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert hk.status_code == 200, hk.text
    assert hk.json()["totalCount"] == 2
    assert hk.json()["data"][0]["closePrice"] == 405.0

    # Block trades from native flow_block_trade without raw_json
    blk = client.post(
        "/api/compat/v1/stock/block-trades",
        json={"stockCode": "000001", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert blk.status_code == 200, blk.text
    assert blk.json()["totalCount"] == 1
    assert blk.json()["data"][0]["tradePrice"] == 10.15

    # Announcements from native text_announcement even when open_announcement_catalog_batch table exists (empty)
    ann = client.get(
        "/api/compat/v1/announcements",
        params={"stockCode": "000001.SZ", "beginDate": "2026-01-01", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert ann.status_code == 200, ann.text
    assert ann.json()["totalCount"] == 1
    assert "业绩快报" in ann.json()["data"][0]["title"]

    # Economy PMI fallback to cn_macro_monthly
    pmi = client.post(
        "/api/compat/v1/economic/manufacturing-pmi",
        json={"beginDate": "2025-12-01", "endDate": "2025-12-31", "indicatorCodes": ["110166523"]},
        headers=headers,
    )
    assert pmi.status_code == 200, pmi.text
    assert pmi.json()["data"][0]["dataValue"] == 50.1


def test_etf_fund_market_and_ifund_endpoints_from_canonical(canonical_stack):
    client, headers, _ = canonical_stack
    # ETF unadjusted & adjusted quotes from market_daily_kline + market_adj_factor
    etf_raw = client.post(
        "/api/compat/v1/fund/daily-quotes",
        json={"fundCode": "510300", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert etf_raw.status_code == 200, etf_raw.text
    assert etf_raw.json()["totalCount"] == 2
    assert etf_raw.json()["data"][0]["closePrice"] == 4.05

    etf_adj = client.post(
        "/api/compat/v1/fund/adjusted-quotes",
        json={"fundCode": "510300", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert etf_adj.status_code == 200, etf_adj.text
    assert etf_adj.json()["totalCount"] == 2

    # iFund basic info and NAV
    f_basic = client.post("/api/compat/v1/fund/basic-info", json={"fundCode": "110011"}, headers=headers)
    assert f_basic.status_code == 200, f_basic.text
    assert f_basic.json()["data"][0]["fundName"] == "易方达中小盘混合"

    f_nav = client.post("/api/compat/v1/fund/nav/history", json={"fundCode": "110011"}, headers=headers)
    assert f_nav.status_code == 200, f_nav.text
    assert f_nav.json()["data"][0]["nav"] == 4.512


def test_us_endpoints_on_open_service_with_pagination_pct_change_and_brk_b(canonical_stack):
    client, headers, _ = canonical_stack
    # 1. US basic info from core_instruments (including BRK.B with dot!)
    us_basic = client.get(
        "/api/compat/v1/us-stock/basic-info",
        params={"tsCode": "BRK.B"},
        headers=headers,
    )
    assert us_basic.status_code == 200, us_basic.text
    assert us_basic.json()["data"][0]["tsCode"] == "BRK.B"

    # 2. US trade calendar from core_trade_calendar
    us_cal = client.get(
        "/api/compat/v1/us-stock/trade-cal",
        params={"beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert us_cal.status_code == 200, us_cal.text
    assert us_cal.json()["totalCount"] == 2

    # 3. US daily quotes with pct_change -> pctChg and pageNum=2 pagination
    us_p1 = client.get(
        "/api/compat/v1/us-stock/unadjusted-quotes",
        params={"tsCode": "AAPL", "beginDate": "2026-01-05", "endDate": "2026-01-06", "pageNum": 1, "pageSize": 1},
        headers=headers,
    )
    assert us_p1.status_code == 200, us_p1.text
    b1 = us_p1.json()
    assert b1["totalCount"] == 2
    assert len(b1["data"]) == 1
    assert b1["data"][0]["tradeDate"] == "2026-01-05"
    assert b1["data"][0]["pctChg"] == 1.82

    us_p2 = client.get(
        "/api/compat/v1/us-stock/unadjusted-quotes",
        params={"tsCode": "AAPL", "beginDate": "2026-01-05", "endDate": "2026-01-06", "pageNum": 2, "pageSize": 1},
        headers=headers,
    )
    assert us_p2.status_code == 200, us_p2.text
    b2 = us_p2.json()
    assert b2["totalCount"] == 2
    assert len(b2["data"]) == 1
    assert b2["data"][0]["tradeDate"] == "2026-01-06"
    assert b2["data"][0]["pctChg"] == 2.01

    # 4. US adjusted quotes and adjustment factors from canonical tables
    us_adj = client.get(
        "/api/compat/v1/us-stock/adjusted-quotes",
        params={"tsCode": "AAPL", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert us_adj.status_code == 200, us_adj.text
    assert len(us_adj.json()["data"]) == 2

    us_fac = client.get(
        "/api/compat/v1/us-stock/adjustment-factors",
        params={"tsCode": "AAPL", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert us_fac.status_code == 200, us_fac.text
    assert us_fac.json()["data"][0]["adjFactor"] == 1.0

    # 5. US financial indicators from mirror_us_fina_indicator
    us_fina = client.get(
        "/api/compat/v1/us-stock/financial-indicators",
        params={"tsCode": "AAPL"},
        headers=headers,
    )
    assert us_fina.status_code == 200, us_fina.text
    assert us_fina.json()["data"][0]["roeAvg"] == 157.41


def test_hk_native_9_endpoints_api_310_to_318_on_open_service(canonical_stack):
    client, headers, _ = canonical_stack
    # api-310: /hk-stock/trade-cal
    cal = client.get(
        "/api/compat/v1/hk-stock/trade-cal",
        params={"beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert cal.status_code == 200, cal.text
    assert cal.json()["totalCount"] == 2
    assert cal.json()["data"][0]["calDate"] == "2026-01-05"

    # api-311: /hk-stock/unadjusted-quotes (page 1 & page 2 + bare 5-digit code '00700')
    q1 = client.get(
        "/api/compat/v1/hk-stock/unadjusted-quotes",
        params={"tsCode": "00700", "beginDate": "2026-01-05", "endDate": "2026-01-06", "pageNum": 1, "pageSize": 1},
        headers=headers,
    )
    assert q1.status_code == 200, q1.text
    assert q1.json()["totalCount"] == 2
    assert q1.json()["data"][0]["close"] == 405.0
    assert q1.json()["data"][0]["pctChg"] == 1.76

    q2 = client.get(
        "/api/compat/v1/hk-stock/unadjusted-quotes",
        params={"tsCode": "00700.HK", "beginDate": "2026-01-05", "endDate": "2026-01-06", "pageNum": 2, "pageSize": 1},
        headers=headers,
    )
    assert q2.status_code == 200, q2.text
    assert q2.json()["totalCount"] == 2
    assert q2.json()["data"][0]["tradeDate"] == "2026-01-06"
    assert q2.json()["data"][0]["close"] == 412.0

    # api-312: /hk-stock/adjustment-factors
    fac = client.get(
        "/api/compat/v1/hk-stock/adjustment-factors",
        params={"tsCode": "00700.HK", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert fac.status_code == 200, fac.text
    assert fac.json()["totalCount"] == 2
    assert fac.json()["data"][0]["adjFactor"] == 1.0

    # api-313: /hk-stock/minute-quotes
    mins = client.get(
        "/api/compat/v1/hk-stock/minute-quotes",
        params={"tsCode": "00700.HK", "freq": "5min", "beginTime": "2026-01-05 09:30:00", "endTime": "2026-01-06 16:00:00"},
        headers=headers,
    )
    assert mins.status_code == 200, mins.text
    assert mins.json()["totalCount"] == 2
    assert mins.json()["data"][0]["close"] == 405.0

    # api-314: /hk-stock/realtime-quotes
    rt = client.get(
        "/api/compat/v1/hk-stock/realtime-quotes",
        params={"tsCode": "00700"},
        headers=headers,
    )
    assert rt.status_code == 200, rt.text
    assert rt.json()["data"][0]["tsCode"] == "00700.HK"
    assert rt.json()["data"][0]["close"] == 412.0

    # api-315: /hk-stock/financial-indicators
    fina = client.get(
        "/api/compat/v1/hk-stock/financial-indicators",
        params={"tsCode": "00700.HK", "reportType": "Q4"},
        headers=headers,
    )
    assert fina.status_code == 200, fina.text
    assert fina.json()["data"][0]["basicEps"] == 20.938
    assert fina.json()["data"][0]["grossProfitRatio"] == 52.89

    # api-316: /hk-stock/ggt-top10
    top10 = client.get(
        "/api/compat/v1/hk-stock/ggt-top10",
        params={"tsCode": "00700", "tradeDate": "2026-01-05"},
        headers=headers,
    )
    assert top10.status_code == 200, top10.text
    assert top10.json()["totalCount"] == 1
    assert top10.json()["data"][0]["rank"] == 1
    assert top10.json()["data"][0]["netAmount"] == 1500000000.0

    # api-317: /hk-stock/ggt-daily
    ggt_d = client.get(
        "/api/compat/v1/hk-stock/ggt-daily",
        params={"beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert ggt_d.status_code == 200, ggt_d.text
    assert ggt_d.json()["totalCount"] == 2
    assert ggt_d.json()["data"][0]["buyAmount"] in {250.0, 290.0}

    # api-318: /hk-stock/ggt-monthly (aggregated from flow_hsgt_flow daily)
    ggt_m = client.get(
        "/api/compat/v1/hk-stock/ggt-monthly",
        params={"month": "202601"},
        headers=headers,
    )
    assert ggt_m.status_code == 200, ggt_m.text
    assert ggt_m.json()["totalCount"] == 1
    assert ggt_m.json()["data"][0]["month"] == "202601"
    assert ggt_m.json()["data"][0]["totalBuyAmt"] == 540.0
    assert ggt_m.json()["data"][0]["dayBuyAmt"] == 270.0


def test_batch3_canonical_watermark_mode_and_snapshot_pruning(canonical_stack):
    import core.open_market_products as omp
    from scripts.open_market_runtime import collect_market

    client, headers, settings = canonical_stack

    # 1. Simulate legacy duplicate snapshots in open_market_record (2 versions of a_daily, 1 of hk_daily, 2 of stock_names)
    omp.save_snapshot(
        "a_daily",
        "000001.SZ",
        "2026-01-05",
        "2026-01-05",
        [{"ts_code": "000001.SZ", "trade_date": "20260105", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2, "vol": 1000.0, "amount": 1020.0}],
        captured_at="2026-01-05T10:00:00+00:00",
    )
    omp.save_snapshot(
        "a_daily",
        "000001.SZ",
        "2026-01-05",
        "2026-01-06",
        [
            {"ts_code": "000001.SZ", "trade_date": "20260105", "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2, "vol": 1000.0, "amount": 1020.0},
            {"ts_code": "000001.SZ", "trade_date": "20260106", "open": 10.2, "high": 10.8, "low": 10.1, "close": 10.5, "vol": 1200.0, "amount": 1260.0},
        ],
        captured_at="2026-01-06T10:00:00+00:00",
    )
    omp.save_snapshot(
        "stock_names",
        "000001.SZ",
        "1900-01-01",
        "2026-01-05",
        [{"ts_code": "000001.SZ", "start_date": "19910403", "name": "深发展A", "change_reason": "首发"}],
        captured_at="2026-01-05T10:00:00+00:00",
    )
    omp.save_snapshot(
        "stock_names",
        "000001.SZ",
        "1900-01-01",
        "2026-01-06",
        [
            {"ts_code": "000001.SZ", "start_date": "19910403", "name": "深发展A", "change_reason": "首发"},
            {"ts_code": "000001.SZ", "start_date": "20120802", "name": "平安银行", "change_reason": "更名"},
        ],
        captured_at="2026-01-06T10:00:00+00:00",
    )

    with closing(omp.get_connection()) as conn:
        before_records = conn.execute("SELECT COUNT(*) AS n FROM open_market_record").fetchone()["n"]
        assert before_records == 6

    # 2. Prune keeps every historical snapshot and its JSON rows.
    pruned = omp.prune_snapshots(max_age_hours=0, keep_latest=1, drop_canonical_records=True)
    assert pruned["deleted_snapshots"] == 0
    assert pruned["converted_canonical_watermarks"] == 0
    assert pruned["deleted_records"] == 0

    with closing(omp.get_connection()) as conn:
        remaining_records = conn.execute("SELECT COUNT(*) AS n FROM open_market_record").fetchone()["n"]
        assert remaining_records == 6
        a_daily_records = conn.execute(
            "SELECT COUNT(*) AS n FROM open_market_record r JOIN open_market_snapshot s ON s.snapshot_id=r.snapshot_id WHERE s.dataset='a_daily'"
        ).fetchone()["n"]
        assert a_daily_records == 3

    # 3. A canonical collect writes a watermark and leaves existing JSON rows.
    quality_report = collect_market("a_daily", "000001.SZ", "2026-01-05", "2026-01-06")
    assert quality_report["quality"]["status"] == "ready"
    assert quality_report["quality"]["row_count"] == 2
    with closing(omp.get_connection()) as conn:
        a_daily_records_after = conn.execute(
            "SELECT COUNT(*) AS n FROM open_market_record r JOIN open_market_snapshot s ON s.snapshot_id=r.snapshot_id WHERE s.dataset='a_daily'"
        ).fetchone()["n"]
        assert a_daily_records_after == 3
        kept = conn.execute("SELECT COUNT(*) AS n FROM open_market_record").fetchone()["n"]
        assert kept == 6

    # 4. Verify API endpoints continue to serve both canonical-watermark datasets and non-canonical snapshot datasets
    r_quote = client.post(
        "/api/compat/v1/stock/unadjusted-quotes",
        json={"stockCode": "000001.SZ", "beginDate": "2026-01-05", "endDate": "2026-01-06"},
        headers=headers,
    )
    assert r_quote.status_code == 200, r_quote.text
    assert len(r_quote.json()["data"]) == 2
    assert r_quote.json()["data"][1]["closePrice"] == 10.5

    r_ready = client.get("/ops/readiness", headers={"Authorization": "Bearer " + settings.ops_token})
    assert r_ready.status_code == 200
    assert r_ready.json()["status"] == "ready"


def _bar(day, close):
    return {
        "ts_code": "000001.SZ", "trade_date": day, "open": close, "high": close, "low": close,
        "close": close, "pre_close": close, "vol": 1000.0, "amount": close * 1000,
    }


def _quotes(client, headers, start, end):
    response = client.post(
        "/api/compat/v1/stock/unadjusted-quotes",
        json={"stockCode": "000001.SZ", "beginDate": start, "endDate": end},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return {(row["date"], row["closePrice"]) for row in response.json()["data"]}


def test_watermark_publish_keeps_older_dates_readable(canonical_stack):
    import core.open_market_products as omp

    client, headers, _settings = canonical_stack
    omp.save_snapshot(
        "a_daily", "000001.SZ", "2024-03-15", "2024-03-15", [_bar("20240315", 7.0)],
        captured_at="2024-03-16T00:00:00+00:00",
    )
    omp.save_snapshot(
        "a_daily", "000001.SZ", "2025-06-02", "2025-06-02", [_bar("20250602", 8.0)],
        captured_at="2025-06-03T00:00:00+00:00",
    )
    with closing(omp.get_connection()) as conn:
        conn.execute(
            "INSERT INTO market_daily_kline (instrument_id, trade_date, open, high, low, close, pre_close, change, pct_chg, vol, amount) "
            "VALUES (1, '2025-06-02', 8.0, 8.0, 8.0, 8.0, 8.0, 0.0, 0.0, 1000.0, 8000.0)"
        )
        conn.commit()
        before = conn.execute(
            "SELECT COUNT(*) AS n FROM open_market_record r JOIN open_market_snapshot s ON s.snapshot_id=r.snapshot_id WHERE s.dataset='a_daily'"
        ).fetchone()["n"]
    assert before == 2
    assert _quotes(client, headers, "2024-03-15", "2024-03-15") == {("2024-03-15", 7.0)}
    assert _quotes(client, headers, "2025-06-02", "2025-06-02") == {("2025-06-02", 8.0)}

    omp.save_snapshot(
        "a_daily", "000001.SZ", "2026-01-05", "2026-01-06",
        [_bar("20260105", 10.2), _bar("20260106", 10.5)],
        captured_at="2026-01-08T00:00:00+00:00", metadata_only=True,
    )
    with closing(omp.get_connection()) as conn:
        after = conn.execute(
            "SELECT COUNT(*) AS n FROM open_market_record r JOIN open_market_snapshot s ON s.snapshot_id=r.snapshot_id WHERE s.dataset='a_daily'"
        ).fetchone()["n"]
    assert after == 2
    assert _quotes(client, headers, "2024-03-15", "2024-03-15") == {("2024-03-15", 7.0)}
    assert _quotes(client, headers, "2025-06-02", "2025-06-02") == {("2025-06-02", 8.0)}
    assert _quotes(client, headers, "2026-01-05", "2026-01-06") == {("2026-01-05", 10.2), ("2026-01-06", 10.5)}

    omp.save_snapshot(
        "a_daily", "000001.SZ", "2024-03-15", "2024-03-15", [_bar("20240315", 7.5)],
        captured_at="2026-01-09T00:00:00+00:00",
    )
    assert _quotes(client, headers, "2024-03-15", "2024-03-15") == {("2024-03-15", 7.5)}
    assert _quotes(client, headers, "2025-06-02", "2025-06-02") == {("2025-06-02", 8.0)}
