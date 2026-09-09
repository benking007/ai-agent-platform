"""screen_badcase store 与管理员端点。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection as real_get_connection
from routes.screen_badcase_routes import router
from services import screen_badcase_store as store

BJ_TZ = timezone(timedelta(hours=8))


SQLITE_SCHEMA = """
CREATE TABLE screen_badcase (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    user_id INTEGER NULL,
    surface TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    raw_query TEXT NOT NULL,
    stage TEXT NOT NULL,
    fail_code TEXT NOT NULL,
    reason TEXT NOT NULL,
    parsed_contract TEXT NULL,
    upstream_response TEXT NULL,
    reviewed INTEGER NOT NULL DEFAULT 0,
    review_note TEXT NULL
)
"""


class _BorrowedConnection:
    """共享内存库租约：store.close() 不关闭 fixture 持有的底层连接。"""

    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def close(self):
        return None


def _store_connection(monkeypatch):
    connection = real_get_connection(":memory:")
    connection.execute(SQLITE_SCHEMA)
    connection.commit()
    monkeypatch.setattr(
        store, "get_connection", lambda: _BorrowedConnection(connection)
    )
    return connection


def _insert(**overrides):
    values = {
        "user_id": 7,
        "surface": "dashboard",
        "trace_id": "trace-1",
        "raw_query": "筛出低估值且高增长的股票",
        "stage": "executor_route",
        "fail_code": "field_unsupported",
        "reason": "缺少所需字段",
        "parsed_contract": {"logic": "AND", "predicates": ["peg"]},
        "upstream_response": {"error": "unsupported"},
        "created_at": datetime(2026, 9, 9, 10, 30, 0, 123456, tzinfo=BJ_TZ),
    }
    values.update(overrides)
    return store.insert_screen_badcase(**values)


def test_store_insert_list_filter_and_mark_reviewed(monkeypatch):
    connection = _store_connection(monkeypatch)
    try:
        first_id = _insert()
        second_id = _insert(
            user_id=None,
            trace_id="trace-2",
            fail_code="empty_result",
            stage="empty_result",
            reason="没有匹配标的",
            parsed_contract="plain contract",
            upstream_response=None,
            created_at=datetime(2026, 9, 9, 11, 0, tzinfo=BJ_TZ),
        )

        assert first_id == 1
        assert second_id == 2
        page = store.list_screen_badcases(limit=1, offset=0)
        assert page["total"] == 2
        assert [item["id"] for item in page["items"]] == [2]
        assert page["items"][0]["parsed_contract"] == "plain contract"

        filtered = store.list_screen_badcases(
            reviewed=False,
            fail_code="field_unsupported",
            from_dt=datetime(2026, 9, 9, 10, 0, tzinfo=BJ_TZ),
            to_dt=datetime(2026, 9, 9, 10, 59, 59, tzinfo=BJ_TZ),
        )
        assert filtered["total"] == 1
        assert filtered["items"][0]["parsed_contract"] == {
            "logic": "AND",
            "predicates": ["peg"],
        }
        assert filtered["items"][0]["upstream_response"] == {"error": "unsupported"}
        assert filtered["items"][0]["reviewed"] is False

        assert store.mark_reviewed(first_id, "已补充字段映射") is True
        assert store.mark_reviewed(first_id, "已补充字段映射") is True
        assert store.mark_reviewed(999, "不存在") is False
        reviewed = store.list_screen_badcases(reviewed=True)
        assert reviewed["total"] == 1
        assert reviewed["items"][0]["review_note"] == "已补充字段映射"
    finally:
        connection.close()


def test_insert_failure_is_silent(monkeypatch, caplog):
    def fail_connection():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(store, "get_connection", fail_connection)
    result = _insert()

    assert result is None
    assert "insert screen_badcase failed" in caplog.text


def _admin_app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    return app


def test_admin_list_requires_password_and_forwards_filters(monkeypatch):
    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin")
    captured = {}

    def fake_list(**kwargs):
        captured.update(kwargs)
        return {"items": [{"id": 3}], "total": 1}

    import routes.screen_badcase_routes as route_module

    monkeypatch.setattr(route_module, "list_screen_badcases", fake_list)
    client = TestClient(_admin_app())

    denied = client.get("/api/v1/admin/screen-badcases")
    assert denied.status_code == 401

    response = client.get(
        "/api/v1/admin/screen-badcases",
        params={
            "reviewed": "false",
            "fail_code": "field_unsupported",
            "from": "2026-09-01T00:00:00+08:00",
            "to": "2026-09-09T23:59:59+08:00",
            "limit": 20,
            "offset": 40,
        },
        headers={"X-Admin-Password": "test-admin"},
    )
    assert response.status_code == 200
    assert response.json() == {"items": [{"id": 3}], "total": 1}
    assert captured == {
        "reviewed": False,
        "fail_code": "field_unsupported",
        "from_dt": datetime(2026, 9, 1, 0, 0, tzinfo=BJ_TZ),
        "to_dt": datetime(2026, 9, 9, 23, 59, 59, tzinfo=BJ_TZ),
        "limit": 20,
        "offset": 40,
    }


def test_admin_review_marks_record_and_returns_404(monkeypatch):
    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", "test-admin")
    calls = []

    import routes.screen_badcase_routes as route_module

    monkeypatch.setattr(
        route_module,
        "mark_reviewed",
        lambda id, note: calls.append((id, note)) or id == 5,
    )
    client = TestClient(_admin_app())
    headers = {"X-Admin-Password": "test-admin"}

    response = client.post(
        "/api/v1/admin/screen-badcases/5/review",
        json={"review_note": "确认需要新增字段"},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "id": 5, "reviewed": True}

    missing = client.post(
        "/api/v1/admin/screen-badcases/6/review",
        json={"review_note": "not found"},
        headers=headers,
    )
    assert missing.status_code == 404
    assert calls == [(5, "确认需要新增字段"), (6, "not found")]
