# -*- coding: utf-8 -*-
"""历史 ``mybot_run.progress_json`` 的只读出站。"""
from __future__ import annotations

import unittest

from app.mybot_progress import progress_notes_for_api
from app.schema_mysql import MYSQL_SCHEMA
from app.schema_sqlite import SCHEMA


class ProgressNotesTests(unittest.TestCase):
    def test_api_notes_keep_phase_order(self):
        notes = progress_notes_for_api(
            {
                "complete": {"text": "做完了", "fallback": 1, "agent": "A"},
                "dispatch": {"text": "已发出", "fallback": 0, "agent": "A"},
            }
        )
        self.assertEqual([item["phase"] for item in notes], ["dispatch", "complete"])
        self.assertFalse(notes[0]["fallback"])
        self.assertTrue(notes[1]["fallback"])

    def test_bad_json_and_empty_text_are_dropped(self):
        self.assertEqual(progress_notes_for_api("{not json"), [])
        self.assertEqual(progress_notes_for_api({"dispatch": {"text": "  "}}), [])

    def test_progress_json_in_create_table(self):
        self.assertIn("progress_json", SCHEMA)
        self.assertIn("progress_json", MYSQL_SCHEMA)


if __name__ == "__main__":
    unittest.main()
