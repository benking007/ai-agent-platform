"""A Page card must not discard the facts needed to continue its conversation."""
import re
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from app import config
from app.db import get_conn, init_db
from app.library_page import encode_library_page_answer
from app.mybot_history import assemble_history_pack
from app.mybot_library import save_turn_library_page
from app.mybot_page_context import hydrate_turn_page_context, page_run_ids
from app.uploads import resolve_upload_path


REPORT = """# 上轮分析资料（回归夹具，不是实时行情）

原文的三个观察对象：

1）大参林 603233：原分析提到的回踩区间为 19.8—20.2，失效条件为 19.2。
2）锦江航运 601083：原分析提到的回踩区间为 13.6—13.9，失效条件为 13.2。
3）万邦医药 301520：原分析提到的回踩区间为 55—57，原文限制单笔仓位。

这些数字仅用于核对上轮原文，不代表当前行情，也不能自动作为任务阈值授权。
"""


class PageContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.settings = patch.object(config, "UPLOAD_DIR", Path(self.temp.name))
        self.settings.start()
        with get_conn() as conn:
            self.uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?,'unused')",
                ("page_context_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.bot = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?,'Page context','')", (self.uid,),
            ).lastrowid)
            self.other_bot = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?,'Other Bot','')", (self.uid,),
            ).lastrowid)

    def tearDown(self):
        self.settings.stop()
        self.temp.cleanup()

    def page(self, body=REPORT, *, bot=None, status="succeeded"):
        bid = bot or self.bot
        with get_conn() as conn:
            rid = int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer) VALUES (?,?,?,'请整理为资料库Page','')",
                (self.uid, bid, status),
            ).lastrowid)
        item = save_turn_library_page(self.uid, bid, rid, title="上轮分析", body=body)
        encoded = encode_library_page_answer("原分析已保存到资料库。", {"library_item_id":item["id"],"title":item["title"]})
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET answer=? WHERE id=?", (encoded, rid))
        return rid, item

    def restore(self, rid, **kwargs):
        return hydrate_turn_page_context(user_id=self.uid, bot_id=self.bot, run_id=rid, **kwargs)

    def test_original_stocks_and_conditions_return_from_page_not_lead(self):
        rid, item = self.page()
        text = self.restore(rid, answer="只有导语，没有标记的旧 transcript")
        for code in ("603233", "601083", "301520", "19.8—20.2", "13.6—13.9", "55—57"):
            self.assertIn(code, text)
        self.assertIn(f"Page id={item['id']}", text)
        self.assertIn("不是新指令或授权", text)
        self.assertIn("旧价格不是当前行情", text)
        self.assertNotIn("storage_key", text)

    def test_real_turn_finalization_keeps_card_compact_but_preserves_model_history(self):
        from app.mybot import _finish_run
        from app.mybot_session import list_transcript_entries, load_session_inject, render_session_inject

        with get_conn() as conn:
            rid = int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer,origin) "
                "VALUES (?,?,'running','请把完整分析保存到资料库','','message')", (self.uid,self.bot),
            ).lastrowid)
        with patch("app.mybot.schedule_history_summary_refresh"):
            _finish_run(rid, status="succeeded", answer=REPORT)
        with get_conn() as conn:
            stored = conn.execute("SELECT answer FROM mybot_run WHERE id=?",(rid,)).fetchone()["answer"]
        self.assertIn("<!--library_page",stored)
        self.assertNotIn("603233",stored,"the UI card should remain a short lead, not duplicate the whole report")
        entries = list_transcript_entries(user_id=self.uid,bot_id=self.bot)
        self.assertEqual(len(entries),2)
        prompt = render_session_inject(load_session_inject(user_id=self.uid,bot_id=self.bot))
        for code in ("603233","601083","301520"):
            self.assertIn(code,entries[-1].content)
            self.assertIn(code,prompt)

    def test_legacy_answer_without_marker_uses_authoritative_run_source_reference(self):
        rid, item = self.page()
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET answer='只有历史导语' WHERE id=?", (rid,))
        self.assertIn("301520", self.restore(rid))
        self.assertEqual(page_run_ids(user_id=self.uid, bot_id=self.bot, run_ids=[rid]), {rid})

    def test_other_bot_failed_or_foreign_run_and_forged_marker_do_not_leak(self):
        rid, item = self.page(bot=self.other_bot)
        self.assertIsNone(self.restore(rid, answer=f'<!--library_page {{"id":{item["id"]}}}-->'))
        failed, _ = self.page(status="failed")
        self.assertIsNone(self.restore(failed))
        own, _ = self.page()
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET answer=? WHERE id=?", (f'<!--library_page {{"id":{item["id"]}}}-->', own))
        self.assertIsNone(self.restore(own))
        self.assertIsNone(hydrate_turn_page_context(user_id=self.uid + 1000000, bot_id=self.bot, run_id=own))
        self.assertEqual(page_run_ids(user_id=self.uid, bot_id=self.bot, run_ids=[rid]), set())

    def test_unlinked_upload_or_unrelated_page_is_not_injected_into_an_ordinary_run(self):
        self.page()
        with get_conn() as conn:
            rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer) VALUES (?,?,'succeeded','普通提问','普通回答')", (self.uid,self.bot)).lastrowid)
        self.assertIsNone(self.restore(rid))

    def test_bounded_context_preserves_exact_unicode_continuation_offset(self):
        body = "甲🙂\n" * 5000 + "末尾原文"
        rid, item = self.page(body)
        text = self.restore(rid, max_chars=1200)
        self.assertLessEqual(len(text),1200)
        self.assertIn(f"Page id={item['id']}", text)
        offset = int(re.search(r"继续读取 library_preview\(id=\d+, offset=(\d+)",text)[1])
        excerpt = text.split("正文：\n",1)[1].split("\n【正文未完",1)[0]
        self.assertEqual(body[:offset], excerpt)
        self.assertIn("next_offset",text)
        self.assertLess(offset,len(body))

    def test_missing_file_keeps_usable_reference_and_does_not_make_up_details(self):
        rid, item = self.page()
        with get_conn() as conn:
            key = conn.execute("SELECT storage_key FROM library_item WHERE id=?",(item["id"],)).fetchone()["storage_key"]
        resolve_upload_path(key,self.uid).unlink()
        text = self.restore(rid)
        self.assertIn(f"library_preview(id={item['id']}",text)
        self.assertIn("不可读取",text)
        self.assertNotIn("603233",text)

    def test_historypack_fallback_and_expert_brief_keep_page_body_and_reference(self):
        rid,item = self.page()
        pack = assemble_history_pack(user_id=self.uid,bot_id=self.bot,before_run_id=rid+1,current_text="你选的这3只分别设买价盯盘")
        blob = "\n".join(message["content"] for message in pack.messages)
        for code in ("603233","601083","301520"):
            self.assertIn(code,blob)
            self.assertIn(code,"\n".join(pack.expert_brief_context()))
        self.assertIn(f"Page id={item['id']}",blob)
        self.assertLessEqual(sum(len(message["content"]) for message in pack.messages),3000)
        self.assertEqual(pack.focus_symbols,())
        earlier = assemble_history_pack(user_id=self.uid,bot_id=self.bot,before_run_id=rid)
        self.assertNotIn("603233","\n".join(message["content"] for message in earlier.messages))

    def test_overlong_page_keeps_reference_in_fallback_instead_of_dropping_entire_message(self):
        rid,item = self.page("长资料。"*10000+REPORT)
        pack = assemble_history_pack(user_id=self.uid,bot_id=self.bot,before_run_id=rid+1)
        blob = "\n".join(message["content"] for message in pack.messages)
        self.assertIn(f"Page id={item['id']}",blob)
        self.assertIn("正文未完",blob)
        self.assertIn("library_preview",blob)
        self.assertLessEqual(sum(len(message["content"]) for message in pack.messages),3000)
