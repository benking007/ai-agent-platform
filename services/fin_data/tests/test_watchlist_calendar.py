"""watchlist-calendar 缺参契约：codes 必填，文案与参数名一致。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from composite_routes.watchlist_calendar import router


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/composite")
    return TestClient(app)


def test_watchlist_calendar_missing_codes_is_400_and_names_codes():
    r = _client().get("/api/v1/composite/watchlist-calendar")
    assert r.status_code == 400
    body = r.json()
    assert body["error"] == "missing_codes"
    assert "codes" in body["detail"]
    assert "ts_code" not in body["detail"]


def test_watchlist_calendar_empty_codes_keeps_missing_codes():
    r = _client().get("/api/v1/composite/watchlist-calendar", params={"codes": ""})
    assert r.status_code == 400
    body = r.json()
    assert body["error"] == "missing_codes"
    assert "codes" in body["detail"]


def test_watchlist_calendar_whitespace_codes_keeps_missing_codes():
    r = _client().get("/api/v1/composite/watchlist-calendar", params={"codes": " , , "})
    assert r.status_code == 400
    assert r.json()["error"] == "missing_codes"


def test_watchlist_calendar_openapi_marks_codes_required():
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/composite")
    params = {
        item["name"]: item
        for item in app.openapi()["paths"]["/api/v1/composite/watchlist-calendar"][
            "get"
        ]["parameters"]
    }
    assert params["codes"]["required"] is True
    assert "codes" in params["codes"]["description"]
    assert ".SH" in params["codes"]["description"]
