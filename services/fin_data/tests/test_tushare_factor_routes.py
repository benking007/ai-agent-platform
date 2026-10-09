"""Tushare 因子 L1：校验、目录、缓存、分页、退避、回退与分位测试。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core._timeutil import BJ_TZ
from core.db_connection import get_connection
from factors.service import (
    FACTOR_CACHE_TTL_SECONDS,
    CacheEntry,
    FactorCacheStore,
    FactorCatalog,
    TushareFactorService,
    load_event_factor_catalog,
    load_market_factor_catalog,
    load_pro_factor_catalog,
)
from routes import tushare_factor_routes

PRO_COUNT = len(load_pro_factor_catalog())
EVENT_COUNT = len(load_event_factor_catalog())
MARKET_COUNT = len(load_market_factor_catalog())

LOCAL_FACTOR_NAMES = {
    "moneyflow_net",
    "margin_balance",
    "chip_winner_rate",
    "holder_number",
    "analyst_consensus",
    "pledge_ratio",
    "ma_bull_align",
    "ma_bear_align",
    "ma_tightness",
    "bb_width",
    "dist_to_252d_high",
    "dist_to_252d_low",
    "vol_compress_21_252",
    "price_mom_div",
    "price_vol_div",
    "macd_golden_cross_days",
}
LOCAL_COUNT = len(LOCAL_FACTOR_NAMES)
PRODUCTION_TUSHARE_CATALOG = (
    Path(__file__).resolve().parents[1] / "factors" / "tushare_factor_catalog.json"
)

CATALOG_ITEMS = [
    {
        "factor_name": "pegh5",
        "factor_type": "Value",
        "factor_desc": "PEGH5 官方算法全文",
        "enabled": True,
    },
    {
        "factor_name": "MACD",
        "factor_type": "Momentum",
        "factor_desc": "MACD 官方算法全文",
        "enabled": True,
    },
]


def _write_catalog(path: Path, items=None) -> None:
    path.write_text(
        json.dumps(items or CATALOG_ITEMS, ensure_ascii=False), encoding="utf-8"
    )


def _make_client(
    tmp_path: Path,
    call_fn,
    *,
    now: datetime | None = None,
    sleep_fn=lambda _seconds: None,
) -> tuple[TestClient, TushareFactorService, str]:
    catalog_path = tmp_path / "catalog.json"
    _write_catalog(catalog_path)
    db_path = str(tmp_path / "factor-cache.db")
    service = TushareFactorService(
        FactorCatalog(catalog_path, call_fn=call_fn, sleep_fn=sleep_fn),
        FactorCacheStore(db_path),
        call_fn=call_fn,
        sleep_fn=sleep_fn,
        now_fn=(lambda: now) if now is not None else None,
    )
    tushare_factor_routes._service = service
    app = FastAPI()
    app.include_router(tushare_factor_routes.router)
    return TestClient(app), service, db_path


def test_value_requires_ts_code_or_factor_name(tmp_path):
    client, _, _ = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get("/api/v1/tushare/factor/value")
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_parameters"


def test_value_rejects_unknown_factor_before_upstream(tmp_path):
    calls = []

    def fake_call(*args, **kwargs):
        calls.append((args, kwargs))
        return []

    client, _, _ = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "not_in_catalog", "trade_date": "20260904"},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "unknown_factor"
    assert calls == []


def test_value_validates_trade_date(tmp_path):
    client, _, _ = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pegh5", "trade_date": "20260231"},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_date"


def test_cache_write_hit_and_null_preserved(tmp_path):
    calls: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        calls.append((api_name, kwargs))
        assert api_name == "factor_value"
        return [
            {
                "factor_name": "pegh5",
                "ts_code": "000001.SZ",
                "trade_date": "20260904",
                "factor_value": None,
            },
            {
                "factor_name": "pegh5",
                "ts_code": "600519.SH",
                "trade_date": "20260904",
                "factor_value": 1.25,
            },
        ]

    client, _, db_path = _make_client(tmp_path, fake_call)
    params = {"factor_name": "pegh5", "trade_date": "20260904"}
    first = client.get("/api/v1/tushare/factor/value", params=params)
    second = client.get("/api/v1/tushare/factor/value", params=params)

    assert first.status_code == 200
    assert first.json()["cached"] is False
    assert first.json()["items"][0]["factor_value"] is None
    assert second.json()["cached"] is True
    assert len([call for call in calls if call[0] == "factor_value"]) == 1

    conn = get_connection(db_path=db_path)
    try:
        row = conn.execute(
            "SELECT factor_value FROM factor_cache WHERE ts_code = %s",
            ("000001.SZ",),
        ).fetchone()
        assert row["factor_value"] is None
    finally:
        conn.close()


def test_partial_stock_cache_is_not_a_full_market_hit(tmp_path):
    calls: list[dict] = []

    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        calls.append(kwargs)
        if kwargs.get("ts_code"):
            return [
                {
                    "factor_name": "pegh5",
                    "ts_code": kwargs["ts_code"],
                    "trade_date": "20260904",
                    "factor_value": 1.0,
                }
            ]
        return [
            {
                "factor_name": "pegh5",
                "ts_code": "000001.SZ",
                "trade_date": "20260904",
                "factor_value": 1.0,
            },
            {
                "factor_name": "pegh5",
                "ts_code": "600519.SH",
                "trade_date": "20260904",
                "factor_value": 2.0,
            },
        ]

    client, _, _ = _make_client(tmp_path, fake_call)
    client.get(
        "/api/v1/tushare/factor/value",
        params={
            "ts_code": "000001.SZ",
            "factor_name": "pegh5",
            "trade_date": "20260904",
        },
    )
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pegh5", "trade_date": "20260904"},
    )
    assert response.json()["cached"] is False
    assert response.json()["count"] == 2
    assert len(calls) == 2


def test_6000_limit_reloads_by_ts_code_batches_at_most_2000(tmp_path):
    factor_calls: list[dict] = []
    universe = [f"{index:06d}.SZ" for index in range(2501)]

    def fake_call(api_name, **kwargs):
        if api_name == "stock_basic":
            if kwargs["list_status"] == "L":
                return [{"ts_code": code} for code in universe]
            return []
        assert api_name == "factor_value"
        factor_calls.append(kwargs)
        codes = [code for code in kwargs.get("ts_code", "").split(",") if code]
        if not codes:
            return [
                {
                    "factor_name": "pegh5",
                    "ts_code": f"CAP{index:04d}",
                    "trade_date": "20260904",
                    "factor_value": float(index),
                }
                for index in range(6000)
            ]
        return [
            {
                "factor_name": "pegh5",
                "ts_code": code,
                "trade_date": "20260904",
                "factor_value": 1.0,
            }
            for code in codes
        ]

    client, _, _ = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pegh5", "trade_date": "20260904"},
    )
    assert response.status_code == 200
    assert response.json()["count"] == 2501
    batches = [
        len(call["ts_code"].split(",")) for call in factor_calls if call.get("ts_code")
    ]
    assert batches == [2000, 501]
    assert max(batches) <= 2000


def test_rate_limit_retries_three_times_then_succeeds(tmp_path):
    attempts = 0
    delays: list[float] = []

    def fake_call(api_name, **_kwargs):
        nonlocal attempts
        assert api_name == "factor_value"
        attempts += 1
        if attempts <= 3:
            raise RuntimeError("HTTP 429 rate limit")
        return [
            {
                "factor_name": "pegh5",
                "ts_code": "600519.SH",
                "trade_date": "20260904",
                "factor_value": 1.0,
            }
        ]

    client, _, _ = _make_client(tmp_path, fake_call, sleep_fn=delays.append)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "ts_code": "600519.SH",
            "factor_name": "pegh5",
            "trade_date": "20260904",
        },
    )
    assert response.status_code == 200
    assert attempts == 4
    assert delays == [0.25, 0.5, 1.0]


def test_rate_limit_exhaustion_is_structured_not_empty(tmp_path):
    def fake_call(api_name, **_kwargs):
        assert api_name == "factor_value"
        raise RuntimeError("HTTP 403 频率超限")

    client, _, _ = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pegh5", "trade_date": "20260904"},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "tushare_rate_limit"
    assert "items" not in response.json()


def test_today_empty_before_1900_falls_back_to_previous_open_date(tmp_path):
    calls: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        calls.append((api_name, kwargs))
        if api_name == "trade_cal":
            return [
                {"cal_date": "20260904", "is_open": 1},
                {"cal_date": "20260907", "is_open": 1},
            ]
        assert api_name == "factor_value"
        if kwargs["trade_date"] == "20260907":
            return []
        return [
            {
                "factor_name": "pegh5",
                "ts_code": "600519.SH",
                "trade_date": "20260904",
                "factor_value": None,
            }
        ]

    now = datetime(2026, 9, 7, 18, 59, tzinfo=BJ_TZ)
    client, _, _ = _make_client(tmp_path, fake_call, now=now)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pegh5", "trade_date": "20260907"},
    )
    payload = response.json()
    assert response.status_code == 200
    assert payload["as_of"] == "20260904"
    assert payload["requested_trade_date"] == "20260907"
    assert payload["fallback"] is True
    assert payload["items"][0]["factor_value"] is None
    assert any(api == "trade_cal" for api, _ in calls)


def test_today_empty_after_1900_is_not_permanently_cached(tmp_path):
    attempts = 0

    def fake_call(api_name, **_kwargs):
        nonlocal attempts
        if api_name == "trade_cal":
            return []
        assert api_name == "factor_value"
        attempts += 1
        return []

    now = datetime(2026, 9, 7, 19, 5, tzinfo=BJ_TZ)
    client, _, _ = _make_client(tmp_path, fake_call, now=now)
    params = {"factor_name": "pegh5", "trade_date": "20260907"}
    first = client.get("/api/v1/tushare/factor/value", params=params)
    second = client.get("/api/v1/tushare/factor/value", params=params)
    assert first.json()["as_of"] is None
    assert second.json()["cached"] is False
    assert attempts == 2


def test_with_pct_uses_market_snapshot_and_excludes_null(tmp_path):
    def fake_call(api_name, **_kwargs):
        assert api_name == "factor_value"
        return [
            {
                "factor_name": "pegh5",
                "ts_code": "A",
                "trade_date": "20260904",
                "factor_value": 1,
            },
            {
                "factor_name": "pegh5",
                "ts_code": "B",
                "trade_date": "20260904",
                "factor_value": 2,
            },
            {
                "factor_name": "pegh5",
                "ts_code": "C",
                "trade_date": "20260904",
                "factor_value": None,
            },
        ]

    client, _, _ = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pegh5",
            "trade_date": "20260904",
            "with_pct": "true",
        },
    )
    payload = response.json()
    by_code = {item["ts_code"]: item for item in payload["items"]}
    assert by_code["A"]["pct_rank"] == 0.0
    assert by_code["B"]["pct_rank"] == 1.0
    assert by_code["C"]["pct_rank"] is None
    assert payload["count"] == 3
    assert payload["pct_scope"] == "market"
    assert payload["pct_cross_date"] == "20260904"
    assert payload["pct_method"] == (
        "cross_sectional_rank_after_mean_plus_minus_5sigma_clip"
    )
    assert "filtered_by" not in payload
    assert "filtered_count" not in payload


def test_catalog_fresh_hit_filter_and_stale_refresh(tmp_path):
    path = tmp_path / "catalog.json"
    _write_catalog(path)
    calls: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        calls.append((api_name, kwargs))
        return [
            {
                "factor_name": "return_252d",
                "factor_type": "Momentum",
                "factor_desc": "完整算法逻辑",
            }
        ]

    catalog = FactorCatalog(path, call_fn=fake_call)
    fresh = catalog.load(factor_type="value")
    assert fresh.refreshed is False
    assert [item["factor_name"] for item in fresh.items] == ["pegh5"]
    assert calls == []

    stale_at = time.time() - 8 * 24 * 3600
    os.utime(path, (stale_at, stale_at))
    refreshed = catalog.load()
    assert refreshed.refreshed is True
    assert refreshed.items[0]["factor_name"] == "return_252d"
    assert calls[0][0] == "factor_list"
    assert calls[0][1]["asset_type"] == "STK"
    assert (
        json.loads(path.read_text(encoding="utf-8"))[0]["factor_desc"] == "完整算法逻辑"
    )


SEARCH_CATALOG_ITEMS = [
    {
        "factor_name": "pegh5",
        "factor_type": "Value",
        "factor_desc": "PEGH5 估值类官方算法全文",
        "enabled": True,
    },
    {
        "factor_name": "MACD",
        "factor_type": "Momentum",
        "factor_desc": "MACD 动量指标官方算法全文",
        "enabled": True,
    },
    {
        "factor_name": "vol_20d",
        "factor_type": "Volatility",
        "factor_desc": "20 日波动率",
        "enabled": True,
    },
]


def _make_search_client(tmp_path: Path) -> TestClient:
    catalog_path = tmp_path / "catalog.json"
    _write_catalog(catalog_path, SEARCH_CATALOG_ITEMS)
    service = TushareFactorService(
        FactorCatalog(catalog_path, call_fn=lambda *_args, **_kwargs: []),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=lambda *_args, **_kwargs: [],
        sleep_fn=lambda _seconds: None,
    )
    tushare_factor_routes._service = service
    app = FastAPI()
    app.include_router(tushare_factor_routes.router)
    return TestClient(app)


def test_list_default_keeps_full_items(tmp_path):
    client = _make_search_client(tmp_path)
    response = client.get("/api/v1/tushare/factor/list")
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == 3 + LOCAL_COUNT + PRO_COUNT + EVENT_COUNT + MARKET_COUNT
    assert payload["local_count"] == LOCAL_COUNT
    assert payload["pro_count"] == PRO_COUNT
    assert payload["event_count"] == EVENT_COUNT
    assert payload["market_count"] == MARKET_COUNT
    assert {item["factor_name"] for item in payload["items"]} >= {
        "pegh5",
        "MACD",
        "vol_20d",
        *LOCAL_FACTOR_NAMES,
    }
    assert all("factor_desc" in item for item in payload["items"])


def test_list_brief_omits_factor_desc(tmp_path):
    client = _make_search_client(tmp_path)
    response = client.get("/api/v1/tushare/factor/list", params={"brief": 1})
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == 3 + LOCAL_COUNT + PRO_COUNT + EVENT_COUNT + MARKET_COUNT
    assert payload["local_count"] == LOCAL_COUNT
    assert payload["pro_count"] == PRO_COUNT
    assert payload["event_count"] == EVENT_COUNT
    assert payload["market_count"] == MARKET_COUNT
    assert LOCAL_FACTOR_NAMES.issubset(
        {item["factor_name"] for item in payload["items"]}
    )
    for item in payload["items"]:
        assert set(item) == {"factor_name", "factor_type", "enabled"}


def test_list_q_matches_name_type_and_chinese_desc(tmp_path):
    client = _make_search_client(tmp_path)

    by_name = client.get("/api/v1/tushare/factor/list", params={"q": "macd"})
    by_name_names = {item["factor_name"] for item in by_name.json()["items"]}
    assert "MACD" in by_name_names
    assert "pro_macd_dif" in by_name_names

    by_type = client.get("/api/v1/tushare/factor/list", params={"q": "value"})
    by_type_names = [item["factor_name"] for item in by_type.json()["items"]]
    assert "pegh5" in by_type_names
    # 本地条目 desc 含「同 /factor/value」，q=value 也会命中。
    assert LOCAL_FACTOR_NAMES.issubset(set(by_type_names))

    by_momentum = client.get("/api/v1/tushare/factor/list", params={"q": "动量"})
    by_momentum_names = {item["factor_name"] for item in by_momentum.json()["items"]}
    assert "MACD" in by_momentum_names

    by_vol = client.get("/api/v1/tushare/factor/list", params={"q": "波动"})
    by_vol_names = {item["factor_name"] for item in by_vol.json()["items"]}
    assert "vol_20d" in by_vol_names


def test_list_factor_type_exact_and_stackable_with_q(tmp_path):
    client = _make_search_client(tmp_path)

    exact = client.get(
        "/api/v1/tushare/factor/list", params={"factor_type": "Momentum"}
    )
    assert [item["factor_name"] for item in exact.json()["items"]] == ["MACD"]

    unknown_type = client.get(
        "/api/v1/tushare/factor/list", params={"factor_type": "moneyflow"}
    )
    assert unknown_type.json()["count"] == 0
    assert unknown_type.json()["items"] == []

    stacked = client.get(
        "/api/v1/tushare/factor/list",
        params={"factor_type": "Momentum", "q": "动量", "brief": 1},
    )
    items = stacked.json()["items"]
    assert [item["factor_name"] for item in items] == ["MACD"]
    assert set(items[0]) == {"factor_name", "factor_type", "enabled"}

    stacked_miss = client.get(
        "/api/v1/tushare/factor/list",
        params={"factor_type": "Momentum", "q": "波动"},
    )
    assert stacked_miss.json()["count"] == 0


def test_value_openapi_documents_four_constraints(tmp_path):
    client, _, _ = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    spec = client.app.openapi()
    params = {
        item["name"]: item
        for item in spec["paths"]["/api/v1/tushare/factor/value"]["get"]["parameters"]
    }
    factor_name = params["factor_name"]["description"]
    assert "unknown_factor" in factor_name
    assert "/list" in factor_name
    assert "ma_250" in factor_name
    assert "不要猜测 moneyflow_net" not in factor_name
    assert "local_factor_not_served" not in factor_name
    assert "factor_type=Local" in factor_name
    assert "moneyflow_net" in factor_name
    assert "直接计算" in factor_name
    assert "Event" in factor_name
    assert "evt_" in factor_name
    assert "with_pct" in factor_name
    assert "至少提供一个" in params["ts_code"]["description"]
    assert "互斥" in params["trade_date"]["description"]
    assert "全市场快照" in params["with_pct"]["description"]
    assert "带 ts_code 或日期区间时返回 400" not in params["with_pct"]["description"]
    value_spec = spec["paths"]["/api/v1/tushare/factor/value"]["get"]
    value_desc = value_spec.get("description") or value_spec.get("summary") or ""
    assert "仅支持 trade_date+factor_name 全市场快照" not in value_desc

    list_spec = spec["paths"]["/api/v1/tushare/factor/list"]["get"]
    list_desc = list_spec.get("description") or list_spec.get("summary") or ""
    assert "factor_type=Local" in list_desc
    assert "moneyflow_net" in list_desc
    assert "/factor/value 不提供" not in list_desc
    assert "直接计算" in list_desc
    assert "同 /factor/value" in list_desc
    assert "Technical" in list_desc
    assert "pro_*" in list_desc
    assert "Event" in list_desc
    assert "evt_*" in list_desc


def _make_production_merge_client(tmp_path: Path) -> TestClient:
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_bytes(PRODUCTION_TUSHARE_CATALOG.read_bytes())
    service = TushareFactorService(
        FactorCatalog(catalog_path, call_fn=lambda *_args, **_kwargs: []),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=lambda *_args, **_kwargs: [],
        sleep_fn=lambda _seconds: None,
    )
    tushare_factor_routes._service = service
    app = FastAPI()
    app.include_router(tushare_factor_routes.router)
    return TestClient(app)


def test_list_merges_local_catalog_count_232_to_238(tmp_path):
    client = _make_production_merge_client(tmp_path)
    response = client.get("/api/v1/tushare/factor/list")
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == 232 + LOCAL_COUNT + PRO_COUNT + EVENT_COUNT + MARKET_COUNT
    assert payload["local_count"] == LOCAL_COUNT
    assert payload["pro_count"] == PRO_COUNT
    assert payload["event_count"] == EVENT_COUNT
    assert payload["market_count"] == MARKET_COUNT
    local_items = [
        item for item in payload["items"] if item.get("factor_type") == "Local"
    ]
    assert {item["factor_name"] for item in local_items} == LOCAL_FACTOR_NAMES
    assert all(item.get("serving") == "fin-data" for item in local_items)


def test_list_q_moneyflow_hits_local_moneyflow_net(tmp_path):
    client = _make_production_merge_client(tmp_path)
    response = client.get("/api/v1/tushare/factor/list", params={"q": "资金流"})
    payload = response.json()
    assert response.status_code == 200
    names = [item["factor_name"] for item in payload["items"]]
    assert "moneyflow_net" in names
    assert payload["local_count"] >= 1


def test_list_brief_includes_local_entries(tmp_path):
    client = _make_production_merge_client(tmp_path)
    response = client.get("/api/v1/tushare/factor/list", params={"brief": 1})
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == 232 + LOCAL_COUNT + PRO_COUNT + EVENT_COUNT + MARKET_COUNT
    assert payload["local_count"] == LOCAL_COUNT
    assert payload["pro_count"] == PRO_COUNT
    assert payload["event_count"] == EVENT_COUNT
    assert payload["market_count"] == MARKET_COUNT
    names = {item["factor_name"] for item in payload["items"]}
    assert LOCAL_FACTOR_NAMES.issubset(names)
    for item in payload["items"]:
        assert set(item) == {"factor_name", "factor_type", "enabled"}


def test_list_factor_type_local_exact_filter(tmp_path):
    client = _make_production_merge_client(tmp_path)
    response = client.get(
        "/api/v1/tushare/factor/list", params={"factor_type": "Local"}
    )
    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == LOCAL_COUNT
    assert payload["local_count"] == LOCAL_COUNT
    assert {item["factor_name"] for item in payload["items"]} == LOCAL_FACTOR_NAMES
    assert all(item["factor_type"] == "Local" for item in payload["items"])


def test_value_serves_local_factor_via_compute(tmp_path):
    calls: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        calls.append((api_name, kwargs))
        if api_name == "moneyflow":
            return [
                {
                    "ts_code": "600519.SH",
                    "trade_date": "20260909",
                    "net_mf_amount": 500,
                },
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20260909",
                    "net_mf_amount": 120,
                },
                {
                    "ts_code": "510050.SH",
                    "trade_date": "20260909",
                    "net_mf_amount": 9999,
                },
            ]
        raise AssertionError((api_name, kwargs))

    client, _, _ = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "moneyflow_net", "trade_date": "20260909"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert {item["ts_code"] for item in body["items"]} == {"000001.SZ", "600519.SH"}
    assert all(item["factor_name"] == "moneyflow_net" for item in body["items"])
    assert all("factor_value" in item for item in body["items"])
    assert "直接计算" in body["note"]
    assert body["cached"] is False
    assert body["degraded"] is True
    assert calls and calls[0][0] == "moneyflow"

    folded = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "MoneyFlow_Net", "trade_date": "20260909"},
    )
    assert folded.status_code == 200
    folded_body = folded.json()
    # 两只股票达不到交易所覆盖率下限，残缺快照不进缓存，大小写折叠仍回源计算。
    assert folded_body["cached"] is False
    assert folded_body["degraded"] is True
    assert folded_body["items"][0]["factor_name"] == "moneyflow_net"


def _pct_market_rows():
    return [
        {
            "factor_name": "pegh5",
            "ts_code": "000001.SZ",
            "trade_date": "20260904",
            "factor_value": 1,
        },
        {
            "factor_name": "pegh5",
            "ts_code": "600519.SH",
            "trade_date": "20260904",
            "factor_value": 2,
        },
        {
            "factor_name": "pegh5",
            "ts_code": "000002.SZ",
            "trade_date": "20260904",
            "factor_value": 3,
        },
        {
            "factor_name": "pegh5",
            "ts_code": "300750.SZ",
            "trade_date": "20260904",
            "factor_value": None,
        },
    ]


def test_with_pct_single_ts_code_keeps_market_rank(tmp_path):
    calls: list[dict] = []

    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        calls.append(kwargs)
        assert "ts_code" not in kwargs
        return _pct_market_rows()

    client, _, _ = _make_client(tmp_path, fake_call)
    market = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pegh5",
            "trade_date": "20260904",
            "with_pct": "true",
        },
    )
    assert market.status_code == 200
    market_body = market.json()
    market_rank = {item["ts_code"]: item["pct_rank"] for item in market_body["items"]}

    filtered = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pegh5",
            "trade_date": "20260904",
            "ts_code": "000001.sz",
            "with_pct": "true",
        },
    )
    assert filtered.status_code == 200
    body = filtered.json()
    assert body["count"] == 1
    assert body["items"][0]["ts_code"] == "000001.SZ"
    assert body["items"][0]["pct_rank"] == market_rank["000001.SZ"]
    assert body["pct_scope"] == "market"
    assert body["pct_cross_date"] == "20260904"
    assert body["filtered_by"] == "ts_code"
    assert body["filtered_count"] == 1
    assert body["cached"] is True
    assert len(calls) == 1


def test_with_pct_multiple_codes_keeps_market_ranks(tmp_path):
    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        assert "ts_code" not in kwargs
        return _pct_market_rows()

    client, _, _ = _make_client(tmp_path, fake_call)
    market = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pegh5",
            "trade_date": "20260904",
            "with_pct": "true",
        },
    ).json()
    market_rank = {item["ts_code"]: item["pct_rank"] for item in market["items"]}

    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pegh5",
            "trade_date": "20260904",
            "ts_code": "600519.sh,000002.SZ,999999.SZ",
            "with_pct": "true",
        },
    )
    assert response.status_code == 200
    body = response.json()
    codes = [item["ts_code"] for item in body["items"]]
    assert codes == ["000002.SZ", "600519.SH"]
    assert {item["ts_code"] for item in body["items"]} == {"600519.SH", "000002.SZ"}
    for item in body["items"]:
        assert item["pct_rank"] == market_rank[item["ts_code"]]
    assert body["count"] == 2
    assert body["filtered_by"] == "ts_code"
    assert body["filtered_count"] == 2
    assert body["pct_scope"] == "market"


def test_with_pct_date_range_uses_end_date_as_cross_section(tmp_path):
    calls: list[dict] = []

    def fake_call(api_name, **kwargs):
        assert api_name == "factor_value"
        calls.append(kwargs)
        assert kwargs.get("trade_date") == "20260904"
        assert "start_date" not in kwargs
        assert "end_date" not in kwargs
        assert "ts_code" not in kwargs
        return _pct_market_rows()

    client, _, _ = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "pegh5",
            "start_date": "20260901",
            "end_date": "20260904",
            "with_pct": "true",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["pct_scope"] == "market"
    assert body["pct_cross_date"] == "20260904"
    assert body["count"] == 4
    assert "filtered_by" not in body
    assert len(calls) == 1


def test_with_pct_without_any_date_still_requires_market_snapshot(tmp_path):
    client, _, _ = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "pegh5", "with_pct": "true"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "pct_requires_market_snapshot"
    assert body["error"] == "pct_requires_market_snapshot"
    assert "日期" in body["message"]
    assert "横截面" in body["message"]


def test_with_pct_missing_factor_name_is_400(tmp_path):
    client, _, _ = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "ts_code": "000001.SZ",
            "trade_date": "20260904",
            "with_pct": "true",
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_parameters"
    assert "factor_name" in response.json()["message"]


def test_value_local_factor_rejects_with_pct(tmp_path):
    client, _, _ = _make_client(tmp_path, lambda *_args, **_kwargs: [])
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={
            "factor_name": "moneyflow_net",
            "trade_date": "20260909",
            "with_pct": True,
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "local_factor_pct_unsupported"


def test_value_local_chip_market_is_explicitly_unsupported(tmp_path):
    calls = []

    def fake_call(*args, **kwargs):
        calls.append((args, kwargs))
        return []

    client, _, _ = _make_client(tmp_path, fake_call)
    response = client.get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "chip_winner_rate", "trade_date": "20260909"},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "local_factor_market_unsupported"
    assert "ts_code" in response.json()["message"]
    assert calls == []


@pytest.mark.parametrize("trade_date", [None, "20260909", "20260910"])
@pytest.mark.parametrize(
    "age,expected", [(0, True), (1799, True), (1800, False), (3600, False), (-1, False)]
)
def test_open_and_today_cache_freshness(trade_date, age, expected):
    now = datetime(2026, 9, 10, 20, tzinfo=BJ_TZ)
    service = TushareFactorService()
    query = {"trade_date": trade_date} if trade_date else {}
    entry = CacheEntry([], trade_date or "20260910", now - timedelta(seconds=age))
    assert service._can_use_cache(query, entry, now) is expected


@pytest.mark.parametrize("trade_date", [None, "20260910"])
def test_publication_window_invalidates_recent_prepublication_snapshot(trade_date):
    fetched_at = datetime(2026, 9, 10, 18, 59, tzinfo=BJ_TZ)
    entry = CacheEntry([], "20260910", fetched_at)
    query = {"trade_date": trade_date} if trade_date else {}
    service = TushareFactorService()
    assert service._can_use_cache(query, entry, fetched_at)
    assert not service._can_use_cache(query, entry, fetched_at + timedelta(minutes=1))


def test_old_open_snapshot_and_missing_timestamp_are_invalid():
    service = TushareFactorService()
    now = datetime(2026, 9, 10, 20, tzinfo=BJ_TZ)
    assert not service._can_use_cache({}, CacheEntry([], "20260901"), now)
    assert not service._can_use_cache(
        {"trade_date": "20260910"}, CacheEntry([], "20260910"), now
    )
    assert not service._can_use_cache(
        {}, CacheEntry([], "20260901", now - timedelta(days=9)), now
    )
    # 日期匹配不能豁免年龄约束，旧历史记录同样要补齐可信抓取时间。
    assert not service._can_use_cache(
        {"trade_date": "20260901"}, CacheEntry([], "20260901"), now
    )
    assert service._can_use_cache(
        {"trade_date": "20260901"}, CacheEntry([], "20260901", now), now
    )


@pytest.mark.parametrize("as_of", [None, "20260909"])
def test_today_empty_or_fallback_rechecked_after_publication(as_of):
    service = TushareFactorService()
    before = datetime(2026, 9, 10, 18, 59, tzinfo=BJ_TZ)
    after = before + timedelta(minutes=2)
    query = {"trade_date": "20260910"}
    assert service._can_use_cache(query, CacheEntry([], as_of, before), before)
    assert not service._can_use_cache(query, CacheEntry([], as_of, after), after)


@pytest.mark.parametrize("trade_date", [None, "20260910"])
def test_persistent_cache_hit_then_expiry_refetches(tmp_path, trade_date):
    calls = []
    now = [datetime(2026, 9, 10, 20, tzinfo=BJ_TZ)]

    def fake_call(api_name, **kwargs):
        calls.append(api_name)
        assert api_name == "factor_value"
        return [
            {
                "factor_name": "pegh5",
                "ts_code": "600519.SH",
                "trade_date": "20260910",
                "factor_value": float(len(calls)),
            }
        ]

    _, service, db_path = _make_client(tmp_path, fake_call, now=now[0])
    service.now_fn = lambda: now[0]
    params = {"factor_name": "pegh5", "trade_date": trade_date}
    assert service.query_values(**params)["cached"] is False
    # 新 store 对象模拟进程重建，验证 fetched_at 来自数据库而非内存。
    service.cache = FactorCacheStore(db_path)
    assert service.query_values(**params)["cached"] is True
    assert calls == ["factor_value"]
    now[0] += timedelta(seconds=FACTOR_CACHE_TTL_SECONDS)
    result = service.query_values(**params)
    assert result["cached"] is False
    assert result["items"][0]["factor_value"] == 2.0
    assert service.query_values(**params)["cached"] is True
    assert calls == ["factor_value", "factor_value"]


@pytest.mark.parametrize(
    "raw_timestamp",
    ["2026-09-10 19:59:00.000000", "2026-09-10T11:59:00+00:00", "bad-date"],
)
def test_cache_load_timestamp_parsing(tmp_path, raw_timestamp):
    store = FactorCacheStore(str(tmp_path / "cache.db"))
    query = {"factor_name": "pegh5"}
    store.store(query, [], as_of=None)
    conn = store._connect()
    try:
        conn.execute(
            "UPDATE factor_cache_requests SET fetched_at = %s", (raw_timestamp,)
        )
        conn.commit()
    finally:
        conn.close()
    entry = store.load(query)
    assert entry is not None
    now = datetime(2026, 9, 10, 20, tzinfo=BJ_TZ)
    assert TushareFactorService()._can_use_cache(query, entry, now) is (
        raw_timestamp != "bad-date"
    )
    if raw_timestamp != "bad-date":
        assert entry.fetched_at == datetime(2026, 9, 10, 11, 59, tzinfo=timezone.utc)
