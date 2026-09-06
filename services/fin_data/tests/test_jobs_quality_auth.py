"""jobs / quality 写接口必须带管理密码。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.jobs_routes import router as jobs_router
from routes.quality_routes import router as quality_router


def _app():
    app = FastAPI()
    app.include_router(jobs_router)
    app.include_router(quality_router)
    return app


def test_jobs_and_quality_writes_require_admin_password(monkeypatch):
    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin-password")
    import routes.jobs_routes as jobs_mod

    monkeypatch.setattr(
        jobs_mod, "list_jobs", lambda **_kwargs: {"items": [], "total": 0}
    )
    client = TestClient(_app())

    denied = client.post("/api/v1/jobs", json={"type": "refresh", "scope": "quality"})
    assert denied.status_code == 401

    quality_denied = client.post("/api/v1/quality/run")
    assert quality_denied.status_code == 401

    listed = client.get("/api/v1/jobs")
    assert listed.status_code == 200


def test_jobs_create_accepts_admin_password(monkeypatch):
    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin-password")

    created: dict = {}

    def fake_create(*args, **kwargs):
        created["ok"] = True
        return {"id": 1, "type": "refresh", "status": "pending"}

    import routes.jobs_routes as jobs_mod

    monkeypatch.setattr(jobs_mod, "create_job", fake_create)
    monkeypatch.setattr(jobs_mod, "wake_worker", lambda: None)
    client = TestClient(_app())
    response = client.post(
        "/api/v1/jobs",
        json={"type": "refresh", "scope": "quality"},
        headers={"X-Admin-Password": "test-admin-password"},
    )
    assert response.status_code == 200, response.text
    assert created.get("ok") is True
