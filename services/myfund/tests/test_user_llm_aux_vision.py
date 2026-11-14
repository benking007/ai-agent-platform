# -*- coding: utf-8 -*-
"""BYOK on auxiliary calls and the per-model vision flag."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import user_llm  # noqa: E402
from app.agent_types import AgentEvent, AgentResult  # noqa: E402
from app.auth import get_current_user  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.mybot_models import resolve_mybot_model  # noqa: E402
from app.mybot_progress import progress_notes_for_api, record_run_notice  # noqa: E402
from app.mybot_stream import AdaptState, adapt_agent_event  # noqa: E402
from app.points import get_balance  # noqa: E402
from app.user_llm_keys import is_byok_model_key  # noqa: E402
from app.user_llm_schema import EXTRA_COLUMNS, ensure_sqlite_columns, schema  # noqa: E402

API_KEY = "sk-test-SECRET-abcdef123456"


def setUpModule() -> None:
    init_db()


def _user_with_bot() -> tuple[int, int]:
    with get_conn() as conn:
        user_id = int(conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (f"aux_{uuid.uuid4().hex[:10]}", "unused"),
        ).lastrowid)
        bot_id = int(conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, ?, 1)",
            (user_id, "bot", ""),
        ).lastrowid)
    return user_id, bot_id


class AuxVisionTests(unittest.TestCase):
    def setUp(self) -> None:
        user_llm.set_resolver(lambda host, port: ["93.184.216.34"])
        self.addCleanup(user_llm.set_resolver, None)
        self.user_id, self.bot_id = _user_with_bot()
        app = FastAPI()
        app.include_router(user_llm.router)
        app.dependency_overrides[get_current_user] = lambda: {"id": self.user_id, "username": "u"}
        self.api = TestClient(app)
        resp = self.api.post("/api/user/llm/providers", json={
            "name": "P", "kind": "openai_compatible",
            "base_url": "https://api.example.com/v1", "api_key": API_KEY,
        })
        self.assertEqual(resp.status_code, 200, resp.text)
        self.provider_id = resp.json()["id"]

    def _model(self, **overrides) -> dict:
        body = {"label": "Text Only", "model_name": "text-1"}
        body.update(overrides)
        resp = self.api.post(f"/api/user/llm/providers/{self.provider_id}/models", json=body)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _set_default(self, model_id: int) -> None:
        resp = self.api.put("/api/user/llm/default", json={"model_id": model_id})
        self.assertEqual(resp.status_code, 200, resp.text)

    def test_vision_flag_defaults_off_and_round_trips(self) -> None:
        model = self._model()
        self.assertFalse(model["supports_vision"])
        self.assertTrue(self._model(label="Eyes", model_name="vl-1", supports_vision=True)["supports_vision"])
        patched = self.api.patch(f"/api/user/llm/models/{model['id']}", json={"supports_vision": True})
        self.assertTrue(patched.json()["supports_vision"])
        listed = self.api.get("/api/user/llm").json()["providers"][0]["models"]
        self.assertEqual([m["supports_vision"] for m in listed], [True, True])

    def test_sqlite_back_fills_column_and_mysql_migration_matches(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.executescript(schema())
        ensure_sqlite_columns(conn)
        ensure_sqlite_columns(conn)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(user_llm_model)")}
        self.assertIn("supports_vision", cols)
        migration = (ROOT / "migrations" / "20261114_user_llm_vision.sql").read_text(encoding="utf-8")
        for table, columns in EXTRA_COLUMNS.items():
            for name, decl in columns.items():
                self.assertIn(f"ALTER TABLE {table} ADD COLUMN {name} {decl};", migration)

    def test_image_turn_on_text_model_falls_back_to_platform_with_notice(self) -> None:
        self._set_default(self._model()["id"])
        plain = resolve_mybot_model(None, user_id=self.user_id, bot_id=self.bot_id)
        self.assertTrue(is_byok_model_key(plain.key))
        self.assertIsNone(plain.notice)
        image = resolve_mybot_model(None, user_id=self.user_id, bot_id=self.bot_id, needs_vision=True)
        self.assertFalse(is_byok_model_key(image.key))
        self.assertIn("Text Only", image.notice)
        self.assertIn("平台模型", image.notice)

    def test_image_turn_stays_on_vision_model(self) -> None:
        self._set_default(self._model(label="Eyes", model_name="vl-1", supports_vision=True)["id"])
        route = resolve_mybot_model(None, user_id=self.user_id, bot_id=self.bot_id, needs_vision=True)
        self.assertTrue(is_byok_model_key(route.key))
        self.assertIsNone(route.notice)

    def test_helper_model_key(self) -> None:
        self.assertEqual(user_llm.helper_model_key(self.user_id, self.bot_id, fallback="flash"), "flash")
        self.assertEqual(user_llm.helper_model_key(None, fallback="flash"), "flash")
        self._set_default(self._model()["id"])
        key = user_llm.helper_model_key(self.user_id, self.bot_id, fallback="flash")
        self.assertTrue(is_byok_model_key(key))
        self.assertEqual(
            user_llm.helper_model_key(self.user_id, self.bot_id, fallback="flash", needs_vision=True), "flash")

    def test_history_summary_runs_on_byok_model(self) -> None:
        from app.mybot_history import _llm_summarize

        self._set_default(self._model()["id"])
        agent = AsyncMock(return_value=AgentResult(answer="摘要"))
        with patch("app.agent_runtime.run_agent", new=agent):
            asyncio.run(_llm_summarize("", [{"role": "user", "content": "继续"}],
                                       user_id=self.user_id, bot_id=self.bot_id))
        self.assertTrue(is_byok_model_key(agent.await_args.args[0]))
        self.assertNotIn("user_id", agent.await_args.kwargs["context"])

    def test_notification_summary_uses_byok_without_points(self) -> None:
        from app.workflow_notifications import summarize_notification

        self._set_default(self._model()["id"])
        before = get_balance(self.user_id)
        completion = AsyncMock(return_value={"content": "市场上涨。风险仍在。", "usage": {
            "prompt_tokens": 1000, "completion_tokens": 200}})
        with (patch("app.workflow_notifications.chat_completion", new=completion),
              patch("app.points.get_balance", return_value=0)):
            text = summarize_notification("市场上涨。风险仍在。", user_id=self.user_id, run_id=1,
                                          bot_id=self.bot_id)
        self.assertEqual(text, "市场上涨。风险仍在。")
        self.assertTrue(is_byok_model_key(completion.await_args.args[0]))
        self.assertEqual(get_balance(self.user_id), before)

    def test_prompt_draft_uses_byok_and_skips_points_gate(self) -> None:
        from app.automation_prompt_draft import _prepare

        self._set_default(self._model()["id"])
        with patch("app.points.ensure_points_for_run", side_effect=AssertionError("no points gate")):
            key = _prepare(SimpleNamespace(task_id=None), self.user_id, "{}")
        self.assertTrue(is_byok_model_key(key))

    def test_notice_streams_and_persists_first(self) -> None:
        steps = adapt_agent_event(AdaptState(), AgentEvent(kind="notice", text="改用平台模型",
                                                           metadata={"kind": "model_fallback"}))
        self.assertEqual(steps, [{"kind": "step", "step": "notice", "text": "改用平台模型",
                                  "notice_kind": "model_fallback"}])
        with get_conn() as conn:
            run_id = int(conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, progress_json) "
                "VALUES (?, ?, 'running', '看图', ?)",
                (self.user_id, self.bot_id, '{"complete": {"text": "旧完成"}}'),
            ).lastrowid)
        record_run_notice(run_id, self.user_id + 999, "别人的", kind="model_fallback")
        record_run_notice(run_id, self.user_id, "改用平台模型", kind="model_fallback")
        with get_conn() as conn:
            raw = conn.execute("SELECT progress_json FROM mybot_run WHERE id = ?", (run_id,)).fetchone()[0]
        notes = progress_notes_for_api(raw)
        self.assertEqual([(n["phase"], n["text"]) for n in notes],
                         [("notice", "改用平台模型"), ("complete", "旧完成")])
        self.assertEqual(notes[0]["kind"], "model_fallback")

    def test_local_turn_streams_and_records_the_fallback_notice(self) -> None:
        from app.mybot_local import _announce_model_notice

        with get_conn() as conn:
            run_id = int(conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message) VALUES (?, ?, 'running', '看图')",
                (self.user_id, self.bot_id),
            ).lastrowid)
        seen: list[AgentEvent] = []
        _announce_model_notice(seen.append, "改用平台模型", user_id=self.user_id, run_id=run_id)
        self.assertEqual([(e.kind, e.text) for e in seen], [("notice", "改用平台模型")])
        with get_conn() as conn:
            raw = conn.execute("SELECT progress_json FROM mybot_run WHERE id = ?", (run_id,)).fetchone()[0]
        self.assertEqual(progress_notes_for_api(raw)[0]["text"], "改用平台模型")

    def test_local_turn_asks_for_vision_only_with_images(self) -> None:
        from contextlib import ExitStack

        from app.mybot_local import _execute_light_chat

        class Stop(Exception):
            pass

        for images, expected in ((["/tmp/a.png"], True), (None, False)):
            with self.subTest(images=images), ExitStack() as stack:
                for target in ("app.mybot_local._mybot_local_system_base",
                               "app.mybot_messaging.messaging_runtime_hint",
                               "app.mybot_mentions.load_turn_mention_hint", "app.mybot_memo.memo_injection_text",
                               "app.skill_service.runtime_hint", "app.mybot_work_agreement.runtime_agreement"):
                    stack.enter_context(patch(target, return_value=""))
                stack.enter_context(patch("app.mybot_local.bot_chat_tool_allowlist", return_value=[]))
                stack.enter_context(patch("app.skill_service.filter_tools", return_value=[]))
                stack.enter_context(patch("app.mybot_research.classify_research_intent",
                                          return_value=SimpleNamespace(requires_research=False)))
                resolve = stack.enter_context(patch("app.mybot_models.resolve_mybot_model", side_effect=Stop))
                with self.assertRaises(Stop):
                    asyncio.run(_execute_light_chat(user_id=self.user_id, bot_id=self.bot_id, text="看看这张图",
                                                    persona="", bot_name="b", image_paths=images))
                self.assertEqual(resolve.call_args.kwargs["needs_vision"], expected)


if __name__ == "__main__":
    unittest.main()
