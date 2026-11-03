"""Router → canonical identity → real facts → scoped loader → cache, offline.

Fixtures mirror atomic API envelopes; the facts adapter itself is never mocked.
The production registry's specific declaration is executed through its real
optional-router loader, without starting unrelated providers/jobs/databases.
"""
import ast
import copy
import inspect
from collections import Counter

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import router_registry
from product_analysis import loader
from product_analysis import router as routes
from product_analysis.service import Service
from product_analysis.store import Store


BASE = "/api/v1/composite/product-analysis"
MASTER = {
    "600570": {"code": "600570", "market": "SH", "name": "恒生电子", "currency": "CNY"},
    "920118": {"code": "920118", "market": "BJ", "name": "并行科技", "currency": "CNY"},
    "00700": {"code": "00700", "market": "HK", "exchange": "HKEX", "name": "腾讯控股", "currency": "HKD"},
}


class AtomicAPI:
    """Only the documented local read APIs are permitted; no network fallback."""
    def __init__(self):
        self.calls = []
        self.unexpected = []
        self.fail_paths = set()

    async def __call__(self, path, params=None):
        params = dict(params or {})
        self.calls.append((path, params))
        if path in self.fail_paths:
            return {"error": "upstream_unavailable", "detail": "private_token_should_not_escape"}
        answer = self.payload(path, params)
        return copy.deepcopy(answer)

    def payload(self, path, p):
        if path == "/api/v1/instruments":
            rows = [row for code, row in MASTER.items()
                    if p.get("code") == code or (p.get("name") and p["name"] in row["name"])]
            return {"items": [{**r, "instrument_type": "equity", "governance_flag": "active", "is_index": 0}
                              for r in rows], "count": len(rows), "has_more": False}
        if path == "/api/v1/realtime/quotes":
            symbol = p["symbols"]
            return {"items": [{"symbol": symbol, "name": MASTER[symbol[2:]]["name"], "last": 21.32,
                               "prev_close": 21.32, "open": 21.10, "high": 21.80, "low": 20.90,
                               "change_percent": 0, "time": "20261103153000",
                               "currency": "HKD" if symbol.startswith("hk") else "CNY"}]}
        if path == "/api/v1/tushare/fina/indicator":
            return {"items": [{"ts_code": p["ts_code"], "end_date": "20260930", "ann_date": "20261030",
                               "roe": 12, "roa": 6, "grossprofit_margin": 70, "netprofit_margin": 20,
                               "debt_to_assets": 30, "tr_yoy": 10, "netprofit_yoy": -4, "eps": 0.51}]}
        if path == "/api/v1/tushare/fina/income":
            return {"items": [
                {"ts_code": p["ts_code"], "end_date": "20260930", "ann_date": "20261030", "report_type": "1",
                 "revenue": 4000000000, "total_revenue": 4000000000, "n_income": 700000000, "n_income_attr_p": 650000000},
                {"ts_code": p["ts_code"], "end_date": "20260630", "ann_date": "20260820", "report_type": "1",
                 "revenue": 2500000000, "total_revenue": 2500000000, "n_income": 450000000, "n_income_attr_p": 420000000},
            ]}
        if path == "/api/v1/tushare/fina/cashflow":
            return {"items": [
                {"ts_code": p["ts_code"], "end_date": "20260930", "ann_date": "20261030", "report_type": "1", "n_cashflow_act": 600000000},
                {"ts_code": p["ts_code"], "end_date": "20260630", "ann_date": "20260820", "report_type": "1", "n_cashflow_act": 300000000},
            ]}
        if path == "/api/v1/tushare/stock/daily-basic":
            return {"items": [{"ts_code": p["ts_code"], "trade_date": "20261103", "pe_ttm": 7.5, "pb": 1.2,
                               "ps_ttm": 2, "dv_ttm": 3.2, "total_mv": 1200000, "circ_mv": 1000000,
                               "turnover_rate": 0}]}
        if path == "/api/v1/aspd/eps-forecast":
            # Actual atomic schema has no observation date: do not invent one.
            return {"code": p["code"], "count": 2, "records": [
                {"year": "2026", "n_institutions": 15, "eps_min": 1.0, "eps_avg": 1.5, "eps_max": 2.0, "industry_avg": 1.2},
                {"year": "2027", "n_institutions": 12, "eps_min": 1.5, "eps_avg": 2.0, "eps_max": 2.5, "industry_avg": 1.4},
            ]}
        if path == "/api/v1/aspd/announcements":
            return {"code": p["code"], "count": 3, "records": [
                {"title": "2026年第三季度报告", "date": "2026-10-30", "url": "https://example.invalid/notice/1"},
                {"title": "董事会决议公告", "date": "2026-10-29", "url": "https://example.invalid/notice/2"},
                {"title": "投资者关系活动记录", "date": "2026-10-28", "url": "https://example.invalid/notice/3"},
            ]}
        if path == "/api/v1/kaipanla/stock-deep-analysis":
            return {"stock": {"symbol": p["symbol"], "name": MASTER[p["symbol"]]["name"]},
                    "data_date": "2026-11-03", "ready": False, "reason_code": "analysis_coverage_incomplete",
                    "completeness": {"status": "incomplete", "missing_sections": ["institution"]},
                    "warnings": [], "sections": [{"name": "auction", "warnings": [], "evidence": [{
                        "dataset": "auction", "scope": p["symbol"], "data_date": "2026-11-03",
                        "evidence_ids": ["test-evidence"], "semantic_status": "verified", "warnings": [],
                        "auction": {"first_label": "09:15", "last_label": "09:25", "min_price": 21.10, "max_price": 21.80},
                    }]}]}
        if path == "/api/v1/tushare/fina/holdernumber":
            return {"items": [{"ts_code": p["ts_code"], "end_date": "20260930", "ann_date": "20261030", "holder_num": 100000},
                              {"ts_code": p["ts_code"], "end_date": "20260630", "ann_date": "20260820", "holder_num": 110000}]}
        if path == "/api/v1/xtick/fundamental":
            return {"symbol": p["symbol"], "available": True, "stale": True, "data_as_of": "2026-08-20",
                    "collection_stopped_on": "2026-09-04", "shareholder_count": [
                        {"report_date": "2026-06-30", "public_date": "2026-08-20", "holder": 110000}],
                    "top_holder": [{"report_date": "2026-06-30", "public_date": "2026-08-20", "rank": 1,
                                    "holder_name": "历史股东", "hold_num": 10000, "hold_ratio": 3.0}]}
        if path == "/api/v1/tushare/stock/quote/factor-pro":
            return {"items": [{"ts_code": p["ts_code"], "trade_date": "20261103", "rsi_qfq_6": 65,
                               "rsi_qfq_12": 60, "rsi_qfq_24": 55, "kdj_k_qfq": 50, "kdj_d_qfq": 45,
                               "kdj_qfq": 60, "macd_dif_qfq": 1.2, "macd_dea_qfq": 1.0}]}
        if path == "/api/v1/tushare/hk/fina/indicator":
            return {"items": [{"ts_code": p["ts_code"], "end_date": "20260630", "ann_date": "20260813",
                               "operate_income_yoy": 12, "holder_profit_yoy": 20, "gross_profit_ratio": 50,
                               "basic_eps": 15, "currency": "CNY"}]}
        if path == "/api/v1/web/quote":
            return {"symbol": "00700.HK", "currency": "HKD", "quote_time_epoch": 1793700000,
                    "trailing_pe": 20, "price_to_book": 4, "forward_pe": 17, "market_cap": 5000000000000}
        self.unexpected.append((path, p))
        raise AssertionError(f"Unexpected atomic route: {path}")


@pytest.fixture
def integrated(tmp_path, monkeypatch):
    atomic = AtomicAPI()
    monkeypatch.setattr(loader, "_fetch_json", atomic)

    async def forbid_real_http(*args, **kwargs):
        raise AssertionError("Real HTTP requests are forbidden in integration tests")

    monkeypatch.setattr(httpx.AsyncClient, "send", forbid_real_http)
    service = Service(Store(tmp_path / "integration.sqlite"), clock=lambda: 1793700000.0)
    monkeypatch.setattr(routes, "get_service", lambda: service)
    app = FastAPI()
    # Read the actual production declaration and run its real mounting helper.
    tree = ast.parse(inspect.getsource(router_registry.register_routers))
    declarations = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name) and node.func.id == "_include_optional_router"
                    and len(node.args) >= 3 and isinstance(node.args[2], ast.Constant)
                    and node.args[2].value == "product_analysis.router"]
    assert len(declarations) == 1
    label = declarations[0].args[1].value
    assert router_registry._include_optional_router(app, label, "product_analysis.router")
    with TestClient(app) as client:
        yield client, atomic, service
    assert not atomic.unexpected


def metric_map(module):
    return {metric["key"]: metric for metric in module["metrics"]}


def test_registry_mounts_three_documented_get_endpoints(integrated):
    client, _, _ = integrated
    schema = client.get("/openapi.json").json()
    assert {BASE, BASE + "/section", BASE + "/monitor"}.issubset(schema["paths"])
    assert all("get" in schema["paths"][path] for path in (BASE, BASE + "/section", BASE + "/monitor"))
    assert schema["paths"][BASE]["get"]["summary"] == "按研究视角获取产品分析事实包"


def test_cn_route_real_facts_cache_lazy_section_paging_and_monitor(integrated):
    client, atomic, service = integrated
    cold = client.get(BASE, params={"query": "600570"})
    assert cold.status_code == 200
    cold = cold.json()
    assert cold["subject"]["id"] == "CN:600570.SH"
    assert cold["status"] == "partial"
    assert metric_map(cold["modules"]["quote"])["price"]["value"] == 21.32
    assert metric_map(cold["modules"]["quote"])["change_pct"]["value"] == 0
    assert metric_map(cold["modules"]["valuation"])["market_cap"]["value"] == 12000000000
    financials = metric_map(cold["modules"]["fundamentals"])
    assert financials["revenue"]["value"] == 4000000000
    assert financials["net_profit_attributable"]["value"] == 650000000
    assert financials["operating_cashflow"]["value"] == 600000000
    assert financials["operating_cashflow"]["currency"] == "CNY"
    assert financials["operating_cashflow"]["period"] == "2026-09-30"
    assert financials["operating_cashflow"]["as_of"] == "2026-10-30"
    assert ("/api/v1/tushare/fina/income", {"ts_code": "600570.SH", "limit": 2, "report_type": "1"}) in atomic.calls
    assert ("/api/v1/tushare/fina/cashflow", {"ts_code": "600570.SH", "limit": 2, "report_type": "1"}) in atomic.calls
    consensus = [item for item in cold["modules"]["valuation"]["items"] if item.get("kind") == "consensus_eps"]
    assert [(item["forecast_year"], item["eps"]) for item in consensus] == [(2026, 1.5), (2027, 2.0)]
    assert all(item["as_of"] is None for item in consensus)
    assert "forecast_observation_time" in cold["modules"]["valuation"]["missing"]
    assert not any(key.startswith("forward_pe_") for key in metric_map(cold["modules"]["valuation"]))
    assert cold["modules"]["fundamentals"]["as_of"] == "2026-10-30"
    assert cold["modules"]["fundamentals"]["as_of"] != cold["modules"]["quote"]["as_of"]
    assert cold["modules"]["specialty"]["analysis_ready"] is False
    assert "specialty" in cold["missing_modules"]
    assert cold["usage"]["internal_http_requests"] == len(atomic.calls)
    assert cold["usage"]["llm_calls"] == 0
    old_calls = len(atomic.calls)
    warm = client.get(BASE, params={"query": "恒生电子"}).json()
    assert warm["snapshot_id"] == cold["snapshot_id"]
    assert warm["cache"]["hits"] == 5
    # Identity lookup is a separate canonical-master read; modules are cached.
    assert len(atomic.calls) == old_calls + 1
    assert warm["usage"]["internal_http_requests"] == 1
    first = client.get(BASE + "/section", params={"snapshot_id": cold["snapshot_id"], "section": "events", "limit": 1}).json()
    second = client.get(BASE + "/section", params={"snapshot_id": cold["snapshot_id"], "section": "events",
                                                 "offset": first["next_offset"], "limit": 1}).json()
    assert first["data"]["items"][0]["title"] == "2026年第三季度报告"
    assert second["data"]["items"][0]["title"] == "董事会决议公告"
    before_lazy = len(atomic.calls)
    lazy = client.get(BASE + "/section", params={"snapshot_id": cold["snapshot_id"], "section": "technicals", "limit": 3}).json()
    assert lazy["snapshot_id"] != cold["snapshot_id"]
    assert lazy["data"]["metrics"][0]["key"] == "rsi_6"
    assert len(atomic.calls) == before_lazy + 1
    assert "technicals" not in service.store.snapshot(cold["snapshot_id"], now=service.clock())["modules"]
    ownership = client.get(BASE + "/section", params={"snapshot_id": lazy["snapshot_id"], "section": "ownership"}).json()
    assert ownership["data"]["metrics"][0]["key"] == "shareholder_count"
    assert ownership["data"]["metrics"][0]["value"] == 100000
    assert ownership["data"]["metrics"][0]["period"] == "2026-09-30"
    assert ("/api/v1/tushare/fina/holdernumber", {"ts_code": "600570.SH", "limit": 2}) in atomic.calls
    assert not any(path.startswith("/api/v1/xtick/") for path, _ in atomic.calls)
    report = client.get(BASE + "/monitor").json()
    assert report["status"] == "partial"
    assert report["counts"]["module_loads"] == 7
    assert report["counts"]["internal_http_requests"] == len(atomic.calls)
    assert report["counts"]["llm_calls"] == 0
    assert "600570" not in str(report) and "恒生电子" not in str(report)
    assert not any("onepage" in path or "dossier" in path for path, _ in atomic.calls)


def test_beijing_identity_propagates_to_atomic_requests_and_lazy_section(integrated):
    client, atomic, _ = integrated
    body = client.get(BASE, params={"query": "920118", "market": "CN", "exchange": "BJ", "focus": "trading"}).json()
    assert body["subject"]["id"] == "CN:920118.BJ"
    assert body["subject"]["exchange"] == "BJ"
    assert metric_map(body["modules"]["quote"])["price"]["value"] == 21.32
    assert ("/api/v1/realtime/quotes", {"symbols": "bj920118"}) in atomic.calls
    assert ("/api/v1/tushare/stock/quote/factor-pro", {"ts_code": "920118.BJ", "limit": 1}) in atomic.calls
    page = client.get(BASE + "/section", params={"snapshot_id": body["snapshot_id"], "section": "fundamentals"}).json()
    assert page["data"]["metrics"]
    assert ("/api/v1/tushare/fina/indicator", {"ts_code": "920118.BJ", "limit": 1}) in atomic.calls
    assert not any("920118.SH" in str(params) or "920118.SZ" in str(params) for _, params in atomic.calls)


def test_hk_currency_and_unsupported_modules_never_hit_mainland_routes(integrated):
    client, atomic, _ = integrated
    body = client.get(BASE, params={"query": "700", "market": "HK"}).json()
    assert body["subject"]["id"] == "HK:00700.HK"
    quote = body["modules"]["quote"]
    assert metric_map(quote)["price"]["currency"] == "HKD"
    assert any("15 分钟" in text for text in quote["limitations"])
    eps = metric_map(body["modules"]["fundamentals"])["eps"]
    assert eps["currency"] == "CNY"
    assert body["modules"]["events"]["status"] == "unsupported"
    assert body["modules"]["specialty"]["status"] == "unsupported"
    assert body["status"] == "partial"
    before = len(atomic.calls)
    technical = client.get(BASE + "/section", params={"snapshot_id": body["snapshot_id"], "section": "technicals"}).json()
    assert technical["data"]["status"] == "unsupported"
    assert technical["data"]["missing"] == ["technicals_not_supported_for_hk"]
    assert len(atomic.calls) == before
    assert not any(path.startswith("/api/v1/kaipanla/") or path in {
        "/api/v1/aspd/announcements", "/api/v1/tushare/fina/indicator", "/api/v1/tushare/stock/quote/factor-pro"
    } for path, _ in atomic.calls)


def test_atomic_error_survives_fact_service_cache_as_missing_not_zero(integrated):
    client, atomic, _ = integrated
    atomic.fail_paths.add("/api/v1/aspd/announcements")
    first = client.get(BASE, params={"query": "600570"}).json()
    assert first["modules"]["events"]["status"] == "error"
    assert first["modules"]["events"]["metrics"] == first["modules"]["events"]["items"] == []
    assert "events" in first["missing_modules"]
    assert "private_token" not in str(first)
    second = client.get(BASE, params={"query": "600570"}).json()
    assert second["cache"]["hits"] == 5
    assert Counter(path for path, _ in atomic.calls)["/api/v1/aspd/announcements"] == 1
    report = client.get(BASE + "/monitor").json()
    assert report["status"] == "partial"
    assert report["counts"]["module_errors"] == 1


def test_price_refresh_reuses_persistent_slow_eps_resource_without_forging_asof(integrated):
    client, atomic, service = integrated
    first = client.get(BASE, params={"query": "600570"}).json()
    assert first["usage"]["resource_cache_misses"] == 1
    assert first["usage"]["resource_cache_hits"] == 0
    service.clock = lambda: 1793700016.0
    refreshed = client.get(BASE, params={"query": "600570"}).json()
    counts = Counter(path for path, _ in atomic.calls)
    assert refreshed["snapshot_id"] != first["snapshot_id"]
    assert counts["/api/v1/realtime/quotes"] == 2
    assert counts["/api/v1/tushare/stock/daily-basic"] == 2
    assert counts["/api/v1/aspd/eps-forecast"] == 1
    assert refreshed["usage"]["resource_cache_hits"] == 1
    assert refreshed["usage"]["resource_cache_misses"] == 0
    forecasts = [item for item in refreshed["modules"]["valuation"]["items"] if item.get("kind") == "consensus_eps"]
    assert forecasts and all(item["as_of"] is None for item in forecasts)
    assert "forecast_observation_time" in refreshed["modules"]["valuation"]["missing"]
    report = client.get(BASE + "/monitor").json()
    assert report["counts"]["resource_cache_hits"] == 1
    assert report["counts"]["resource_cache_misses"] == 1
    assert report["storage"]["resource_rows"] == 1
