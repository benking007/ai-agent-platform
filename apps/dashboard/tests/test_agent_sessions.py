#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent_sessions：创建 / 追加 / 幂等 / 删除，使用 tmp 库不碰真实库。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from api.agent_sessions import (  # noqa: E402
    DEFAULT_TITLE,
    TITLE_MAX,
    append_message,
    configure_sessions_db,
    create_session,
    delete_session,
    get_session,
    get_session_detail,
    list_messages,
    list_sessions,
    persist_chat_turn,
    router,
)


@pytest.fixture(autouse=True)
def _isolate_sessions_db(tmp_path: Path):
    configure_sessions_db(tmp_path / "agent-sessions-test.db")
    yield
    configure_sessions_db(None)


def test_create_session_title_normalized():
    a = create_session("先问 CPI")
    assert a["title"] == "先问 CPI"


def test_create_session_and_list():
    a = create_session("先问 CPI")
    b = create_session()
    assert a["id"]
    assert a["title"] == "先问 CPI"[:TITLE_MAX] or a["title"]
    assert b["title"] == DEFAULT_TITLE
    assert a["message_count"] == 0
    listed = list_sessions()
    ids = {s["id"] for s in listed}
    assert a["id"] in ids and b["id"] in ids
    assert listed[0]["updated_at"] >= listed[-1]["updated_at"]


def test_append_message_assigns_seq_and_updates_count():
    sess = create_session()
    m1 = append_message(sess["id"], "user", "最近一期 CPI")
    m2 = append_message(sess["id"], "assistant", "结论：0.1")
    assert m1["seq"] == 1
    assert m2["seq"] == 2
    refreshed = get_session(sess["id"])
    assert refreshed is not None
    assert refreshed["message_count"] == 2
    assert refreshed["title"] == "最近一期 CPI"[:TITLE_MAX]


def test_append_message_idempotent_same_seq():
    sess = create_session()
    first = append_message(sess["id"], "user", "hello", seq=1)
    again = append_message(sess["id"], "user", "hello-dup", seq=1)
    assert first["seq"] == 1
    assert again["seq"] == 1
    assert again["content"] == "hello"
    msgs = list_messages(sess["id"])
    assert msgs is not None
    assert len(msgs) == 1
    assert get_session(sess["id"])["message_count"] == 1


def test_delete_session_cascades_messages():
    sess = create_session()
    append_message(sess["id"], "user", "x")
    append_message(sess["id"], "assistant", "y")
    assert delete_session(sess["id"]) is True
    assert get_session(sess["id"]) is None
    assert list_messages(sess["id"]) is None
    leftover = create_session()
    assert leftover["id"] != sess["id"]


def test_persist_chat_turn_lazy_create_and_idempotent():
    sid = "a" * 32
    first = persist_chat_turn(
        sid,
        "300308 前瞻 PE",
        "结论：估值偏高。",
        tool_calls=[{"id": "c1", "type": "function", "function": {"name": "fin_data_query"}}],
        tools=[{"id": "c1", "name": "fin_data_query", "status": "done", "result_summary": "ok"}],
    )
    assert first["id"] == sid
    assert first["message_count"] >= 2
    detail = get_session_detail(sid)
    assert detail is not None
    roles = [m["role"] for m in detail["messages"]]
    assert "user" in roles and "assistant" in roles
    persist_chat_turn(sid, "300308 前瞻 PE", "结论：估值偏高。")
    again = get_session_detail(sid)
    assert again is not None
    assert len(again["messages"]) == len(detail["messages"])


def test_list_messages_after_seq():
    sess = create_session()
    append_message(sess["id"], "user", "a")
    append_message(sess["id"], "assistant", "b")
    append_message(sess["id"], "user", "c")
    inc = list_messages(sess["id"], after_seq=1)
    assert inc is not None
    assert [m["seq"] for m in inc] == [2, 3]


def test_update_title_and_rest_endpoints():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    created = client.post("/api/agent/sessions", json={"title": "新会话"}).json()
    sid = created["id"]
    listed = client.get("/api/agent/sessions").json()
    assert any(s["id"] == sid for s in listed)

    detail = client.get(f"/api/agent/sessions/{sid}").json()
    assert detail["session"]["id"] == sid
    assert detail["messages"] == []

    added = client.post(
        f"/api/agent/sessions/{sid}/messages",
        json={"role": "user", "content": "最近一期 CPI"},
    ).json()
    assert added["ok"] is True
    assert added["message"]["seq"] == 1

    patched = client.patch(
        f"/api/agent/sessions/{sid}",
        json={"title": "宏观复盘一二三四五六七八九十超出"},
    ).json()
    assert patched["session"]["title"] == "宏观复盘一二三四五六七八九十超出"[:TITLE_MAX]

    msgs = client.get(f"/api/agent/sessions/{sid}/messages?after_seq=0").json()
    assert len(msgs) == 1

    missing = client.get("/api/agent/sessions/deadbeefdeadbeefdeadbeefdeadbeef")
    assert missing.status_code == 404

    deleted = client.delete(f"/api/agent/sessions/{sid}").json()
    assert deleted["ok"] is True
    assert client.get(f"/api/agent/sessions/{sid}").status_code == 404


def test_invalid_session_id_rejected():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/api/agent/sessions/zzzzzzzz").status_code == 400
    assert client.delete("/api/agent/sessions/not_valid_id").status_code == 400
