"""pro_* 技术因子：目录合并、过滤与 /value 单票/全市场（mock 上游）。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from factors.pro_tech_factors import (
    PRO_FACTOR_SPECS,
    PRO_FIELD_MAP,
    catalog_items,
    reset_dataset_cache_for_test,
)
from factors.service import (
    FactorCacheStore,
    FactorCatalog,
    TushareFactorService,
    load_event_factor_catalog,
    load_market_factor_catalog,
    load_pro_factor_catalog,
)
from routes import tushare_factor_routes

PRODUCTION_TUSHARE_CATALOG = (
    Path(__file__).resolve().parents[1] / "factors" / "tushare_factor_catalog.json"
)
PRO_CATALOG_PATH = (
    Path(__file__).resolve().parents[1] / "factors" / "pro_factor_catalog.json"
)
PRO_COUNT = len(load_pro_factor_catalog())
EVENT_COUNT = len(load_event_factor_catalog())
MARKET_COUNT = len(load_market_factor_catalog())
LOCAL_COUNT = 10
TUSHARE_COUNT = 232


def _make_client(tmp_path: Path, call_fn) -> TestClient:
    reset_dataset_cache_for_test()
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_bytes(PRODUCTION_TUSHARE_CATALOG.read_bytes())
    service = TushareFactorService(
        FactorCatalog(catalog_path, call_fn=call_fn),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=call_fn,
        sleep_fn=lambda _seconds: None,
    )
    tushare_factor_routes._service = service
    app = FastAPI()
    app.include_router(tushare_factor_routes.router)
    return TestClient(app)


def test_pro_catalog_json_matches_field_map():
    payload = json.loads(PRO_CATALOG_PATH.read_text(encoding="utf-8"))
    names = [item["factor_name"] for item in payload]
    assert len(names) == len(PRO_FIELD_MAP) == PRO_COUNT == 78
    assert set(names) == set(PRO_FIELD_MAP)
    generated = {item["factor_name"]: item for item in catalog_items()}
    for item in payload:
        assert item["factor_type"] == "Technical"
        assert item["enabled"] is True
        assert item["serving"] == "fin-data"
        assert "stk_factor_pro" in item["factor_desc"]
        assert item["factor_name"] in generated
        assert generated[item["factor_name"]]["factor_desc"] == item["factor_desc"]
    assert {field for _, field, _, _ in PRO_FACTOR_SPECS} == set(PRO_FIELD_MAP.values())


def test_list_merges_count_238_to_316(tmp_path):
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
    assert "pro_macd_dif" in names
    assert "pro_kdj_k" in names
    technical = [
        item for item in payload["items"] if item["factor_type"] == "Technical"
    ]
    assert len(technical) == PRO_COUNT
    assert all(item.get("serving") == "fin-data" for item in technical)


def test_list_q_macd_hits_pro_macd_dif(tmp_path):
    client = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get("/api/v1/tushare/factor/list", params={"q": "macd"})
    payload = response.json()
    assert response.status_code == 200
    names = [item["factor_name"] for item in payload["items"]]
    assert "pro_macd_dif" in names
    assert payload["pro_count"] >= 1


def test_list_factor_type_technical(tmp_path):
    client = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get(
        "/api/v1/tushare/factor/list", params={"factor_type": "Technical"}
    )
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == PRO_COUNT
    assert payload["pro_count"] == PRO_COUNT
    assert payload["local_count"] == 0
    assert {item["factor_name"] for item in payload["items"]} == set(PRO_FIELD_MAP)
    assert all(item["factor_type"] == "Technical" for item in payload["items"])


def _pro_row(ts_code: str, trade_date: str, **fields):
    return {"ts_code": ts_code, "trade_date": trade_date, **fields}


def test_value_single_stock_pro_macd_dif(tmp_path):
    calls: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        calls.append((api_name, kwargs))
        assert api_name == "stk_factor_pro"
        assert kwargs["ts_code"] == "600519.SH"
        assert kwargs["trade_date"] == "20260909"
        return [
            _pro_row(
                "600519.SH",
                "20260909",
                macd_dif_qfq=12.5,
                kdj_k_qfq=70.1,
            ),
            _pro_row("00700.HK", "20260909", macd_dif_qfq=1.0),
        ]

    client = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pro_macd_dif",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["items"][0] == {
        "factor_name": "pro_macd_dif",
        "ts_code": "600519.SH",
        "trade_date": "20260909",
        "factor_value": 12.5,
    }
    assert "stk_factor_pro" in body["note"]
    assert calls and calls[0][0] == "stk_factor_pro"

    folded = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "PRO_MACD_DIF",
            "ts_code": "600519.SH",
            "trade_date": "20260909",
        },
    )
    assert folded.status_code == 200
    assert folded.json()["cached"] is True
    assert folded.json()["items"][0]["factor_name"] == "pro_macd_dif"


def test_value_market_pro_kdj_k_and_dataset_cache(tmp_path):
    calls: list[str] = []

    def fake_call(api_name, **kwargs):
        assert api_name == "stk_factor_pro"
        calls.append(kwargs.get("trade_date") or "")
        assert not kwargs.get("ts_code")
        return [
            _pro_row("000001.SZ", "20260909", kdj_k_qfq=55.0, macd_dif_qfq=1.2),
            _pro_row("600519.SH", "20260909", kdj_k_qfq=80.5, macd_dif_qfq=3.4),
            _pro_row("510050.SH", "20260909", kdj_k_qfq=10.0, macd_dif_qfq=0.1),
        ]

    client = _make_client(tmp_path, fake_call)
    first = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pro_kdj_k", "trade_date": "20260909"},
    )
    assert first.status_code == 200
    body = first.json()
    assert body["cached"] is False
    assert {item["ts_code"] for item in body["items"]} == {"000001.SZ", "600519.SH"}
    by_code = {item["ts_code"]: item["factor_value"] for item in body["items"]}
    assert by_code["600519.SH"] == 80.5
    assert all(item["factor_name"] == "pro_kdj_k" for item in body["items"])

    other = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pro_macd_dif", "trade_date": "20260909"},
    )
    assert other.status_code == 200
    assert {item["factor_value"] for item in other.json()["items"]} == {1.2, 3.4}
    assert calls == ["20260909"]


def test_value_pro_with_pct_market_snapshot(tmp_path):
    def fake_call(api_name, **_kwargs):
        assert api_name == "stk_factor_pro"
        return [
            _pro_row("000001.SZ", "20260909", kdj_k_qfq=10.0),
            _pro_row("600519.SH", "20260909", kdj_k_qfq=90.0),
            _pro_row("000002.SZ", "20260909", kdj_k_qfq=None),
        ]

    client = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pro_kdj_k",
            "trade_date": "20260909",
            "with_pct": "true",
        },
    )
    assert response.status_code == 200
    by_code = {item["ts_code"]: item for item in response.json()["items"]}
    assert by_code["000001.SZ"]["pct_rank"] == 0.0
    assert by_code["600519.SH"]["pct_rank"] == 1.0
    assert by_code["000002.SZ"]["pct_rank"] is None
    assert (
        response.json()["pct_method"]
        == "cross_sectional_rank_after_mean_plus_minus_5sigma_clip"
    )


def test_value_unknown_pro_name_is_404(tmp_path):
    calls = []

    def fake_call(*args, **kwargs):
        calls.append((args, kwargs))
        return []

    client = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pro_not_a_factor", "trade_date": "20260909"},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "unknown_factor"
    assert calls == []
