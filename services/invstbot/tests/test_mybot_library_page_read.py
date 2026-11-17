"""Bounded, owner-scoped Page rereads through the existing library_preview tool."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from app import config
from app.agent_tool_registry import TOOL_REGISTRY
from app.agent_tools import invoke_tool
from app.db import get_conn, init_db
from app.mybot_library import (
    LIBRARY_READ_TOOLS,
    library_preview,
    save_bot_text,
    save_turn_library_page,
    store_upload,
)
from app.uploads import resolve_upload_path


class MybotLibraryPageReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        cls.settings = patch.multiple(
            config, UPLOAD_DIR=root / "uploads",
        )
        cls.settings.start()
        init_db()

    @classmethod
    def tearDownClass(cls):
        cls.settings.stop()
        cls.directory.cleanup()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?, 'unused')", ("page_read_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.foreign_uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?, 'unused')", ("page_read_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.bot = self._bot(conn, self.uid)
            self.other_bot = self._bot(conn, self.uid)
            self.foreign_bot = self._bot(conn, self.foreign_uid)

    @staticmethod
    def _bot(conn, uid):
        return int(conn.execute(
            "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'page reader', '')", (uid,),
        ).lastrowid)

    def _read_raw(self, item_id, *, uid=None, bot=None, surface="mybot_local", user_turn=True, **args):
        return asyncio.run(invoke_tool("library_preview", {"id": item_id, **args}, context={
            "user_id": self.uid if uid is None else uid,
            "bot_id": self.bot if bot is None else bot,
            "surface": surface,
            "user_turn": user_turn,
            "turn_origin": "message" if user_turn else "wake",
            "schedule_wake": not user_turn,
            "_agent_run": {"surface": surface},
        }))

    def _read(self, item_id, **args):
        return json.loads(self._read_raw(item_id, **args))

    def _page(self, body, **kwargs):
        return save_bot_text(self.uid, self.bot, title="此前三个标的.md", body=body, **kwargs)

    def test_default_preview_retains_tail_cursor_and_can_recover_stocks_after_8000_characters(self):
        body = "# 原始分析\n\n" + "分析背景和风险说明。" * 1000 + "\n## 三只标的\n甲公司 600001、乙公司 600002、丙公司 600003。"
        page = self._page(body)
        first = self._read(page["id"])
        self.assertEqual(first["preview"]["text"], body[:8000])
        self.assertTrue(first["preview"]["truncated"])
        self.assertEqual(first["preview"]["next_offset"], 8000)
        self.assertEqual(first["preview"]["total_chars"], len(body))
        second = self._read(page["id"], offset=first["preview"]["next_offset"])
        self.assertIn("600001、乙公司 600002、丙公司 600003", second["preview"]["text"])
        self.assertFalse(second["preview"]["has_more"])
        self.assertIsNone(second["preview"]["next_offset"])
        self.assertEqual(first["preview"]["text"] + second["preview"]["text"], body)
        with get_conn() as conn:
            ui = library_preview(conn, self.uid, self.bot, page["id"])
        self.assertEqual(ui["preview"], {"type": "text", "text": body[:8000]})

    def test_unicode_offsets_are_characters_and_paging_reassembles_the_exact_document(self):
        body = "中文🙂é字符\n" * 1800
        page = self._page(body)
        segment = self._read(page["id"], offset=7997, limit=7)["preview"]
        self.assertEqual(segment["text"], body[7997:8004])
        self.assertEqual(segment["end_offset"], 8004)
        pieces = []
        offset = 0
        while True:
            result = self._read(page["id"], offset=offset, limit=2048)["preview"]
            pieces.append(result["text"])
            self.assertLessEqual(len(result["text"]), 2048)
            if not result["has_more"]:
                break
            self.assertGreater(result["next_offset"], offset)
            offset = result["next_offset"]
        self.assertEqual("".join(pieces), body)

    def test_exact_end_and_past_end_offsets_do_not_promise_more_content(self):
        page = self._page("a" * 8000)
        first = self._read(page["id"])["preview"]
        self.assertFalse(first["truncated"])
        for offset in (8000, 9000):
            preview = self._read(page["id"], offset=offset)["preview"]
            self.assertEqual(preview["text"], "")
            self.assertEqual(preview["offset"], 8000)
            self.assertEqual(preview["end_offset"], 8000)
            self.assertFalse(preview["has_more"])
            self.assertIsNone(preview["next_offset"])

    def test_utf8_bom_does_not_shift_unicode_continuation_offsets(self):
        body = "中文🙂" * 3000 + "\n尾部标的 600001、600002、600003"
        item = store_upload(self.uid, self.bot, "bom.md", "text/markdown", body.encode("utf-8-sig"))
        first = self._read(item["id"])["preview"]
        self.assertEqual(first["text"], body[:8000])
        self.assertEqual(first["total_chars"], len(body))
        self.assertEqual(first["next_offset"], 8000)
        tail = self._read(item["id"], offset=first["next_offset"])["preview"]
        self.assertEqual(tail["text"], body[8000:])
        self.assertEqual(first["text"] + tail["text"], body)
        self.assertNotIn("\ufeff", first["text"])

    def test_invalid_offset_and_limit_types_are_not_silently_coerced(self):
        page = self._page("private content")
        for offset in (-1, True, 1.2, "3", None):
            with self.subTest(offset=offset):
                self.assertIn("offset 必须", self._read_raw(page["id"], offset=offset))
        for limit in (0, -1, 8001, False, 2.5, "20", None):
            with self.subTest(limit=limit):
                self.assertIn("limit 必须", self._read_raw(page["id"], limit=limit))
        self.assertEqual(self._read(page["id"], limit=1)["preview"]["text"], "p")

    def test_foreign_user_foreign_bot_missing_and_artifact_are_indistinguishable(self):
        page = self._page("PRIVATE_MARKER")
        with get_conn() as conn:
            artifact = int(conn.execute(
                "INSERT INTO library_item(user_id,bot_id,kind,title,source,source_ref) VALUES (?,?,'file','artifact.md','artifact',?)",
                (self.uid, self.bot, uuid.uuid4().hex),
            ).lastrowid)
        failures = [
            self._read(page["id"], bot=self.other_bot),
            self._read(page["id"], uid=self.foreign_uid, bot=self.foreign_bot),
            self._read(999999999),
            self._read(artifact),
        ]
        self.assertTrue(all(result == {"ok": False, "message": "资料不存在"} for result in failures), failures)
        spoofed = self._read_raw(page["id"], uid=self.foreign_uid, bot=self.foreign_bot, _user_id=self.uid, _bot_id=self.bot)
        self.assertNotIn("PRIVATE_MARKER", spoofed)

    def test_origin_metadata_is_derived_from_owned_turn_and_never_exposes_storage_paths(self):
        with get_conn() as conn:
            run_id = int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message) VALUES (?,?,'succeeded','question')",
                (self.uid, self.bot),
            ).lastrowid)
        page = save_turn_library_page(self.uid, self.bot, run_id, title="研报", body="# 内容\n正文")
        result = self._read(page["id"])
        self.assertEqual(result["item"]["bot_id"], self.bot)
        self.assertEqual(result["item"]["source_run_id"], run_id)
        self.assertEqual(result["item"]["source"], "bot")
        payload = json.dumps(result)
        self.assertNotIn("storage_key", payload)
        self.assertNotIn("source_ref", payload)
        self.assertNotIn(self.directory.name, payload)
        plain = self._page("Plain Page")
        self.assertNotIn("source_run_id", self._read(plain["id"])["item"])

    def test_uploaded_markdown_and_text_can_be_paged_but_binary_types_keep_their_preview(self):
        for suffix in ("markdown", "txt"):
            body = ("Uploaded🙂 " * 1000).encode("utf-8")
            item = store_upload(self.uid, self.bot, f"note.{suffix}", "text/plain", body)
            preview = self._read(item["id"], offset=8000)["preview"]
            self.assertEqual(preview["text"], body.decode("utf-8")[8000:])
            self.assertIn("has_more", preview)
        csv = store_upload(self.uid, self.bot, "sheet.csv", "text/csv", b"a,b\n1,2")
        result = self._read(csv["id"])
        self.assertEqual(result["preview"], {"type": "text", "text": "a,b\n1,2"})

    def test_oversized_or_invalid_utf8_pages_fail_explicitly_without_loading_unbounded_data(self):
        oversized = store_upload(self.uid, self.bot, "large.md", "text/markdown", b"a" * (2 * 1024 * 1024 + 1))
        self.assertIn("超过 2MiB", self._read_raw(oversized["id"]))
        invalid = store_upload(self.uid, self.bot, "invalid.txt", "text/plain", b"\xff\xfePRIVATE")
        self.assertIn("UTF-8", self._read_raw(invalid["id"]))
        binary = store_upload(self.uid, self.bot, "binary.md", "text/markdown", b"text\x00bytes")
        self.assertIn("不是可读取的文本", self._read_raw(binary["id"]))

    def test_read_is_allowed_on_wake_but_cannot_mutate_the_page_or_access_arbitrary_paths(self):
        page = self._page("# Current Page\noriginal bytes")
        with get_conn() as conn:
            before = dict(conn.execute("SELECT * FROM library_item WHERE id=?", (page["id"],)).fetchone())
        path = resolve_upload_path(before["storage_key"], self.uid)
        original = path.read_bytes()
        result = self._read(page["id"], user_turn=False, path="/etc/passwd", url="https://private.invalid", body="replace", title="replace")
        self.assertTrue(result["ok"])
        self.assertEqual(result["preview"]["text"], original.decode("utf-8"))
        with get_conn() as conn:
            after = dict(conn.execute("SELECT * FROM library_item WHERE id=?", (page["id"],)).fetchone())
        self.assertEqual(before, after)
        self.assertEqual(path.read_bytes(), original)
        denied = self._read_raw(page["id"], surface="invest")
        self.assertNotIn("original bytes", denied)
        self.assertIn("只能在当前 bot", denied)

    def test_missing_page_file_looks_like_missing_or_foreign_item(self):
        page = self._page("body")
        with get_conn() as conn:
            row = conn.execute("SELECT storage_key FROM library_item WHERE id=?", (page["id"],)).fetchone()
        resolve_upload_path(row["storage_key"], self.uid).unlink()
        self.assertEqual(self._read(page["id"]), {"ok": False, "message": "资料不存在"})

    def test_tool_name_and_authorization_scope_stay_compatible(self):
        self.assertEqual(LIBRARY_READ_TOOLS, ("library_list", "library_search", "library_preview"))
        spec = TOOL_REGISTRY["library_preview"]
        self.assertEqual(spec.access, "write")
        self.assertEqual(spec.credential_scope, "user")
        self.assertIn("next_offset", spec.description)
        self.assertEqual(spec.schema["parameters"]["properties"]["limit"]["maximum"], 8000)


if __name__ == "__main__":
    unittest.main()
