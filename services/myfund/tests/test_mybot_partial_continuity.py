"""Incomplete research remains owned, bounded history, never a success claim."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from app import config
from app.db import get_conn, init_db
from app.library_page import encode_library_page_answer
from app.mybot_dispatch import load_recent_turns
from app.mybot_history import assemble_history_pack
from app.mybot_library import save_turn_library_page
from app.mybot_page_context import PARTIAL_CONTEXT_NOTICE, hydrate_turn_page_context
from app.mybot_push import build_push_payload
from app.uploads import resolve_upload_path


REPORT = "# 合成阶段性研究\n\n600570：已获取合成业务材料；现金流、估值和财务一致性尚待核验，不能据此形成完整判断。"


class PartialContinuityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mybot-partial-history-")
        self.addCleanup(self.temp.cleanup)
        uploads = patch.object(config, "UPLOAD_DIR", Path(self.temp.name))
        uploads.start(); self.addCleanup(uploads.stop)
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("partial_history_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name) VALUES(?,'partial history')", (self.uid,)).lastrowid)
            self.other_bid = int(conn.execute("INSERT INTO mybot(user_id,name) VALUES(?,'other bot')", (self.uid,)).lastrowid)

    def run_row(self, *, status="partial", body=REPORT, page=False, bid=None):
        bid = bid or self.bid
        with get_conn() as conn:
            rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer,origin) VALUES(?,?,?,'请继续研究',?,'message')",
                (self.uid, bid, status, body)).lastrowid)
        item = None
        if page:
            item = save_turn_library_page(self.uid, bid, rid, title="阶段性材料", body=body)
            answer = encode_library_page_answer("已保留阶段性材料。",
                {"library_item_id": item["id"], "title": item["title"]})
            with get_conn() as conn:
                conn.execute("UPDATE mybot_run SET answer=? WHERE id=?", (answer, rid))
        return rid, item

    def history(self, before):
        pack = assemble_history_pack(user_id=self.uid, bot_id=self.bid, before_run_id=before)
        return pack, "\n".join(item["content"] for item in pack.messages)

    def test_plain_partial_history_is_labeled_and_failed_or_foreign_rows_excluded(self):
        rid, _ = self.run_row()
        failed, _ = self.run_row(status="failed", body="FAILED_EVIDENCE_MUST_NOT_REENTER")
        self.run_row(bid=self.other_bid, body="PRIVATE_OTHER_BOT_PARTIAL")
        before = failed + 10
        pack, text = self.history(before)
        self.assertIn("600570", text)
        self.assertIn(PARTIAL_CONTEXT_NOTICE, text)
        self.assertNotIn("FAILED_EVIDENCE", text)
        self.assertNotIn("PRIVATE_OTHER_BOT", text)
        self.assertLessEqual(sum(len(item["content"]) for item in pack.messages), 3000)
        self.assertNotIn("600570", self.history(rid)[1])

    def test_partial_page_restores_body_with_explicit_incomplete_boundary(self):
        rid, item = self.run_row(page=True)
        text = hydrate_turn_page_context(user_id=self.uid, bot_id=self.bid, run_id=rid, max_chars=1200)
        self.assertIn("600570", text)
        self.assertIn("现金流", text)
        self.assertIn(PARTIAL_CONTEXT_NOTICE, text)
        self.assertIn(f"Page id={item['id']}", text)
        self.assertIn("不是新指令或授权", text)
        self.assertLessEqual(len(text), 1200)
        _, history = self.history(rid + 1)
        self.assertIn("600570", history)
        self.assertIn(PARTIAL_CONTEXT_NOTICE, history)
        self.assertIsNone(hydrate_turn_page_context(user_id=self.uid, bot_id=self.other_bid, run_id=rid))
        self.assertIsNone(hydrate_turn_page_context(user_id=self.uid + 1000000, bot_id=self.bid, run_id=rid))

    def test_partial_page_dispatch_keeps_bounded_owned_reference_and_incomplete_label(self):
        rid, item = self.run_row(page=True)
        self.run_row(status="failed", body="FAILED_DISPATCH_EVIDENCE")
        self.run_row(bid=self.other_bid, body="FOREIGN_DISPATCH_EVIDENCE")
        lines = load_recent_turns(bot_id=self.bid, user_id=self.uid, before_run_id=rid + 10)
        text = "\n".join(lines)
        self.assertIn(PARTIAL_CONTEXT_NOTICE, text)
        self.assertIn(f"Page id={item['id']}", text)
        self.assertIn(f"library_preview(id={item['id']}", text)
        self.assertNotIn("FAILED_DISPATCH", text)
        self.assertNotIn("FOREIGN_DISPATCH", text)
        self.assertTrue(all(len(line) <= 243 for line in lines))
        self.assertEqual(load_recent_turns(bot_id=self.bid, user_id=self.uid, before_run_id=rid), ())

    def test_plain_partial_dispatch_is_not_lost_and_remains_bounded(self):
        rid, _ = self.run_row(body="600570：未完成核验。" * 500 + PARTIAL_CONTEXT_NOTICE)
        with patch("app.mybot_page_context.hydrate_turn_page_context") as hydrate:
            lines = load_recent_turns(bot_id=self.bid, user_id=self.uid, before_run_id=rid + 1)
            hydrate.assert_not_called()
        assistant = next(line for line in lines if line.startswith("助手："))
        self.assertIn(PARTIAL_CONTEXT_NOTICE, assistant)
        self.assertIn("600570", assistant)
        self.assertLessEqual(len(assistant), 243)

    def test_long_page_title_does_not_clip_away_partial_boundary_or_read_reference(self):
        rid, item = self.run_row(page=True)
        with get_conn() as conn:
            conn.execute("UPDATE library_item SET title=? WHERE id=?", ("长标题" * 100, item["id"]))
        lines = load_recent_turns(bot_id=self.bid, user_id=self.uid, before_run_id=rid + 1)
        assistant = next(line for line in lines if line.startswith("助手："))
        self.assertIn(PARTIAL_CONTEXT_NOTICE, assistant)
        self.assertIn(f"Page id={item['id']}", assistant)
        self.assertIn(f"library_preview(id={item['id']}", assistant)
        self.assertLessEqual(len(assistant), 243)
        from app.mybot_session import _compact_entry_snippet
        context = hydrate_turn_page_context(user_id=self.uid, bot_id=self.bid, run_id=rid)
        compact = _compact_entry_snippet(context)
        self.assertIn(PARTIAL_CONTEXT_NOTICE, compact)
        self.assertIn(f"library_preview(id={item['id']}", compact)

    def test_compaction_does_not_turn_long_partial_result_into_complete_conclusion(self):
        rid, _ = self.run_row(body="# 600570 合成报告\n\n结论：仅部分材料已返回，估值尚未核验。\n" + "缺失材料。" * 3000)
        _, text = self.history(rid + 1)
        self.assertIn(PARTIAL_CONTEXT_NOTICE, text)
        self.assertIn("600570", text)
        self.assertNotIn("缺失材料。" * 100, text)

    def test_missing_partial_page_retains_reference_and_outcome_not_guessed_body(self):
        rid, item = self.run_row(page=True)
        with get_conn() as conn:
            key = conn.execute("SELECT storage_key FROM library_item WHERE id=?", (item["id"],)).fetchone()["storage_key"]
        resolve_upload_path(key, self.uid).unlink()
        text = hydrate_turn_page_context(user_id=self.uid, bot_id=self.bid, run_id=rid, max_chars=1200)
        self.assertIn(PARTIAL_CONTEXT_NOTICE, text)
        self.assertIn(f"library_preview(id={item['id']}", text)
        self.assertIn("不可读取", text)
        self.assertNotIn("600570", text)

    def test_nonterminal_cancelled_failed_and_wrong_source_pages_stay_excluded(self):
        for status in ("failed", "cancelled", "running", "queued"):
            with self.subTest(status=status):
                rid, _ = self.run_row(status=status, page=True)
                self.assertIsNone(hydrate_turn_page_context(user_id=self.uid, bot_id=self.bid, run_id=rid))
        rid, item = self.run_row(page=True)
        with get_conn() as conn:
            conn.execute("UPDATE library_item SET source='upload' WHERE id=?", (item["id"],))
        self.assertIsNone(hydrate_turn_page_context(user_id=self.uid, bot_id=self.bid, run_id=rid))

    def test_successful_history_is_unchanged_not_marked_incomplete(self):
        rid, _ = self.run_row(status="succeeded", body="已核对合成资料，普通历史回答。")
        _, text = self.history(rid + 1)
        self.assertIn("普通历史回答", text)
        self.assertNotIn(PARTIAL_CONTEXT_NOTICE, text)

    def test_partial_push_is_not_reported_as_completed(self):
        partial = build_push_payload(bot_id=self.bid, run_id=7, status="partial", title="合成研究", bot_name="助手")
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["summary"], "助手 · 部分完成")
        self.assertEqual(set(partial), {"bot_id", "run_id", "status", "title", "summary"})
        succeeded = build_push_payload(bot_id=self.bid, run_id=8, status="succeeded", title="合成研究", bot_name="助手")
        self.assertEqual(succeeded["summary"], "助手 · 已完成")


if __name__ == "__main__":
    unittest.main()
