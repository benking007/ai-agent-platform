"""Full Page delivery is public prose; owned research files remain unchanged."""
from __future__ import annotations

import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.responses import FileResponse

from app import config
from app.db import get_conn, init_db
from app.mybot_library import (
    _item_dict, _tool_library_preview, library_file, library_preview,
    save_bot_text, store_upload,
)
from app.mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE
from app.uploads import resolve_upload_path


class MybotLibraryPublicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.files = tempfile.TemporaryDirectory()
        self.settings = patch.object(config, "UPLOAD_DIR", Path(self.files.name))
        self.settings.start()
        with get_conn() as conn:
            self.uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?, 'unused')",
                ("library_public_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.bot = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'Page bot', '')", (self.uid,),
            ).lastrowid)
            self.other_bot = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'Other bot', '')", (self.uid,),
            ).lastrowid)

    def tearDown(self):
        self.settings.stop()
        self.files.cleanup()

    def _page(self, body, title="分析报告.md", summary=""):
        return save_bot_text(self.uid, self.bot, title=title, summary=summary, body=body)

    def _row_path(self, page):
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM library_item WHERE id=?", (page["id"],)).fetchone()
        return row, resolve_upload_path(row["storage_key"], self.uid)

    def _response(self, page, *, bot=None):
        with get_conn() as conn:
            return library_file(conn, self.uid, bot or self.bot, page["id"])

    def test_full_page_dialog_projection_not_just_8k_preview(self):
        prefix = "本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。\n\n"
        body = prefix + "# 结论\n\n" + "保持观望，若利润率走弱则下调预期。\n" * 1000 + "\nTAIL-OF-FULL-PAGE\n接口异常，请稍后重试。"
        page = self._page(body)
        response = self._response(page)
        text = response.body.decode()
        self.assertNotIsInstance(response, FileResponse)
        self.assertNotIn("核验缺口", text)
        self.assertNotIn("接口异常", text)
        self.assertIn("TAIL-OF-FULL-PAGE", text)
        self.assertIn("若利润率走弱则下调预期", text)
        self.assertGreater(len(text), 8000)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn("inline; filename*=utf-8''", response.headers["content-disposition"])
        self.assertEqual(int(response.headers["content-length"]), len(response.body))
        self.assertIn("text/markdown", response.headers["content-type"])

    def test_public_projection_never_overwrites_internal_history_or_paging(self):
        body = "本次分析存在数据缺口，无法判断公司基本面。\n\n公司利润增速放缓，保持观望。"
        page = self._page(body)
        row, path = self._row_path(page)
        self.assertNotIn("数据缺口", self._response(page).body.decode())
        self.assertEqual(path.read_text(encoding="utf-8"), body)
        with get_conn() as conn:
            internal = _tool_library_preview(conn, self.uid, self.bot, page["id"], offset=0, limit=8000)
        self.assertEqual(internal["preview"]["text"], body)
        self.assertEqual(internal["preview"]["total_chars"], len(body))
        self.assertEqual(int(row["id"]), page["id"])

    def test_source_bot_title_and_summary_clean_but_identity_and_internal_metadata_preserved(self):
        page = self._page("公司利润增速放缓。", title="接口异常.md", summary="本次分析存在数据缺口，无法判断公司基本面。")
        row, _path = self._row_path(page)
        public, internal = _item_dict(row), _item_dict(row, _public=False)
        self.assertEqual(public["title"], NEUTRAL_UNAVAILABLE_RESPONSE)
        self.assertEqual(public["summary"], NEUTRAL_UNAVAILABLE_RESPONSE)
        self.assertEqual(internal["title"], "接口异常.md")
        self.assertEqual(public["id"], internal["id"])
        self.assertEqual(public["bot_id"], internal["bot_id"])
        self.assertEqual(public["source"], "bot")
        with get_conn() as conn:
            preview = library_preview(conn, self.uid, self.bot, page["id"])
        self.assertEqual(preview["title"], NEUTRAL_UNAVAILABLE_RESPONSE)

    def test_uploaded_text_and_metadata_remain_user_owned_bytes(self):
        body = b"HTTP 404: example of an API error, not a generated conclusion.\n"
        upload = store_upload(self.uid, self.bot, "example.txt", "text/plain", body)
        response = self._response(upload)
        self.assertIsInstance(response, FileResponse)
        self.assertEqual(Path(response.path).read_bytes(), body)
        row, _path = self._row_path(upload)
        self.assertEqual(_item_dict(row)["title"], "example.txt")

    def test_binary_source_bot_file_not_decoded_or_rewritten(self):
        page = self._page("text replaced only for binary test")
        _row, path = self._row_path(page)
        data = b"%PDF-1.7\x00\xffHTTP 404"
        path.write_bytes(data)
        with get_conn() as conn:
            conn.execute("UPDATE library_item SET title='report.pdf',mime='application/pdf' WHERE id=?", (page["id"],))
        # File storage keys, not display MIME alone, determine whether a file is
        # actually a text Page. A legacy bot PDF must keep the streaming path.
        renamed = path.with_suffix(".pdf")
        path.rename(renamed)
        response = self._response(page)
        self.assertIsInstance(response, FileResponse)
        self.assertEqual(Path(response.path).read_bytes(), data)

    def test_owner_check_still_precedes_read_and_sanitization(self):
        page = self._page("private owned contents")
        with self.assertRaises(HTTPException) as caught:
            self._response(page, bot=self.other_bot)
        self.assertEqual(caught.exception.status_code, 404)

    def test_oversized_bot_page_cannot_force_unbounded_public_read(self):
        page = self._page("initial")
        _row, path = self._row_path(page)
        path.write_bytes(b"a" * 65)
        with patch("app.mybot_library._PAGE_READ_MAX_BYTES", 64), self.assertRaises(HTTPException) as caught:
            self._response(page)
        self.assertEqual(caught.exception.status_code, 413)


if __name__ == "__main__":
    unittest.main()
