# -*- coding: utf-8 -*-
"""长回答在回合结束后收成资料库页面：阈值、显式触发、卡片、保存失败回退。"""

from __future__ import annotations

import unittest
import uuid
from unittest.mock import patch

from app.db import get_conn, init_db
from app.library_page import (
    LIBRARY_PAGE_FAIL_NOTICE,
    LIBRARY_PAGE_MIN_CODEPOINTS,
    library_page_summary,
    library_page_title,
    page_body,
    persist_turn_library_page,
    present_stored_answer,
    should_persist_library_page,
    visible_assistant_body,
)
from app.mybot import _finish_run, _run_dict
from app.mybot_library import list_library, search_library_by_title
from app.mybot_peer_thread import build_peer_thread


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _seed_bot() -> tuple[int, int]:
    username = _unique("page_user")
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash) VALUES (?, ?)",
            (username, "unused"),
        )
        user_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, ?, 1)",
            (user_id, "资料页", "简洁"),
        )
        bot_id = int(cur.lastrowid)
    return user_id, bot_id


def conn_row_for_view(run_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM mybot_run WHERE id = ?",
            (int(run_id),),
        ).fetchone()


def _seed_running(user_id: int, bot_id: int, text: str) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer, origin) "
            "VALUES (?, ?, 'running', ?, '', 'message')",
            (int(user_id), int(bot_id), text),
        )
        return int(cur.lastrowid)


def _report(extra: str = "") -> str:
    return "\n".join(
        [
            "# 贵州茅台深度分析",
            "",
            "估值与资金面共振，短线观望为主。等待回调后再看多头接力。",
            "",
            "## 结论",
            "",
            "当前价位已经计入大部分乐观预期。量能没有同步放大。",
            "",
            "## 估值",
            "",
            "若盈利兑现不及预期，估值收缩会先于价格反映。",
            "",
            extra,
        ]
    ).strip()


def _over_threshold() -> str:
    pad = "补充观察。" * (LIBRARY_PAGE_MIN_CODEPOINTS // 4)
    return _report(pad)


class LibraryPageDecisionTests(unittest.TestCase):
    def test_threshold_is_unicode_code_points_and_ignores_thinking(self):
        short = "甲" * LIBRARY_PAGE_MIN_CODEPOINTS
        long = "甲" * (LIBRARY_PAGE_MIN_CODEPOINTS + 1)
        self.assertFalse(should_persist_library_page(short, "今天怎么样"))
        self.assertTrue(should_persist_library_page(long, "今天怎么样"))
        noisy = f"<think>内部推理{'密' * 2000}</think>\n{short}"
        self.assertEqual(page_body(noisy), short)
        self.assertEqual(
            len(visible_assistant_body(noisy)), LIBRARY_PAGE_MIN_CODEPOINTS
        )
        self.assertFalse(should_persist_library_page(page_body(noisy), "今天怎么样"))

    def test_explicit_request_persists_under_threshold(self):
        body = "就这一句。"
        self.assertLess(len(body), LIBRARY_PAGE_MIN_CODEPOINTS)
        self.assertFalse(should_persist_library_page(body, "帮我看看"))
        for question in ("帮我写成页面", "存进资料库", "make a library page"):
            self.assertTrue(should_persist_library_page(body, question), question)
        self.assertFalse(should_persist_library_page("", "写成页面"))

    def test_expert_long_form_under_threshold_still_persists(self):
        body = _report()
        self.assertLess(len(body), LIBRARY_PAGE_MIN_CODEPOINTS)
        self.assertFalse(
            should_persist_library_page(body, "600519 趋势怎样", expert=False)
        )
        self.assertTrue(
            should_persist_library_page(body, "帮我写一份茅台深度研报", expert=True)
        )

    def test_summary_reads_prose_glued_under_a_heading(self):
        body = "\n".join(
            [
                "# 标题",
                "",
                "## 目录",
                "",
                "- 估值",
                "- 结论",
                "",
                "## 估值",
                "PE 18.2，短线观望。",
                "",
                "## 结论",
                "已有估值材料，资金面待补。",
            ]
        )
        self.assertEqual(library_page_title(body, "用户问题"), "标题")
        self.assertEqual(library_page_summary(body), "PE 18.2，短线观望。")


class LibraryPagePersistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_finish_over_threshold_creates_one_library_card(self):
        user_id, bot_id = _seed_bot()
        run_id = _seed_running(user_id, bot_id, "600519 趋势怎样")
        body = _over_threshold()
        _finish_run(run_id, status="succeeded", answer=body)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
            items = search_library_by_title(conn, user_id, bot_id, "贵州茅台")
            listed = list_library(conn, user_id, bot_id)["items"]
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("<!--library_page", row["answer"])
        self.assertNotIn("估值收缩", row["answer"])
        full = conn_row_for_view(run_id)
        view = _run_dict(full)
        self.assertIn("估值与资金面共振", view["answer"])
        self.assertNotIn("library_page", view["answer"])
        self.assertNotIn("估值收缩", view["answer"])
        cards = view["cards"]
        self.assertEqual(cards[0]["type"], "reader")
        self.assertEqual(cards[0]["kind"], "library")
        self.assertEqual(cards[0]["title"], "贵州茅台深度分析")
        self.assertIn("估值与资金面共振", cards[0]["excerpt"])
        self.assertEqual(cards[0]["toc"][:2], ["结论", "估值"])
        self.assertFalse(cards[0]["markdown"])
        item_id = int(cards[0]["library_item_id"])
        self.assertEqual(len(items), 1)
        self.assertEqual(int(items[0]["id"]), item_id)
        self.assertEqual(items[0]["source"], "bot")
        self.assertTrue(any(int(item["id"]) == item_id for item in listed))
        again = persist_turn_library_page(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            answer=body,
            user_message="600519 趋势怎样",
        )
        _display, again_cards = present_stored_answer(again)
        self.assertEqual(int(again_cards[0]["library_item_id"]), item_id)
        with get_conn() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM library_item WHERE user_id = ? AND bot_id = ? AND source = 'bot'",
                (user_id, bot_id),
            ).fetchone()
        self.assertEqual(int(count["n"]), 1)

    def test_explicit_short_answer_still_creates_a_page(self):
        user_id, bot_id = _seed_bot()
        question = "今天只看一句结论，写成页面"
        run_id = _seed_running(user_id, bot_id, question)
        _finish_run(run_id, status="succeeded", answer="今天没有新公告。")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
            found = search_library_by_title(conn, user_id, bot_id, "今天只看一句结论")
        display, cards = present_stored_answer(str(row["answer"]))
        self.assertEqual(cards[0]["kind"], "library")
        self.assertEqual(cards[0]["title"], question)
        self.assertIn("没有新公告", display)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["source"], "bot")

    def test_save_failure_keeps_the_long_bubble_and_a_notice(self):
        user_id, bot_id = _seed_bot()
        run_id = _seed_running(user_id, bot_id, "600519 趋势怎样")
        body = _over_threshold()
        with patch(
            "app.library_page.save_turn_library_page",
            side_effect=RuntimeError("disk"),
        ):
            _finish_run(run_id, status="succeeded", answer=body)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
            listed = list_library(conn, user_id, bot_id)["items"]
        stored = str(row["answer"])
        self.assertIn(LIBRARY_PAGE_FAIL_NOTICE, stored)
        self.assertIn("估值收缩", stored)
        self.assertIn("<!--library_page_failed-->", stored)
        display, cards = present_stored_answer(stored, allow_legacy_reader=True)
        self.assertIn(LIBRARY_PAGE_FAIL_NOTICE, display)
        self.assertIn("估值收缩", display)
        self.assertNotIn("library_page", display)
        self.assertFalse(any(card.get("type") == "reader" for card in cards))
        self.assertEqual(listed, [])

    def test_peer_thread_prefers_the_library_page_over_embedded_markdown(self):
        user_id, bot_id = _seed_bot()
        run_id = _seed_running(user_id, bot_id, "写成页面")
        stored = persist_turn_library_page(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            answer="短结论。",
            user_message="请把这句写成页面",
        )
        thread = build_peer_thread(
            call_id="exp_page",
            bot_id=bot_id,
            run_id=run_id,
            session_id=f"mybot:{bot_id}:{run_id}",
            call_status="succeeded",
            run_status="succeeded",
            request_json={"user_text": "请把这句写成页面"},
            answer_json={
                "text": "不该用这份嵌入正文",
                "cards": [
                    {
                        "type": "reader",
                        "title": "旧研报",
                        "excerpt": "旧摘要",
                        "toc": ["旧目录"],
                        "markdown": "# 旧研报\n\n" + ("全文 " * 80),
                    }
                ],
            },
            run_answer=stored,
            has_from=True,
            agent={
                "id": 1,
                "kind": "myfund_expert",
                "name": "麦复AI专家",
                "icon": "",
                "open_url": "",
            },
        )
        reply = next(item for item in thread["messages"] if item["kind"] == "reply")
        self.assertEqual(reply["reader"]["kind"], "library")
        self.assertNotEqual(reply["reader"]["title"], "旧研报")
        self.assertFalse(reply["reader"]["markdown"])
        self.assertGreater(int(reply["reader"]["library_item_id"]), 0)
        self.assertIn("短结论", reply["text"])


if __name__ == "__main__":
    unittest.main()
