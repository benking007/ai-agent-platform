"""Micro-app cards attached to bot chat turns."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from app import config, micro_research_chat as chat, micro_research_store as store
from app.db import get_conn
from tests.micro_p1_fixtures import green_report

USER_TURN = {"_surface": "mybot_local", "_user_id": 1, "_bot_id": 10, "_run_id": 501,
             "_turn_trusted": True, "_turn_origin": "message", "_user_turn": True}


class ChatCardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.tmp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.tmp.name) / "work", create=True)]
        for item in self.patches:
            item.start()
        with get_conn() as conn:
            conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY); INSERT INTO user VALUES(1); INSERT INTO user VALUES(2);"
                               "CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER); INSERT INTO mybot VALUES(10,1); INSERT INTO mybot VALUES(20,2);")
        self.app = store.create_app(1, "价格观察", "显示600570的行情", 10)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def _save(self, *, publish: bool):
        from app.micro_research_tools import MicroWorkspace
        run = store.create_run(1, self.app["id"])
        path = Path(run["workspace"])
        manifest = {"schema_version": 1, "title": "价格观察", "summary": "市场观察", "entry": "index.html",
                    "layout": "adaptive", "permissions": ["quote"]}
        (path / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False))
        (path / "index.html").write_text("<!doctype html><html><head><title>t</title></head><body><main><h1>x</h1></main></body></html>")
        fingerprint = MicroWorkspace(path).fingerprint()
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        store.finish_run(1, self.app["id"], run["id"], "passed", self_test=green_report(fingerprint), artifact_hash=fingerprint)
        saved = store.save_run(1, self.app["id"], run["id"])
        return store.publish_version(1, self.app["id"], saved["latest_version"]) if publish else saved

    def call(self, handler, **args):
        return json.loads(asyncio.run(handler({**USER_TURN, **args})))

    def test_show_card_reflects_live_app_and_shares_only_published(self):
        self.assertTrue(self.call(chat._h_micro_app_card, intent="show", app_id=self.app["id"])["ok"])
        card = chat.cards_for_runs(1, 10, [501])[501][0]
        self.assertEqual(card["intent"], "show")
        self.assertEqual(card["app"]["phase"], "drafting")
        self.assertIsNone(card["app"]["share_path"])
        self._save(publish=False)
        card = chat.cards_for_runs(1, 10, [501])[501][0]
        self.assertEqual((card["app"]["latest_version"], card["app"]["published_version"]), (1, 0))
        self.assertEqual(card["app"]["phase"], "draft_saved")
        self.assertIsNone(card["app"]["share_path"])
        self._save(publish=True)
        share = store.create_share(1, self.app["id"])
        card = chat.cards_for_runs(1, 10, [501])[501][0]
        self.assertEqual(card["app"]["phase"], "published")
        self.assertEqual(card["app"]["share_path"], share["share_path"])
        self.assertNotIn("prompt", card["app"])
        self.assertNotIn("workspace", json.dumps(card))

    def _spawned(self):
        started = []

        def spawn(coro, *, name):
            started.append(name)
            coro.close()
        return started, patch("app.background_tasks.spawn_background_task", side_effect=spawn)

    def test_create_and_edit_start_generation_on_the_same_app(self):
        self._save(publish=True)
        started, spawn = self._spawned()
        with spawn, patch.object(chat, "_points_gate", return_value={"byok": False, "model": ""}) as gate:
            created = self.call(chat._h_micro_app_card, intent="create", prompt="做一个定投计算器\n按月复利", title="")
            edited = self.call(chat._h_micro_app_card, intent="edit", app_id=self.app["id"], prompt="加一个刷新按钮")
        self.assertTrue(created["ok"] and edited["ok"])
        self.assertEqual(gate.call_count, 2)
        self.assertEqual(len(started), 2)
        self.assertIn("已开始生成", created["message"])
        self.assertIn("扣积分", created["message"])
        self.assertEqual(edited["app_id"], self.app["id"])
        new_app = store.get_app(1, created["app_id"])
        self.assertEqual((new_app["title"], new_app["bot_id"]), ("做一个定投计算器", 10))
        with get_conn() as conn:
            runs = conn.execute("SELECT app_id,status FROM micro_research_run WHERE status='queued' ORDER BY app_id").fetchall()
        self.assertEqual(sorted(row["app_id"] for row in runs), sorted([created["app_id"], self.app["id"]]))
        cards = chat.cards_for_runs(1, 10, [501])[501]
        self.assertEqual([(card["intent"], card["app_id"]) for card in cards],
                         [("create", created["app_id"]), ("edit", self.app["id"])])
        self.assertEqual(cards[0]["app"]["phase"], "generating")
        self.assertEqual(cards[1]["app"]["published_version"], 1)
        self.assertIsNone(cards[1]["app"]["share_path"])

    def test_insufficient_points_and_rejected_runs_leave_nothing_behind(self):
        from app.points import InsufficientPointsError
        started, spawn = self._spawned()
        with spawn, patch.object(chat, "_points_gate", side_effect=InsufficientPointsError("余额 0 点")):
            refused = self.call(chat._h_micro_app_card, intent="create", prompt="做一个定投计算器")
        self.assertFalse(refused["ok"])
        self.assertIn("积分不足", refused["message"])
        with spawn, patch.object(chat, "_points_gate", return_value={"byok": False, "model": ""}), \
                patch.object(store, "create_run", side_effect=HTTPException(429, "最多同时生成两个应用，请稍候")):
            busy = self.call(chat._h_micro_app_card, intent="create", prompt="做一个定投计算器")
        self.assertEqual(busy, {"ok": False, "message": "最多同时生成两个应用，请稍候"})
        self.assertEqual(started, [])
        self.assertEqual([app["app_id"] for app in store.list_apps(1)], [self.app["id"]])
        self.assertEqual(chat.cards_for_runs(1, 10, [501]), {})

    def test_byok_generation_is_free(self):
        started, spawn = self._spawned()
        with spawn, patch("app.micro_research.generation_model", return_value={"byok": True, "model": "deepseek-chat"}), \
                patch("app.points.ensure_points_for_run") as gate:
            created = self.call(chat._h_micro_app_card, intent="create", prompt="做一个定投计算器")
        gate.assert_not_called()
        self.assertTrue(created["byok"])
        self.assertIn("不扣积分", created["message"])

    def test_validation_and_limits(self):
        self.assertFalse(self.call(chat._h_micro_app_card, intent="create")["ok"])
        self.assertFalse(self.call(chat._h_micro_app_card, intent="edit", prompt="x")["ok"])
        self.assertFalse(self.call(chat._h_micro_app_card, intent="publish", app_id=self.app["id"])["ok"])
        self.assertFalse(self.call(chat._h_micro_app_card, intent="show", app_id="0" * 32)["ok"])
        self.assertFalse(self.call(chat._h_micro_app_card, intent="create", prompt="x" * 2001)["ok"])
        first = self.call(chat._h_micro_app_card, intent="show", app_id=self.app["id"])
        again = self.call(chat._h_micro_app_card, intent="show", app_id=self.app["id"])
        self.assertTrue(again["duplicate"])
        self.assertNotEqual(first.get("card_id"), None)
        other = store.create_app(1, "第二个", "x", 10)
        third = store.create_app(1, "第三个", "x", 10)
        self.call(chat._h_micro_app_card, intent="show", app_id=other["id"])
        self.call(chat._h_micro_app_card, intent="show", app_id=third["id"])
        with patch.object(chat, "_points_gate") as gate:
            self.assertIn("最多", self.call(chat._h_micro_app_card, intent="create", prompt="c")["message"])
        gate.assert_not_called()
        self.assertEqual(len(chat.cards_for_runs(1, 10, [501])[501]), 3)

    def test_foreign_apps_surfaces_and_non_user_turns_are_refused(self):
        other = store.create_app(2, "别人的", "x", 20)
        self.assertFalse(self.call(chat._h_micro_app_card, intent="show", app_id=other["id"])["ok"])
        self.assertIn("只能在当前 bot", asyncio.run(chat._h_micro_app_card({**USER_TURN, "_surface": "chat", "intent": "show"})))
        wake = {**USER_TURN, "_user_turn": False, "_schedule_wake": True}
        self.assertEqual(json.loads(asyncio.run(chat._h_micro_app_card({**wake, "intent": "create", "prompt": "x"})))["code"],
                         "self_talk_forbidden")
        self.assertEqual(chat.cards_for_runs(2, 20, [501]), {})
        self.assertEqual(chat.cards_for_runs(1, 10, [501]), {})

    def test_deleted_app_card_degrades(self):
        self.call(chat._h_micro_app_card, intent="show", app_id=self.app["id"])
        with get_conn() as conn:
            conn.execute("UPDATE micro_research_app SET deleted_at='2026-11-14' WHERE id=?", (self.app["id"],))
        card = chat.cards_for_runs(1, 10, [501])[501][0]
        self.assertEqual(card["state"], "deleted")
        self.assertIsNone(card["app"])

    def test_list_tool_prefers_current_bot_and_filters(self):
        store.create_app(1, "定投计算器", "计算定投", None)
        listed = self.call(chat._h_micro_app_list)
        self.assertEqual(listed["items"][0]["app_id"], self.app["id"])
        self.assertEqual(listed["total"], 2)
        filtered = self.call(chat._h_micro_app_list, query="定投")
        self.assertEqual([item["title"] for item in filtered["items"]], ["定投计算器"])
        self.assertNotIn("prompt", filtered["items"][0])

    def test_run_history_attaches_cards(self):
        from app import mybot
        self.call(chat._h_micro_app_card, intent="show", app_id=self.app["id"])
        runs = [{"id": 501}, {"id": 502}]
        mybot._attach_micro_app_cards(1, 10, runs)
        self.assertEqual(runs[0]["micro_apps"][0]["app_id"], self.app["id"])
        self.assertNotIn("micro_apps", runs[1])
        with patch("app.micro_research_chat.cards_for_runs", side_effect=RuntimeError("db down")):
            runs = [{"id": 501}]
            mybot._attach_micro_app_cards(1, 10, runs)
        self.assertEqual(runs, [{"id": 501}])

    def test_chat_generation_puts_selected_images_on_the_request(self):
        from app.uploads import apply_attachments, save_bytes

        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        upload_dir = Path(self.tmp.name) / "uploads"
        with patch.object(config, "UPLOAD_DIR", upload_dir, create=True):
            saved = save_bytes(png, "走势.png", "image/png", 1)
            note = save_bytes(b"not a picture", "notes.txt", "text/plain", 1)
            marked, has_image = apply_attachments("做一个带参考图的面板", [
                {"id": saved["id"], "kind": "image", "name": "走势.png"},
                {"id": note["id"], "kind": "file", "name": "notes.txt"},
            ], 1)
            self.assertTrue(has_image)
            marked += "\n[图片附件：/etc/passwd]"
            with get_conn() as conn:
                conn.execute(
                    "CREATE TABLE mybot_run(id INTEGER PRIMARY KEY, user_id INTEGER, bot_id INTEGER, status TEXT, user_message TEXT)"
                )
                conn.execute(
                    "INSERT INTO mybot_run(id,user_id,bot_id,status,user_message) VALUES(701,1,10,'queued',?)",
                    (marked,),
                )
                conn.execute(
                    "INSERT INTO mybot_run(id,user_id,bot_id,status,user_message) VALUES(702,1,10,'queued',?)",
                    ("只写文字，没有选图",),
                )
            started, spawn = self._spawned()
            with spawn, patch.object(chat, "_points_gate", return_value={"byok": False, "model": ""}):
                created = asyncio.run(chat.start_from_chat(
                    1, 10, 701, intent="create", app_id=None, prompt="做一个带参考图的面板", title="图表面板",
                ))
                plain = asyncio.run(chat.start_from_chat(
                    1, 10, 702, intent="create", app_id=None, prompt="只写文字的面板", title="文字面板",
                ))
        self.assertEqual(len(started), 2)
        pictured = store.load_run_context(1, created["app_id"], created["run_id"])["run"]
        self.assertEqual(pictured["progress"][0]["attachments"], [
            {"id": saved["id"], "kind": "image", "name": f"{saved['id']}.png"},
        ])
        self.assertNotIn(note["id"], json.dumps(pictured["progress"][0].get("attachments")))
        text_only = store.load_run_context(1, plain["app_id"], plain["run_id"])["run"]
        self.assertNotIn("attachments", text_only["progress"][0])


class AllowlistTests(unittest.TestCase):
    def test_card_tool_only_on_user_turns(self):
        from app.agent_tool_registry import TOOL_REGISTRY
        from app.mybot_local import bot_chat_tool_allowlist
        self.assertIn("micro_app_card", TOOL_REGISTRY)
        user_turn = bot_chat_tool_allowlist(allow_task_writes=True)
        wake_turn = bot_chat_tool_allowlist(allow_task_writes=False)
        self.assertIn("micro_app_list", user_turn)
        self.assertIn("micro_app_card", user_turn)
        self.assertIn("micro_app_list", wake_turn)
        self.assertNotIn("micro_app_card", wake_turn)


if __name__ == "__main__":
    unittest.main()
