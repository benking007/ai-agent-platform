"""CR-04a: source-specific fallback and additive response date contract."""

from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core._timeutil import BJ_TZ
from factors.pro_tech_factors import reset_dataset_cache_for_test
from factors.service import FactorCacheStore, FactorCatalog, TushareFactorService
from routes import tushare_factor_routes


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    reset_dataset_cache_for_test()

    def make(call_fn, now):
        path = tmp_path / "catalog.json"
        path.write_bytes(
            (
                Path(__file__).parents[1] / "factors/tushare_factor_catalog.json"
            ).read_bytes()
        )
        service = TushareFactorService(
            FactorCatalog(path, call_fn=call_fn),
            FactorCacheStore(str(tmp_path / "cache.db")),
            call_fn=call_fn,
            now_fn=lambda: now,
            sleep_fn=lambda _: None,
        )
        monkeypatch.setattr(tushare_factor_routes, "_service", service)
        app = FastAPI()
        app.include_router(tushare_factor_routes.router)
        return TestClient(app)

    yield make
    reset_dataset_cache_for_test()


@pytest.mark.parametrize(
    "factor,api", [("pro_kdj_k", "stk_factor_pro"), ("pegh5", "factor_value")]
)
@pytest.mark.parametrize("code", [None, "600519.SH"])
@pytest.mark.parametrize("day,hour", [(10, 10), (10, 20), (12, 10)])
def test_fallback_uses_latest_published_source_date(
    make_client, factor, api, code, day, hour
):
    requested = f"202609{day}"
    calls = []

    def call(name, **kwargs):
        calls.append((name, kwargs))
        if name == "trade_cal":
            return [
                {"cal_date": d, "is_open": 1}
                for d in ("20260908", "20260909", requested)
            ]
        assert name == api
        assert kwargs.get("ts_code") == code
        if kwargs["trade_date"] != "20260908":
            return []
        return [
            {
                "ts_code": "600519.SH",
                "trade_date": "20260908",
                "factor_name": factor,
                "factor_value": 12,
                "kdj_k_qfq": 12,
            }
        ]

    client = make_client(call, datetime(2026, 9, day, hour, tzinfo=BJ_TZ))
    params = {"factor_name": factor, "trade_date": requested}
    if code:
        params["ts_code"] = code
    else:
        params["with_pct"] = "true"
    for _ in range(2):
        response = client.get("/api/v1/tushare/factor/value", params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["requested_date"] == body["requested_trade_date"] == requested
        assert body["data_date"] == body["as_of"] == "20260908"
        assert body["fallback"] is True
        assert body["items"][0]["trade_date"] == body["data_date"]
        if not code:
            assert "pct_rank" in body["items"][0]
    dates = [kwargs["trade_date"] for name, kwargs in calls if name == api]
    assert dates[:3] == [requested, "20260909", "20260908"]


@pytest.mark.parametrize(
    "factor,api,field",
    [
        ("pro_kdj_k", "stk_factor_pro", "kdj_k_qfq"),
        ("pegh5", "factor_value", "factor_value"),
        ("moneyflow_net", "moneyflow", "net_mf_amount"),
        ("flow_mf_dc_net", "moneyflow_dc", "net_amount"),
    ],
)
@pytest.mark.parametrize(
    "requested,code",
    [
        (None, "600519.SH"),
        ("20260910", "600519.SH"),
        ("20260910", None),
    ],
)
@pytest.mark.parametrize("empty", [False, True])
def test_date_contract_all_sources_and_cache(
    make_client, factor, api, field, requested, code, empty
):
    def call(name, **kwargs):
        if name == "trade_cal":
            return []
        assert name == api
        if empty:
            return []
        return [
            {
                "ts_code": "600519.SH",
                "trade_date": "20260910",
                "factor_name": factor,
                field: 12,
            }
        ]

    client = make_client(call, datetime(2026, 9, 10, 10, tzinfo=BJ_TZ))
    params = {"factor_name": factor}
    if code:
        params["ts_code"] = code
    if requested:
        params["trade_date"] = requested
    for index in range(2):
        response = client.get("/api/v1/tushare/factor/value", params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["requested_date"] == requested
        assert body["data_date"] == (None if empty else "20260910")
        assert body["count"] == (0 if empty else 1)
        # 全市场 moneyflow 只有一只股票，覆盖率不达标，残缺结果不缓存。
        if factor == "moneyflow_net" and not code:
            assert body["cached"] is False
            assert body["degraded"] is True
        else:
            assert body["cached"] is bool(index)
            assert "degraded" not in body
        if not empty:
            assert body["data_date"] == body["as_of"]


@pytest.mark.parametrize(
    "factor,api,field",
    [
        ("moneyflow_net", "moneyflow", "net_mf_amount"),
        ("flow_mf_dc_net", "moneyflow_dc", "net_amount"),
    ],
)
@pytest.mark.parametrize("code", [None, "600519.SH"])
def test_local_event_keep_own_lookback(make_client, factor, api, field, code):
    def call(name, **kwargs):
        assert name == api  # No generic trade_cal calls for these sources.
        if kwargs.get("trade_date") == "20260910":
            return []
        return [{"ts_code": "600519.SH", "trade_date": "20260909", field: 12}]

    client = make_client(call, datetime(2026, 9, 10, 20, tzinfo=BJ_TZ))
    params = {"factor_name": factor, "trade_date": "20260910"}
    if code:
        params["ts_code"] = code
    body = client.get("/api/v1/tushare/factor/value", params=params).json()
    assert body["requested_date"] == body["requested_trade_date"] == "20260910"
    assert body["data_date"] == body["as_of"] == "20260909"
    assert body["fallback"] is True
