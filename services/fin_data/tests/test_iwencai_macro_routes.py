"""问财宏观自然语言查询 /api/v1/macro/query 单测。

mock urllib.request.urlopen，不打真上游。覆盖：
  正常返回 datas、网关错误透传、key 缺失、page/limit 校验、空数据提示。
"""
from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
import urllib.request

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeHTTPResponse:
    def __init__(self, body: str, status: int = 200):
        self._body = body.encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _client():
    from routes import iwencai_macro_routes

    app = FastAPI()
    app.include_router(iwencai_macro_routes.router)
    return TestClient(app)


def _headers_lower(req: urllib.request.Request) -> dict[str, str]:
    return {k.lower(): v for k, v in req.header_items()}


@pytest.fixture
def dummy_key(monkeypatch):
    monkeypatch.setenv("IWENCAI_API_KEY", "test-iwencai-key")


def test_normal_datas_success(monkeypatch, dummy_key):
    captured: dict = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["headers"] = _headers_lower(req)
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeHTTPResponse(
            json.dumps(
                {
                    "datas": [
                        {"指标名称": "GDP", "数值": "126.06万亿", "时间": "2024年"},
                    ],
                    "code_count": 50,
                    "chunks_info": {"query": "2024年中国GDP"},
                },
                ensure_ascii=False,
            )
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    c = _client()
    r = c.post(
        "/api/v1/macro/query",
        json={"query": "2024年中国GDP", "limit": 3},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["query"] == "2024年中国GDP"
    assert body["code_count"] == 50
    assert body["returned_count"] == 1
    assert body["page"] == 1
    assert body["limit"] == 3
    assert body["has_more"] is True
    assert body["datas"][0]["指标名称"] == "GDP"
    assert body["chunks_info"]["query"] == "2024年中国GDP"
    assert len(body["trace_id"]) == 64
    assert "empty_data_tip" not in body

    assert captured["url"] == "https://openapi.iwencai.com/v1/query2data"
    assert captured["timeout"] == 30
    assert captured["payload"] == {
        "query": "2024年中国GDP",
        "page": "1",
        "limit": "3",
        "is_cache": "1",
        "expand_index": "true",
    }
    hdrs = captured["headers"]
    assert hdrs["authorization"] == "Bearer test-iwencai-key"
    assert hdrs["content-type"] == "application/json"
    assert hdrs["x-claw-call-type"] == "normal"
    assert hdrs["x-claw-skill-id"] == "hithink-macro-query"
    assert hdrs["x-claw-skill-version"] == "1.0.0"
    assert hdrs["x-claw-plugin-id"] == "none"
    assert hdrs["x-claw-plugin-version"] == "none"
    assert len(hdrs["x-claw-trace-id"]) == 64


def test_gateway_http_error_passthrough(monkeypatch, dummy_key):
    gateway_body = {"code": 403, "msg": "额度不足"}

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(
            url="https://openapi.iwencai.com/v1/query2data",
            code=403,
            msg="Forbidden",
            hdrs=None,
            fp=io.BytesIO(json.dumps(gateway_body, ensure_ascii=False).encode("utf-8")),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    r = _client().post("/api/v1/macro/query", json={"query": "GDP"})
    assert r.status_code == 403
    body = r.json()
    assert body["code"] == 403
    assert body["msg"] == "额度不足"
    assert body["status_code"] == 403


def test_gateway_200_without_datas_passthrough(monkeypatch, dummy_key):
    def fake_urlopen(req, timeout=None):
        return FakeHTTPResponse(
            json.dumps({"status": "error", "message": "查询次数超限"}, ensure_ascii=False)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    r = _client().post("/api/v1/macro/query", json={"query": "GDP"})
    assert r.status_code == 200
    body = r.json()
    assert "datas" not in body or body.get("datas") is None
    assert body["message"] == "查询次数超限"
    assert body["status_code"] == 200
    assert "success" not in body


def test_missing_api_key(monkeypatch):
    monkeypatch.delenv("IWENCAI_API_KEY", raising=False)
    called = {"n": 0}

    def fake_urlopen(*_a, **_k):
        called["n"] += 1
        raise AssertionError("urlopen should not be called when key is missing")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    r = _client().post("/api/v1/macro/query", json={"query": "GDP"})
    assert r.status_code == 503
    assert r.json()["error"] == "IWENCAI_API_KEY 未配置"
    assert called["n"] == 0


def test_page_limit_validation(monkeypatch, dummy_key):
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not call")),
    )
    c = _client()
    r_page = c.post("/api/v1/macro/query", json={"query": "GDP", "page": 0})
    assert r_page.status_code == 422

    r_limit_low = c.post("/api/v1/macro/query", json={"query": "GDP", "limit": 0})
    assert r_limit_low.status_code == 422

    r_limit_high = c.post("/api/v1/macro/query", json={"query": "GDP", "limit": 51})
    assert r_limit_high.status_code == 422

    r_missing_query = c.post("/api/v1/macro/query", json={"limit": 3})
    assert r_missing_query.status_code == 422


def test_empty_datas_tip(monkeypatch, dummy_key):
    def fake_urlopen(req, timeout=None):
        return FakeHTTPResponse(
            json.dumps({"datas": [], "code_count": 0, "chunks_info": {}}, ensure_ascii=False)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    r = _client().post("/api/v1/macro/query", json={"query": "不存在的宏观指标xyz"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["returned_count"] == 0
    assert body["datas"] == []
    assert body["has_more"] is False
    assert "empty_data_tip" in body
    assert "同花顺问财" in body["empty_data_tip"]


def test_network_error_structured(monkeypatch, dummy_key):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    r = _client().post("/api/v1/macro/query", json={"query": "GDP"})
    assert r.status_code == 502
    assert "error" in r.json()
    assert "网络错误" in r.json()["error"]
