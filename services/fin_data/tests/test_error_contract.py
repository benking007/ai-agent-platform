"""4xx 结构化错误契约：取值类 + Pydantic 校验错误。"""

from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI, Query
from fastapi.testclient import TestClient

from app.error_contract import (
    closest_supported,
    install_validation_error_handler,
    validation_error_body,
    value_error_body,
)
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


def _days_overflow_detail() -> list[dict]:
    return [
        {
            "type": "less_than_equal",
            "loc": ["query", "days"],
            "msg": "Input should be less than or equal to 365",
            "input": "400",
            "ctx": {"le": 365},
        }
    ]


def _missing_trade_date_detail() -> list[dict]:
    return [
        {
            "type": "missing",
            "loc": ["query", "trade_date"],
            "msg": "Field required",
            "input": None,
        }
    ]


def _int_parsing_detail() -> list[dict]:
    return [
        {
            "type": "int_parsing",
            "loc": ["query", "days"],
            "msg": "Input should be a valid integer",
            "input": "abc",
        }
    ]


def _client_with_validation(*routers) -> TestClient:
    app = FastAPI()
    for router in routers:
        app.include_router(router)
    install_validation_error_handler(app)
    return TestClient(app)


def test_validation_error_body_maps_overflow_missing_and_format():
    overflow = validation_error_body(_days_overflow_detail())
    assert overflow["error"] == "value_out_of_range"
    assert overflow["fields"] == ["days"]
    assert "365" in overflow["hint"]
    assert overflow["detail"] == _days_overflow_detail()

    missing = validation_error_body(_missing_trade_date_detail())
    assert missing["error"] == "missing_param"
    assert missing["fields"] == ["trade_date"]
    assert "必填" in missing["hint"]
    assert "trade_date" in missing["hint"]
    assert missing["detail"] == _missing_trade_date_detail()

    bad_fmt = validation_error_body(_int_parsing_detail())
    assert bad_fmt["error"] == "invalid_format"
    assert bad_fmt["fields"] == ["days"]
    assert "整数" in bad_fmt["hint"]
    assert bad_fmt["detail"] == _int_parsing_detail()


def test_validation_error_body_keeps_raw_detail_array():
    raw = _days_overflow_detail()
    body = validation_error_body(raw)
    assert isinstance(body["detail"], list)
    assert body["detail"] is not raw
    assert body["detail"] == raw
    assert body["detail"][0]["type"] == "less_than_equal"
    assert body["detail"][0]["loc"] == ["query", "days"]
    assert body["detail"][0]["ctx"]["le"] == 365
    assert set(body) >= {"detail", "error", "message", "fields", "hint"}


def test_validation_hint_does_not_invent_numbers_without_ctx():
    body = validation_error_body(
        [
            {
                "type": "less_than_equal",
                "loc": ["query", "days"],
                "msg": "Input should be less than or equal",
                "input": "400",
            }
        ]
    )
    assert body["error"] == "value_out_of_range"
    assert "365" not in body["hint"]
    assert not any(ch.isdigit() for ch in body["hint"])
    assert "days" in body["hint"]


def _days_query_app(*, with_handler: bool) -> TestClient:
    app = FastAPI()

    @app.get("/probe")
    def probe(days: int = Query(90, ge=1, le=365)):
        return {"days": days}

    if with_handler:
        install_validation_error_handler(app)
    return TestClient(app)


def test_validation_http_keeps_fastapi_detail_array():
    bare = _days_query_app(with_handler=False).get("/probe", params={"days": 400})
    wrapped = _days_query_app(with_handler=True).get("/probe", params={"days": 400})
    assert bare.status_code == 422
    assert wrapped.status_code == 422
    assert list(bare.json()) == ["detail"]
    assert wrapped.json()["detail"] == bare.json()["detail"]
    assert isinstance(wrapped.json()["detail"], list)
    assert wrapped.json()["detail"][0]["type"] == "less_than_equal"
    assert wrapped.json()["detail"][0]["loc"] == ["query", "days"]


def test_gold_extra_history_days_overflow_has_range_contract():
    from composite_routes.gold_market_extra import router

    response = _client_with_validation(router).get(
        "/gold-extra-history", params={"metric": "gsr", "days": 400}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "value_out_of_range"
    assert "days" in body["fields"]
    assert "365" in body["hint"]
    assert isinstance(body["detail"], list)
    assert body["detail"][0]["type"] == "less_than_equal"
    assert "days" in [str(part) for part in body["detail"][0]["loc"]]
    assert body["detail"][0]["ctx"]["le"] == 365


def test_top_list_missing_trade_date_has_missing_param_contract():
    from routes.tushare_flow_routes import router

    response = _client_with_validation(router).get(
        "/api/v1/tushare/flow/top-list", params={"ts_code": "600519.SH"}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "missing_param"
    assert "trade_date" in body["fields"]
    assert "必填" in body["hint"]
    assert "trade_date" in body["hint"]
    assert isinstance(body["detail"], list)
    assert body["detail"][0]["type"] == "missing"
    assert "trade_date" in [str(part) for part in body["detail"][0]["loc"]]


def test_gold_extra_history_invalid_days_has_invalid_format_contract():
    from composite_routes.gold_market_extra import router

    response = _client_with_validation(router).get(
        "/gold-extra-history", params={"metric": "gsr", "days": "abc"}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "invalid_format"
    assert "days" in body["fields"]
    assert "整数" in body["hint"]
    assert isinstance(body["detail"], list)
    assert body["detail"][0]["type"] == "int_parsing"


def test_business_400_body_unchanged_with_validation_handler(monkeypatch):
    from composite_routes.gold_factors import router
    from core import gold_factor_db as gdb

    monkeypatch.setattr(gdb, "latest_date", lambda: None)
    monkeypatch.setattr(gdb, "fetch_rows", lambda *a, **k: [])
    params = {"factor": "gold_real_rate"}
    bare = _client_for(router).get("/gold-factors", params=params)
    wrapped = _client_with_validation(router).get("/gold-factors", params=params)
    assert bare.status_code == 400
    assert wrapped.status_code == 400
    assert wrapped.json() == bare.json()
    body = wrapped.json()
    assert body["error"] == "bad_factor"
    assert "factor 必须是" in body["detail"]
    assert body["message"] == body["detail"]
    assert body["supported"] == list(FACTOR_KEYS)
    assert "did_you_mean" in body
    assert "hint" in body
    assert "fields" not in body
