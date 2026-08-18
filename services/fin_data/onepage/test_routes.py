from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import onepage.interpret as interpret_module
import onepage.routes as routes_module
from onepage.routes import _build_kline


def _minimal_source_map() -> dict[str, tuple[dict[str, list[dict[str, object]]], None]]:
    return {
        "kline_daily": (
            {
                "items": [
                    {
                        "trade_date": "20260814",
                        "open": 1500.0,
                        "high": 1510.0,
                        "low": 1490.0,
                        "close": 1505.0,
                        "vol": 1000.0,
                    }
                ]
            },
            None,
        ),
        "kline_factor": (
            {
                "items": [
                    {
                        "trade_date": "20260814",
                        "close_qfq": 1505.0,
                        "macd": 1.0,
                        "macd_dif": 1.2,
                        "macd_dea": 0.2,
                        "rsi_6": 55.0,
                    }
                ]
            },
            None,
        ),
        "fundamental": (
            {
                "items": [
                    {
                        "end_date": "20260630",
                        "roe": 12.0,
                        "tr_yoy": 8.0,
                        "netprofit_yoy": 10.0,
                    }
                ]
            },
            None,
        ),
        "balance_sheet": (
            {"items": [{"end_date": "20260630", "net_assets": 100.0}]},
            None,
        ),
    }


def test_kline_calculates_ma_on_full_history_before_display_slice() -> None:
    dates = [(date(2020, 1, 1) + timedelta(days=index)).strftime("%Y%m%d") for index in range(750)]
    daily_rows = [
        {
            "trade_date": date,
            "open": float(index),
            "high": float(index + 1),
            "low": float(index - 1),
            "close": float(index),
            "vol": float(index * 10),
            "amount": float(index * 100),
        }
        for index, date in enumerate(dates, start=1)
    ]
    factor_rows = [
        {
            "trade_date": date,
            "open_qfq": float(index),
            "high_qfq": float(index + 1),
            "low_qfq": float(index - 1),
            "close_qfq": float(index),
        }
        for index, date in enumerate(dates, start=1)
    ]

    kline, volume = _build_kline(daily_rows, factor_rows)

    assert kline["full_count"] == 750
    assert len(kline["dates"]) == 250
    assert len(kline["ma"]["ma250"]) == 250
    assert all(value is not None for value in kline["ma"]["ma250"])
    assert kline["ma_calculation_start"]["ma250"] == "2020-09-06"
    assert len(volume["vol"]) == 250


def test_aggregate_score_records_reproducibility_snapshot_and_accurate_risk_error(
    monkeypatch, tmp_path
) -> None:
    async def fake_sources(code: str, ts_code: str):
        assert code == "600519"
        assert ts_code == "600519.SH"
        return _minimal_source_map()

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)

    result = asyncio.run(routes_module.onepage(code="600519"))

    snapshot = result["score"]["data_snapshot"]
    assert snapshot["as_of"] == "2026-08-14"
    assert snapshot["fundamental_period"] == "2026-06-30"
    assert result["schema_version"] == "2.0"
    assert set(result["cards"]) == {"business", "company", "finance", "price", "catalyst"}
    assert result["score"]["rating"] in {"优秀", "良好", "中性", "警惕"}
    assert "business" in result["score"]["breakdown"]
    datetime.fromisoformat(snapshot["scored_at"])
    assert "goodwill" not in str(result.get("errors") or {})
    assert result["risk"]["goodwill"]["available"] is False
    assert result["degraded"] is False
    assert result["status"] == "fresh"
    assert result["cache"]["hit"] is False


def test_comparable_builder_maps_industry_pe_pb_and_roe_without_fabrication() -> None:
    comparable = routes_module._build_comparable(
        "600519",
        {
            "sector": {
                "L1": {"ts_code": "801120.SI", "name": "食品饮料"},
            }
        },
        {
            "industry": {"ts_code": "801120.SI", "name": "食品饮料", "level": "L1", "stock_count": 12},
            "date": "20260814",
            "top5_cheapest": [
                {"ts_code": "000001.SZ", "name": "甲公司", "pe_ttm": 12.3, "pb": 1.8},
                {"ts_code": "000002.SZ", "name": "乙公司", "pe_ttm": 18.4, "pb": 2.1},
            ],
            "top5_dearest": [
                {"ts_code": "000003.SZ", "name": "丙公司", "pe_ttm": 30.0, "pb": 4.2},
            ],
        },
        {
            "000001.SZ": {"items": [{"end_date": "20251231", "roe": 11.2}]},
            "000002.SZ": {"items": [{"end_date": "20251231", "roe": 9.8}]},
        },
    )

    assert comparable["available"] is True
    assert comparable["status"] == "loaded"
    assert comparable["industry"]["name"] == "食品饮料"
    assert [item["ts_code"] for item in comparable["items"]] == [
        "000001.SZ",
        "000002.SZ",
        "000003.SZ",
    ]
    assert comparable["items"][0]["pe_ttm"] == 12.3
    assert comparable["items"][0]["pb"] == 1.8
    assert comparable["items"][0]["roe"] == 11.2
    assert comparable["items"][2]["roe"] is None


def test_comparable_503_is_not_loaded_and_exposed_as_source_error(monkeypatch) -> None:
    async def fake_fetch_one(client, path: str, params: dict[str, object]):
        if path.endswith("/industry-valuation/rank"):
            return {
                "sector": {"L1": {"ts_code": "801120.SI", "name": "食品饮料"}}
            }, None
        return {}, {"error": "HTTP 503", "path": path, "status_code": 503}

    monkeypatch.setattr(routes_module, "_fetch_one", fake_fetch_one)

    comparable, error = asyncio.run(routes_module._fetch_comparable("600519", "600519.SH"))

    assert comparable["available"] is False
    assert comparable["status"] == "not_loaded"
    assert comparable["items"] == []
    assert error["status_code"] == 503
    assert error["path"].endswith("/industry-valuation")


def test_frontend_contains_dynamic_degradation_notice_and_comparable_table_renderer() -> None:
    onepage_dir = Path(__file__).parent
    template = (onepage_dir / "template.html").read_text(encoding="utf-8")
    javascript = (onepage_dir / "static" / "onepage.js").read_text(encoding="utf-8")
    stylesheet = (onepage_dir / "static" / "onepage.css").read_text(encoding="utf-8")

    assert "data-degradation-notice" in template
    assert "缺失维度按中性 50 分计权" in template
    assert "观点不一致" in template
    assert "view-disagree-badge" in template
    assert "function renderComparable" in javascript
    assert "renderComparable(data)" in javascript
    assert "kline_factor" in javascript
    assert "benchmark" in javascript
    assert "解读已失效，点击重新评估" in javascript
    assert "payload.detail" in javascript
    assert "loadSeq" in javascript
    assert "seq !== loadSeq" in javascript
    assert "function renderStaleInterpret" in javascript
    assert "interpret_stale" in javascript
    assert "view_disagree" in javascript
    assert 'id="ai-prompt-btn"' in template
    assert 'id="ai-prompt-modal"' in template
    assert "/api/v1/composite/onepage/prompt" in javascript
    assert "openPromptModal" in javascript
    assert ".prompt-modal" in stylesheet
    assert "html.onepage-embedded .prompt-modal" in stylesheet
    assert "function revealModal" in javascript
    assert ".degradation-notice" in stylesheet
    assert 'id="query-history"' in template
    assert "报告查询历史" in template
    assert "function renderQueryHistory" in javascript
    assert "/api/v1/composite/onepage/history" in javascript
    assert ".query-history" in stylesheet
    assert 'id="ai-usage"' in template
    assert "本次为缓存数据" in javascript
    assert "实时计算" in javascript
    assert "formatUsageLine" in javascript
    assert "缓存免计算" in javascript
    assert "function renderRadar" in javascript
    assert "function renderDimensionCards" in javascript
    assert "card-business" in template
    assert "评分规则说明" in template
    assert "本页面仅供参考，不构成投资建议。市场有风险，投资需谨慎。" in template
    assert "好生意" in template
    assert "function showErrorPage" in javascript
    assert "function hideErrorPage" in javascript
    assert "onepage-error-page" in javascript
    assert "回首页" in javascript
    assert "error.status >= 400" in javascript
    assert "unknown_code" in javascript
    assert ".onepage-error-page" in stylesheet
    assert "缓存已过期" in javascript


def test_download_is_a_static_inline_snapshot(monkeypatch) -> None:
    aggregate = {
        "code": "600519",
        "as_of": "2026-08-14",
        "name": "测试股票",
        "snapshot": {},
        "score": {"total": 50.0, "rating": "中性"},
        "errors": {},
    }

    async def fake_onepage(code: str):
        assert code == "600519"
        return aggregate

    async def fake_interpret(code: str, data: dict, **kwargs):
        return {
            "conclusion": "数据不足或 AI 服务暂不可用",
            "bull": [],
            "bear": [],
            "catalysts": [],
            "risks": [],
            "dispute": "",
            "is_fallback": True,
            "source": "rule-fallback",
            "score": 50.0,
            "rating": "中性",
        }

    async def fake_vendor():
        return "window.echarts = window.echarts || {};"

    monkeypatch.setattr(routes_module, "onepage", fake_onepage)
    monkeypatch.setattr(interpret_module, "interpret_for_aggregate", fake_interpret)
    monkeypatch.setattr(routes_module, "_load_echarts_vendor", fake_vendor)

    response = asyncio.run(routes_module.onepage_download(code="600519"))
    body = response.body.decode("utf-8")

    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert "onepage-600519-2026-08-14.html" in response.headers["content-disposition"]
    assert '<script id="onepage-data" type="application/json">' in body
    assert "静态快照，数据截至 2026-08-14" in body
    assert "window.echarts = window.echarts || {};" in body
    assert '<link rel="stylesheet" href="/onepage/static/onepage.css">' not in body
    assert '<script src="/onepage/static/onepage.js"></script>' not in body


def test_download_supports_head_attachment(monkeypatch) -> None:
    aggregate = {
        "code": "600519",
        "as_of": "2026-08-14",
        "name": "测试股票",
        "snapshot": {},
        "score": {"total": 50.0, "rating": "中性"},
        "errors": {},
    }

    async def fake_onepage(code: str):
        assert code == "600519"
        return aggregate

    async def fake_interpret(code: str, data: dict, **kwargs):
        return {
            "conclusion": "数据不足或 AI 服务暂不可用",
            "bull": [],
            "bear": [],
            "catalysts": [],
            "risks": [],
            "dispute": "",
            "is_fallback": True,
            "source": "rule-fallback",
            "score": 50.0,
            "rating": "中性",
        }

    async def fake_vendor():
        return "window.echarts = window.echarts || {};"

    monkeypatch.setattr(routes_module, "onepage", fake_onepage)
    monkeypatch.setattr(interpret_module, "interpret_for_aggregate", fake_interpret)
    monkeypatch.setattr(routes_module, "_load_echarts_vendor", fake_vendor)

    app = FastAPI()
    app.include_router(routes_module.page_router)
    response = TestClient(app).head("/onepage/download?code=600519")

    assert response.status_code == 200
    assert response.content == b""
    assert "attachment" in response.headers["content-disposition"]
    assert "onepage-600519-2026-08-14.html" in response.headers["content-disposition"]


def test_snapshot_prefers_dv_ttm_over_inflated_dv_ratio() -> None:
    snapshot, _name = routes_module._build_snapshot(
        [
            {
                "trade_date": "20260817",
                "dv_ratio": 11.4721,
                "dv_ttm": 3.21,
                "pe_ttm": 22.3,
                "pb": 2.2,
            }
        ],
        [],
    )
    assert snapshot["dividend_yield"] == pytest.approx(3.21)
    assert snapshot["dv_ratio"] == pytest.approx(11.4721)
    assert snapshot["dv_ttm"] == pytest.approx(3.21)


def test_legacy_cache_hit_rematerializes_v2(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    routes_module.page_cache.save(
        "600519",
        aggregate={
            "code": "600519",
            "name": "贵州茅台",
            "as_of": "2026-08-17",
            "snapshot": {"price": 1297.99, "pe_ttm": 19.85, "change_percent": 0.3},
            "fundamental": {
                "latest": {"end_date": "20260630", "roe": 15.0, "grossprofit_margin": 91.0},
                "history": [{"end_date": "20260630", "roe": 15.0, "grossprofit_margin": 91.0}],
            },
            "valuation": {"pe_percentile": 40.0, "pb_percentile": 45.0},
            "risk": {"goodwill": {}, "pledge": {}, "risk_penalty": {"items": {}}},
            "events": {"dividend": {"count": 0, "items": []}, "share_float": {"count": 0, "items": []},
                       "repurchase": {"count": 0, "items": []}},
            "score": {
                "total": 70.0,
                "rating": "增持",
                "breakdown": {
                    "fundamental": 80, "valuation": 60, "flow": 50, "technical": 40, "sentiment": 70,
                },
            },
            "comparable": {"industry": {"name": "食品饮料"}},
        },
    )
    result = asyncio.run(routes_module.onepage(code="600519"))
    assert result["cache"]["hit"] is True
    assert result["schema_version"] == "2.0"
    assert result["score"]["recomputed_note"] == "按 2.0 重算"
    assert result["score"]["rating"] in {"优秀", "良好", "中性", "警惕"}
    assert "business" in result["cards"]


def test_missing_or_malformed_code_returns_friendly_400() -> None:
    app = FastAPI()
    app.include_router(routes_module.router)
    app.include_router(routes_module.page_router)
    client = TestClient(app)

    missing = client.get("/api/v1/composite/onepage")
    assert missing.status_code == 400
    assert missing.json()["error"] == "bad_code"
    assert "6 位数字" in missing.json()["detail"]
    assert "Traceback" not in missing.text

    for code in ("", "abc", "1234567"):
        response = client.get("/api/v1/composite/onepage", params={"code": code})
        assert response.status_code == 400
        assert response.json()["error"] == "bad_code"
        assert "Traceback" not in response.text

        page = client.get("/onepage", params={"code": code})
        assert page.status_code == 400
        assert page.json()["error"] == "bad_code"


def test_unknown_six_digit_code_returns_friendly_404(monkeypatch, tmp_path) -> None:
    async def fake_sources(code: str, ts_code: str):
        return {
            name: ({"items": []}, None)
            for name in (
                "snapshot_daily_basic",
                "snapshot_realtime",
                "kline_daily",
                "kline_factor",
                "fundamental",
                "cashflow",
                "balance_sheet",
                "income",
                "pledge",
                "flow",
                "northbound",
                "events_dividend",
                "events_share_float",
                "events_repurchase",
                "forecast",
                "research",
                "benchmark",
                "mainbz",
                "sw_industry",
                "announcements",
                "fund_portfolio",
            )
        }

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)

    result = asyncio.run(routes_module.onepage(code="999999"))
    assert result.status_code == 404
    body = json.loads(result.body.decode("utf-8"))
    assert body["error"] == "unknown_code"
    assert "未找到该股票" in body["detail"]
    assert "Traceback" not in body["detail"]
    assert routes_module.page_cache.load("999999") is None


def test_cached_unknown_stock_is_invalidated_to_404(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    routes_module.page_cache.save(
        "999999",
        aggregate={
            "code": "999999",
            "name": "",
            "snapshot": {"price": None},
            "kline": {"dates": []},
            "score": {"total": 50.0, "rating": "中性", "breakdown": {"business": 50}},
        },
    )
    result = asyncio.run(routes_module.onepage(code="999999"))
    assert result.status_code == 404
    assert routes_module.page_cache.load("999999") is None


def test_refresh_clears_interpret_and_flags_stale(monkeypatch, tmp_path) -> None:
    async def fake_sources(code: str, ts_code: str):
        return _minimal_source_map()

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)

    first = asyncio.run(routes_module.onepage(code="600519"))
    routes_module.page_cache.save(
        "600519",
        aggregate=first,
        interpret={"conclusion": "旧解读", "is_fallback": False},
    )
    refreshed = asyncio.run(routes_module.onepage(code="600519", refresh=True))
    cached = routes_module.page_cache.load("600519")

    assert refreshed["interpret_stale"] is True
    assert "interpret" not in refreshed
    assert cached is not None
    assert cached.get("interpret") is None


def test_legacy_v1_cache_hit_rematerializes_and_keeps_interpret(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    routes_module.page_cache.save(
        "600519",
        aggregate={
            "code": "600519",
            "name": "贵州茅台",
            "as_of": "2026-08-17",
            "snapshot": {"price": 1297.99, "pe_ttm": 19.85, "pb": 6.4, "dividend_yield": 4.0},
            "fundamental": {
                "latest": {
                    "end_date": "20260630",
                    "roe": 15.0,
                    "grossprofit_margin": 91.0,
                    "netprofit_margin": 50.0,
                    "tr_yoy": 9.0,
                    "netprofit_yoy": 6.0,
                },
                "history": [{"end_date": "20241231", "roe": 30.0, "netprofit_yoy": 8.0}],
                "cashflow_history": [{"end_date": "20241231", "n_cashflow_act": 100, "free_cashflow": 80}],
            },
            "valuation": {"pe_percentile": 40.0, "pb_percentile": 45.0, "pe_ttm": 19.85, "pb": 6.4},
            "risk": {
                "goodwill": {"to_net_assets_percent": 0.1},
                "pledge": {"pledge_ratio": 0.0},
                "risk_penalty": {"items": {}},
            },
            "events": {
                "dividend": {"count": 1, "items": []},
                "share_float": {"count": 0, "items": []},
                "repurchase": {"count": 0, "items": []},
            },
            "factors": {"latest": {}},
            "kline": {"ma": {}, "dates": ["2026-08-17"]},
            "forecast": {"records": []},
            "comparable": {"industry": {"name": "食品饮料"}},
            "score": {
                "total": 70.0,
                "rating": "增持",
                "breakdown": {"fundamental": 80, "valuation": 60, "flow": 50, "technical": 40, "sentiment": 70},
            },
        },
        interpret={"conclusion": "旧1.0解读应保留", "is_fallback": False},
    )

    result = asyncio.run(routes_module.onepage(code="600519"))
    cached = routes_module.page_cache.load("600519")

    assert result["schema_version"] == "2.0"
    assert set(result["cards"]) == {"business", "company", "finance", "price", "catalyst"}
    assert result["score"]["recomputed_note"] == "按 2.0 重算"
    assert result["interpret"]["conclusion"] == "旧1.0解读应保留"
    assert cached is not None
    assert cached["aggregate"]["schema_version"] == "2.0"
    assert cached["interpret"]["conclusion"] == "旧1.0解读应保留"


def test_expired_cache_is_served_stale_and_background_rebuild_keeps_interpret(
    monkeypatch, tmp_path
) -> None:
    rebuilds = {"count": 0}

    async def fake_sources(code: str, ts_code: str):
        rebuilds["count"] += 1
        return _minimal_source_map()

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module.score_history, "HISTORY_DIR", tmp_path / "score_history")
    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)

    first = asyncio.run(routes_module.onepage(code="600519"))
    assert first["cache"]["stale"] is False
    routes_module.page_cache.save(
        "600519",
        aggregate=first,
        interpret={"conclusion": "仍有效的解读", "is_fallback": False},
    )
    path = tmp_path / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["expires_at"] = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(timespec="seconds")
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    stale = asyncio.run(routes_module.onepage(code="600519"))
    assert stale["cache"]["hit"] is True
    assert stale["cache"]["stale"] is True
    assert stale["cache"]["expires_at"]
    assert stale["interpret"]["conclusion"] == "仍有效的解读"
    assert rebuilds["count"] == 1

    before_history = list(routes_module.score_history.list_history("600519"))
    asyncio.run(routes_module._rebuild_stale_aggregate("600519"))
    cached = routes_module.page_cache.load("600519")
    assert cached is not None
    assert routes_module.page_cache.is_aggregate_expired(cached) is False
    assert cached["interpret"]["conclusion"] == "仍有效的解读"
    assert rebuilds["count"] == 2
    assert routes_module.score_history.list_history("600519") == before_history

    fresh = asyncio.run(routes_module.onepage(code="600519"))
    assert fresh["cache"]["hit"] is True
    assert fresh["cache"]["stale"] is False


def test_page_cache_concurrent_saves_do_not_corrupt(monkeypatch, tmp_path) -> None:
    import threading

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    errors: list[str] = []

    def _writer(index: int) -> None:
        try:
            routes_module.page_cache.save(
                "600519",
                aggregate={"code": "600519", "name": "贵州茅台", "as_of": "2026-08-18", "seq": index},
                interpret={"conclusion": f"v{index}"},
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))

    threads = [threading.Thread(target=_writer, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    cached = routes_module.page_cache.load("600519")
    assert cached is not None
    assert isinstance(cached.get("aggregate"), dict)
    assert cached["aggregate"]["code"] == "600519"
    leftovers = list(tmp_path.glob(".600519.*.tmp"))
    assert leftovers == []


def test_bg_rebuild_disabled_when_env_zero(monkeypatch) -> None:
    monkeypatch.setenv("ONEPAGE_CACHE_BG_REBUILD", "0")
    assert routes_module._bg_rebuild_enabled() is False
    monkeypatch.setenv("ONEPAGE_CACHE_BG_REBUILD", "1")
    assert routes_module._bg_rebuild_enabled() is True


def test_bg_rebuild_disabled_get_returns_stale_without_scheduling(monkeypatch, tmp_path) -> None:
    """ONEPAGE_CACHE_BG_REBUILD=0 时 GET 仍返回 stale，但不调度后台重建。"""
    rebuild_calls: list[str] = []
    fetches = {"count": 0}

    async def fake_sources(code: str, ts_code: str):
        fetches["count"] += 1
        return _minimal_source_map()

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    async def fake_rebuild(code: str) -> None:
        rebuild_calls.append(code)

    monkeypatch.setenv("ONEPAGE_CACHE_BG_REBUILD", "0")
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module.score_history, "HISTORY_DIR", tmp_path / "score_history")
    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)
    monkeypatch.setattr(routes_module, "_rebuild_stale_aggregate", fake_rebuild)
    routes_module._rebuilds_in_flight.clear()

    first = asyncio.run(routes_module.onepage(code="600519"))
    assert first["cache"]["stale"] is False
    path = tmp_path / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.pop("expires_at", None)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    stale = asyncio.run(routes_module.onepage(code="600519"))
    assert stale["cache"]["hit"] is True
    assert stale["cache"]["stale"] is True
    assert rebuild_calls == []
    assert fetches["count"] == 1
    cached = routes_module.page_cache.load("600519")
    assert cached is not None
    assert routes_module.page_cache.is_aggregate_expired(cached) is True


def test_concurrent_stale_gets_schedule_single_rebuild(monkeypatch, tmp_path) -> None:
    scheduled: list[str] = []

    def fake_schedule(code: str) -> None:
        if code in routes_module._rebuilds_in_flight:
            return
        routes_module._rebuilds_in_flight.add(code)
        scheduled.append(code)

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module, "_schedule_stale_rebuild", fake_schedule)
    routes_module._rebuilds_in_flight.clear()
    routes_module.page_cache.save(
        "600519",
        aggregate={
            "code": "600519",
            "name": "贵州茅台",
            "as_of": "2026-08-18",
            "schema_version": "2.0",
            "snapshot": {"price": 1400, "name": "贵州茅台"},
            "kline": {"dates": ["2026-08-18"], "close_qfq": [1400]},
            "score": {
                "total": 70.0,
                "rating": "良好",
                "breakdown": {"business": 80, "company": 70, "finance": 60, "price": 50, "catalyst": 40},
            },
            "cards": {"business": {}, "company": {}, "finance": {}, "price": {}, "catalyst": {}},
        },
        interpret={"conclusion": "仍有效", "is_fallback": False},
    )
    path = tmp_path / "600519.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.pop("expires_at", None)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    first = asyncio.run(routes_module.onepage(code="600519"))
    second = asyncio.run(routes_module.onepage(code="600519"))
    assert first["cache"]["stale"] is True
    assert second["cache"]["stale"] is True
    assert scheduled == ["600519"]
    routes_module._rebuilds_in_flight.discard("600519")


def test_fetch_sources_uses_ifund_not_tushare_portfolio(monkeypatch) -> None:
    paths: list[str] = []

    async def fake_fetch_one(client, path: str, params: dict[str, object]):
        paths.append(path)
        return {}, None

    def fake_ifund(code: str, **kwargs):
        assert code == "600519"
        return {
            "available": True,
            "source": "ifund",
            "quarter": "2026Q2",
            "holder_count": 3,
            "total_mkv": 100.0,
            "error": None,
        }

    async def fake_moneyflow(code: str, **kwargs):
        return {"code": code, "records": [{"time": "2026-08-18", "main_net": 1.0}], "available": True, "source": "tushare/moneyflow"}

    async def fake_holder(ts_code: str, **kwargs):
        return {"available": True, "value": 296404, "end_date": "2026-06-30", "source": "tushare/stk_holdernumber"}

    monkeypatch.setattr(routes_module, "_fetch_one", fake_fetch_one)
    monkeypatch.setattr(routes_module, "fetch_stock_holdings", fake_ifund)
    monkeypatch.setattr(routes_module, "fetch_moneyflow", fake_moneyflow)
    monkeypatch.setattr(routes_module, "fetch_holder_number", fake_holder)
    fetched = asyncio.run(routes_module._fetch_sources("600519", "600519.SH"))
    payload, error = fetched["fund_portfolio"]
    assert error is None
    assert payload["source"] == "ifund"
    assert payload["holder_count"] == 3
    assert all("fund/portfolio" not in path for path in paths)
    assert all("aspd/moneyflow" not in path for path in paths)
    flow, flow_error = fetched["flow"]
    assert flow["available"] is True
    assert flow["source"] == "tushare/moneyflow"
    assert flow_error is None
    holder, holder_error = fetched["holder_number"]
    assert holder["value"] == 296404
    assert holder_error is None


def test_onepage_attaches_ifund_float_ratio(monkeypatch, tmp_path) -> None:
    sources = _minimal_source_map()
    sources["snapshot_daily_basic"] = (
        {"items": [{"trade_date": "20260814", "circ_mv": 200000.0, "close": 10.0}]},
        None,
    )
    sources["fund_portfolio"] = (
        {
            "available": True,
            "source": "ifund",
            "quarter": "2026Q2",
            "holder_count": 10,
            "total_mkv": 10000.0,
            "float_ratio": None,
            "note": "ifund fund_holdings，报告期 2026Q2",
        },
        None,
    )

    async def fake_sources(code: str, ts_code: str):
        return sources

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)

    result = asyncio.run(routes_module.onepage(code="600519"))
    assert result["fund_portfolio"]["float_ratio"] == pytest.approx(5.0)
    fund = next(item for item in result["cards"]["company"]["metrics"] if item["key"] == "fund_holdings")
    assert fund["missing"] is False
    assert "10 只" in fund["display"]
    assert "占流通 5.00%" in fund["display"]
    assert "2026Q2" in fund["display"]


def test_degraded_cache_is_stale_and_schedules_rebuild(monkeypatch, tmp_path) -> None:
    scheduled: list[str] = []

    def fake_schedule(code: str) -> None:
        scheduled.append(code)

    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(routes_module, "_schedule_stale_rebuild", fake_schedule)
    routes_module.page_cache.save(
        "600519",
        aggregate={
            "code": "600519",
            "name": "贵州茅台",
            "as_of": "2026-08-18",
            "schema_version": "2.0",
            "snapshot": {"price": 1400, "name": "贵州茅台", "pe_ttm": 20},
            "kline": {"dates": ["2026-08-18"], "close_qfq": [1400]},
            "errors": {"income": {"error": "HTTP 503"}, "cashflow": {"error": "HTTP 503"}},
            "degraded": True,
            "status": "degraded",
            "score": {
                "total": 70.0,
                "rating": "良好",
                "breakdown": {"business": 80, "company": 70, "finance": 60, "price": 50, "catalyst": 40},
            },
            "cards": {"business": {}, "company": {}, "finance": {}, "price": {}, "catalyst": {}},
        },
    )
    result = asyncio.run(routes_module.onepage(code="600519"))
    assert result["cache"]["hit"] is True
    assert result["cache"]["stale"] is True
    assert result["cache"]["degraded"] is True
    assert result["degraded"] is True
    assert scheduled == ["600519"]


def test_empty_fund_portfolio_is_backfilled_on_cache_hit(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ONEPAGE_FUND_BACKFILL", "1")
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path)

    def fake_ifund(code: str, **kwargs):
        return {
            "available": True,
            "source": "ifund",
            "quarter": "2026Q2",
            "holder_count": 1222,
            "total_mkv": 3701624.61,
            "error": None,
        }

    monkeypatch.setattr(routes_module, "fetch_stock_holdings", fake_ifund)
    routes_module.page_cache.save(
        "601318",
        aggregate={
            "code": "601318",
            "name": "中国平安",
            "as_of": "2026-08-18",
            "schema_version": "2.0",
            "snapshot": {"price": 50, "name": "中国平安", "circ_mv": 55219000, "pe_ttm": 8},
            "kline": {"dates": ["2026-08-18"], "close_qfq": [50]},
            "industry": {"l1": "非银金融", "l2": "保险Ⅱ", "label": "非银金融 - 保险Ⅱ"},
            "fund_portfolio": {},
            "score": {
                "total": 70.0,
                "rating": "良好",
                "breakdown": {"business": 80, "company": 70, "finance": 60, "price": 50, "catalyst": 40},
            },
            "cards": {"business": {}, "company": {}, "finance": {}, "price": {}, "catalyst": {}},
        },
    )
    result = asyncio.run(routes_module.onepage(code="601318"))
    assert result["fund_portfolio"]["holder_count"] == 1222
    assert result["fund_portfolio"]["quarter"] == "2026Q2"
    fund = next(item for item in result["cards"]["company"]["metrics"] if item["key"] == "fund_holdings")
    assert "1222 只" in fund["display"]
    cached = routes_module.page_cache.load("601318")
    assert cached is not None
    assert cached["aggregate"].get("fund_portfolio") == {}
