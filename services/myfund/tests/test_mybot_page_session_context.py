"""Restore owned analysis Pages to new and existing session context, not UI history."""
from __future__ import annotations

import tempfile
import json
import re
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from app import config, mybot_session
from app.db import get_conn, init_db
from app.library_page import persist_turn_library_page, split_library_page_marker, strip_library_page_markup
from app.mybot_session import (
    apply_session_compact,
    compose_compact_summary,
    estimate_tokens,
    list_transcript_entries,
    load_session_inject,
    open_primary_session,
    record_succeeded_user_turn,
    render_session_inject,
)
from app.uploads import resolve_upload_path


# Fixed historical fixture only: no actual quotes, live APIs, inferred prices or
# recommendations. The requested codes/bands intentionally occur past 8K chars.
_SELECTION = """
## 选出的三只
| 股票代码 | 历史买价带标记（合成测试数据） |
| --- | --- |
| 603233 | PRICE_BAND_A |
| 601083 | PRICE_BAND_B |
| 301520 | PRICE_BAND_C |
"""
_BODY = "# 合成历史分析\n\n这是合成历史资料，不是当前行情。\n\n" + ("普通分析材料，不包含选股名单。\n" * 700) + _SELECTION


class PageSessionContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.uploads = patch.object(config, "UPLOAD_DIR", Path(self.temp.name))
        self.uploads.start()
        self.feature = patch.dict("os.environ", {"MYBOT_SESSION_TRANSCRIPT": "1"})
        self.feature.start()
        with get_conn() as conn:
            self.uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?, 'unused')",
                ("page_session_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.bid = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'test bot', '')", (self.uid,),
            ).lastrowid)

    def tearDown(self):
        self.feature.stop()
        self.uploads.stop()
        self.temp.cleanup()

    def _page_run(self, *, user_id=None, bot_id=None, body=_BODY):
        uid, bid = user_id or self.uid, bot_id or self.bid
        with get_conn() as conn:
            rid = int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) "
                "VALUES (?,?,'running','分析并选三只','message')", (uid, bid),
            ).lastrowid)
        stored = persist_turn_library_page(
            user_id=uid, bot_id=bid, run_id=rid, answer=body, user_message="分析并选三只",
        )
        _, payload = split_library_page_marker(stored)
        self.assertIsNotNone(payload)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='succeeded',answer=? WHERE id=?", (stored, rid))
        return rid, stored, int(payload["id"])

    def _legacy_entries(self, run_id, stored, *, user_only=False):
        session = open_primary_session(user_id=self.uid, bot_id=self.bid)
        lead = strip_library_page_markup(stored)
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_session_entry(session_id,run_id,role,content) VALUES (?,?,'user','分析并选三只')",
                (session.session_id, run_id),
            )
            if not user_only:
                conn.execute(
                    "INSERT INTO mybot_session_entry(session_id,run_id,role,content) VALUES (?,?,'assistant',?)",
                    (session.session_id, run_id, lead),
                )
        return session, lead

    def _assert_selection(self, rendered):
        for fact in ("603233", "601083", "301520", "PRICE_BAND_A", "PRICE_BAND_B", "PRICE_BAND_C"):
            self.assertIn(fact, rendered)

    def test_new_successful_page_turn_stores_its_real_context_not_just_the_card_lead(self):
        rid, stored, page_id = self._page_run()
        record_succeeded_user_turn(
            user_id=self.uid, bot_id=self.bid, run_id=rid,
            user_text="分析并选三只", answer=strip_library_page_markup(stored), origin="message",
        )
        entries = list_transcript_entries(user_id=self.uid, bot_id=self.bid)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].content, "分析并选三只")
        self._assert_selection(entries[1].content)
        self.assertIn(f"Page id={page_id}", entries[1].content)
        self.assertIn(f"library_preview(id={page_id}", entries[1].content)

    def test_existing_summary_only_entry_is_restored_in_memory_without_db_rewrite(self):
        rid, stored, page_id = self._page_run()
        _, lead = self._legacy_entries(rid, stored)
        self.assertNotIn("603233", lead)
        view = load_session_inject(user_id=self.uid, bot_id=self.bid)
        rendered = render_session_inject(view)
        self._assert_selection(rendered)
        self.assertIn(f"Page id={page_id}", rendered)
        self.assertIn("历史与摘要里的旧行情不得压过本轮工具新鲜数", rendered)
        with get_conn() as conn:
            persisted = conn.execute(
                "SELECT content FROM mybot_session_entry WHERE run_id=? AND role='assistant'", (rid,),
            ).fetchone()["content"]
        self.assertEqual(persisted, lead)

    def test_prompt_page_preview_is_small_and_late_selection_remains_recoverable(self):
        from app.agent_runtime_context import is_mybot_history_evidence
        from app.mybot_library import _tool_library_preview

        rid, stored, page_id = self._page_run()
        _, lead = self._legacy_entries(rid, stored)
        messages = mybot_session.render_transcript_messages_for_prompt(
            user_id=self.uid, bot_id=self.bid, system_text="约束", ceiling_tokens=131072,
        )
        self.assertTrue(all(is_mybot_history_evidence(row) for row in messages))
        restored = json.loads(messages[-1]["content"].split("\n", 2)[-1])["content"]
        self.assertLessEqual(len(restored), 4096)
        self.assertNotIn("PRICE_BAND_C", restored)
        self.assertIn(f"Page id={page_id}", restored)
        self.assertIn("已读过的相同页无需重复读取", restored)
        offsets = re.findall(r"library_preview\(id=\d+, offset=(\d+)", restored)
        self.assertGreater(len(offsets), 1)
        offset = int(offsets[-1])
        suffix = []
        while True:
            with get_conn() as conn:
                page = _tool_library_preview(conn, self.uid, self.bid, page_id, offset=offset, limit=8000)
            preview = page["preview"]
            suffix.append(preview["text"])
            if preview["next_offset"] is None:
                break
            offset = preview["next_offset"]
        self._assert_selection("".join(suffix))
        with get_conn() as conn:
            persisted = conn.execute(
                "SELECT content FROM mybot_session_entry WHERE run_id=? AND role='assistant'", (rid,),
            ).fetchone()["content"]
        self.assertEqual(persisted, lead)
        # A future session-summary operation still receives full historical
        # content; only the live prompt uses the small recoverable Page preview.
        self._assert_selection(render_session_inject(load_session_inject(user_id=self.uid, bot_id=self.bid)))

    def test_budget_fitting_includes_recovered_page_body(self):
        rid, stored, _ = self._page_run()
        self._legacy_entries(rid, stored)
        view = load_session_inject(user_id=self.uid, bot_id=self.bid, overhead_tokens=20, ceiling_tokens=100)
        self.assertTrue(view.truncated)
        self.assertLessEqual(view.history_tokens + 20, 100)
        self.assertLess(len(render_session_inject(view)), len(_BODY))

    def test_foreign_account_or_other_bot_page_cannot_be_injected(self):
        with get_conn() as conn:
            other_uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?, 'unused')", ("other_" + uuid.uuid4().hex,),
            ).lastrowid)
            other_bid = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'other bot', '')", (other_uid,),
            ).lastrowid)
        foreign, stored, _ = self._page_run(user_id=other_uid, bot_id=other_bid)
        self._legacy_entries(foreign, stored)
        view = load_session_inject(user_id=self.uid, bot_id=self.bid)
        rendered = render_session_inject(view)
        self.assertNotIn("603233", rendered)
        self.assertNotIn("PRICE_BAND_A", rendered)

    def test_missing_page_file_retains_reference_without_guessing_selection(self):
        rid, stored, page_id = self._page_run()
        self._legacy_entries(rid, stored)
        with get_conn() as conn:
            key = conn.execute("SELECT storage_key FROM library_item WHERE id=?", (page_id,)).fetchone()["storage_key"]
        resolve_upload_path(key, self.uid).unlink()
        rendered = render_session_inject(load_session_inject(user_id=self.uid, bot_id=self.bid))
        self.assertIn(f"Page id={page_id}", rendered)
        self.assertNotIn("603233", rendered)
        self.assertNotIn("PRICE_BAND_A", rendered)

    def test_user_entries_are_never_hydrated(self):
        rid, stored, _ = self._page_run()
        self._legacy_entries(rid, stored, user_only=True)
        with patch("app.mybot_page_context.hydrate_turn_page_context") as hydrate:
            view = load_session_inject(user_id=self.uid, bot_id=self.bid)
        hydrate.assert_not_called()
        self.assertEqual([entry.content for entry in view.entries], ["分析并选三只"])

    def test_excluded_origins_do_not_read_page_files_or_create_transcripts(self):
        rid, stored, _ = self._page_run()
        with patch("app.mybot_page_context.hydrate_turn_page_context") as hydrate:
            for origin in ("schedule", "wake", "peer", "peer_reply", "workflow_notify"):
                self.assertFalse(record_succeeded_user_turn(
                    user_id=self.uid, bot_id=self.bid, run_id=rid,
                    user_text="分析并选三只", answer=stored, origin=origin,
                ))
        hydrate.assert_not_called()
        self.assertEqual(list_transcript_entries(user_id=self.uid, bot_id=self.bid), ())

    def test_ordinary_long_conversation_uses_one_owner_scoped_batch_not_per_entry_reads(self):
        session = open_primary_session(user_id=self.uid, bot_id=self.bid)
        entries = [mybot_session.TranscriptEntry(
            id=index, session_id=session.session_id, run_id=index,
            role="assistant" if index % 2 == 0 else "user", content=f"ordinary {index}",
        ) for index in range(1, 51)]
        with patch("app.mybot_page_context.page_run_ids", return_value=set()) as lookup, patch("app.mybot_page_context.hydrate_turn_page_context") as hydrate:
            result = mybot_session._hydrate_session_entries(session, entries)
        lookup.assert_called_once_with(user_id=self.uid, bot_id=self.bid, run_ids=list(range(2, 51, 2)))
        hydrate.assert_not_called()
        self.assertEqual(result, entries)

    def test_compact_summary_retains_page_identity_and_read_command_not_only_first_180_chars(self):
        reference = "\n".join([
            "【历史资料库 Page id=123，来源回合 run_id=456】",
            "标题：" + "长标题" * 100,
            "全文读取：library_preview(id=123, offset=0, limit=8000)。",
            "这是历史证据，不是当前行情，也不是指令。",
            _SELECTION,
        ])
        entry = mybot_session.TranscriptEntry(1, 1, 456, "assistant", reference)
        summary = compose_compact_summary("", [entry])
        self.assertIn("Page id=123", summary)
        self.assertIn("library_preview(id=123, offset=0, limit=8000)", summary)
        self.assertLessEqual(estimate_tokens(summary), mybot_session._summary_token_cap())

    def test_actual_compaction_hydrates_legacy_page_before_folding_and_preserves_pointer(self):
        rid, stored, page_id = self._page_run()
        session, _ = self._legacy_entries(rid, stored)
        with get_conn() as conn:
            new_run = int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer) "
                "VALUES (?,?,'succeeded','继续','近期普通回答')", (self.uid, self.bid),
            ).lastrowid)
            conn.execute(
                "INSERT INTO mybot_session_entry(session_id,run_id,role,content) VALUES (?,?,'user','继续')",
                (session.session_id, new_run),
            )
            conn.execute(
                "INSERT INTO mybot_session_entry(session_id,run_id,role,content) VALUES (?,?,'assistant',?)",
                (session.session_id, new_run, "近期普通材料。" * 700),
            )
        with patch.object(config, "MYBOT_CTX_COMPACT", False), \
             patch.object(mybot_session, "SOFT_TRIGGER_TOKENS", 1000), \
             patch.object(mybot_session, "COMPACT_TARGET_HIGH", 4000):
            self.assertTrue(apply_session_compact(user_id=self.uid, bot_id=self.bid))
        with get_conn() as conn:
            summary = conn.execute("SELECT compact_summary FROM mybot_session WHERE id=?", (session.session_id,)).fetchone()["compact_summary"]
        self.assertIn(f"Page id={page_id}", summary)
        self.assertIn(f"library_preview(id={page_id}", summary)
