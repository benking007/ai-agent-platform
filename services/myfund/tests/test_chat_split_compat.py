# -*- coding: utf-8 -*-
"""Direct-module and ``app.chat`` compatibility checks for the chat split."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import chat, chat_ask_user, chat_persistence, chat_proposal  # noqa: E402


class _ConnContext:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, _exc_type, _exc, _traceback):
        return False


class ChatSplitDirectModuleTests(unittest.TestCase):
    def test_facade_explicitly_reexports_moved_functions(self):
        exports = {
            chat_ask_user: (
                "_ASK_USER_MARK",
                "_ask_user_from_events",
                "_ask_user_view",
                "_mark_ask_user_answered_mysql",
                "_mark_events_answered",
                "_session_ask_user_event",
                "_strip_marked_json",
                "extract_ask_user",
                "mark_ask_user_answered",
                "strip_ask_user_json",
            ),
            chat_proposal: (
                "_AUTOMATION_HINTS",
                "_AUTOMATION_INTENT_HINTS",
                "_AUTOMATION_INTENT_VERB_RE",
                "_PROPOSAL_MARK",
                "_SCHEDULE_TYPES",
                "_proposal_view",
                "_session_proposal_event",
                "_with_automations_context",
                "extract_proposal",
                "is_automation_intent",
                "persist_proposal_from_answer",
                "strip_display_json",
                "strip_proposal_json",
            ),
            chat_persistence: (
                "_append_artifact_if_missing",
                "_artifact_from_events",
                "_job_artifact_event",
                "_persist_assistant_if_needed",
                "_persist_duplicate_assistant_jsonl",
                "_persist_duplicate_assistant_mysql",
                "_session_artifact_event",
                "finalize_chat_message",
            ),
        }
        for module, names in exports.items():
            for name in names:
                with self.subTest(module=module.__name__, name=name):
                    self.assertIs(getattr(chat, name), getattr(module, name))

    def test_direct_modules_parse_and_normalize_artifacts(self):
        ask = chat_ask_user.extract_ask_user(
            '先确认。\n{"ask_user":{"question":"选哪个？","choices":["A","B"]}}'
        )
        self.assertEqual(ask["question"], "选哪个？")
        self.assertTrue(ask["allow_custom"])

        proposal = chat_proposal.extract_proposal(
            '{"proposal":{"name":"日报","task_type":"CUSTOM",'
            '"schedule_type":"daily","schedule_value":"09:00"}}'
        )
        self.assertEqual(proposal["name"], "日报")
        self.assertEqual(proposal["schedule_value"], "09:00")

        artifact = chat_persistence._artifact_from_events(
            [
                {"kind": "artifact", "md_rel": "", "html_rel": "ignored.html"},
                {
                    "kind": "artifact",
                    "title": " 报告 ",
                    "md_rel": "report.md",
                    "html_rel": "report.html",
                },
            ]
        )
        self.assertEqual(
            artifact,
            {
                "title": "报告",
                "md_rel": "report.md",
                "html_rel": "report.html",
            },
        )


class ChatSplitPatchCompatibilityTests(unittest.TestCase):
    def test_direct_module_resolves_facade_automation_patch(self):
        item = {
            "id": 7,
            "name": "盘前复盘",
            "status": "active",
            "task_type": "W6_SCHEDULED_REPORT",
            "schedule_type": "daily",
            "schedule_value": "09:00",
        }
        with patch("app.chat.list_automations_summary", return_value=[item]) as mocked:
            text = chat_proposal._with_automations_context(3, "创建一个自动化任务")
        mocked.assert_called_once_with(3)
        self.assertIn("盘前复盘", text)

    def test_direct_module_resolves_facade_parser_patch(self):
        wrapped = chat._extract_json_object
        with patch("app.chat._extract_json_object", wraps=wrapped) as mocked:
            parsed = chat_ask_user.extract_ask_user(
                '{"ask_user":{"question":"继续吗？"}}'
            )
        self.assertEqual(parsed["question"], "继续吗？")
        mocked.assert_called_once()

    def test_persistence_helper_resolves_facade_artifact_patch(self):
        existing = {
            "title": "已有",
            "md_rel": "old.md",
            "html_rel": "old.html",
        }
        with patch("app.chat._artifact_from_events", return_value=existing) as mocked:
            updated = chat_persistence._append_artifact_if_missing(
                [],
                {
                    "title": "新",
                    "md_rel": "new.md",
                    "html_rel": "new.html",
                },
            )
        self.assertIsNone(updated)
        mocked.assert_called_once_with([])

    def test_ask_user_update_uses_facade_storage_collaborators(self):
        conn = object()
        events = [{"kind": "ask_user", "question": "选哪个？"}]
        records = [{"role": "assistant", "id": "message-1", "events": events}]
        store = Mock()
        store.update_message_events.return_value = True
        with (
            patch("app.chat.get_conn", return_value=_ConnContext(conn)),
            patch("app.chat._coerce_session_pk", return_value=9),
            patch("app.chat._lookup_session_uuid", return_value="session-9"),
            patch("app.chat._session_store_messages", return_value=records),
            patch("app.chat._parse_stored_events", side_effect=lambda value: value),
            patch("app.chat.default_store", return_value=store),
            patch("app.chat._mark_ask_user_answered_mysql") as mysql_fallback,
        ):
            marked = chat_ask_user.mark_ask_user_answered(9, "A")
        self.assertTrue(marked)
        self.assertEqual(events[0]["answer"], "A")
        self.assertTrue(events[0]["answered"])
        store.update_message_events.assert_called_once_with(
            "session-9", "message-1", events
        )
        mysql_fallback.assert_not_called()

    def test_assistant_persistence_uses_facade_insert_collaborator(self):
        conn = Mock()
        events = [{"kind": "status", "text": "完成"}]
        with (
            patch("app.chat.get_conn", return_value=_ConnContext(conn)),
            patch("app.chat._lookup_session_uuid", return_value="session-5"),
            patch("app.chat._session_store_messages", return_value=[]),
            patch("app.chat._insert_chat_message") as insert_message,
            patch("app.chat._ensure_chat_session_columns") as ensure_columns,
        ):
            chat_persistence._persist_assistant_if_needed(
                5,
                "回答",
                events,
                job_id="job-5",
                orchestration={"status": "completed"},
            )
        insert_message.assert_called_once_with(
            conn,
            5,
            "assistant",
            "回答",
            events,
            session_uuid="session-5",
            job_id="job-5",
            orchestration={"status": "completed"},
            research_decision=None,
        )
        ensure_columns.assert_called_once_with(conn)
        conn.execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
