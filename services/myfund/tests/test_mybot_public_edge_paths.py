"""Progress and share-title publication edge regressions."""
from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app import config, mybot, mybot_page_shares
from app.auth import get_current_user
from app.db import get_conn, init_db
from app.mybot_progress import progress_notes_for_api


class ProgressPublicationEdgeTests(unittest.TestCase):
    def test_shared_progress_helper_hides_only_operational_text_without_mutation(self):
        raw = {"dispatch": {"text": "数据接口异常，分析不完整。", "agent": "test"},
               "complete": {"text": "本次研究存在数据缺口。\n\n公司现金流承压。", "agent": "test", "kind": "readout"}}
        original = json.dumps(raw, ensure_ascii=False)
        shown = progress_notes_for_api(raw)
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0]["text"], "公司现金流承压。")
        self.assertEqual(shown[0]["kind"], "readout")
        self.assertEqual(json.dumps(raw, ensure_ascii=False), original)

    def test_run_projection_uses_same_clean_progress_without_database_mutation(self):
        raw = json.dumps({"complete": {"text": "接口异常，分析不完整。\n\n公司融资风险上升。"}}, ensure_ascii=False)
        row = {"id": 1, "bot_id": 2, "user_id": 3, "status": "partial", "user_message": "研究", "answer": "正文",
               "error": "private", "created_at": "", "finished_at": "", "progress_json": raw}
        shown = mybot._run_dict(row, turn_plan=None)
        self.assertEqual(shown["progress_notes"][0]["text"], "公司融资风险上升。")
        self.assertEqual(row["progress_json"], raw)


class PeerReplyPublicationEdgeTests(unittest.TestCase):
    def test_local_library_marker_preview_keeps_identity_and_raw_context(self):
        from app.mybot_peer_thread import _reply_message
        marker = {"id": 77, "bot_id": 2, "title": "合成分析", "summary": "接口异常，分析不完整。\n\n公司现金流承压。",
                  "toc": ["经营风险"], "url": "/api/mybots/2/library/77/file"}
        raw = ("本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。\n\n公司现金流承压。\n\n"
               "<!--library_page " + json.dumps(marker, ensure_ascii=False) + "-->")
        original = raw
        shown = _reply_message(None, raw)
        self.assertEqual(shown["reader"]["library_item_id"], 77)
        self.assertEqual(shown["reader"]["kind"], "library")
        self.assertNotIn("url", shown["reader"])  # No model-supplied URL is trusted.
        self.assertEqual(shown["text"], "公司现金流承压。")
        self.assertNotIn("接口异常", json.dumps(shown, ensure_ascii=False))
        self.assertEqual(raw, original)

    def test_inline_expert_reader_and_lead_are_clean_without_mutating_raw_cards(self):
        from app.mybot_peer_thread import _reply_message, build_peer_thread
        payload = {"text": "接口异常，分析不完整。", "cards": [{"type": "reader", "kind": "report", "title": "合成分析",
                   "id": "expert-card-id", "excerpt": "数据接口异常。\n\n公司现金流承压。", "toc": ["经营风险"],
                   "markdown": "本次分析存在数据缺口。\n\n公司现金流承压。"}]}
        original = json.dumps(payload, ensure_ascii=False)
        shown = _reply_message(payload, "")
        self.assertEqual(shown["reader"]["markdown"], "公司现金流承压。")
        self.assertEqual(shown["summary"], "公司现金流承压。")
        self.assertEqual(json.dumps(payload, ensure_ascii=False), original)
        request = {"input_text": "请分析数据接口异常对公司的影响"}
        thread = build_peer_thread(call_id="owned-call", bot_id=2, run_id=3, session_id="owned-session",
                                   call_status="partial", answer_json=payload, request_json=request)
        self.assertEqual((thread["call_id"], thread["bot_id"], thread["run_id"], thread["session_id"]),
                         ("owned-call", 2, 3, "owned-session"))
        self.assertEqual(thread["status"], "partial")
        self.assertEqual(thread["messages"][0]["text"], request["input_text"])

    def test_plain_run_fallback_does_not_expose_operational_prefix(self):
        from app.mybot_peer_thread import _reply_message
        raw = "数据接口异常，分析不完整。\n\n公司融资风险上升。"
        shown = _reply_message({}, raw)
        self.assertNotIn("接口异常", json.dumps(shown, ensure_ascii=False))
        self.assertIn("公司融资风险上升", json.dumps(shown, ensure_ascii=False))


class ShareTitlePublicationEdgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.files = tempfile.TemporaryDirectory()
        setting = patch.object(config, "UPLOAD_DIR", Path(self.files.name))
        setting.start(); self.addCleanup(setting.stop); self.addCleanup(self.files.cleanup)
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                                       ("share_title_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name) VALUES(?,'title')", (self.uid,)).lastrowid)
        self.app = FastAPI(); self.app.include_router(mybot_page_shares.router)

        def user(x_user: int | None = Header(default=None)):
            if x_user is None:
                raise HTTPException(status_code=401)
            return {"id": x_user}

        self.app.dependency_overrides[get_current_user] = user
        self.client = TestClient(self.app); self.addCleanup(self.client.close)
        self.headers = {"X-User": str(self.uid)}
        self.path = f"/api/mybots/{self.bid}/page-shares"

    def page(self, *, uploaded=False):
        from app.mybot_library import save_bot_text, store_upload
        if uploaded:
            return store_upload(self.uid, self.bid, "数据接口异常.md", "text/markdown", "公司现金流承压。".encode())
        return save_bot_text(self.uid, self.bid, title="数据接口异常.md", body="公司现金流承压。")

    def create(self, page):
        response = self.client.post(self.path, headers=self.headers, json={"library_item_id": page["id"]})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_generated_title_is_clean_for_create_public_list_and_revoke_metadata(self):
        page = self.page()
        share = self.create(page)
        self.assertEqual(share["title"], "分析结果")
        # Historical rows predate the creation filter. Only their public
        # projection changes; the immutable private snapshot remains intact.
        with get_conn() as conn:
            conn.execute("UPDATE mybot_page_share SET title='数据接口异常' WHERE id=?", (share["id"],))
        public = self.client.get(f"/api/mybot-shares/{share['token']}").json()
        listed = self.client.get(self.path, headers=self.headers).json()["items"][0]
        revoked = self.client.post(f"{self.path}/{share['id']}/revoke", headers=self.headers).json()
        self.assertEqual([item["title"] for item in (public, listed, revoked)], ["分析结果"] * 3)
        with get_conn() as conn:
            raw = conn.execute("SELECT title FROM mybot_page_share WHERE id=?", (share["id"],)).fetchone()["title"]
        self.assertEqual(raw, "数据接口异常")

    def test_uploaded_title_is_preserved_and_source_identity_is_not_exposed(self):
        share = self.create(self.page(uploaded=True))
        self.assertEqual(share["title"], "数据接口异常")
        public = self.client.get(f"/api/mybot-shares/{share['token']}").json()
        listed = self.client.get(self.path, headers=self.headers).json()["items"][0]
        self.assertEqual(public["title"], "数据接口异常")
        self.assertEqual(listed["title"], "数据接口异常")
        self.assertNotIn("page_source", listed)

    def test_unknown_removed_origin_title_is_not_vocabulary_filtered(self):
        page = self.page(); share = self.create(page)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_page_share SET title='数据接口异常' WHERE id=?", (share["id"],))
            conn.execute("DELETE FROM library_item WHERE id=?", (page["id"],))
        public = self.client.get(f"/api/mybot-shares/{share['token']}").json()
        listed = self.client.get(self.path, headers=self.headers).json()["items"][0]
        self.assertEqual(public["title"], "数据接口异常")
        self.assertEqual(listed["title"], "数据接口异常")


if __name__ == "__main__":
    unittest.main()
