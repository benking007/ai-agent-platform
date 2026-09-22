"""POST /api/v1/screen/execute 的契约、组合与回执测试。"""

from __future__ import annotations

import copy
import sqlite3
from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import realtime_routes, screen_routes
from services.screen_executor import (
    ScreenDataStore,
    ScreenExecutor,
    ScreenPredicateV1,
    _adjusted_values,
    _kline_metric,
)

SCHEMA = """
CREATE TABLE core_trade_calendar (
    market TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_trade_day INTEGER NOT NULL
);
CREATE TABLE core_instruments (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL UNIQUE,
    name TEXT,
    market TEXT NOT NULL,
    asset_type TEXT,
    is_index INTEGER DEFAULT 0,
    list_status TEXT,
    list_date TEXT,
    delist_date TEXT
);
CREATE TABLE market_daily_kline (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    pre_close REAL,
    pct_chg REAL,
    vol REAL,
    amount REAL,
    PRIMARY KEY (instrument_id, trade_date)
);
CREATE TABLE market_adj_factor (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    adj_factor REAL,
    PRIMARY KEY (instrument_id, trade_date)
);
CREATE TABLE market_daily_basic (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    pe_ttm REAL,
    turnover_rate REAL,
    volume_ratio REAL,
    PRIMARY KEY (instrument_id, trade_date)
);
CREATE TABLE flow_money_flow (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    main_net REAL,
    PRIMARY KEY (instrument_id, trade_date)
);
CREATE TABLE fundamental_fina_indicator (
    instrument_id INTEGER NOT NULL,
    end_date TEXT NOT NULL,
    ann_date TEXT,
    roe REAL,
    or_yoy REAL,
    netprofit_yoy REAL,
    fcff REAL,
    PRIMARY KEY (instrument_id, end_date)
);
"""

DATES = ["2026-08-31", "2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04"]
CLOSES = {
    1: [8.0, 9.0, 10.0, 11.0, 13.0],
    2: [11.0, 10.0, 9.0, 8.0, 7.0],
    3: [10.0, 10.0, 10.0, 10.0, 10.0],
}
STRATEGY_DATES = [
    (date(2026, 7, 5) + timedelta(days=offset)).isoformat() for offset in range(62)
]

PLATFORM_DATES = [
    (date(2026, 8, 14) + timedelta(days=offset)).isoformat() for offset in range(22)
]
PLATFORM_CASES = {
    10: {
        "symbol": "600010.SH",
        "name": "边界突破",
        "market": "SH",
        "platform_high": 105.0,
        "platform_low": 97.0,
        "base_close": 80.0,
        "current_close": 106.0,
        "current_volume": 160.0,
    },
    11: {
        "symbol": "000011.SZ",
        "name": "宽幅突破",
        "market": "SZ",
        "platform_high": 112.0,
        "platform_low": 88.0,
        "base_close": 100.0,
        "current_close": 113.0,
        "current_volume": 200.0,
    },
    12: {
        "symbol": "000012.SZ",
        "name": "未突破平台",
        "market": "SZ",
        "platform_high": 105.0,
        "platform_low": 97.0,
        "base_close": 100.0,
        "current_close": 102.0,
        "current_volume": 150.0,
    },
}


@pytest.fixture
def screen_db(tmp_path) -> str:
    path = str(tmp_path / "screen.db")
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO core_trade_calendar VALUES ('SH', ?, 1)",
        [(trade_date,) for trade_date in DATES],
    )
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id, symbol, name, market, asset_type, is_index, list_status, list_date) "
        "VALUES (?, ?, ?, ?, 'EQUITY', 0, 'L', '2020-01-01')",
        [
            (1, "600001.SH", "上行股份", "SH"),
            (2, "000002.SZ", "下行股份", "SZ"),
            (3, "830003.BJ", "横盘股份", "BJ"),
        ],
    )
    conn.execute(
        "INSERT INTO core_instruments "
        "(id, symbol, name, market, asset_type, is_index, list_status, list_date) "
        "VALUES (4, '510300.SH', '沪深300ETF', 'SH', 'ETF', 0, 'L', '2020-01-01')"
    )
    for instrument_id, closes in CLOSES.items():
        for index, (trade_date, close) in enumerate(zip(DATES, closes, strict=True)):
            previous = closes[index - 1] if index else close
            pct_chg = (close / previous - 1.0) * 100.0 if previous else None
            conn.execute(
                "INSERT INTO market_daily_kline VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    instrument_id,
                    trade_date,
                    previous,
                    max(previous, close),
                    min(previous, close),
                    close,
                    previous,
                    pct_chg,
                    100.0 + instrument_id * 10 + index,
                    1_000.0,
                ),
            )
            conn.execute(
                "INSERT INTO market_adj_factor VALUES (?, ?, 1.0)",
                (instrument_id, trade_date),
            )
            conn.execute(
                "INSERT INTO market_daily_basic VALUES (?, ?, ?, ?, ?)",
                (
                    instrument_id,
                    trade_date,
                    8.0 + instrument_id,
                    float(instrument_id + index),
                    1.0,
                ),
            )
            conn.execute(
                "INSERT INTO flow_money_flow VALUES (?, ?, ?)",
                (
                    instrument_id,
                    trade_date,
                    1_000_000.0 if instrument_id == 1 else -100_000.0,
                ),
            )
    conn.executemany(
        "INSERT INTO fundamental_fina_indicator VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "2026-06-30", "2026-08-20", 15.0, 20.0, 30.0, 8_000_000.0),
            (1, "2026-03-31", "2026-04-20", 12.0, 15.0, 10.0, 6_000_000.0),
            (2, "2026-06-30", "2026-08-21", 5.0, -3.0, -5.0, -2_000_000.0),
        ],
    )
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def strategy_fields_db(tmp_path) -> str:
    path = str(tmp_path / "strategy-fields.db")
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO core_trade_calendar VALUES ('SH', ?, 1)",
        [(trade_date,) for trade_date in STRATEGY_DATES],
    )
    instruments = [
        (101, "600101.SH", "温和上行"),
        (102, "600102.SH", "快速上行"),
        (103, "600103.SH", "均线向下"),
        (104, "600104.SH", "均线走平"),
    ]
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id, symbol, name, market, asset_type, is_index, list_status, list_date) "
        "VALUES (?, ?, ?, 'SH', 'EQUITY', 0, 'L', '2020-01-01')",
        instruments,
    )
    closes_by_instrument = {
        101: [100.0 + offset for offset in range(62)],
        102: [10.0 + offset for offset in range(62)],
        103: [200.0 - offset for offset in range(62)],
        104: [100.0] * 62,
    }
    for instrument_id, closes in closes_by_instrument.items():
        for trade_date, close in zip(STRATEGY_DATES, closes, strict=True):
            conn.execute(
                "INSERT INTO market_daily_kline VALUES "
                "(?, ?, ?, ?, ?, ?, ?, 0, 100, 1000)",
                (
                    instrument_id,
                    trade_date,
                    close,
                    close,
                    close,
                    close,
                    close,
                ),
            )
            conn.execute(
                "INSERT INTO market_adj_factor VALUES (?, ?, 1.0)",
                (instrument_id, trade_date),
            )
    conn.executemany(
        "INSERT INTO fundamental_fina_indicator VALUES (?, ?, ?, 10, ?, ?, 0)",
        [
            (101, "2026-06-30", "2026-08-20", 20.0, 30.0),
            (101, "2026-03-31", "2026-04-20", 15.0, 10.0),
            (102, "2026-06-30", "2026-08-20", 15.0, 16.0),
            (102, "2026-03-31", "2026-04-20", 15.0, 15.0),
            (103, "2026-06-30", "2026-08-20", 5.0, 20.0),
            (103, "2026-03-31", "2026-04-20", 10.0, 10.0),
            (104, "2026-06-30", "2026-08-20", 25.0, 15.0),
            (104, "2026-03-31", "2026-04-20", 5.0, 0.0),
        ],
    )
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def pe_percentile_db(tmp_path) -> str:
    path = str(tmp_path / "pe-percentile.db")
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO core_trade_calendar VALUES ('SH', ?, ?)",
        [
            ("2021-09-04", 0),
            ("2021-09-06", 1),
            ("2023-09-04", 1),
            ("2024-09-04", 1),
            ("2025-09-04", 1),
            ("2026-09-04", 1),
        ],
    )
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id, symbol, name, market, asset_type, is_index, list_status, list_date) "
        "VALUES (?, ?, ?, 'SH', 'EQUITY', 0, 'L', '2020-01-01')",
        [
            (1, "600001.SH", "高分位"),
            (2, "600002.SH", "边界分位"),
            (3, "600003.SH", "窗口不足"),
        ],
    )
    for instrument_id in (1, 2, 3):
        conn.execute(
            "INSERT INTO market_daily_kline VALUES "
            "(?, '2026-09-04', 10, 10, 10, 10, 10, 0, 100, 1000)",
            (instrument_id,),
        )
    history = {
        1: [10.0, 20.0, 30.0, 20.0],
        2: [10.0, 20.0, 30.0, 5.0],
    }
    complete_dates = [
        "2023-09-04",
        "2024-09-04",
        "2025-09-04",
        "2026-09-04",
    ]
    for instrument_id, values in history.items():
        conn.executemany(
            "INSERT INTO market_daily_basic VALUES (?, ?, ?, 1, 1)",
            [
                (instrument_id, trade_date, value)
                for trade_date, value in zip(complete_dates, values, strict=True)
            ],
        )
    conn.executemany(
        "INSERT INTO market_daily_basic VALUES (3, ?, ?, 1, 1)",
        [
            ("2024-09-04", 10.0),
            ("2025-09-04", 20.0),
            ("2026-09-04", 5.0),
        ],
    )
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def platform_db(tmp_path) -> str:
    path = str(tmp_path / "platform.db")
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO core_trade_calendar VALUES ('SH', ?, 1)",
        [(trade_date,) for trade_date in PLATFORM_DATES],
    )
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id, symbol, name, market, asset_type, is_index, list_status, list_date) "
        "VALUES (?, ?, ?, ?, 'EQUITY', 0, 'L', '2020-01-01')",
        [
            (instrument_id, case["symbol"], case["name"], case["market"])
            for instrument_id, case in PLATFORM_CASES.items()
        ],
    )
    for instrument_id, case in PLATFORM_CASES.items():
        for index, trade_date in enumerate(PLATFORM_DATES):
            is_current = index == len(PLATFORM_DATES) - 1
            is_platform_base = index == len(PLATFORM_DATES) - 7
            is_platform = len(PLATFORM_DATES) - 6 <= index < len(PLATFORM_DATES) - 1
            if is_current:
                close = float(case["current_close"])
            elif is_platform_base:
                close = float(case["base_close"])
            else:
                close = 100.0
            if is_current or is_platform_base:
                high, low = close + 1.0, close - 1.0
            elif is_platform:
                high = float(case["platform_high"])
                low = float(case["platform_low"])
            else:
                high, low = 101.0, 99.0
            previous = (
                100.0
                if index == 0
                else (
                    float(case["base_close"])
                    if index == len(PLATFORM_DATES) - 6
                    else 100.0
                )
            )
            volume = float(case["current_volume"]) if is_current else 100.0
            conn.execute(
                "INSERT INTO market_daily_kline VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    instrument_id,
                    trade_date,
                    close,
                    high,
                    low,
                    close,
                    previous,
                    (close / previous - 1.0) * 100.0,
                    volume,
                    1_000.0,
                ),
            )
            conn.execute(
                "INSERT INTO market_adj_factor VALUES (?, ?, 1.0)",
                (instrument_id, trade_date),
            )
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def client(monkeypatch, screen_db) -> TestClient:
    executor = ScreenExecutor(ScreenDataStore(screen_db))
    monkeypatch.setattr(screen_routes, "_executor", executor)
    app = FastAPI()
    app.include_router(screen_routes.router)
    return TestClient(app)


@pytest.fixture
def platform_client(monkeypatch, platform_db) -> TestClient:
    executor = ScreenExecutor(ScreenDataStore(platform_db))
    monkeypatch.setattr(screen_routes, "_executor", executor)
    app = FastAPI()
    app.include_router(screen_routes.router)
    return TestClient(app)


@pytest.fixture
def pe_percentile_client(monkeypatch, pe_percentile_db) -> TestClient:
    executor = ScreenExecutor(ScreenDataStore(pe_percentile_db))
    monkeypatch.setattr(screen_routes, "_executor", executor)
    app = FastAPI()
    app.include_router(screen_routes.router)
    return TestClient(app)


@pytest.fixture
def strategy_fields_client(monkeypatch, strategy_fields_db) -> TestClient:
    executor = ScreenExecutor(ScreenDataStore(strategy_fields_db))
    monkeypatch.setattr(screen_routes, "_executor", executor)
    app = FastAPI()
    app.include_router(screen_routes.router)
    return TestClient(app)


def _predicate(
    field_id: str,
    op: str,
    value,
    *,
    window: str,
    unit: str,
    missing: str = "drop",
) -> dict:
    return {
        "field_id": field_id,
        "op": op,
        "window": window,
        "unit": unit,
        "value": value,
        "missing": missing,
    }


def _request(*predicates: dict, logic: str = "AND", limit: int = 100) -> dict:
    return {
        "schema_version": 1,
        "stage": "screen",
        "kind": "screen_only",
        "universe": {"mode": "all"},
        "as_of": "2026-09-04",
        "logic": logic,
        "predicates": list(predicates),
        "sort": {"field_id": predicates[0]["field_id"], "direction": "desc"},
        "limit": limit,
        "scope": "A",
    }


def _platform_request(*predicates: dict, logic: str = "AND") -> dict:
    request = _request(*predicates, logic=logic)
    request["as_of"] = PLATFORM_DATES[-1]
    return request


def test_legal_request_and_and_combination(client: TestClient) -> None:
    response = client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate("close", "gt", 10, window="1d", unit="yuan"),
            _predicate("price_change_pct", "gt", 5, window="1d", unit="percent"),
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["as_of"] == "2026-09-04"
    assert payload["resolved_as_of"] == "2026-09-04"
    assert payload["coverage"] == {
        "data_as_of": "2026-09-04",
        "scanned": 3,
        "matched": 1,
        "returned": 1,
        "truncated": False,
        "truncated_count": 0,
        "per_predicate": payload["coverage"]["per_predicate"],
    }
    assert [item["symbol"] for item in payload["results"]] == ["600001.SH"]
    assert payload["results"][0]["name"] == "上行股份"
    assert payload["results"][0]["evidence"]["close"] == 13.0
    assert all(item["executed"] for item in payload["coverage"]["per_predicate"])


def test_non_trade_day_is_normalized_to_latest_trade_day(client: TestClient) -> None:
    request = _request(_predicate("close", "gt", 0, window="1d", unit="yuan"))
    request["as_of"] = "2026-09-06"

    response = client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 200
    payload = response.json()
    assert payload["as_of"] == "2026-09-04"
    assert payload["resolved_as_of"] == "2026-09-04"
    assert payload["coverage"]["data_as_of"] == "2026-09-04"


def test_trade_day_without_kline_falls_back_to_latest_data_day(
    client: TestClient, screen_db: str
) -> None:
    conn = sqlite3.connect(screen_db)
    conn.execute("INSERT INTO core_trade_calendar VALUES ('SH', '2026-09-07', 1)")
    conn.commit()
    conn.close()
    request = _request(
        _predicate("close", "gt", 0, window="1d", unit="yuan"),
        _predicate("price_change_pct", "gt", -100, window="1d", unit="percent"),
        _predicate("consecutive_up_days", "gte", 0, window="5d", unit="count"),
    )
    request["as_of"] = "2026-09-07"

    response = client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 200
    payload = response.json()
    assert payload["as_of"] == "2026-09-04"
    assert payload["resolved_as_of"] == "2026-09-04"
    assert payload["coverage"]["data_as_of"] == "2026-09-04"
    receipts = payload["coverage"]["per_predicate"]
    assert len(receipts) == 3
    assert all(receipt["counts"]["evaluated"] > 0 for receipt in receipts)
    assert all(receipt["counts"]["missing"] == 0 for receipt in receipts)
    assert all(receipt["data_as_of"] == "2026-09-04" for receipt in receipts)


def test_as_of_before_kline_origin_returns_typed_empty_reason(
    client: TestClient, screen_db: str
) -> None:
    conn = sqlite3.connect(screen_db)
    conn.execute("INSERT INTO core_trade_calendar VALUES ('SH', '2026-08-28', 1)")
    conn.commit()
    conn.close()
    request = _request(_predicate("close", "gt", 0, window="1d", unit="yuan"))
    request["as_of"] = "2026-08-28"

    response = client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 422
    payload = response.json()
    assert payload["error"] == "as_of_data_unavailable"
    assert payload["empty_reason"] == "as_of_data_unavailable"
    assert payload["as_of"] == "2026-08-28"
    assert payload["resolved_as_of"] is None
    assert payload["results"] == []


def test_or_combines_only_executable_predicates(client: TestClient) -> None:
    response = client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate("close", "lt", 8, window="1d", unit="yuan"),
            _predicate("price_change_pct", "gt", 5, window="1d", unit="percent"),
            logic="OR",
        ),
    )

    assert response.status_code == 200
    assert {item["symbol"] for item in response.json()["results"]} == {
        "600001.SH",
        "000002.SZ",
    }


def test_partial_unsupported_is_audited_without_failing_request(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate("close", "gt", 10, window="1d", unit="yuan"),
            _predicate("free_cash_flow", "gt", 0, window="ttm", unit="yuan"),
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == ["600001.SH"]
    first, second = payload["coverage"]["per_predicate"]
    assert first["executed"] is True
    assert first["unsupported"] is False
    assert second["executed"] is False
    assert second["unsupported"] is True
    assert "unsupported_reason" in second
    assert second["counts"] == {"evaluated": 0, "matched": 0, "missing": 0}


def test_all_unsupported_returns_typed_422(client: TestClient) -> None:
    response = client.post(
        "/api/v1/screen/execute",
        json=_request(_predicate("free_cash_flow", "gt", 0, window="ttm", unit="yuan")),
    )

    assert response.status_code == 422
    payload = response.json()
    assert payload["error"] == "all_predicates_unsupported"
    assert payload["empty_reason"] == "all_predicates_unsupported"
    receipt = payload["coverage"]["per_predicate"][0]
    assert receipt["executed"] is False
    assert "fcff/ocfps/cfps" in receipt["unsupported_reason"]
    assert "资本开支" in receipt["unsupported_reason"]


def test_pe_percentile_inclusive_rank_hits_and_strict_boundary_excludes(
    pe_percentile_client: TestClient,
) -> None:
    boundary = _predicate("pe_percentile", "lte", 0.25, window="3y", unit="percentile")

    response = pe_percentile_client.post(
        "/api/v1/screen/execute", json=_request(boundary)
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == ["600002.SH"]
    assert payload["results"][0]["evidence"] == {"pe_percentile": 0.25}
    receipt = payload["coverage"]["per_predicate"][0]
    assert receipt["executed"] is True
    assert receipt["unsupported"] is False
    assert receipt["counts"] == {"evaluated": 2, "matched": 1, "missing": 1}
    assert receipt["window_coverage"] == {
        "start_date": "2023-09-04",
        "end_date": "2026-09-04",
        "expected_trade_days": 4,
        "available_trade_days": 4,
        "complete_series": 2,
        "complete": True,
    }

    strict = copy.deepcopy(boundary)
    strict["op"] = "lt"
    response = pe_percentile_client.post(
        "/api/v1/screen/execute", json=_request(strict)
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["results"] == []
    assert payload["empty_reason"] == "no_matches"
    assert payload["coverage"]["per_predicate"][0]["counts"] == {
        "evaluated": 2,
        "matched": 0,
        "missing": 1,
    }


def test_pe_percentile_incomplete_window_returns_typed_no_data(
    pe_percentile_client: TestClient,
) -> None:
    response = pe_percentile_client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate("pe_percentile", "lte", 0.2, window="5y", unit="percentile")
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["results"] == []
    assert payload["empty_reason"] == "no_predicate_data"
    receipt = payload["coverage"]["per_predicate"][0]
    assert receipt["executed"] is True
    assert receipt["unsupported"] is False
    assert receipt["counts"] == {"evaluated": 0, "matched": 0, "missing": 3}
    assert receipt["window_coverage"] == {
        "start_date": "2021-09-04",
        "end_date": "2026-09-04",
        "expected_trade_days": 5,
        "available_trade_days": 4,
        "complete_series": 0,
        "complete": False,
        "reason": "market_daily_basic_window_incomplete",
    }


@pytest.mark.parametrize(
    "mutate, field",
    [
        (lambda body: body.update(schema_version=2), "schema_version"),
        (lambda body: body.update(kind="unknown"), "kind"),
        (lambda body: body.update(as_of="20260904"), "as_of"),
        (lambda body: body.update(logic="XOR"), "logic"),
        (lambda body: body.update(predicates=[]), "predicates"),
        (lambda body: body.update(scope="HK"), "scope"),
        (lambda body: body.update(limit=0), "limit"),
        (lambda body: body.update(limit=5001), "limit"),
        (
            lambda body: body.update(universe={"mode": "symbols", "symbols": []}),
            "universe",
        ),
        (
            lambda body: body.update(universe={"mode": "hongkong"}),
            "universe",
        ),
    ],
)
def test_invalid_contract_returns_field_specific_422(
    client: TestClient, mutate, field: str
) -> None:
    request = _request(_predicate("close", "gt", 0, window="1d", unit="yuan"))
    mutate(request)

    response = client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert any(field in [str(part) for part in item["loc"]] for item in detail)


def test_empty_result_has_explicit_reason(client: TestClient) -> None:
    response = client.post(
        "/api/v1/screen/execute",
        json=_request(_predicate("close", "gt", 100, window="1d", unit="yuan")),
    )

    assert response.status_code == 200
    assert response.json()["results"] == []
    assert response.json()["empty_reason"] == "no_matches"


def test_limit_reports_truncation_and_pre_limit_match_count(client: TestClient) -> None:
    response = client.post(
        "/api/v1/screen/execute",
        json=_request(_predicate("close", "gt", 0, window="1d", unit="yuan"), limit=1),
    )

    assert response.status_code == 200
    coverage = response.json()["coverage"]
    assert coverage["matched"] == 3
    assert coverage["returned"] == 1
    assert coverage["truncated"] is True
    assert coverage["truncated_count"] == 2
    assert response.json()["results"][0]["symbol"] == "600001.SH"


def test_moneyflow_and_financial_sources_are_executable(client: TestClient) -> None:
    response = client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate("main_net_inflow", "gt", 50, window="1d", unit="wan_yuan"),
            _predicate("roe", "gte", 10, window="latest_quarter", unit="percent"),
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == ["600001.SH"]
    assert payload["results"][0]["evidence"] == {
        "main_net_inflow": 100.0,
        "roe": 15.0,
    }
    assert payload["coverage"]["data_as_of"] == "2026-09-04"
    assert {item["data_as_of"] for item in payload["coverage"]["per_predicate"]} == {
        "2026-09-04"
    }


@pytest.mark.parametrize(
    ("op", "expected_symbols"),
    [
        ("gt", ["600101.SH", "600102.SH"]),
        ("lt", ["600103.SH"]),
        ("eq", ["600104.SH"]),
    ],
)
def test_ma_slope_positive_negative_and_zero_boundary(
    strategy_fields_client: TestClient,
    op: str,
    expected_symbols: list[str],
) -> None:
    response = strategy_fields_client.post(
        "/api/v1/screen/execute",
        json=_request(_predicate("ma_slope", op, 0, window="60d", unit="percent")),
    )

    assert response.status_code == 200
    payload = response.json()
    assert {item["symbol"] for item in payload["results"]} == set(expected_symbols)
    slopes = [item["evidence"]["ma_slope"] for item in payload["results"]]
    if op == "gt":
        assert all(value > 0 for value in slopes)
    elif op == "lt":
        assert all(value < 0 for value in slopes)
    else:
        assert slopes == [0.0]


def test_multi_ma_bullish_complete_fields_and_ma_spread_sort(
    strategy_fields_client: TestClient,
) -> None:
    request = _request(
        _predicate("is_multi_ma_bullish", "eq", True, window="60d", unit="boolean"),
        _predicate("ma_slope", "gt", 0, window="60d", unit="percent"),
        _predicate("ma5_vs_ma60", "gt", 0, window="60d", unit="percent"),
    )
    request["sort"] = {"field_id": "ma5_vs_ma60", "direction": "asc"}

    response = strategy_fields_client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == [
        "600101.SH",
        "600102.SH",
    ]
    spreads = [item["evidence"]["ma5_vs_ma60"] for item in payload["results"]]
    assert spreads == sorted(spreads)
    assert [item["field_id"] for item in payload["coverage"]["per_predicate"]] == [
        "is_multi_ma_bullish",
        "ma_slope",
        "ma5_vs_ma60",
    ]


@pytest.mark.parametrize(
    ("op", "expected_symbols"),
    [
        ("gt", ["600101.SH", "600104.SH"]),
        ("lt", ["600103.SH"]),
        ("eq", ["600102.SH"]),
    ],
)
def test_revenue_growth_acceleration_positive_negative_and_zero_boundary(
    strategy_fields_client: TestClient,
    op: str,
    expected_symbols: list[str],
) -> None:
    response = strategy_fields_client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate(
                "revenue_growth_acceleration",
                op,
                0,
                window="latest_quarter",
                unit="percentage_point",
            )
        ),
    )

    assert response.status_code == 200
    assert {item["symbol"] for item in response.json()["results"]} == set(
        expected_symbols
    )


def test_growth_accelerator_complete_fields_and_strict_profit_threshold(
    strategy_fields_client: TestClient,
) -> None:
    request = _request(
        _predicate(
            "revenue_growth_acceleration",
            "gt",
            0,
            window="latest_quarter",
            unit="percentage_point",
        ),
        _predicate(
            "profit_growth_acceleration",
            "gt",
            0,
            window="latest_quarter",
            unit="percentage_point",
        ),
        _predicate(
            "netprofit_growth_yoy",
            "gt",
            15,
            window="latest_quarter",
            unit="percent",
        ),
    )
    request["sort"] = {
        "field_id": "profit_growth_acceleration",
        "direction": "desc",
    }

    response = strategy_fields_client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == ["600101.SH"]
    assert payload["results"][0]["evidence"] == {
        "revenue_growth_acceleration": 5.0,
        "profit_growth_acceleration": 20.0,
        "netprofit_growth_yoy": 30.0,
    }


def test_netprofit_growth_yoy_ttm_is_explicitly_unsupported(
    strategy_fields_client: TestClient,
) -> None:
    response = strategy_fields_client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate(
                "netprofit_growth_yoy",
                "gt",
                15,
                window="ttm",
                unit="percent",
            )
        ),
    )

    assert response.status_code == 422
    receipt = response.json()["coverage"]["per_predicate"][0]
    assert receipt["executed"] is False
    assert "只有报告期口径" in receipt["unsupported_reason"]
    assert "不伪装为 TTM" in receipt["unsupported_reason"]


def test_amplitude_5d_uses_previous_five_days_and_lte_boundary(
    platform_client: TestClient,
) -> None:
    response = platform_client.post(
        "/api/v1/screen/execute",
        json=_platform_request(
            _predicate("amplitude_5d", "lte", 10, window="5d", unit="percent")
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == [
        "600010.SH",
        "000012.SZ",
    ]
    evidence = {item["symbol"]: item["evidence"] for item in payload["results"]}
    assert evidence["600010.SH"]["amplitude_5d"] == pytest.approx(10.0)
    assert evidence["000012.SZ"]["amplitude_5d"] == pytest.approx(8.0)
    assert payload["coverage"]["per_predicate"] == [
        {
            "field_id": "amplitude_5d",
            "executed": True,
            "unsupported": False,
            "counts": {"evaluated": 3, "matched": 2, "missing": 0},
            "data_as_of": PLATFORM_DATES[-1],
        }
    ]

    wide_response = platform_client.post(
        "/api/v1/screen/execute",
        json=_platform_request(
            _predicate("amplitude_5d", "gt", 10, window="5d", unit="percent")
        ),
    )
    assert wide_response.status_code == 200
    wide_results = wide_response.json()["results"]
    assert [item["symbol"] for item in wide_results] == ["000011.SZ"]
    assert wide_results[0]["evidence"]["amplitude_5d"] == pytest.approx(24.0)


def test_close_vs_high_20d_uses_current_close_over_previous_highs(
    platform_client: TestClient,
) -> None:
    response = platform_client.post(
        "/api/v1/screen/execute",
        json=_platform_request(
            _predicate("close_vs_high", "gte", 1.0, window="20d", unit="ratio")
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == [
        "600010.SH",
        "000011.SZ",
    ]
    evidence = {item["symbol"]: item["evidence"] for item in payload["results"]}
    assert evidence["600010.SH"]["close_vs_high"] == pytest.approx(106.0 / 105.0)
    assert evidence["000011.SZ"]["close_vs_high"] == pytest.approx(113.0 / 112.0)


def test_volume_ratio_5d_uses_current_volume_over_previous_five_day_average(
    platform_client: TestClient,
) -> None:
    response = platform_client.post(
        "/api/v1/screen/execute",
        json=_platform_request(
            _predicate("volume_ratio", "gt", 1.5, window="5d", unit="ratio")
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == [
        "000011.SZ",
        "600010.SH",
    ]
    evidence = {item["symbol"]: item["evidence"] for item in payload["results"]}
    assert evidence["600010.SH"]["volume_ratio"] == pytest.approx(1.6)
    assert evidence["000011.SZ"]["volume_ratio"] == pytest.approx(2.0)


def test_platform_breakout_three_predicates_and_hit_constructed_sample(
    platform_client: TestClient,
) -> None:
    response = platform_client.post(
        "/api/v1/screen/execute",
        json=_platform_request(
            _predicate("close_vs_high", "gte", 1.0, window="20d", unit="ratio"),
            _predicate("volume_ratio", "gt", 1.5, window="5d", unit="ratio"),
            _predicate("amplitude_5d", "lte", 10, window="5d", unit="percent"),
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["symbol"] for item in payload["results"]] == ["600010.SH"]
    assert payload["results"][0]["evidence"] == pytest.approx(
        {
            "close_vs_high": 106.0 / 105.0,
            "volume_ratio": 1.6,
            "amplitude_5d": 10.0,
        }
    )
    receipts = payload["coverage"]["per_predicate"]
    assert [item["field_id"] for item in receipts] == [
        "close_vs_high",
        "volume_ratio",
        "amplitude_5d",
    ]
    assert all(item["executed"] is True for item in receipts)
    assert all(item["unsupported"] is False for item in receipts)


def test_runtime_source_failure_is_partial_when_another_predicate_executes(
    client: TestClient, screen_db: str
) -> None:
    conn = sqlite3.connect(screen_db)
    conn.execute("DROP TABLE fundamental_fina_indicator")
    conn.commit()
    conn.close()

    response = client.post(
        "/api/v1/screen/execute",
        json=_request(
            _predicate("close", "gt", 10, window="1d", unit="yuan"),
            _predicate("roe", "gte", 10, window="latest_quarter", unit="percent"),
        ),
    )

    assert response.status_code == 200
    assert [item["symbol"] for item in response.json()["results"]] == ["600001.SH"]
    assert response.json()["partial_failures"][0]["code"] == (
        "predicate_data_unavailable"
    )
    failed = response.json()["coverage"]["per_predicate"][1]
    assert failed["executed"] is False
    assert failed["unsupported"] is True


def test_realtime_predicate_reuses_existing_single_condition_executor(
    monkeypatch, screen_db
) -> None:
    calls: list[dict] = []

    def fake_realtime_fetcher(**kwargs):
        calls.append(kwargs)
        return {
            "upstream_status": 200,
            "fetched_at": "2026-09-04T10:00:00+08:00",
            "items": [
                {"symbol": "600001.SH", "change_percent": 6.0},
                {"symbol": "830003.BJ", "change_percent": 2.0},
            ],
        }

    monkeypatch.setattr(
        screen_routes,
        "_executor",
        ScreenExecutor(
            ScreenDataStore(screen_db),
            realtime_fetcher=fake_realtime_fetcher,
            now_fn=lambda: date(2026, 9, 4),
        ),
    )
    app = FastAPI()
    app.include_router(screen_routes.router)
    request = _request(
        _predicate(
            "realtime_price_change_pct",
            "gt",
            5,
            window="realtime",
            unit="percent",
        )
    )

    response = TestClient(app).post("/api/v1/screen/execute", json=request)

    assert response.status_code == 200
    assert [item["symbol"] for item in response.json()["results"]] == ["600001.SH"]
    assert calls == [{"q": "最新涨跌幅大于5%", "limit": 5000, "add_index": 0}]


def test_c1_screening_and_snapshot_universe_values_are_accepted(
    client: TestClient,
) -> None:
    base = _request(_predicate("close", "gt", 0, window="1d", unit="yuan"))
    screening = copy.deepcopy(base)
    screening["universe"] = {
        "mode": "screening",
        "asset_type": "stock",
        "symbols": [],
        "ref": None,
        "watchlist_id": None,
        "filters": {"market": "A"},
    }
    snapshot = copy.deepcopy(base)
    snapshot["universe"] = {
        "mode": "snapshot",
        "asset_type": "stock",
        "symbols": ["600001.SH"],
        "ref": None,
        "watchlist_id": None,
        "filters": {"market": "A"},
    }

    assert (
        client.post("/api/v1/screen/execute", json=screening).json()["coverage"][
            "scanned"
        ]
        == 3
    )
    snapshot_response = client.post("/api/v1/screen/execute", json=snapshot)
    assert snapshot_response.status_code == 200
    assert snapshot_response.json()["coverage"]["scanned"] == 1


def test_dynamic_watchlist_is_a_typed_universe_422(client: TestClient) -> None:
    request = _request(_predicate("close", "gt", 0, window="1d", unit="yuan"))
    request["universe"] = {"mode": "watchlist", "watchlist_id": 7}

    response = client.post("/api/v1/screen/execute", json=request)

    assert response.status_code == 422
    assert response.json()["error"] == "universe_resolution_failed"
    assert response.json()["empty_reason"] == "universe_unresolved"


def test_existing_get_realtime_conditions_contract_is_unchanged(monkeypatch) -> None:
    calls: list[dict] = []

    def fake_fetch(**kwargs):
        calls.append(kwargs)
        return {"source": "fake", "items": []}

    monkeypatch.setattr(realtime_routes, "fetch_realtime_conditions", fake_fetch)
    app = FastAPI()
    app.include_router(realtime_routes.router)

    response = TestClient(app).get(
        "/api/v1/realtime/conditions",
        params={"strategy": "box_breakout", "limit": 3, "add_index": 0},
    )

    assert response.status_code == 200
    assert response.json() == {"source": "fake", "items": []}
    # 路由内部传递单调时钟 deadline，不改变公开 GET 参数和响应。
    assert isinstance(calls[0].pop("deadline"), float)
    assert calls == [
        {
            "strategy": "box_breakout",
            "q": None,
            "limit": 3,
            "add_index": 0,
            "debug": False,
        }
    ]


def test_existing_get_realtime_conditions_empty_query_error_is_unchanged() -> None:
    app = FastAPI()
    app.include_router(realtime_routes.router)

    response = TestClient(app).get("/api/v1/realtime/conditions")

    assert response.status_code == 400
    assert response.json() == {
        "error": "query_is_empty",
        "message": "strategy 与 q 不能同时为空",
    }


def test_adjusted_values_fail_closed_without_complete_factors() -> None:
    bars = [
        {"close": 10.0, "adj_factor": 1.0},
        {"close": 20.0, "adj_factor": 2.0},
    ]
    assert _adjusted_values(bars, "close") == [5.0, 20.0]
    assert _adjusted_values([{"close": 10.0}, {"close": 20.0}], "close") is None
    assert (
        _adjusted_values(
            [{"close": 10.0, "adj_factor": 1.0}, {"close": 20.0}],
            "close",
        )
        is None
    )
    assert (
        _adjusted_values(
            [
                {"close": 10.0, "adj_factor": 0.0},
                {"close": 20.0, "adj_factor": 1.0},
            ],
            "close",
        )
        is None
    )


def test_drawdown_is_positive_percent_from_peak() -> None:
    bars = [
        {
            "trade_date": f"202601{index + 1:02d}",
            "close": 100.0 if index < 19 else 85.0,
            "adj_factor": 1.0,
        }
        for index in range(20)
    ]
    predicate = ScreenPredicateV1(
        field_id="drawdown",
        op="gt",
        window="20d",
        unit="percent",
        value=10,
    )
    current, _previous = _kline_metric("drawdown", predicate, bars, "20260120")
    assert current == pytest.approx(15.0)
