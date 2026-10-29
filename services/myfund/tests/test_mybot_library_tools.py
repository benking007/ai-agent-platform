# -*- coding: utf-8 -*-
"""Bot 本地对话读写管理页资料库：当前用户 + 当前 bot 的 library_item。"""
from __future__ import annotations

import asyncio
import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.agent_runtime import default_tool_allowlist
from app.agent_tool_registry import TOOL_REGISTRY
from app.agent_tools import invoke_tool
from app.agent_types import AgentResult
from app.automation_policy import AUTOMATION_CHILD_TOOLS, AUTOMATION_TOOL_GROUPS
from app.db import get_conn, init_db
from app.main import app
from app.mybot_library import (
    BOT_TEXT_MAX_CHARS,
    LIBRARY_READ_TOOLS,
    LIBRARY_WRITE_TOOLS,
    SOURCE_BOT,
)
from app.mybot_local import _library_runtime_hint, bot_chat_tool_allowlist, execute_local_turn
from app.mybot_route import RouteDecision
from app.uploads import resolve_upload_path

_BODY = "# 持仓\n\n钱押在哪。UNIQUE_LIBRARY_BODY_9f3a\n"
_FORBIDDEN = ("钉钉", "dingtalk", "DingTalk", "输出区")


def _register(client: TestClient, username: str) -> tuple[dict, int]:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass1234"},
    )
    assert response.status_code < 400, response.text
    body = response.json()
    return {"Authorization": f"Bearer {body['token']}"}, int(body["id"])


def _turn_context(*, user_id: int, bot_id: int, user: bool = True, surface: str = "mybot_local") -> dict:
    return {
        "user_id": user_id,
        "bot_id": bot_id,
        "surface": surface,
        "user_turn": user,
        "turn_origin": "message" if user else "wake",
        "schedule_wake": not user,
        "_agent_run": {"surface": surface},
    }


class LibraryToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        tag = uuid.uuid4().hex[:8]
        cls.alice, cls.alice_id = _register(cls.client, f"lib_alice_{tag}")
        cls.bob, cls.bob_id = _register(cls.client, f"lib_bob_{tag}")

    def _bot(self, headers: dict, name: str) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=headers,
            json={"name": name, "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def _save(self, bot_id: int, **kwargs) -> dict:
        payload = {"title": "持仓分析_2026-10-29.md", "body": _BODY}
        payload.update(kwargs)
        text = asyncio.run(
            invoke_tool(
                "library_save",
                payload,
                context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
            )
        )
        return json.loads(text)

    def test_descriptions_name_manage_library_and_skip_other_stores(self):
        names = LIBRARY_READ_TOOLS + LIBRARY_WRITE_TOOLS
        grouped = {tool for tools in AUTOMATION_TOOL_GROUPS.values() for tool in tools}
        for name in names:
            spec = TOOL_REGISTRY[name]
            self.assertEqual(spec.access, "write", name)
            self.assertEqual(spec.credential_scope, "user", name)
            text = spec.description
            self.assertIn("管理页", text, name)
            self.assertIn("library_item", text, name)
            self.assertIn("当前", text, name)
            for banned in _FORBIDDEN:
                self.assertNotIn(banned, text, name)
            self.assertNotIn(name, default_tool_allowlist("invest"), name)
            self.assertNotIn(name, grouped, name)
            self.assertNotIn(name, AUTOMATION_CHILD_TOOLS, name)
        self.assertIn("source 记为 bot", TOOL_REGISTRY["library_save"].description)
        self.assertIn("资料库列表", TOOL_REGISTRY["library_save"].description)
        self.assertIn("library_list", bot_chat_tool_allowlist(allow_task_writes=False))
        self.assertNotIn("library_save", bot_chat_tool_allowlist(allow_task_writes=False))
        self.assertIn("library_save", bot_chat_tool_allowlist(allow_task_writes=True))
        hint = _library_runtime_hint(True)
        self.assertIn("library_save", hint)
        self.assertIn("管理页", hint)
        quiet = _library_runtime_hint(False)
        self.assertIn("library_list", quiet)
        self.assertNotIn("library_save", quiet)
        for banned in _FORBIDDEN:
            self.assertNotIn(banned, hint)
            self.assertNotIn(banned, quiet)

    def test_save_shows_in_library_list_and_preview(self):
        bot_id = self._bot(self.alice, "资料库")
        other_id = self._bot(self.alice, "另一个")
        bob_id = self._bot(self.bob, "鲍勃")
        saved = self._save(bot_id)
        self.assertTrue(saved["ok"], saved)
        self.assertTrue(saved["created"])
        self.assertTrue(saved["visible_in_library"])
        self.assertEqual(saved["source"], SOURCE_BOT)
        item_id = int(saved["item"]["id"])
        self.assertEqual(saved["item"]["source"], "bot")
        self.assertEqual(saved["item"]["ext"], "md")
        self.assertEqual(saved["item"]["title"], "持仓分析_2026-10-29.md")

        again = self._save(bot_id, body=_BODY + "第二份\n")
        self.assertNotEqual(int(again["item"]["id"]), item_id)

        listing = self.client.get(f"/api/mybots/{bot_id}/library", headers=self.alice)
        self.assertEqual(listing.status_code, 200, listing.text)
        items = listing.json()["items"]
        by_id = {int(item["id"]): item for item in items}
        self.assertIn(item_id, by_id)
        self.assertIn(int(again["item"]["id"]), by_id)
        self.assertEqual(by_id[item_id]["source"], "bot")
        self.assertTrue(all(item["source"] != "artifact" for item in items))

        preview = self.client.get(
            f"/api/mybots/{bot_id}/library/{item_id}",
            headers=self.alice,
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["preview"]["type"], "text")
        self.assertIn("UNIQUE_LIBRARY_BODY_9f3a", preview.json()["preview"]["text"])
        downloaded = self.client.get(
            f"/api/mybots/{bot_id}/library/{item_id}/file",
            headers=self.alice,
        )
        self.assertEqual(downloaded.status_code, 200, downloaded.text)
        self.assertIn("UNIQUE_LIBRARY_BODY_9f3a", downloaded.text)

        with get_conn() as conn:
            row = conn.execute(
                "SELECT storage_key, source FROM library_item WHERE id = ?",
                (item_id,),
            ).fetchone()
            conn.execute(
                "INSERT INTO library_item ("
                "user_id, bot_id, kind, title, summary, url, storage_key, mime, "
                "size_bytes, source, source_ref, created_at"
                ") VALUES (?, ?, 'doc', 'out.md', '', '', 'analyses/out.md', "
                "'text/markdown', 12, 'artifact', ?, ?)",
                (self.alice_id, bot_id, f"ar:{uuid.uuid4().hex[:12]}", "2026-10-02 00:00:00"),
            )
        path = resolve_upload_path(str(row["storage_key"]), self.alice_id)
        self.assertIsNotNone(path)
        self.assertEqual(row["source"], "bot")
        self.assertIn("UNIQUE_LIBRARY_BODY_9f3a", path.read_text(encoding="utf-8"))

        visible = self.client.get(f"/api/mybots/{bot_id}/library", headers=self.alice)
        self.assertTrue(all(item["source"] != "artifact" for item in visible.json()["items"]))
        self.assertTrue(any(item["source"] == "bot" for item in visible.json()["items"]))
        with get_conn() as conn:
            artifact_id = int(
                conn.execute(
                    "SELECT id FROM library_item WHERE user_id = ? AND bot_id = ? AND source = 'artifact'",
                    (self.alice_id, bot_id),
                ).fetchone()["id"]
            )
        missing = self.client.get(
            f"/api/mybots/{bot_id}/library/{artifact_id}",
            headers=self.alice,
        )
        self.assertEqual(missing.status_code, 404, missing.text)

        uploaded = self.client.post(
            f"/api/mybots/{bot_id}/upload",
            headers=self.alice,
            files={"file": ("note.md", b"# user upload\n", "text/markdown")},
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        self.assertEqual(uploaded.json()["source"], "upload")
        listed_ids = {
            int(item["id"])
            for item in self.client.get(f"/api/mybots/{bot_id}/library", headers=self.alice).json()["items"]
        }
        self.assertIn(int(uploaded.json()["id"]), listed_ids)
        self.assertIn(item_id, listed_ids)

        other = self.client.get(f"/api/mybots/{other_id}/library", headers=self.alice)
        self.assertEqual(other.json()["items"], [])
        foreign = self.client.get(f"/api/mybots/{bot_id}/library", headers=self.bob)
        self.assertEqual(foreign.status_code, 404, foreign.text)

        found = json.loads(
            asyncio.run(
                invoke_tool(
                    "library_search",
                    {"title": "持仓"},
                    context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
                )
            )
        )
        self.assertGreaterEqual(found["total"], 2)
        self.assertTrue(all("持仓" in item["title"] for item in found["items"]))
        missed = json.loads(
            asyncio.run(
                invoke_tool(
                    "library_search",
                    {"title": "UNIQUE_LIBRARY_BODY_9f3a"},
                    context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
                )
            )
        )
        self.assertEqual(missed["total"], 0, missed)
        looked = json.loads(
            asyncio.run(
                invoke_tool(
                    "library_preview",
                    {"id": item_id},
                    context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
                )
            )
        )
        self.assertEqual(looked["preview"]["type"], "text")
        self.assertIn("UNIQUE_LIBRARY_BODY_9f3a", looked["preview"]["text"])
        denied = json.loads(
            asyncio.run(
                invoke_tool(
                    "library_preview",
                    {"id": item_id},
                    context=_turn_context(user_id=self.bob_id, bot_id=bob_id),
                )
            )
        )
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["message"], "资料不存在")
        absent = asyncio.run(
            invoke_tool(
                "library_preview",
                {"id": item_id},
                context=_turn_context(user_id=self.alice_id, bot_id=other_id),
            )
        )
        self.assertIn("资料不存在", absent)

    def test_plain_text_and_rejects(self):
        bot_id = self._bot(self.alice, "文本")
        saved = self._save(bot_id, title="备忘", body="纯文本一行\n第二行", ext="txt")
        self.assertEqual(saved["item"]["title"], "备忘.txt")
        self.assertEqual(saved["item"]["ext"], "txt")
        preview = json.loads(
            asyncio.run(
                invoke_tool(
                    "library_preview",
                    {"id": saved["item"]["id"]},
                    context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
                )
            )
        )
        self.assertIn("第二行", preview["preview"]["text"])

        mismatch = asyncio.run(
            invoke_tool(
                "library_save",
                {"title": "笔记.txt", "body": "x", "ext": "md"},
                context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
            )
        )
        self.assertIn("不一致", mismatch)
        empty = asyncio.run(
            invoke_tool(
                "library_save",
                {"title": "空", "body": "  \n"},
                context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
            )
        )
        self.assertIn("正文不能为空", empty)
        pdf = asyncio.run(
            invoke_tool(
                "library_save",
                {"title": "简报", "body": "x", "ext": "pdf"},
                context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
            )
        )
        self.assertIn("Markdown", pdf)
        huge = asyncio.run(
            invoke_tool(
                "library_save",
                {"title": "太长", "body": "文" * (BOT_TEXT_MAX_CHARS + 1)},
                context=_turn_context(user_id=self.alice_id, bot_id=bot_id),
            )
        )
        self.assertIn(str(BOT_TEXT_MAX_CHARS), huge)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM library_item WHERE bot_id = ? AND title LIKE '太长%'",
                (bot_id,),
            ).fetchone()
        self.assertEqual(int(row["n"]), 0)

    def test_non_user_turn_and_other_surface_cannot_write(self):
        bot_id = self._bot(self.alice, "闸门")
        kept = self._save(bot_id, title="醒着也能读", body="这份还在")
        self.assertTrue(kept["ok"], kept)
        before = self._count(bot_id)
        for origin, flags in (
            ("wake", {"schedule_wake": True, "user_turn": False, "turn_origin": "wake"}),
            ("peer", {"peer_message": True, "user_turn": False, "turn_origin": "peer"}),
        ):
            context = {
                "user_id": self.alice_id,
                "bot_id": bot_id,
                "surface": "mybot_local",
                "_agent_run": {"surface": "mybot_local"},
                **flags,
            }
            text = asyncio.run(
                invoke_tool(
                    "library_save",
                    {"title": f"不该写入-{origin}", "body": "不行"},
                    context=context,
                )
            )
            payload = json.loads(text)
            self.assertFalse(payload["ok"], text)
            self.assertEqual(payload["code"], "self_talk_forbidden")
        expert = asyncio.run(
            invoke_tool(
                "library_save",
                {"title": "专家不写", "body": "不行"},
                context=_turn_context(
                    user_id=self.alice_id,
                    bot_id=bot_id,
                    surface="expert",
                ),
            )
        )
        self.assertIn("管理页", expert)
        self.assertNotIn("钉钉", expert)
        self.assertEqual(self._count(bot_id), before)
        listed = json.loads(
            asyncio.run(
                invoke_tool(
                    "library_list",
                    {},
                    context=_turn_context(user_id=self.alice_id, bot_id=bot_id, user=False),
                )
            )
        )
        self.assertTrue(listed["ok"], listed)
        self.assertEqual([item["id"] for item in listed["items"]], [kept["item"]["id"]])

    def test_context_identity_wins_over_model_args(self):
        alice_bot = self._bot(self.alice, "归属")
        bob_bot = self._bot(self.bob, "别人的")
        text = asyncio.run(
            invoke_tool(
                "library_save",
                {
                    "title": "归属测试",
                    "body": "只属于爱丽丝",
                    "_user_id": self.bob_id,
                    "_bot_id": bob_bot,
                },
                context=_turn_context(user_id=self.alice_id, bot_id=alice_bot),
            )
        )
        saved = json.loads(text)
        self.assertTrue(saved["ok"], text)
        alice_items = self.client.get(
            f"/api/mybots/{alice_bot}/library", headers=self.alice
        ).json()["items"]
        self.assertTrue(any(item["title"] == "归属测试.md" for item in alice_items))
        bob_items = self.client.get(
            f"/api/mybots/{bob_bot}/library", headers=self.bob
        ).json()["items"]
        self.assertEqual(bob_items, [])

    def test_stale_system_prompt_still_points_at_library_tools(self):
        decision = RouteDecision("local", "chat", "unclassified", (), None)

        async def _run(**kwargs):
            light = AsyncMock(return_value=AgentResult(answer="好"))
            with (
                patch("app.mybot_local._mybot_local_system_base", return_value="你是用户的 Bot「甲」。"),
                patch("app.agent_runtime.run_agent", new=light),
            ):
                await execute_local_turn(
                    decision,
                    user_id=self.alice_id,
                    bot_id=1,
                    text="把持仓分析写进资料库",
                    **kwargs,
                )
            return light.await_args.kwargs

        user = asyncio.run(_run())
        self.assertIn("library_save", user["system_extra"])
        self.assertIn("管理页", user["system_extra"])
        self.assertNotIn("钉钉", user["system_extra"])
        self.assertIn("library_save", user["tools_allowlist"])
        wake = asyncio.run(_run(schedule_wake=True))
        self.assertIn("library_list", wake["system_extra"])
        self.assertNotIn("library_save", wake["system_extra"])
        self.assertNotIn("library_save", wake["tools_allowlist"])
        self.assertIn("library_preview", wake["tools_allowlist"])

    def _count(self, bot_id: int) -> int:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM library_item WHERE user_id = ? AND bot_id = ?",
                (self.alice_id, bot_id),
            ).fetchone()
        return int(row["n"])
