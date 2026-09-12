"""取值类 4xx 结构化错误契约：supported / did_you_mean / hint。"""

from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.error_contract import closest_supported, value_error_body
from gold_factors.factor_core import FACTOR_KEYS


def _client_for(router) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_closest_supported_is_conservative():
    gold = list(FACTOR_KEYS)
    assert closest_supported("gold_real_rate", gold) == []
    assert closest_supported("full", ["basic", "minimal"]) == []
    assert closest_supported("volume_surge", ["volume_ratio_range", "new_high"]) == []
    assert closest_supported("gold_etf_enty", gold) == ["gold_etf_entry"]
    assert closest_supported("BASIC", ["basic", "minimal"]) == ["basic"]


def test_value_error_body_keeps_legacy_fields():
    body = value_error_body(
        "bad_preset",
        "未知 preset: 'full'",
        supported=["basic", "minimal"],
        got="full",
        hint="合法 preset 仅 basic / minimal",
        extra={"detail": "未知 preset: 'full'", "valid": ["basic", "minimal"]},
    )
    assert body["error"] == "bad_preset"
    assert body["detail"] == "未知 preset: 'full'"
    assert body["valid"] == ["basic", "minimal"]
    assert body["supported"] == ["basic", "minimal"]
    assert body["did_you_mean"] == []
    assert body["hint"]


def test_gold_factors_bad_factor_has_supported_and_hint(monkeypatch):
    from composite_routes.gold_factors import router
    from core import gold_factor_db as gdb

    monkeypatch.setattr(gdb, "latest_date", lambda: None)
    monkeypatch.setattr(gdb, "fetch_rows", lambda *a, **k: [])
    response = _client_for(router).get(
        "/gold-factors", params={"factor": "gold_real_rate"}
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "bad_factor"
    assert "factor 必须是" in body["detail"]
    assert body["message"] == body["detail"]
    assert body["supported"] == list(FACTOR_KEYS)
    assert len(body["supported"]) == 6
    assert "不带 factor" in body["hint"]
    assert "did_you_mean" in body


def test_gold_factors_valid_factor_unaffected(monkeypatch):
    from composite_routes.gold_factors import router
    from core import gold_factor_db as gdb

    rows = [
        {
            "date": "2026-09-10",
            "factor_key": "gold_gsr",
            "value": 80.0,
            "percentile": 50.0,
            "state": "正常",
            "note": "ok",
        }
    ]
    monkeypatch.setattr(gdb, "latest_date", lambda: "2026-09-10")
    monkeypatch.setattr(
        gdb,
        "fetch_rows",
        lambda as_of=None, factor_key=None, conn=None: [
            row for row in rows if factor_key is None or row["factor_key"] == factor_key
        ],
    )
    response = _client_for(router).get(
        "/gold-factors", params={"date": "20260910", "factor": "gold_gsr"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["items"][0]["key"] == "gold_gsr"
    assert "error" not in body


def test_commodity_dossier_bad_preset_keeps_valid_and_adds_contract():
    from composite_routes.commodity_dossier import router

    response = _client_for(router).get("/commodity-dossier", params={"preset": "full"})
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "bad_preset"
    assert body["valid"] == ["basic", "minimal"]
    assert body["supported"] == ["basic", "minimal"]
    assert body["valid"] == body["supported"]
    assert "did_you_mean" in body
    assert "basic" in body["hint"]


def test_commodity_dossier_valid_preset_resolution_unaffected():
    from composite_routes.commodity_dossier import PRESETS, _resolve_includes

    fields, err = _resolve_includes("basic", "")
    assert err is None
    assert fields == list(PRESETS["basic"])
    fields, err = _resolve_includes("minimal", "")
    assert err is None
    assert fields == list(PRESETS["minimal"])


def test_aspd_bad_codes_empty_announces_params_and_format():
    from aspd_routes import router

    response = _client_for(router).get("/api/v1/aspd/quote/realtime")
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "bad_codes"
    assert body["detail"] == "codes 为空"
    assert body["supported"] == ["codes", "symbols", "ts_code"]
    assert "000001" in body["hint"]
    assert "逗号" in body["hint"]


def test_aspd_valid_codes_skip_bad_codes(monkeypatch):
    from aspd_routes import mootdx as mootdx_routes
    from aspd_routes import router

    monkeypatch.setattr(
        mootdx_routes, "mootdx_quotes_realtime", lambda codes: [{"code": codes[0]}]
    )
    response = _client_for(router).get(
        "/api/v1/aspd/quote/realtime", params={"codes": "000001"}
    )
    assert response.status_code == 200
    assert response.json()["count"] == 1


def test_industry_valuation_bad_subject_points_to_ind():
    from composite_routes.industry_valuation import router

    response = _client_for(router).get("/industry-valuation")
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "bad_subject"
    assert body["detail"] == "ind 和 keyword 必须二选一"
    assert "ind" in body["hint"]
    assert "keyword" in body["hint"]


def test_industry_valuation_keyword_no_match_points_to_ind(monkeypatch):
    from composite_routes import _industry_valuation as iv

    async def fake_classify(level):
        return [{"ts_code": "801080.SI", "name": "电子", "level": level}]

    monkeypatch.setattr(iv, "_fetch_sw_classify", fake_classify)
    response = _client_for(iv.router).get(
        "/industry-valuation", params={"keyword": "不存在的行业xyz"}
    )
    assert response.status_code == 404
    body = response.json()
    assert body["error"] == "keyword_no_match"
    assert "更短" in body["detail"]
    assert "ind" in body["hint"]
    assert "申万" in body["hint"]


def test_industry_valuation_keyword_hit_unaffected(monkeypatch):
    from composite_routes import _industry_valuation as iv

    async def fake_classify(level):
        return [{"ts_code": "801080.SI", "name": "电子", "level": level}]

    monkeypatch.setattr(iv, "_fetch_sw_classify", fake_classify)
    code, name = asyncio.run(iv._resolve_industry(ind="", keyword="电子", level="L1"))
    assert code == "801080.SI"
    assert name == "电子"


def test_unknown_strategy_same_structure_keeps_guidance():
    from routes import realtime_routes
    from services.realtime_conditions import STRATEGY_QUERIES

    response = _client_for(realtime_routes.router).get(
        "/api/v1/realtime/conditions", params={"strategy": "volume_surge"}
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "unknown_strategy"
    assert "请改用 ?q=<自然语言条件>" in body["message"]
    assert body["supported"] == sorted(STRATEGY_QUERIES)
    assert "did_you_mean" in body
    assert "?q=" in body["hint"]


def test_unknown_factor_hints_list_without_dumping_catalog(tmp_path):
    from factors.service import (
        FactorCacheStore,
        FactorCatalog,
        TushareFactorService,
    )
    from routes import tushare_factor_routes

    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(
        json.dumps(
            [
                {
                    "factor_name": "pegh5",
                    "factor_type": "Value",
                    "factor_desc": "PEGH5",
                    "enabled": True,
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    service = TushareFactorService(
        FactorCatalog(
            catalog_path, call_fn=lambda *a, **k: [], sleep_fn=lambda _s: None
        ),
        FactorCacheStore(str(tmp_path / "factor-cache.db")),
        call_fn=lambda *a, **k: [],
        sleep_fn=lambda _s: None,
    )
    tushare_factor_routes._service = service
    response = _client_for(tushare_factor_routes.router).get(
        "/api/v1/tushare/factor/value",
        params={"factor_name": "not_in_catalog", "trade_date": "20260904"},
    )
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "unknown_factor"
    assert body["error"] == "unknown_factor"
    assert "因子不在本地目录中" in body["message"]
    assert "/api/v1/tushare/factor/list" in body["hint"]
    assert "supported" not in body
    assert body["did_you_mean"] == []


def test_unknown_factor_valid_name_still_resolves(tmp_path):
    from factors.service import FactorCatalog

    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(
        json.dumps(
            [
                {
                    "factor_name": "pegh5",
                    "factor_type": "Value",
                    "factor_desc": "PEGH5",
                    "enabled": True,
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    catalog = FactorCatalog(
        catalog_path, call_fn=lambda *a, **k: [], sleep_fn=lambda _s: None
    )
    assert catalog.resolve_factor_name("pegh5") == "pegh5"
