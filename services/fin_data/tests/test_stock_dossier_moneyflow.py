"""Focused regression tests for the stock-dossier moneyflow field."""

from __future__ import annotations

import asyncio

import httpx

from composite_routes import _stock as dossier
from composite_routes import stock_dossier as dossier_route


def setup_function() -> None:
    dossier._moneyflow_cache.clear()


def test_moneyflow_uses_quick_mode_and_caches_success(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    async def fake_fetch(path: str, params: dict[str, str]):
        calls.append((path, params))
        return {
            "records": [
                {
                    "time": f"2026-09-0{day}",
                    "main_net": day,
                    "super_net": day * 2,
                    "large_net": day * 3,
                }
                for day in (6, 1, 5, 2, 4, 3)
            ]
        }

    monkeypatch.setattr(dossier, "fetch_json", fake_fetch)

    first = asyncio.run(dossier._fetch_moneyflow_5d("000001"))
    second = asyncio.run(dossier._fetch_moneyflow_5d("000001"))

    assert calls == [
        (
            "/api/v1/aspd/moneyflow/daily120",
            {"code": "000001", "quick": "true"},
        )
    ]
    assert first["date_range"] == "2026-09-02 ~ 2026-09-06"
    assert first["main_net_5d_yuan"] == 20
    assert first["_cache"]["hit"] is False
    assert second["_cache"]["hit"] is True


def test_moneyflow_timeout_is_explicit_and_never_zero_filled(monkeypatch) -> None:
    async def slow_fetch(*_args, **_kwargs):
        await asyncio.sleep(1)

    monkeypatch.setattr(dossier, "fetch_json", slow_fetch)
    monkeypatch.setattr(dossier, "MONEYFLOW_FIELD_TIMEOUT", 0.01)

    result = asyncio.run(dossier._fetch_moneyflow_5d("000001"))

    assert result["error"] == "upstream_timeout"
    assert result["status_code"] == 504
    assert result["available"] is False
    assert result["zero_filled"] is False
    assert "not zero-filled" in result["detail"]
    assert "main_net_5d_yuan" not in result


def test_moneyflow_http_failure_preserves_upstream_reason(monkeypatch) -> None:
    request = httpx.Request("GET", "http://fin-data/api/v1/aspd/moneyflow/daily120")
    response = httpx.Response(
        503,
        request=request,
        json={"error": "upstream_unavailable", "detail": "eastmoney timed out"},
    )

    async def failed_fetch(*_args, **_kwargs):
        raise httpx.HTTPStatusError("503", request=request, response=response)

    monkeypatch.setattr(dossier, "fetch_json", failed_fetch)

    result = asyncio.run(dossier._fetch_moneyflow_5d("000001"))

    assert result == {
        "error": "upstream_unavailable",
        "detail": "eastmoney timed out",
        "source": "aspd/moneyflow/daily120",
        "status_code": 503,
        "available": False,
        "zero_filled": False,
    }


def test_dossier_meta_marks_moneyflow_failure(monkeypatch) -> None:
    async def failed_moneyflow(_code: str):
        return {
            "error": "upstream_timeout",
            "detail": "values were not zero-filled",
            "source": "aspd/moneyflow/daily120",
            "status_code": 504,
        }

    monkeypatch.setitem(
        dossier._FETCHER_MAP,
        "moneyflow_5d",
        (failed_moneyflow, "aspd/moneyflow/daily120"),
    )

    result = asyncio.run(
        dossier_route(code="000001", preset="basic", include="moneyflow_5d")
    )

    assert result["moneyflow_5d"]["error"] == "upstream_timeout"
    assert result["_meta"]["failed_fields"] == ["moneyflow_5d"]
    assert result["_meta"]["sources"][0]["status"] == "fail"
