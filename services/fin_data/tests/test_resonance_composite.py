"""Resonance composite 聚合：解析与降级语义。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import httpx

_FIN_DATA = Path(__file__).resolve().parents[1]
_ROUTES = _FIN_DATA / "composite_routes"


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, _ROUTES / rel)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


rc = _load("fin_data_resonance_client", "_resonance_client.py")


def test_lights_and_composite_from_indicators():
    overview = {
        "date": "2026-10-17",
        "verdict": "机会共振",
        "red_count": 0,
        "green_count": 4,
        "indicators": [
            {"key": "composite_signal", "state": "green", "value": 72.0, "display": "72", "note": "综合"},
            {"key": "price_position", "state": "green", "value": 12.0, "display": "12.0%", "note": "60日"},
        ],
    }
    lights = rc.lights_from_indicators(overview["indicators"])
    cp, cs = rc.composite_fields_from_overview(overview, lights)
    assert cp == 72.0
    assert cs == 72.0
    row = rc.etf_overview_row({"code": "510300", "name": "HS300", "idx": "沪深300"}, overview)
    assert row["verdict_class"] == "opportunity"
    assert row["composite_prob"] == 72.0
    assert "composite_signal" in row["lights"]


def test_summarize_supply():
    raw = {
        "today": "2026-10-20",
        "updated": "2026-10-20",
        "unlock": {"horizon": "2026-12-15", "total_forward_yi": 100.0, "top": [{"code": "688001"}]},
        "reduction": {"days": 30, "total_yi": 5.5, "count": 10, "top": [{"code": "600000"}]},
        "ipo": {"total_funds_yi": 200.0, "months": [{"month": "2026-10", "count": 2}]},
    }
    out = rc.summarize_supply(raw)
    assert out["unlock_total_forward_yi"] == 100.0
    assert out["reduction_total_yi"] == 5.5
    assert len(out["unlock_top"]) == 1


def test_resonance_get_success():
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    async def _run():
        client = AsyncMock(spec=httpx.AsyncClient)
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json = MagicMock(return_value=[{"code": "510300"}])
        client.get = AsyncMock(return_value=resp)
        return await rc.resonance_get(client, "/api/etf/list")

    assert asyncio.run(_run()) == [{"code": "510300"}]


def test_resonance_get_failure_returns_none():
    import asyncio
    from unittest.mock import AsyncMock

    async def _run():
        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(side_effect=httpx.ConnectError("down"))
        return await rc.resonance_get(client, "/api/etf/list")

    assert asyncio.run(_run()) is None
