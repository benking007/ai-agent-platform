"""OnePage 报告查询历史：存储去重 / 排序 / API。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import onepage.query_history as history_module
import onepage.routes as routes_module


def _freeze_now(monkeypatch, instant: datetime) -> None:
    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return instant.replace(tzinfo=None)
            return instant.astimezone(tz)

    monkeypatch.setattr(history_module, "datetime", _FrozenDateTime)


def test_record_sorts_newest_first_and_dedups_same_code(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_PATH", tmp_path / "onepage_history.json")
    first = datetime(2026, 8, 17, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    second = datetime(2026, 8, 18, 9, 30, tzinfo=timezone(timedelta(hours=8)))
    third = datetime(2026, 8, 18, 11, 0, tzinfo=timezone(timedelta(hours=8)))

    _freeze_now(monkeypatch, first)
    history_module.record("000858", name="五粮液")
    _freeze_now(monkeypatch, second)
    history_module.record("600519", name="贵州茅台")
    _freeze_now(monkeypatch, third)
    items = history_module.record("000858", name="五粮液")

    assert [item["code"] for item in items] == ["000858", "600519"]
    assert items[0]["name"] == "五粮液"
    assert items[0]["last_query_at"].startswith("2026-08-18T11:00:00")
    assert items[1]["last_query_at"].startswith("2026-08-18T09:30:00")
    assert history_module.list_history() == items


def test_record_keeps_existing_name_when_new_name_blank(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_PATH", tmp_path / "onepage_history.json")
    history_module.record("600519", name="贵州茅台")
    items = history_module.record("600519", name="  ")
    assert len(items) == 1
    assert items[0]["name"] == "贵州茅台"


def test_record_ignores_invalid_code(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_PATH", tmp_path / "onepage_history.json")
    assert history_module.record("abc") == []
    assert history_module.record("60051") == []
    assert history_module.list_history() == []


def test_list_history_respects_limit_and_clear(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_PATH", tmp_path / "onepage_history.json")
    monkeypatch.setattr(history_module, "MAX_HISTORY_ITEMS", 3)
    for index, code in enumerate(("600519", "000858", "000001", "601318")):
        _freeze_now(
            monkeypatch,
            datetime(2026, 8, 18, 10, index, tzinfo=timezone(timedelta(hours=8))),
        )
        history_module.record(code, name=f"股票{code}")

    items = history_module.list_history(limit=2)
    assert [item["code"] for item in items] == ["601318", "000001"]
    assert history_module.clear() == []
    assert history_module.list_history() == []


def test_history_api_get_and_delete(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(history_module, "HISTORY_PATH", tmp_path / "onepage_history.json")
    history_module.record("600519", name="贵州茅台")
    history_module.record("000858", name="五粮液")

    app = FastAPI()
    app.include_router(routes_module.router)
    client = TestClient(app)

    response = client.get("/api/v1/composite/onepage/history")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert [item["code"] for item in body["items"]] == ["000858", "600519"]
    assert set(body["items"][0]) >= {"code", "name", "last_query_at"}

    limited = client.get("/api/v1/composite/onepage/history", params={"limit": 1})
    assert [item["code"] for item in limited.json()["items"]] == ["000858"]

    deleted = client.delete("/api/v1/composite/onepage/history")
    assert deleted.status_code == 200
    assert deleted.json()["items"] == []
    assert client.get("/api/v1/composite/onepage/history").json()["items"] == []


def test_aggregate_query_records_history_and_dedups(monkeypatch, tmp_path) -> None:
    history_path = tmp_path / "onepage_history.json"
    monkeypatch.setattr(history_module, "HISTORY_PATH", history_path)
    monkeypatch.setattr(routes_module.query_history, "HISTORY_PATH", history_path)
    monkeypatch.setattr(routes_module.page_cache, "CACHE_DIR", tmp_path / "cache")

    async def fake_sources(code: str, ts_code: str):
        payload = {
            "snapshot_realtime": (
                {"items": [{"name": "贵州茅台" if code == "600519" else "五粮液", "last": 100.0}]},
                None,
            ),
        }
        payload.update({
            name: ({"items": []}, None)
            for name in (
                "snapshot_daily_basic",
                "kline_daily",
                "kline_factor",
                "fundamental",
                "cashflow",
                "balance_sheet",
                "pledge",
                "flow",
                "northbound",
                "events_dividend",
                "events_share_float",
                "events_repurchase",
                "forecast",
                "research",
                "benchmark",
            )
        })
        return payload

    async def fake_comparable(code: str, ts_code: str):
        return {"available": False, "items": [], "status": "not_loaded"}, None

    monkeypatch.setattr(routes_module, "_fetch_sources", fake_sources)
    monkeypatch.setattr(routes_module, "_fetch_comparable", fake_comparable, raising=False)

    first = asyncio.run(routes_module.onepage(code="600519"))
    asyncio.run(routes_module.onepage(code="000858"))
    asyncio.run(routes_module.onepage(code="600519"))

    items = history_module.list_history()
    assert first["name"] == "贵州茅台"
    assert [item["code"] for item in items] == ["600519", "000858"]
    assert items[0]["name"] == "贵州茅台"
    assert items[1]["name"] == "五粮液"


def test_dashboard_and_page_frontends_render_query_history() -> None:
    onepage_dir = Path(__file__).parent
    dashboard = (
        Path(__file__).resolve().parents[3]
        / "apps"
        / "dashboard"
        / "static"
        / "findata"
        / "page_onepage.js"
    ).read_text(encoding="utf-8")
    javascript = (onepage_dir / "static" / "onepage.js").read_text(encoding="utf-8")
    template = (onepage_dir / "template.html").read_text(encoding="utf-8")

    assert "报告查询历史" in dashboard
    assert "/api/v1/composite/onepage/history" in dashboard
    assert "renderQueryHistory" in dashboard
    assert "暂无查询历史" in dashboard
    assert "historyWrap.hidden = false" in dashboard
    assert "报告查询历史" in template
    assert "renderQueryHistory" in javascript
    assert "/api/v1/composite/onepage/history" in javascript
    assert "暂无查询历史" in javascript
    assert 'type: "queried"' in javascript
    assert "data.type === 'queried'" in dashboard
    assert "onepage-embedded" in javascript
    new_app = (
        Path(__file__).resolve().parents[3]
        / "apps"
        / "dashboard"
        / "static"
        / "findata"
        / "new_app.js"
    ).read_text(encoding="utf-8")
    new_index = (
        Path(__file__).resolve().parents[3]
        / "apps"
        / "dashboard"
        / "static"
        / "findata"
        / "new_index.html"
    ).read_text(encoding="utf-8")
    assert "page_onepage.js?v=20260818token" in new_app
    assert "page_onepage.js?v=20260818token" in new_index
    assert "loadOnepageModule()" in new_app
