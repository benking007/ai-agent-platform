"""事件/股东/资金/热度因子：目录合并、单票/全市场与 mock 上游。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core._timeutil import BJ_TZ
from factors.event_factors import (
    FACTOR_SPECS,
    FORECAST_TYPE_CODE,
    catalog_items,
    compute_event_values,
)
from factors.service import (
    FactorCacheStore,
    FactorCatalog,
    FactorError,
    TushareFactorService,
    load_event_factor_catalog,
    load_market_factor_catalog,
    load_pro_factor_catalog,
)
from routes import tushare_factor_routes

NOW = datetime(2026, 9, 9, 15, 0, tzinfo=BJ_TZ)
EVENT_CATALOG_PATH = (
    Path(__file__).resolve().parents[1] / "factors" / "event_factor_catalog.json"
)
PRODUCTION_TUSHARE_CATALOG = (
    Path(__file__).resolve().parents[1] / "factors" / "tushare_factor_catalog.json"
)
EVENT_COUNT = len(load_event_factor_catalog())
PRO_COUNT = len(load_pro_factor_catalog())
MARKET_COUNT = len(load_market_factor_catalog())
LOCAL_COUNT = 10
TUSHARE_COUNT = 232


def _compute(factor_name: str, call_fn, **kwargs):
    return compute_event_values(factor_name, call_fn=call_fn, now=NOW, **kwargs)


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


def test_event_catalog_json_matches_specs():
    payload = json.loads(EVENT_CATALOG_PATH.read_text(encoding="utf-8"))
    names = [item["factor_name"] for item in payload]
    spec_names = [name for name, _, _ in FACTOR_SPECS]
    assert len(names) == len(FACTOR_SPECS) == EVENT_COUNT == 24
    assert names == spec_names
    generated = {item["factor_name"]: item for item in catalog_items()}
    for item in payload:
        assert item["factor_type"] in {"Event", "Holder", "Flow", "Heat"}
        assert item["enabled"] is True
        assert item["serving"] == "fin-data"
        assert generated[item["factor_name"]]["factor_desc"] == item["factor_desc"]


def test_list_merges_count_316_to_340(tmp_path):
    client = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get("/api/v1/tushare/factor/list")
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == (
        TUSHARE_COUNT + LOCAL_COUNT + PRO_COUNT + EVENT_COUNT + MARKET_COUNT
    )
    assert payload["count"] == 357
    assert payload["local_count"] == LOCAL_COUNT
    assert payload["pro_count"] == PRO_COUNT
    assert payload["event_count"] == EVENT_COUNT
    names = {item["factor_name"] for item in payload["items"]}
    assert "evt_forecast_np_chg" in names
    assert "flow_mf_dc_net" in names
    assert "heat_ths_rank" in names


def test_list_factor_type_event_and_q(tmp_path):
    client = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    typed = client.get("/api/v1/tushare/factor/list", params={"factor_type": "Event"})
    assert typed.status_code == 200
    assert {item["factor_type"] for item in typed.json()["items"]} == {"Event"}
    assert typed.json()["event_count"] == 3

    searched = client.get("/api/v1/tushare/factor/list", params={"q": "回购"})
    names = {item["factor_name"] for item in searched.json()["items"]}
    assert "act_repurchase_amt_90d" in names


def test_forecast_type_and_np_chg_single_and_market():
    def call_fn(api_name, **kwargs):
        assert api_name == "forecast"
        if kwargs.get("ts_code") == "600519.SH":
            return [
                {
                    "ts_code": "600519.SH",
                    "ann_date": "20250113",
                    "type": "略增",
                    "p_change_min": 10.0,
                    "p_change_max": 20.0,
                },
                {
                    "ts_code": "600519.SH",
                    "ann_date": "20260715",
                    "type": "预增",
                    "p_change_min": 14.0,
                    "p_change_max": 16.0,
                },
            ]
        assert kwargs.get("ann_date") == "20260909"
        return [
            {
                "ts_code": "000007.SZ",
                "ann_date": "20260909",
                "type": "首亏",
                "p_change_min": -20.0,
                "p_change_max": -10.0,
            }
        ]

    single_type = _compute(
        "evt_forecast_type",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert single_type[0]["factor_value"] == FORECAST_TYPE_CODE["预增"]
    assert single_type[0]["trade_date"] == "20260715"

    single_chg = _compute(
        "evt_forecast_np_chg",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert single_chg[0]["factor_value"] == 15.0

    market = _compute("evt_forecast_type", call_fn, trade_date="20260909")
    assert market[0]["ts_code"] == "000007.SZ"
    assert market[0]["factor_value"] == FORECAST_TYPE_CODE["首亏"]


def test_express_yoy_and_rejects_market():
    def call_fn(api_name, **kwargs):
        assert api_name == "express"
        assert kwargs["ts_code"] == "000001.SZ"
        return [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20230117",
                "n_income": 45516000000.0,
                "yoy_net_profit": 36336000000.0,
            }
        ]

    rows = _compute(
        "evt_express_np_yoy",
        call_fn,
        ts_codes=["000001.SZ"],
        trade_date="20260909",
    )
    assert rows[0]["factor_value"] == pytest.approx((45516 / 36336 - 1) * 100.0)

    with pytest.raises(FactorError) as exc:
        _compute("evt_express_np_yoy", call_fn, trade_date="20260909")
    assert exc.value.code == "event_factor_market_unsupported"


def test_holder_net_ratio_signs_and_zero_default():
    def call_fn(api_name, **kwargs):
        assert api_name == "stk_holdertrade"
        return [
            {
                "ts_code": "000001.SZ",
                "ann_date": "20260801",
                "in_de": "IN",
                "change_ratio": 0.5,
            },
            {
                "ts_code": "000001.SZ",
                "ann_date": "20260901",
                "in_de": "DE",
                "change_ratio": 0.2,
            },
            {
                "ts_code": "000001.SZ",
                "ann_date": "20250101",
                "in_de": "IN",
                "change_ratio": 9.0,
            },
        ]

    rows = _compute(
        "act_holder_net_ratio_90d",
        call_fn,
        ts_codes=["000001.SZ"],
        trade_date="20260909",
    )
    assert rows[0]["factor_value"] == pytest.approx(0.3)

    empty = _compute(
        "act_holder_net_ratio_90d",
        lambda *_a, **_k: [],
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert empty[0]["factor_value"] == 0.0


def test_chip_conc_hhi_and_rejects_market():
    def call_fn(api_name, **kwargs):
        assert api_name == "cyq_chips"
        return [
            {"ts_code": "600519.SH", "trade_date": "20260908", "percent": 40.0},
            {"ts_code": "600519.SH", "trade_date": "20260908", "percent": 60.0},
            {"ts_code": "600519.SH", "trade_date": "20260909", "percent": 100.0},
        ]

    rows = _compute(
        "flow_chip_conc",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert rows[0]["factor_value"] == 100.0

    with pytest.raises(FactorError) as exc:
        _compute("flow_chip_conc", call_fn, trade_date="20260909")
    assert exc.value.code == "event_factor_market_unsupported"


def test_moneyflow_dc_single_and_market_rollback():
    def call_fn(api_name, **kwargs):
        assert api_name == "moneyflow_dc"
        if kwargs.get("ts_code") == "600519.SH":
            return [
                {
                    "ts_code": "600519.SH",
                    "trade_date": "20260909",
                    "net_amount": -37405.16,
                }
            ]
        if kwargs.get("trade_date") == "20260909":
            return []
        return [
            {"ts_code": "000001.SZ", "trade_date": "20260908", "net_amount": 120.0},
            {"ts_code": "510050.SH", "trade_date": "20260908", "net_amount": 1.0},
        ]

    single = _compute(
        "flow_mf_dc_net",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert single[0]["factor_value"] == -37405.16

    market = _compute("flow_mf_dc_net", call_fn, trade_date="20260909")
    assert {row["ts_code"] for row in market} == {"000001.SZ"}
    assert market[0]["trade_date"] == "20260908"


def test_limit_up_count_and_surv_market_unsupported():
    def call_fn(api_name, **kwargs):
        if api_name == "limit_list_d":
            return [
                {"ts_code": "000019.SZ", "trade_date": "20260901", "limit": "U"},
                {"ts_code": "000019.SZ", "trade_date": "20260909", "limit": "U"},
                {"ts_code": "000019.SZ", "trade_date": "20260909", "limit": "Z"},
            ]
        raise AssertionError(api_name)

    rows = _compute(
        "heat_limit_up_cnt_20d",
        call_fn,
        ts_codes=["000019.SZ"],
        trade_date="20260909",
    )
    assert rows[0]["factor_value"] == 2.0

    with pytest.raises(FactorError) as exc:
        _compute("heat_surv_cnt_90d", lambda *_a, **_k: [], trade_date="20260909")
    assert exc.value.code == "event_factor_market_unsupported"


def test_auction_premium_and_ths_rank():
    def call_fn(api_name, **kwargs):
        if api_name == "stk_auction":
            return [
                {
                    "ts_code": "600519.SH",
                    "trade_date": "20260909",
                    "price": 1310.0,
                    "pre_close": 1300.0,
                    "amount": 1_000_000.0,
                }
            ]
        if api_name == "ths_hot":
            return [
                {
                    "ts_code": "600127.SH",
                    "trade_date": "20260909",
                    "rank": 1,
                    "hot": 500.0,
                }
            ]
        raise AssertionError(api_name)

    prem = _compute(
        "heat_auction_prem",
        call_fn,
        ts_codes=["600519.SH"],
        trade_date="20260909",
    )
    assert prem[0]["factor_value"] == pytest.approx(10.0 / 1300.0 * 100.0)

    ranked = _compute("heat_ths_rank", call_fn, trade_date="20260909")
    assert ranked[0]["ts_code"] == "600127.SH"
    assert ranked[0]["factor_value"] == 1.0


def test_value_route_serves_event_factor(tmp_path):
    def fake_call(api_name, **kwargs):
        assert api_name == "moneyflow_dc"
        return [
            {
                "ts_code": "600519.SH",
                "trade_date": "20260909",
                "net_amount": -100.0,
            }
        ]

    client = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "flow_mf_dc_net",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0]["factor_value"] == -100.0
    assert "事件" in body["note"] or "直接计算" in body["note"]
