"""OnePage 同业弹窗 + 行业分位：纯函数 / 缓存 / API。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import onepage.peers as peers_module
import onepage.routes as routes_module
from onepage.calculator import cross_sectional_percentile


def test_cross_sectional_percentile_and_missing() -> None:
    assert cross_sectional_percentile([10, 20, 30, 40], 10) == 0.0
    assert cross_sectional_percentile([10, 20, 30, 40], 40) == 100.0
    assert cross_sectional_percentile([10, 20, 30, 40], 25) == 50.0
    assert cross_sectional_percentile([], 20) is None
    assert cross_sectional_percentile([10, 20], None) is None
    assert peers_module.industry_percentile_from_values([12, 18, 30], 18) is not None


def test_select_table_rows_keeps_self_and_caps_at_ten() -> None:
    rows = [
        {"ts_code": f"{index:06d}.SZ", "total_mv": float(index)}
        for index in range(1, 16)
    ]
    rows.append({"ts_code": "600519.SH", "total_mv": 1.0})
    selected = peers_module.select_table_rows(rows, "600519", limit=10)
    assert len(selected) == 10
    assert selected[0]["ts_code"] == "600519.SH"
    assert [row["ts_code"] for row in selected[1:4]] == ["000015.SZ", "000014.SZ", "000013.SZ"]


def test_build_peer_snapshot_computes_pe_percentile_and_table() -> None:
    snapshot = peers_module.build_peer_snapshot(
        "600519",
        membership={"l2_code": "801125.SI", "l2_name": "白酒", "l1_code": "801120.SI", "l1_name": "食品饮料"},
        members=[
            {"ts_code": "600519.SH", "name": "贵州茅台"},
            {"ts_code": "000858.SZ", "name": "五粮液"},
            {"ts_code": "000568.SZ", "name": "泸州老窖"},
        ],
        basics=[
            {"ts_code": "600519.SH", "pe_ttm": 20.0, "pb": 6.0, "total_mv": 20000},
            {"ts_code": "000858.SZ", "pe_ttm": 15.0, "pb": 4.0, "total_mv": 8000},
            {"ts_code": "000568.SZ", "pe_ttm": 25.0, "pb": 5.0, "total_mv": 4000},
        ],
        metric="pe_ttm",
        level="L2",
    )
    assert snapshot["status"] == "loaded"
    assert snapshot["industry"]["name"] == "白酒"
    assert snapshot["sample_count"] == 3
    assert snapshot["percentile"] == 50.0
    assert snapshot["percentiles"]["pe_ttm"] == 50.0
    assert len(snapshot["items"]) == 3
    assert snapshot["items"][0]["is_self"] is True
    assert snapshot["items"][0]["value"] == 20.0


def test_build_peer_snapshot_missing_metric_stays_missing() -> None:
    snapshot = peers_module.build_peer_snapshot(
        "600519",
        membership={"l1_code": "801120.SI", "l1_name": "食品饮料"},
        members=[{"ts_code": "600519.SH", "name": "贵州茅台"}],
        basics=[{"ts_code": "600519.SH", "total_mv": 1}],
        indicators={},
        metric="roe",
        level="L1",
    )
    assert snapshot["items"][0]["display"] == "数据缺失"
    assert snapshot["percentile"] is None
    assert snapshot["percentiles"]["roe"] is None


def test_peer_cache_peek_and_timeout(monkeypatch) -> None:
    peers_module.clear_cache()
    payload = {"status": "loaded", "percentiles": {"pe_ttm": 33.0}, "level": "L2", "industry": {"name": "白酒"}}
    peers_module._store_cache("600519", "pe_ttm", "L2", payload)
    cached = peers_module.peek_cache("600519", "pe_ttm", "L2")
    assert cached["percentiles"]["pe_ttm"] == 33.0
    assert peers_module.peek_percentiles("600519")["pe_ttm"] == 33.0
    peers_module._store_cache(
        "600519",
        "roe",
        "L2",
        {"status": "loaded", "percentiles": {"pe_ttm": None, "roe": 100.0, "grossprofit_margin": 88.0}, "level": "L2"},
    )
    merged = peers_module.peek_percentiles("600519")
    assert merged["pe_ttm"] == 33.0
    assert merged["roe"] == 100.0
    assert merged["grossprofit_margin"] == 88.0
    peers_module.clear_cache()
    assert peers_module.peek_percentiles("600519")["status"] == "not_loaded"

    peers_module._store_cache(
        "000858",
        "pe_ttm",
        "L2",
        {"status": "loaded", "percentiles": {"pe_ttm": 40.0, "roe": None}, "level": "L2", "industry": {"name": "白酒Ⅱ"}},
    )
    peers_module._store_cache(
        "000858",
        "roe",
        "L2",
        {"status": "loaded", "percentiles": {"pe_ttm": None, "roe": 70.0, "grossprofit_margin": 90.0}, "level": "L2"},
    )
    peers_module._store_cache(
        "300750",
        "pe_ttm",
        "L2",
        {"status": "loaded", "percentiles": {"pe_ttm": 15.0, "roe": 55.0}, "level": "L2", "industry": {"name": "电池"}},
    )
    peers_module._store_cache(
        "300750",
        "grossprofit_margin",
        "L2",
        {"status": "loaded", "percentiles": {"grossprofit_margin": 25.0, "roe": None}, "level": "L2"},
    )
    liquor = peers_module.peek_percentiles("000858")
    battery = peers_module.peek_percentiles("300750")
    assert liquor["pe_ttm"] == 40.0
    assert liquor["roe"] == 70.0
    assert liquor["grossprofit_margin"] == 90.0
    assert liquor["industry"]["name"] == "白酒Ⅱ"
    assert battery["pe_ttm"] == 15.0
    assert battery["roe"] == 55.0
    assert battery["grossprofit_margin"] == 25.0
    assert battery["industry"]["name"] == "电池"
    peers_module.clear_cache()

    async def boom(code, metric, level):
        await asyncio.sleep(0)
        raise TimeoutError()

    monkeypatch.setattr(peers_module, "PEER_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(peers_module, "_fetch_peer_snapshot", boom)
    result = asyncio.run(peers_module.fetch_peers("600519", metric="pe_ttm"))
    assert result["status"] == "timeout"
    assert result["error"] == "peer_timeout"
    assert result["reason"] == "peers_unavailable"
    assert result["items"] == []


def test_peer_timeout_retries_once_then_succeeds(monkeypatch) -> None:
    peers_module.clear_cache()
    calls = {"n": 0}

    async def flaky(code, metric, level):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError()
        return {
            "ok": True,
            "status": "loaded",
            "items": [{"ts_code": "600519.SH", "name": "贵州茅台", "is_self": True}],
            "percentile": 35.7,
        }

    monkeypatch.setattr(peers_module, "_fetch_peer_snapshot", flaky)
    result = asyncio.run(peers_module.fetch_peers("600519", metric="pe_ttm"))
    assert calls["n"] == 2
    assert result["status"] == "loaded"
    assert result["percentile"] == 35.7


def test_warmup_percentiles_stores_all_metrics(monkeypatch) -> None:
    peers_module.clear_cache()

    async def fake_snapshot(code, metric, level):
        return {
            "ok": True,
            "status": "loaded",
            "level": "L2",
            "percentiles": {
                "pe_ttm": 40.0,
                "pb": 55.0,
                "roe": 70.0,
                "grossprofit_margin": 80.0,
            },
            "industry": {"name": "白酒"},
        }

    monkeypatch.setattr(peers_module, "_fetch_peer_snapshot", fake_snapshot)
    result = asyncio.run(peers_module.warmup_percentiles("600519"))
    assert result["status"] == "cached"
    assert result["pe_ttm"] == 40.0
    assert result["roe"] == 70.0
    assert result["grossprofit_margin"] == 80.0
    peeked = peers_module.peek_percentiles("600519")
    assert peeked["pb"] == 55.0
    assert peeked.get("reason") in {None, "ok"}
    peers_module.clear_cache()


def test_warmup_failure_marks_peers_unavailable(monkeypatch) -> None:
    peers_module.clear_cache()

    async def boom(code, metric, level):
        raise RuntimeError("peer down")

    monkeypatch.setattr(peers_module, "_fetch_peer_snapshot", boom)
    result = asyncio.run(peers_module.warmup_percentiles("002131"))
    assert result["status"] == "not_loaded"
    assert result["reason"] == "peers_unavailable"
    assert result["pe_ttm"] is None
    peers_module.clear_cache()


def test_empty_members_mark_sample_empty() -> None:
    snapshot = peers_module.build_peer_snapshot(
        "000069",
        membership={"l1_code": "801180.SI", "l1_name": "房地产"},
        members=[],
        basics=[],
        metric="pe_ttm",
        level="L1",
    )
    assert snapshot["reason"] == "sample_empty"
    assert snapshot["ok"] is False
    empty = peers_module.empty_peer_payload("000069", status="not_loaded")
    assert empty["reason"] == "peers_not_loaded"


def test_attach_industry_percentiles_warms_when_cold(monkeypatch) -> None:
    peers_module.clear_cache()

    async def fake_warmup(code: str):
        return {
            "pe_ttm": 22.5,
            "pb": 30.0,
            "roe": 88.0,
            "grossprofit_margin": 91.0,
            "status": "cached",
        }

    monkeypatch.setenv("ONEPAGE_PEER_WARMUP", "1")
    monkeypatch.setattr(routes_module.peers, "warmup_percentiles", fake_warmup)
    cards = {
        "price": {
            "metrics": [
                {
                    "key": "pe_industry_percentile",
                    "label": "PE 行业分位",
                    "tooltip": "行业分位仅展示，不进主评分",
                    "peer_metric": "pe_ttm",
                }
            ]
        }
    }
    filled, percentiles = asyncio.run(routes_module._attach_industry_percentiles("600519", cards))
    pe = next(item for item in filled["price"]["metrics"] if item["key"] == "pe_industry_percentile")
    assert pe["display"] == "22.50%"
    assert percentiles["roe"] == 88.0
    peers_module.clear_cache()


def test_peers_api(monkeypatch) -> None:
    async def fake_fetch(code: str, *, metric: str = "pe_ttm", level: str = "L2"):
        return {
            "ok": True,
            "code": code,
            "metric": metric,
            "items": [{"ts_code": "600519.SH", "name": "贵州茅台", "value": 20.0, "is_self": True}],
            "percentile": 40.0,
            "status": "loaded",
        }

    monkeypatch.setattr(routes_module.peers, "fetch_peers", fake_fetch)
    app = FastAPI()
    app.include_router(routes_module.router)
    client = TestClient(app)

    bad = client.get("/api/v1/composite/onepage/peers", params={"code": "12"})
    assert bad.status_code == 400
    response = client.get("/api/v1/composite/onepage/peers", params={"code": "600519", "metric": "pe_ttm"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["items"][0]["name"] == "贵州茅台"
    assert body["percentile"] == 40.0


def test_frontend_contains_peer_modal_and_industry_note() -> None:
    onepage_dir = Path(__file__).parent
    template = (onepage_dir / "template.html").read_text(encoding="utf-8")
    javascript = (onepage_dir / "static" / "onepage_phase2.js").read_text(encoding="utf-8")
    assert 'id="peer-modal"' in template
    assert "行业分位仅展示，不进主评分" in template
    assert "行业分位暂不可用，稍后自动回填" in template
    assert "/api/v1/composite/onepage/peers" in javascript
    assert "data-peer-metric" in javascript
    assert "is-peer-metric" in javascript
    assert "peers_unavailable" in javascript
    assert "行业分位暂不可用，稍后自动回填" in javascript
