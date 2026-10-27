# -*- coding: utf-8 -*-
"""P2：定时唤醒、一句话创建、一次性删除、资料库、对话工具。"""
from __future__ import annotations

import json
import unittest
import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.agent_runtime import default_tool_allowlist
from app.agent_tool_registry import TOOL_REGISTRY, bind_tool_context_args
from app.agent_tools import _h_create_bot_schedule
from app.automation_runner import collect_due_tasks
from app.db import get_conn, init_db
from app.main import app
from app.mybot_library import _ref_for_url
from app.mybot_schedule_nl import ScheduleParseError, parse_schedule_nl
from app.mybot_wake import finalize_schedule_wake, prepare_wake
from app.scheduler import dispatch_due_task
from app.time_semantics import utc_now

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _register(client: TestClient, username: str) -> tuple[dict, int]:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass1234"},
    )
    assert response.status_code < 400, response.text
    body = response.json()
    return {"Authorization": f"Bearer {body['token']}"}, int(body["id"])


class ScheduleNlTests(unittest.TestCase):
    def test_repeat_and_once(self):
        now = datetime(2026, 10, 27, 8, 0, tzinfo=_SHANGHAI)
        daily = parse_schedule_nl("每天早上 9 点看自选", now=now)
        self.assertEqual(daily["plan_type"], "repeat")
        self.assertEqual(daily["schedule_value"], "0 9 * * *")
        work = parse_schedule_nl("每个工作日 9:30", now=now)
        self.assertEqual(work["schedule_value"], "30 9 * * 1-5")
        weekly = parse_schedule_nl("每周一早上 9 点", now=now)
        self.assertEqual(weekly["schedule_value"], "0 9 * * 1")
        interval = parse_schedule_nl("每30分钟看一眼", now=now)
        self.assertEqual(interval["schedule_value"], "*/30 * * * *")
        once = parse_schedule_nl("明天下午 3 点只提醒一次", now=now)
        self.assertEqual(once["plan_type"], "once")
        self.assertEqual(once["schedule_value"], "0 15 28 10 *")
        with self.assertRaises(ScheduleParseError):
            parse_schedule_nl("今天下午 1 点只提醒一次", now=datetime(2026, 10, 27, 16, 0, tzinfo=_SHANGHAI))


class MybotP2ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        tag = uuid.uuid4().hex[:8]
        cls.alice, cls.alice_id = _register(cls.client, f"p2_alice_{tag}")
        cls.bob, cls.bob_id = _register(cls.client, f"p2_bob_{tag}")

    def _bot(self, headers: dict, name: str) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=headers,
            json={"name": name, "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def test_create_is_scoped_and_disabled_bot_rejects(self):
        bot_id = self._bot(self.alice, "创建定时")
        other = self._bot(self.alice, "另一个")
        created = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
            json={"text": "每天早上 9 点看自选"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertEqual(body["bot_id"], bot_id)
        self.assertEqual(body["plan_type"], "repeat")
        self.assertEqual(body["schedule_value"], "0 9 * * *")
        listed = self.client.get(f"/api/mybots/{bot_id}/schedules", headers=self.alice)
        self.assertEqual([item["id"] for item in listed.json()["items"]], [body["id"]])
        other_list = self.client.get(f"/api/mybots/{other}/schedules", headers=self.alice)
        self.assertEqual(other_list.json()["items"], [])
        foreign = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.bob,
            json={"text": "每天早上 8 点"},
        )
        self.assertEqual(foreign.status_code, 404, foreign.text)

        paused = self.client.patch(
            f"/api/mybots/{bot_id}",
            headers=self.alice,
            json={"enabled": False},
        )
        self.assertEqual(paused.status_code, 200, paused.text)
        denied = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
            json={"text": "每天晚上 8 点"},
        )
        self.assertEqual(denied.status_code, 409, denied.text)

    def test_wake_respects_disabled_and_rate_limit(self):
        bot_id = self._bot(self.alice, "唤醒")
        disabled = self.client.patch(
            f"/api/mybots/{bot_id}",
            headers=self.alice,
            json={"enabled": False},
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        with self.assertRaises(HTTPException) as caught:
            prepare_wake(user_id=self.alice_id, bot_id=bot_id, text="看一下", origin="wake")
        self.assertEqual(caught.exception.status_code, 409)

        live = self._bot(self.alice, "限速")
        for _ in range(3):
            prepared = prepare_wake(
                user_id=self.alice_id, bot_id=live, text="看一下", origin="wake"
            )
            self.assertFalse(prepared["skipped"])
        with self.assertRaises(HTTPException) as limited:
            prepare_wake(user_id=self.alice_id, bot_id=live, text="再看", origin="wake")
        self.assertEqual(limited.exception.status_code, 429)

    def test_wake_endpoint_spawns_without_leaking_coroutine(self):
        bot_id = self._bot(self.alice, "接口唤醒")
        spawned: list[str] = []

        def _close(coro, name=None):
            spawned.append(str(name or ""))
            coro.close()

        with patch("app.background_tasks.spawn_background_task", _close):
            response = self.client.post(
                f"/api/mybots/{bot_id}/wake",
                headers=self.alice,
                json={"text": "到点了看一眼自选"},
            )
        self.assertEqual(response.status_code, 202, response.text)
        self.assertTrue(spawned)
        self.assertTrue(str(response.json()["run_id"]))

    def test_once_success_deletes_repeat_stays(self):
        bot_id = self._bot(self.alice, "一次")
        once = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
            json={"text": "明天下午 3 点只提醒一次看自选"},
        )
        self.assertEqual(once.status_code, 201, once.text)
        once_id = int(once.json()["id"])
        self.assertEqual(once.json()["plan_type"], "once")
        prepared = prepare_wake(
            user_id=self.alice_id,
            bot_id=bot_id,
            task_id=once_id,
            origin="schedule",
        )
        self.assertFalse(prepared["skipped"])
        finalize_schedule_wake(int(prepared["run_id"]), "failed")
        with get_conn() as conn:
            conn.execute(
                "UPDATE mybot_run SET status = 'failed' WHERE id = ?",
                (int(prepared["run_id"]),),
            )
        cooled = prepare_wake(
            user_id=self.alice_id,
            bot_id=bot_id,
            task_id=once_id,
            origin="schedule",
        )
        self.assertTrue(cooled["skipped"])
        self.assertEqual(cooled["reason"], "once_cooldown")
        still = self.client.get(f"/api/mybots/{bot_id}/schedules", headers=self.alice)
        self.assertEqual([item["id"] for item in still.json()["items"]], [once_id])

        done = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
            json={"text": "后天晚上 8 点只提醒一次"},
        )
        self.assertEqual(done.status_code, 201, done.text)
        done_id = int(done.json()["id"])
        succeeded = prepare_wake(
            user_id=self.alice_id,
            bot_id=bot_id,
            task_id=done_id,
            origin="schedule",
        )
        self.assertFalse(succeeded["skipped"])
        finalize_schedule_wake(int(succeeded["run_id"]), "succeeded")
        gone = self.client.get(f"/api/mybots/{bot_id}/schedules", headers=self.alice)
        self.assertEqual([item["id"] for item in gone.json()["items"]], [once_id])

        tomorrow = utc_now().astimezone(_SHANGHAI) + timedelta(days=1)
        repeat = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
            json={
                "cron": f"0 9 {tomorrow.day} {tomorrow.month} *",
                "text": "每天早报",
                "plan": "repeat",
            },
        )
        self.assertEqual(repeat.status_code, 201, repeat.text)
        repeat_id = int(repeat.json()["id"])
        woken = prepare_wake(
            user_id=self.alice_id,
            bot_id=bot_id,
            task_id=repeat_id,
            origin="schedule",
        )
        finalize_schedule_wake(int(woken["run_id"]), "succeeded")
        kept = self.client.get(f"/api/mybots/{bot_id}/schedules", headers=self.alice)
        kept_ids = [item["id"] for item in kept.json()["items"]]
        self.assertIn(repeat_id, kept_ids)
        self.assertIn(once_id, kept_ids)
        repeat_row = next(item for item in kept.json()["items"] if item["id"] == repeat_id)
        self.assertTrue(repeat_row["enabled"])

    def test_dispatch_uses_wake_only_for_bot_tasks(self):
        async def _run():
            wake = AsyncMock(return_value={"skipped": False, "run_id": 1})
            runner = AsyncMock(return_value={"ok": True})
            with patch("app.mybot_wake.wake_scheduled_bot", wake), patch(
                "app.automation_runner.run_automation_task_async", runner
            ):
                await dispatch_due_task({"id": 4, "user_id": 2, "bot_id": 9})
                await dispatch_due_task({"id": 5, "user_id": 2})
            wake.assert_awaited_once()
            self.assertEqual(wake.await_args.kwargs["bot_id"], 9)
            runner.assert_awaited_once()

        import asyncio

        asyncio.run(_run())

    def test_collect_due_keeps_bot_id(self):
        bot_id = self._bot(self.alice, "到期")
        created = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
            json={"cron": "* * * * *", "text": "每分钟", "plan": "repeat"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        task_id = int(created.json()["id"])
        matched = [item for item in collect_due_tasks() if item["id"] == task_id]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["bot_id"], bot_id)

    def test_library_upload_link_and_preview(self):
        bot_id = self._bot(self.alice, "资料")
        uploaded = self.client.post(
            f"/api/mybots/{bot_id}/upload",
            headers=self.alice,
            files={"file": ("note.md", "# 标题\n正文".encode(), "text/markdown")},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        item_id = int(uploaded.json()["id"])
        self.assertEqual(uploaded.json()["kind"], "file")
        image = self.client.post(
            f"/api/mybots/{bot_id}/upload",
            headers=self.alice,
            files={"file": ("dot.png", _PNG, "image/png")},
        )
        self.assertEqual(image.status_code, 200, image.text)
        self.assertEqual(image.json()["kind"], "image")
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, 'succeeded', ?, ?)",
                (self.alice_id, bot_id, "看看 https://example.com/report", "已记录"),
            )
        listing = self.client.get(f"/api/mybots/{bot_id}/library", headers=self.alice)
        self.assertEqual(listing.status_code, 200, listing.text)
        items = listing.json()["items"]
        kinds = {item["kind"] for item in items}
        self.assertIn("file", kinds)
        self.assertIn("image", kinds)
        self.assertIn("link", kinds)
        link = next(item for item in items if item["kind"] == "link")
        self.assertEqual(link["url"], "https://example.com/report")
        self.assertEqual(link["title"], "example.com")
        self.assertFalse(link["title"].startswith("http"))
        note = next(item for item in items if item["title"] == "note.md")
        self.assertEqual(note["ext"], "md")
        image_item = next(item for item in items if item["kind"] == "image")
        self.assertEqual(image_item["ext"], "png")
        self.assertTrue(link["author"])
        preview = self.client.get(
            f"/api/mybots/{bot_id}/library/{item_id}",
            headers=self.alice,
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["preview"]["type"], "text")
        self.assertIn("标题", preview.json()["preview"]["text"])
        foreign = self.client.get(f"/api/mybots/{bot_id}/library", headers=self.bob)
        self.assertEqual(foreign.status_code, 404, foreign.text)
        stopped = self.client.patch(
            f"/api/mybots/{bot_id}",
            headers=self.alice,
            json={"enabled": False},
        )
        self.assertEqual(stopped.status_code, 200, stopped.text)
        blocked = self.client.post(
            f"/api/mybots/{bot_id}/upload",
            headers=self.alice,
            files={"file": ("note.md", b"x", "text/markdown")},
        )
        self.assertEqual(blocked.status_code, 409, blocked.text)

    def test_library_skips_reply_links_and_artifacts(self):
        bot_id = self._bot(self.alice, "只收用户")
        user_url = "https://user.example/a"
        titled_url = "https://news.example/q3"
        reply_url = "https://bot.example/only"
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, 'succeeded', ?, ?)",
                (
                    self.alice_id,
                    bot_id,
                    f"用户发的 {user_url} 和 [三季报]({titled_url})",
                    f"助手附上 {reply_url} 以及 {user_url}",
                ),
            )
            conn.execute(
                "INSERT INTO library_item ("
                "user_id, bot_id, kind, title, summary, url, storage_key, mime, "
                "size_bytes, source, source_ref, created_at"
                ") VALUES (?, ?, 'link', ?, ?, ?, '', '', 0, 'message', ?, ?)",
                (
                    self.alice_id,
                    bot_id,
                    user_url,
                    user_url,
                    user_url,
                    _ref_for_url(user_url),
                    "2026-10-01 00:00:00",
                ),
            )
            conn.execute(
                "INSERT INTO library_item ("
                "user_id, bot_id, kind, title, summary, url, storage_key, mime, "
                "size_bytes, source, source_ref, created_at"
                ") VALUES (?, ?, 'link', ?, ?, ?, '', '', 0, 'message', 'replyonly', ?)",
                (
                    self.alice_id,
                    bot_id,
                    reply_url,
                    reply_url,
                    reply_url,
                    "2026-10-01 00:00:00",
                ),
            )
            task = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, bot_id, name, description, task_type, schedule_type, "
                "schedule_value, symbols, proposal, clarification) "
                "VALUES (?, ?, '产物', '', 'custom', 'daily', '09:00', '[]', '{}', '[]')",
                (self.alice_id, bot_id),
            )
            conn.execute(
                "INSERT INTO automation_run "
                "(task_id, user_id, status, output_path, output_name, started_at) "
                "VALUES (?, ?, 'success', ?, ?, ?)",
                (
                    int(task.lastrowid),
                    self.alice_id,
                    "analyses/out.md",
                    "out.md",
                    "2026-10-02 00:00:00",
                ),
            )
            artifact = conn.execute(
                "INSERT INTO library_item ("
                "user_id, bot_id, kind, title, summary, url, storage_key, mime, "
                "size_bytes, source, source_ref, created_at"
                ") VALUES (?, ?, 'doc', 'out.md', '', '', 'analyses/out.md', "
                "'text/markdown', 0, 'artifact', 'ar:seed', ?)",
                (self.alice_id, bot_id, "2026-10-02 00:00:00"),
            )
            artifact_id = int(artifact.lastrowid)
        listing = self.client.get(f"/api/mybots/{bot_id}/library", headers=self.alice)
        self.assertEqual(listing.status_code, 200, listing.text)
        items = listing.json()["items"]
        by_url = {item["url"]: item for item in items}
        self.assertIn(user_url, by_url)
        self.assertIn(titled_url, by_url)
        self.assertNotIn(reply_url, by_url)
        self.assertEqual(by_url[user_url]["title"], "user.example")
        self.assertEqual(by_url[titled_url]["title"], "三季报")
        self.assertTrue(all(item["source"] != "artifact" for item in items))
        self.assertTrue(all(not str(item["title"]).startswith("http") for item in items))
        hidden = self.client.get(
            f"/api/mybots/{bot_id}/library/{artifact_id}",
            headers=self.alice,
        )
        self.assertEqual(hidden.status_code, 404, hidden.text)
        pdf = self.client.post(
            f"/api/mybots/{bot_id}/upload",
            headers=self.alice,
            files={"file": ("brief.pdf", _PDF, "application/pdf")},
        )
        self.assertEqual(pdf.status_code, 200, pdf.text)
        self.assertEqual(pdf.json()["ext"], "pdf")
        pdf_preview = self.client.get(
            f"/api/mybots/{bot_id}/library/{pdf.json()['id']}",
            headers=self.alice,
        )
        self.assertEqual(pdf_preview.status_code, 200, pdf_preview.text)
        self.assertEqual(pdf_preview.json()["preview"]["type"], "pdf")
        doc = self.client.post(
            f"/api/mybots/{bot_id}/upload",
            headers=self.alice,
            files={"file": ("memo.docx", b"PK\x03\x04memo", "application/octet-stream")},
        )
        self.assertEqual(doc.status_code, 200, doc.text)
        self.assertEqual(doc.json()["ext"], "docx")
        office = self.client.get(
            f"/api/mybots/{bot_id}/library/{doc.json()['id']}",
            headers=self.alice,
        )
        self.assertEqual(office.status_code, 200, office.text)
        self.assertEqual(office.json()["preview"]["type"], "office")


class CreateBotScheduleToolTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        tag = uuid.uuid4().hex[:8]
        cls.alice, cls.alice_id = _register(cls.client, f"p2_tool_{tag}")

    def _bot(self) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "工具", "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def test_registry_is_write_and_off_invest_default(self):
        spec = TOOL_REGISTRY["create_bot_schedule"]
        self.assertEqual(spec.access, "write")
        self.assertEqual(spec.credential_scope, "user")
        props = spec.schema["parameters"]["properties"]
        self.assertEqual(set(props), {"text", "cron", "plan", "name", "prompt"})
        self.assertNotIn("bot_id", props)
        self.assertFalse(spec.schema["parameters"]["additionalProperties"])
        self.assertNotIn("create_bot_schedule", default_tool_allowlist("invest"))

    async def test_tool_uses_context_bot_and_refuses_other_surfaces(self):
        bot_id = self._bot()
        other = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "别的", "persona": "测试"},
        )
        other_id = int(other.json()["id"])
        bound = bind_tool_context_args(
            "create_bot_schedule",
            {
                "text": "每天早上 9 点看自选",
                "bot_id": other_id,
                "_bot_id": other_id,
                "_user_id": 1,
                "_surface": "invest",
            },
            {"user_id": self.alice_id, "bot_id": bot_id, "surface": "mybot_local"},
        )
        self.assertEqual(bound["_bot_id"], bot_id)
        self.assertEqual(bound["_user_id"], self.alice_id)
        self.assertEqual(bound["bot_id"], other_id)
        raw = await _h_create_bot_schedule(bound)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["bot_id"], bot_id)
        self.assertEqual(payload["plan_type"], "repeat")
        listed = self.client.get(f"/api/mybots/{bot_id}/schedules", headers=self.alice)
        self.assertEqual(listed.json()["items"][0]["id"], payload["id"])
        empty = self.client.get(f"/api/mybots/{other_id}/schedules", headers=self.alice)
        self.assertEqual(empty.json()["items"], [])

        refused = await _h_create_bot_schedule(
            {
                "text": "每天早上 8 点",
                "_user_id": self.alice_id,
                "_bot_id": bot_id,
                "_surface": "invest",
            }
        )
        self.assertNotIn('"ok":true', refused)

        expert = bind_tool_context_args(
            "create_bot_schedule",
            {"text": "明天下午 4 点只提醒一次", "plan": "once"},
            {"user_id": self.alice_id, "bot_id": bot_id, "surface": "expert"},
        )
        expert_raw = await _h_create_bot_schedule(expert)
        expert_payload = json.loads(expert_raw)
        self.assertEqual(expert_payload["plan_type"], "once")
        self.assertIn("删除", expert_payload["message"])
