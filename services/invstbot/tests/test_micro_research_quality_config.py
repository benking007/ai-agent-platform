"""Visual policy validation, storage isolation and real admin role boundaries."""
import json

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app import config
from app import micro_research_quality_config as quality
from app.auth import get_current_user
from app.db import get_conn
from app.micro_research_admin import router


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_ENGINE", "sqlite")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "quality.db"))
    api = FastAPI()
    api.include_router(router)
    def current_user(request: Request):
        token = request.headers.get("Authorization")
        if token == "Bearer admin":
            return {"id": 7, "role": "admin"}
        if token == "Bearer member":
            return {"id": 8, "role": "user"}
        raise HTTPException(401, "Login required")
    api.dependency_overrides[get_current_user] = current_user
    with TestClient(api) as instance:
        yield instance


PATH = "/api/admin/micro-research-config/quality"
ADMIN = {"Authorization": "Bearer admin"}


@pytest.mark.parametrize("method,payload", [("get", None), ("put", {"vision_mode": "required"})])
@pytest.mark.parametrize("headers,status", [({}, 401), ({"Authorization": "Bearer member"}, 403)])
def test_quality_endpoint_uses_real_admin_dependency(client, method, payload, headers, status):
    kwargs = {"headers": headers}
    if payload is not None:
        kwargs["json"] = payload
    assert getattr(client, method)(PATH, **kwargs).status_code == status
    assert quality.get_micro_research_quality()["vision_mode"] == "advisory"


def test_missing_table_read_uses_independent_defaults_without_creating_schema(client):
    document = quality.get_micro_research_quality_document()
    assert document == {"config": {"vision_mode": "advisory"}, "defaults": {"vision_mode": "advisory"},
                        "updated_by": None, "updated_at": None, "source": "default", "effect": "next_micro_research_run"}
    document["config"]["vision_mode"] = "off"
    document["defaults"]["vision_mode"] = "required"
    assert quality.get_micro_research_quality()["vision_mode"] == "advisory"
    with get_conn() as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='app_settings'").fetchone() is None


def test_save_reload_and_policy_snapshot_do_not_mutate_in_flight_value(client):
    first = client.put(PATH, headers=ADMIN, json={"vision_mode": "required"})
    assert first.status_code == 200
    snapshot = quality.get_micro_research_quality()
    second = client.put(PATH, headers=ADMIN, json={"vision_mode": "off"})
    assert second.status_code == 200
    assert snapshot == {"vision_mode": "required"}
    document = client.get(PATH, headers=ADMIN).json()
    assert document == second.json()
    assert document["updated_by"] == 7 and document["updated_at"] and document["source"] == "db"
    with get_conn() as conn:
        rows = conn.execute("SELECT k,v FROM app_settings").fetchall()
    assert len(rows) == 1 and rows[0]["k"] == quality.QUALITY_KEY
    assert json.loads(rows[0]["v"]) == {"config": {"vision_mode": "off"}, "updated_by": 7}


@pytest.mark.parametrize("payload", [{}, {"vision_mode": True}, {"vision_mode": None}, {"vision_mode": 1},
                                     {"vision_mode": "REQUIRED"}, {"vision_mode": "auto"},
                                     {"vision_mode": "off", "future": True}, {"vision_mode": ["off"]}])
def test_invalid_policy_is_rejected_before_schema_or_write(client, payload):
    assert client.put(PATH, headers=ADMIN, json=payload).status_code == 422
    assert quality.get_micro_research_quality_document()["source"] == "default"


@pytest.mark.parametrize("raw", ["not-json", "[]", '{"config":{"vision_mode":"off"},"updated_by":true}',
                                '{"config":{"vision_mode":"unsafe"},"updated_by":7}',
                                '{"config":{"vision_mode":"off"},"updated_by":7,"headers":{}}'])
def test_corrupt_stored_policy_falls_back_and_can_be_replaced(client, raw):
    quality.save_micro_research_quality({"vision_mode": "required"}, updated_by=7)
    with get_conn() as conn:
        conn.execute("UPDATE app_settings SET v=? WHERE k=?", (raw, quality.QUALITY_KEY))
    assert quality.get_micro_research_quality_document()["source"] == "default"
    saved = quality.save_micro_research_quality({"vision_mode": "off"}, updated_by=9)
    assert quality.get_micro_research_quality_document() == saved


def test_write_failure_returns_service_unavailable_without_database_detail(client, monkeypatch):
    def unavailable():
        raise RuntimeError("PRIVATE_DATABASE_CREDENTIAL")
    monkeypatch.setattr(quality, "get_conn", unavailable)
    response = client.put(PATH, headers=ADMIN, json={"vision_mode": "required"})
    assert response.status_code == 503 and "PRIVATE_DATABASE_CREDENTIAL" not in response.text
    assert quality.get_micro_research_quality_document()["source"] == "default"


def test_non_integer_administrator_rejected_before_write(client):
    with pytest.raises(TypeError, match="administrator"):
        quality.save_micro_research_quality({"vision_mode": "off"}, updated_by=True)
