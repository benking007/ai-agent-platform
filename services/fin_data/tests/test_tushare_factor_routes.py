"""Tushare 因子 L1：校验、目录、缓存、分页、退避、回退与分位测试。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core._timeutil import BJ_TZ
from core.db_connection import get_connection
from factors.service import FactorCacheStore, FactorCatalog, TushareFactorService
from routes import tushare_factor_routes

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
    by_code = {item["ts_code"]: item for item in response.json()["items"]}
    assert by_code["A"]["pct_rank"] == 0.0
    assert by_code["B"]["pct_rank"] == 1.0
    assert by_code["C"]["pct_rank"] is None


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
