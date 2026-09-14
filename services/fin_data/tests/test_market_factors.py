"""市场级因子：口径、边界、with_pct 拒绝、不传日期默认最近交易日。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core._timeutil import BJ_TZ
from factors.market_factors import (
    FACTOR_SPECS,
    MARKET_FACTOR_KEYS,
    MARKET_TS_CODE,
    catalog_items,
    classify_daily_breadth,
    compute_breadth_series,
    compute_limit_series,
    compute_market_agg_values,
    compute_market_values,
    compute_moneyflow_series,
)
from factors.service import (
    FactorCacheStore,
    FactorCatalog,
    FactorError,
    TushareFactorService,
    load_event_factor_catalog,
    load_local_factor_catalog,
    load_market_factor_catalog,
    load_pro_factor_catalog,
)
from routes import tushare_factor_routes

NOW = datetime(2026, 9, 11, 15, 0, tzinfo=BJ_TZ)
MARKET_CATALOG_PATH = (
    Path(__file__).resolve().parents[1] / "factors" / "market_factor_catalog.json"
)
PRODUCTION_TUSHARE_CATALOG = (
    Path(__file__).resolve().parents[1] / "factors" / "tushare_factor_catalog.json"
)
MARKET_COUNT = len(load_market_factor_catalog())
LOCAL_COUNT = len(load_local_factor_catalog())
PRO_COUNT = len(load_pro_factor_catalog())
EVENT_COUNT = len(load_event_factor_catalog())
TUSHARE_COUNT = 232


def _daily(date: str, rows: list[tuple[str, float | None, float | None]]) -> dict:
    return {
        "items": [
            {
                "ts_code": code,
                "trade_date": date,
                "pct_chg": pct,
                "vol": vol,
            }
            for code, pct, vol in rows
        ]
    }


def _index_payload(*dates: str) -> list[dict]:
    return [{"ts_code": "000001.SH", "trade_date": day} for day in dates]


def _compute(factor_name: str, call_fn, **kwargs):
    return compute_market_values(factor_name, call_fn=call_fn, now=NOW, **kwargs)


def _make_client(tmp_path: Path, call_fn) -> TestClient:
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_bytes(PRODUCTION_TUSHARE_CATALOG.read_bytes())
    service = TushareFactorService(
        FactorCatalog(catalog_path, call_fn=call_fn),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=call_fn,
        sleep_fn=lambda _seconds: None,
        now_fn=lambda: NOW,
    )
    tushare_factor_routes._service = service
    app = FastAPI()
    app.include_router(tushare_factor_routes.router)
    return TestClient(app)


def test_market_catalog_json_matches_specs():
    payload = json.loads(MARKET_CATALOG_PATH.read_text(encoding="utf-8"))
    names = [item["factor_name"] for item in payload]
    spec_names = [name for name, _, _ in FACTOR_SPECS]
    assert len(names) == len(FACTOR_SPECS) == MARKET_COUNT == 13
    assert names == spec_names
    generated = {item["factor_name"]: item for item in catalog_items()}
    for item in payload:
        assert item["factor_type"] == "Market"
        assert item["enabled"] is True
        assert item["serving"] == "fin-data"
        assert generated[item["factor_name"]]["factor_desc"] == item["factor_desc"]
        assert "单位" in item["factor_desc"]
        assert "无个股横截面分位" in item["factor_desc"]


def test_list_merges_market_catalog(tmp_path):
    client = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get("/api/v1/tushare/factor/list")
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == (
        TUSHARE_COUNT + LOCAL_COUNT + PRO_COUNT + EVENT_COUNT + MARKET_COUNT
    )
    assert payload["count"] == 363
    assert payload["market_count"] == MARKET_COUNT
    names = {item["factor_name"] for item in payload["items"]}
    assert MARKET_FACTOR_KEYS <= names
    typed = client.get("/api/v1/tushare/factor/list", params={"factor_type": "Market"})
    assert typed.status_code == 200
    assert typed.json()["count"] == 13
    assert typed.json()["market_count"] == 13
    assert {item["factor_type"] for item in typed.json()["items"]} == {"Market"}


def test_limit_counts_height_boards_and_rates():
    payload = {
        "items": [
            {
                "trade_date": "20260911",
                "ts_code": "000001.SZ",
                "limit": "U",
                "limit_times": 1,
            },
            {
                "trade_date": "20260911",
                "ts_code": "000002.SZ",
                "limit": "U",
                "limit_times": 3,
            },
            {"trade_date": "20260911", "ts_code": "000003.SZ", "limit": "Z"},
            {"trade_date": "20260911", "ts_code": "000004.SZ", "limit": "D"},
            {
                "trade_date": "20260910",
                "ts_code": "000005.SZ",
                "limit": "U",
                "limit_times": 2,
            },
        ]
    }
    dates = ["20260910", "20260911"]
    up = dict(compute_limit_series("mkt_limit_up_cnt", payload, trading_dates=dates))
    down = dict(
        compute_limit_series("mkt_limit_down_cnt", payload, trading_dates=dates)
    )
    height = dict(
        compute_limit_series("mkt_limit_height", payload, trading_dates=dates)
    )
    boards = dict(
        compute_limit_series("mkt_limit_board_cnt", payload, trading_dates=dates)
    )
    broken = dict(
        compute_limit_series("mkt_limit_break_rate", payload, trading_dates=dates)
    )
    sealed = dict(
        compute_limit_series("mkt_limit_seal_rate", payload, trading_dates=dates)
    )
    assert up["20260911"] == 2.0
    assert down["20260911"] == 1.0
    assert height["20260911"] == 3.0
    assert boards["20260911"] == 1.0
    assert broken["20260911"] == pytest.approx(1.0 / 3.0)
    assert sealed["20260911"] == pytest.approx(2.0 / 3.0)
    assert up["20260910"] == 1.0
    assert boards["20260910"] == 1.0


def test_no_limit_up_is_zero_count_but_height_and_rate_missing():
    payload = {
        "items": [{"trade_date": "20260911", "ts_code": "000001.SZ", "limit": "D"}]
    }
    dates = ["20260911"]
    assert compute_limit_series("mkt_limit_up_cnt", payload, trading_dates=dates) == [
        ("20260911", 0.0)
    ]
    assert compute_limit_series("mkt_limit_down_cnt", payload, trading_dates=dates) == [
        ("20260911", 1.0)
    ]
    assert compute_limit_series("mkt_limit_height", payload, trading_dates=dates) == []
    assert (
        compute_limit_series("mkt_limit_break_rate", payload, trading_dates=dates) == []
    )
    assert (
        compute_limit_series("mkt_limit_seal_rate", payload, trading_dates=dates) == []
    )
    assert compute_limit_series(
        "mkt_limit_board_cnt", payload, trading_dates=dates
    ) == [("20260911", 0.0)]


def test_empty_limit_payload_without_calendar_is_missing():
    assert compute_limit_series("mkt_limit_up_cnt", {"items": []}) == []


def test_payload_items_reads_dataframe_like_to_dict():
    class _Frame:
        def to_dict(self, orient="records"):
            assert orient == "records"
            return [
                {
                    "trade_date": "20260911",
                    "limit": "U",
                    "limit_times": 2,
                    "ts_code": "1",
                }
            ]

    assert compute_limit_series(
        "mkt_limit_up_cnt", _Frame(), trading_dates=["20260911"]
    ) == [("20260911", 1.0)]


def test_advance_decline_flat_and_halt_excluded():
    payload = _daily(
        "20260911",
        [
            ("000001.SZ", 1.2, 100),
            ("000002.SZ", -0.5, 80),
            ("000003.SZ", 0.0, 50),
            ("000004.SZ", 2.0, 0),
            ("000005.SZ", -1.0, None),
        ],
    )
    assert classify_daily_breadth(payload) == ("20260911", 1, 1, 1)
    assert compute_breadth_series("mkt_adv_cnt", [payload]) == [("20260911", 1.0)]
    assert compute_breadth_series("mkt_dec_cnt", [payload]) == [("20260911", 1.0)]
    assert compute_breadth_series("mkt_flat_cnt", [payload]) == [("20260911", 1.0)]


def test_empty_or_all_halted_day_is_missing():
    empty = _daily("20260911", [])
    halted = _daily("20260911", [("000001.SZ", 0.0, 0), ("000002.SZ", 1.0, 0)])
    assert classify_daily_breadth(empty) is None
    assert classify_daily_breadth(halted) is None
    assert compute_breadth_series("mkt_adv_cnt", [empty, halted]) == []


def test_adl_is_window_cumsum():
    day1 = _daily(
        "20260910",
        [("000001.SZ", 1.0, 10), ("000002.SZ", -1.0, 10), ("000003.SZ", 1.0, 10)],
    )
    day2 = _daily(
        "20260911",
        [("000001.SZ", -1.0, 10), ("000002.SZ", -1.0, 10), ("000003.SZ", -1.0, 10)],
    )
    values = dict(compute_breadth_series("mkt_adl", [day2, day1]))
    assert values["20260910"] == 1.0
    assert values["20260911"] == 1.0 - 3.0


def test_large_is_elg_plus_lg_and_missing_leg_is_gap():
    payload = {
        "items": [
            {
                "trade_date": "20260911",
                "buy_elg_amount": -100.0,
                "buy_lg_amount": -50.0,
                "buy_md_amount": 20.0,
                "buy_sm_amount": 80.0,
            },
            {
                "trade_date": "20260910",
                "buy_elg_amount": 10.0,
                "buy_md_amount": 1.0,
                "buy_sm_amount": 2.0,
            },
        ]
    }
    large = dict(compute_moneyflow_series("mkt_mf_lg_net", payload))
    mid = dict(compute_moneyflow_series("mkt_mf_md_net", payload))
    small = dict(compute_moneyflow_series("mkt_mf_sm_net", payload))
    assert large["20260911"] == -150.0
    assert "20260910" not in large
    assert mid["20260911"] == 20.0
    assert small["20260910"] == 2.0


def test_dispatch_covers_all_market_keys():
    limit_payload = {
        "items": [
            {"trade_date": "20260911", "limit": "U", "limit_times": 2, "ts_code": "1"},
            {"trade_date": "20260911", "limit": "Z", "ts_code": "2"},
        ]
    }
    daily = _daily("20260911", [("000001.SZ", 1.0, 10), ("000002.SZ", -1.0, 10)])
    money = {
        "items": [
            {
                "trade_date": "20260911",
                "buy_elg_amount": 1.0,
                "buy_lg_amount": 2.0,
                "buy_md_amount": 3.0,
                "buy_sm_amount": 4.0,
            }
        ]
    }
    for key in MARKET_FACTOR_KEYS:
        values = compute_market_agg_values(
            key,
            limit_payload=limit_payload,
            daily_payloads=[daily],
            moneyflow_payload=money,
            trading_dates=["20260911"],
        )
        assert values, key


def _limit_call_fn(api_name, **kwargs):
    if api_name == "index_daily":
        return _index_payload("20260910", "20260911")
    if api_name == "limit_list_d":
        return [
            {
                "trade_date": "20260911",
                "ts_code": "000001.SZ",
                "limit": "U",
                "limit_times": 1,
            },
            {
                "trade_date": "20260911",
                "ts_code": "000002.SZ",
                "limit": "U",
                "limit_times": 3,
            },
            {"trade_date": "20260911", "ts_code": "000003.SZ", "limit": "Z"},
            {"trade_date": "20260911", "ts_code": "000004.SZ", "limit": "D"},
        ]
    raise AssertionError((api_name, kwargs))


def test_value_single_row_empty_ts_code_and_ignores_stock():
    rows = _compute(
        "mkt_limit_up_cnt",
        _limit_call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260911",
    )
    assert rows == [
        {
            "factor_name": "mkt_limit_up_cnt",
            "ts_code": MARKET_TS_CODE,
            "trade_date": "20260911",
            "factor_value": 2.0,
        }
    ]
    assert MARKET_TS_CODE == ""


def test_explicit_no_limit_up_returns_zero_not_missing():
    def call_fn(api_name, **kwargs):
        if api_name == "index_daily":
            return _index_payload("20260911")
        if api_name == "limit_list_d":
            return [{"trade_date": "20260911", "limit": "D", "ts_code": "000001.SZ"}]
        raise AssertionError((api_name, kwargs))

    rows = _compute("mkt_limit_up_cnt", call_fn, trade_date="20260911")
    assert rows[0]["factor_value"] == 0.0
    assert _compute("mkt_limit_height", call_fn, trade_date="20260911") == []
    assert _compute("mkt_limit_break_rate", call_fn, trade_date="20260911") == []


def test_non_trading_day_limit_count_is_missing_not_zero():
    def call_fn(api_name, **kwargs):
        if api_name == "index_daily":
            return _index_payload("20260911")
        if api_name == "limit_list_d":
            return []
        raise AssertionError((api_name, kwargs))

    assert _compute("mkt_limit_up_cnt", call_fn, trade_date="20260912") == []


def test_without_date_defaults_to_latest_index_session():
    calls: list[str] = []

    def call_fn(api_name, **kwargs):
        calls.append(api_name)
        if api_name == "index_daily":
            return _index_payload("20260910", "20260911")
        if api_name == "limit_list_d":
            assert kwargs.get("start_date") == "20260911"
            return [
                {
                    "trade_date": "20260911",
                    "limit": "U",
                    "limit_times": 2,
                    "ts_code": "1",
                }
            ]
        raise AssertionError((api_name, kwargs))

    rows = _compute("mkt_limit_board_cnt", call_fn)
    assert rows == [
        {
            "factor_name": "mkt_limit_board_cnt",
            "ts_code": "",
            "trade_date": "20260911",
            "factor_value": 1.0,
        }
    ]
    assert calls.count("index_daily") == 1


def test_without_date_errors_when_index_empty():
    def call_fn(api_name, **kwargs):
        if api_name == "index_daily":
            return []
        raise AssertionError((api_name, kwargs))

    with pytest.raises(FactorError) as exc:
        _compute("mkt_adv_cnt", call_fn)
    assert exc.value.code == "market_factor_unavailable"
    assert exc.value.status_code == 503
    assert "无法解析最近可用交易日" in exc.value.message


def test_without_date_height_missing_is_structured_error_not_empty():
    def call_fn(api_name, **kwargs):
        if api_name == "index_daily":
            return _index_payload("20260911")
        if api_name == "limit_list_d":
            return [{"trade_date": "20260911", "limit": "D", "ts_code": "1"}]
        raise AssertionError((api_name, kwargs))

    with pytest.raises(FactorError) as exc:
        _compute("mkt_limit_height", call_fn)
    assert exc.value.code == "market_factor_unavailable"
    assert "无有效读数" in exc.value.message


def test_range_dates_rejected():
    with pytest.raises(FactorError) as exc:
        _compute(
            "mkt_adv_cnt",
            lambda *_a, **_k: [],
            start_date="20260901",
            end_date="20260911",
        )
    assert exc.value.code == "invalid_parameters"
    assert "仅支持 trade_date" in exc.value.message


def test_value_http_without_ts_code(tmp_path):
    client = _make_client(tmp_path, _limit_call_fn)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_limit_up_cnt", "trade_date": "20260911"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["ts_code"] == ""
    assert body["items"][0]["factor_value"] == 2.0
    assert "市场级因子" in body["note"]


def test_value_http_without_date_returns_latest(tmp_path):
    client = _make_client(tmp_path, _limit_call_fn)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_limit_down_cnt"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["trade_date"] == "20260911"
    assert body["items"][0]["factor_value"] == 1.0


def test_value_http_without_date_structured_error_not_empty(tmp_path):
    def call_fn(api_name, **kwargs):
        if api_name == "index_daily":
            return []
        return []

    client = _make_client(tmp_path, call_fn)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_adv_cnt"},
    )
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "market_factor_unavailable"
    assert body["error"] == "market_factor_unavailable"
    assert "items" not in body


def test_market_with_pct_rejected(tmp_path):
    client = _make_client(tmp_path, lambda *_a, **_k: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "mkt_limit_up_cnt",
            "trade_date": "20260911",
            "with_pct": "true",
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "market_factor_pct_unsupported"
    assert "市场级因子无个股横截面分位" in body["message"]
    assert "items" not in body


def test_market_with_pct_without_date_still_rejected(tmp_path):
    client = _make_client(tmp_path, lambda *_a, **_k: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_adl", "with_pct": True},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "market_factor_pct_unsupported"


def test_breadth_and_moneyflow_http(tmp_path):
    def call_fn(api_name, **kwargs):
        if api_name == "index_daily":
            return _index_payload("20260910", "20260911")
        if api_name == "daily":
            session = kwargs.get("trade_date")
            if session == "20260910":
                return _daily(
                    "20260910",
                    [("000001.SZ", 1.0, 10), ("000002.SZ", -1.0, 10)],
                )["items"]
            return _daily(
                "20260911",
                [
                    ("000001.SZ", 1.2, 100),
                    ("000002.SZ", -0.5, 80),
                    ("000003.SZ", 0.0, 50),
                    ("000004.SZ", 2.0, 0),
                ],
            )["items"]
        if api_name == "moneyflow_mkt_dc":
            return [
                {
                    "trade_date": "20260911",
                    "buy_elg_amount": -100.0,
                    "buy_lg_amount": -50.0,
                    "buy_md_amount": 20.0,
                    "buy_sm_amount": 80.0,
                }
            ]
        raise AssertionError((api_name, kwargs))

    client = _make_client(tmp_path, call_fn)
    adv = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_adv_cnt", "trade_date": "20260911"},
    ).json()
    assert adv["items"][0]["factor_value"] == 1.0
    adl = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_adl", "trade_date": "20260911"},
    ).json()
    assert adl["items"][0]["factor_value"] == 0.0
    large = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "mkt_mf_lg_net", "trade_date": "20260911"},
    ).json()
    assert large["items"][0]["factor_value"] == -150.0
