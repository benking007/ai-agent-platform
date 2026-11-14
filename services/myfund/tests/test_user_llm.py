# -*- coding: utf-8 -*-
"""BYOK models: CRUD isolation, encrypted keys, SSRF guard, routing and billing."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_KEY_ENC_KEY"] = "user-llm-test-key-0123456789"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["JWT_SECRET"] = "user-llm-test-jwt-secret-not-production"
os.environ.pop("INVSTBOT_BYOK_ALLOW_PRIVATE_URLS", None)

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import user_llm  # noqa: E402
from app.auth import get_current_user  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.llm import LLMError, _build_body, _load_model, resolve_model_timeout_sec  # noqa: E402
from app.model_routing import normalize_model_reference, resolve_model_route  # noqa: E402
from app.mybot_models import resolve_mybot_model  # noqa: E402
from app.points import consume_points, ensure_points_for_run, estimate_run_points, get_balance, InsufficientPointsError  # noqa: E402
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES  # noqa: E402
from app.schema_sqlite import SCHEMA  # noqa: E402
from app.user_llm_keys import make_byok_key, parse_byok_key  # noqa: E402
from app.user_llm_schema import TABLES, schema  # noqa: E402

API_KEY = "sk-test-SECRET-abcdef123456"
PUBLIC_IP = "93.184.216.34"


def setUpModule() -> None:
    init_db()


def _public_resolver(host: str, port: int):
    return [PUBLIC_IP]


def _user_with_bot() -> tuple[int, int]:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (f"byok_{uuid.uuid4().hex[:10]}", "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, ?, 1)",
            (user_id, "bot", ""),
        )
        return user_id, int(cur.lastrowid)


def _client(user_id: int) -> TestClient:
    app = FastAPI()
    app.include_router(user_llm.router)
    app.dependency_overrides[get_current_user] = lambda: {"id": user_id, "username": "u"}
    return TestClient(app)


class _Resp:
    def __init__(self, status: int, payload: dict | None = None):
        self.status_code = status
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeClient:
    calls: list[tuple[str, dict, dict]] = []
    response = _Resp(200, {"data": [{"id": "gpt-x"}, {"id": "gpt-y"}]})

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, headers=None):
        _FakeClient.calls.append((url, headers or {}, self.kwargs))
        return _FakeClient.response


class UserLlmTests(unittest.TestCase):
    def setUp(self) -> None:
        user_llm.set_resolver(_public_resolver)
        user_llm._probe_hits.clear()
        self.user_id, self.bot_id = _user_with_bot()
        self.other_id, self.other_bot = _user_with_bot()
        self.api = _client(self.user_id)
        self.other = _client(self.other_id)

    def tearDown(self) -> None:
        user_llm.set_resolver(None)

    def _provider(self, client: TestClient | None = None, **overrides) -> dict:
        body = {"name": "My OpenAI", "kind": "openai_compatible",
                "base_url": "https://api.example.com/v1/", "api_key": API_KEY}
        body.update(overrides)
        resp = (client or self.api).post("/api/user/llm/providers", json=body)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _model(self, provider_id: int, client: TestClient | None = None, **overrides) -> dict:
        body = {"label": "GPT X", "model_name": "gpt-x", "context_tokens": 32768}
        body.update(overrides)
        resp = (client or self.api).post(f"/api/user/llm/providers/{provider_id}/models", json=body)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def test_schema_registered_for_both_engines(self) -> None:
        for table in TABLES:
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", SCHEMA)
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", MYSQL_SCHEMA)
            self.assertIn(table, MYSQL_TABLES)
        migration = (ROOT / "migrations" / "20261113_user_llm_byok.sql").read_text(encoding="utf-8")
        self.assertIn(schema(mysql=True).strip(), migration)

    def test_key_signature_rejects_tampering(self) -> None:
        key = make_byok_key(7, 9)
        self.assertEqual(parse_byok_key(key), (7, 9))
        self.assertIsNone(parse_byok_key(key.replace("byok:7:", "byok:8:")))
        self.assertIsNone(parse_byok_key(key[:-1] + ("0" if key[-1] != "0" else "1")))
        self.assertIsNone(parse_byok_key("byok:7:9"))
        self.assertIsNone(parse_byok_key("mybot_flash"))
        self.assertEqual(normalize_model_reference(key), key)
        self.assertEqual(resolve_model_route(key).key, key)
        self.assertEqual(normalize_model_reference("byok:7:9:0000000000000000"), "auto")
        self.assertNotEqual(resolve_model_route("byok:7:9:0000000000000000").key, "byok:7:9:0000000000000000")

    def test_base_url_guard(self) -> None:
        check = user_llm.check_base_url
        self.assertEqual(check("https://api.example.com/v1/"), "https://api.example.com/v1")
        for bad in (
            "http://api.example.com/v1",
            "https://user:pw@api.example.com",
            "https://localhost/v1",
            "https://svc.internal/v1",
            "https://127.0.0.1/v1",
            "https://10.1.2.3/v1",
            "https://169.254.169.254/latest",
            "https://[::1]/v1",
            "https://api.example.com/v1?x=1",
            "ftp://api.example.com",
        ):
            with self.assertRaises(user_llm.UnsafeProviderUrl, msg=bad):
                check(bad)
        user_llm.set_resolver(lambda host, port: [PUBLIC_IP, "192.168.1.5"])
        with self.assertRaises(user_llm.UnsafeProviderUrl):
            check("https://rebind.example.com")

        def _fail(host, port):
            raise OSError("nxdomain")

        user_llm.set_resolver(_fail)
        with self.assertRaises(user_llm.UnsafeProviderUrl):
            check("https://missing.example.com")

    def test_provider_api_key_is_encrypted_and_never_returned(self) -> None:
        provider = self._provider()
        self.assertNotIn("api_key", provider)
        self.assertTrue(provider["has_api_key"])
        self.assertEqual(provider["api_key_hint"], "••••3456")
        self.assertEqual(provider["base_url"], "https://api.example.com/v1")
        with get_conn() as conn:
            stored = conn.execute(
                "SELECT api_key_enc FROM user_llm_provider WHERE id = ?", (provider["id"],)
            ).fetchone()["api_key_enc"]
        self.assertTrue(stored.startswith("enc:v1:"))
        self.assertNotIn(API_KEY, stored)
        listing = self.api.get("/api/user/llm")
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn(API_KEY, listing.text)
        updated = self.api.patch(
            f"/api/user/llm/providers/{provider['id']}", json={"name": "Renamed", "api_key": ""}
        ).json()
        self.assertEqual(updated["name"], "Renamed")
        self.assertEqual(updated["api_key_hint"], "••••3456")

    def test_provider_validation(self) -> None:
        bad_url = self.api.post("/api/user/llm/providers", json={
            "name": "x", "kind": "openai_compatible", "base_url": "https://10.0.0.1", "api_key": API_KEY})
        self.assertEqual(bad_url.status_code, 422)
        bad_kind = self.api.post("/api/user/llm/providers", json={
            "name": "x", "kind": "anthropic", "base_url": "https://api.example.com", "api_key": API_KEY})
        self.assertEqual(bad_kind.status_code, 422)
        short_key = self.api.post("/api/user/llm/providers", json={
            "name": "x", "kind": "openai_compatible", "base_url": "https://api.example.com", "api_key": "k"})
        self.assertEqual(short_key.status_code, 422)

    def test_users_cannot_touch_each_others_config(self) -> None:
        provider = self._provider()
        model = self._model(provider["id"])
        self.assertEqual(self.other.get("/api/user/llm").json()["providers"], [])
        self.assertEqual(self.other.patch(f"/api/user/llm/providers/{provider['id']}", json={"name": "x"}).status_code, 404)
        self.assertEqual(self.other.delete(f"/api/user/llm/providers/{provider['id']}").status_code, 404)
        self.assertEqual(self.other.post(f"/api/user/llm/providers/{provider['id']}/models",
                                         json={"label": "x", "model_name": "y"}).status_code, 404)
        self.assertEqual(self.other.patch(f"/api/user/llm/models/{model['id']}", json={"label": "x"}).status_code, 404)
        self.assertEqual(self.other.put("/api/user/llm/default", json={"model_id": model["id"]}).status_code, 404)
        self.assertEqual(self.other.put(f"/api/user/llm/bots/{self.other_bot}", json={"model_id": model["id"]}).status_code, 404)
        self.assertEqual(self.api.put(f"/api/user/llm/bots/{self.other_bot}", json={"model_id": model["id"]}).status_code, 404)
        self.assertEqual(self.other.post(f"/api/user/llm/providers/{provider['id']}/probe").status_code, 404)

    def test_resolver_prefers_bot_override_then_default_then_platform(self) -> None:
        platform = resolve_mybot_model(None, user_id=self.user_id, bot_id=self.bot_id)
        self.assertFalse(platform.key.startswith("byok:"))
        provider = self._provider()
        default_model = self._model(provider["id"])
        bot_model = self._model(provider["id"], label="Bot", model_name="gpt-bot", context_tokens=16384)
        self.api.put("/api/user/llm/default", json={"model_id": default_model["id"]})
        route = resolve_mybot_model(None, user_id=self.user_id, bot_id=self.bot_id)
        self.assertEqual(route.key, make_byok_key(self.user_id, default_model["id"]))
        self.assertEqual(route.backend, "gpt-x")
        self.assertEqual(route.input_tokens, 32768)
        self.api.put(f"/api/user/llm/bots/{self.bot_id}", json={"model_id": bot_model["id"]})
        self.assertEqual(
            resolve_mybot_model(None, user_id=self.user_id, bot_id=self.bot_id).backend, "gpt-bot"
        )
        self.api.patch(f"/api/user/llm/models/{bot_model['id']}", json={"enabled": False})
        self.assertEqual(
            resolve_mybot_model(None, user_id=self.user_id, bot_id=self.bot_id).backend, "gpt-x"
        )
        self.assertEqual(self.api.get("/api/user/llm").json()["default_model_id"], default_model["id"])
        self.api.delete(f"/api/user/llm/providers/{provider['id']}")
        self.assertFalse(resolve_mybot_model(None, user_id=self.user_id).key.startswith("byok:"))
        self.assertIsNone(self.api.get("/api/user/llm").json()["default_model_id"])
        self.assertFalse(resolve_mybot_model(None).key.startswith("byok:"))

    def test_explicit_byok_key_only_for_owner(self) -> None:
        provider = self._provider()
        model = self._model(provider["id"])
        key = make_byok_key(self.user_id, model["id"])
        self.assertEqual(resolve_mybot_model(key, user_id=self.user_id).key, key)
        self.assertFalse(resolve_mybot_model(key, user_id=self.other_id).key.startswith("byok:"))
        self.assertFalse(resolve_mybot_model(key).key.startswith("byok:"))

    def test_load_model_byok_row(self) -> None:
        provider = self._provider()
        model = self._model(provider["id"], timeout_sec=45, max_tokens=4096)
        key = make_byok_key(self.user_id, model["id"])
        row = _load_model(key)
        self.assertEqual(row["catalog"], "byok")
        self.assertEqual(row["backend"], "gpt-x")
        self.assertEqual(row["base_url"], "https://api.example.com/v1")
        self.assertEqual(row["api_key"], API_KEY)
        self.assertEqual(row["max_tokens"], 4096)
        self.assertEqual(resolve_model_timeout_sec(key), 45.0)
        body = _build_body(row, [{"role": "user", "content": "hi"}], stream=False, tools=None,
                           temperature=None, max_tokens=None, role="invest")
        self.assertNotIn("thinking", body)
        self.assertEqual(body["model"], "gpt-x")
        with self.assertRaises(LLMError):
            _load_model(key.replace(f"byok:{self.user_id}:", f"byok:{self.other_id}:"))
        user_llm.set_resolver(lambda host, port: ["10.0.0.8"])
        with self.assertRaises(LLMError):
            _load_model(key)

    def test_deepseek_kind_keeps_thinking_protocol(self) -> None:
        provider = self._provider(kind="deepseek")
        model = self._model(provider["id"], model_name="deepseek-chat")
        row = _load_model(make_byok_key(self.user_id, model["id"]))
        body = _build_body(row, [{"role": "user", "content": "hi"}], stream=False, tools=None,
                           temperature=None, max_tokens=None, role="invest")
        self.assertIn("thinking", body)

    def test_byok_turns_bypass_points(self) -> None:
        provider = self._provider()
        model = self._model(provider["id"])
        key = make_byok_key(self.user_id, model["id"])
        with get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO user_point_account (user_id, balance) VALUES (?, 0)", (self.user_id,))
            conn.execute("UPDATE user_point_account SET balance = 0 WHERE user_id = ?", (self.user_id,))
        estimate = estimate_run_points(self.user_id, "mybot_local", key)
        self.assertEqual((estimate.points, estimate.source), (0, "byok"))
        self.assertEqual(ensure_points_for_run(self.user_id, "mybot_local", key, reserve=True, ref_id="r1").points, 0)
        with self.assertRaises(InsufficientPointsError):
            ensure_points_for_run(self.user_id, "mybot_local", "mybot_flash")
        consume_points(self.user_id, key, 100_000, 50_000, "byok-ref-1")
        self.assertEqual(get_balance(self.user_id), 0)

    def test_probe_returns_model_ids_without_secrets(self) -> None:
        provider = self._provider()
        _FakeClient.calls = []
        _FakeClient.response = _Resp(200, {"data": [{"id": "gpt-x"}, {"id": "gpt-y"}]})
        with patch.object(user_llm.httpx, "Client", _FakeClient):
            resp = self.api.post(f"/api/user/llm/providers/{provider['id']}/probe")
        self.assertEqual(resp.json(), {"ok": True, "status": 200, "error": "", "models": ["gpt-x", "gpt-y"]})
        url, headers, kwargs = _FakeClient.calls[0]
        self.assertEqual(url, "https://api.example.com/v1/models")
        self.assertEqual(headers["Authorization"], f"Bearer {API_KEY}")
        self.assertFalse(kwargs["follow_redirects"])
        _FakeClient.response = _Resp(302)
        with patch.object(user_llm.httpx, "Client", _FakeClient):
            redirected = self.api.post(f"/api/user/llm/providers/{provider['id']}/probe").json()
        self.assertFalse(redirected["ok"])
        self.assertNotIn(API_KEY, str(redirected))

    def test_probe_rate_limited(self) -> None:
        provider = self._provider()
        _FakeClient.response = _Resp(401)
        with patch.object(user_llm.httpx, "Client", _FakeClient):
            codes = [self.api.post(f"/api/user/llm/providers/{provider['id']}/probe").status_code
                     for _ in range(user_llm._PROBE_LIMIT + 1)]
        self.assertEqual(codes[-1], 429)
        self.assertTrue(all(code == 200 for code in codes[:-1]))

    def test_model_test_uses_runtime_path(self) -> None:
        provider = self._provider()
        model = self._model(provider["id"])
        calls = []

        async def _fake_completion(key, messages, **kwargs):
            calls.append(key)
            return {"content": "pong"}

        with patch("app.llm.chat_completion", _fake_completion):
            result = self.api.post(f"/api/user/llm/models/{model['id']}/test").json()
        self.assertTrue(result["ok"])
        self.assertEqual(calls, [make_byok_key(self.user_id, model["id"])])

        async def _fail(key, messages, **kwargs):
            raise LLMError("denied", status_code=401)

        with patch("app.llm.chat_completion", _fail):
            failed = self.api.post(f"/api/user/llm/models/{model['id']}/test").json()
        self.assertEqual((failed["ok"], failed["error"]), (False, "API Key 无效或无权限"))


if __name__ == "__main__":
    unittest.main()
