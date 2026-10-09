# -*- coding: utf-8 -*-
"""chat.py 日志事件解析：占位过滤 + 连续思考去重。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ.setdefault("DB_PATH", _db.name)
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")

from app.chat import _compact_activity_events, _extract_payload_from_log  # noqa: E402


class ChatTraceEventsTest(unittest.TestCase):
    def test_filters_placeholder_and_merges_prefix(self):
        log = "\n".join([
            '[event] {"kind":"reason","text":"分析：思考","icon":"💭"}',
            '[event] {"kind":"reason","text":"用户说帮我选一只基金。这是普通投资问答。","icon":"💭"}',
            '[event] {"kind":"reason","text":"用户说帮我选一只基金。这是普通投资问答。我拉了数据。","icon":"💭"}',
            '[event] {"kind":"reason","text":"用户说帮我选一只基金。这是普通投资问答。我拉了数据。","icon":"💭"}',
            '[event] {"kind":"op","text":"查询行情 510300.SH","icon":"🔍"}',
        ])
        parsed = _extract_payload_from_log(log)
        evs = parsed["events"]
        reasons = [e for e in evs if e.get("kind") == "reason"]
        ops = [e for e in evs if e.get("kind") == "op"]
        self.assertEqual(len(reasons), 1)
        self.assertEqual(len(ops), 1)
        self.assertIn("我拉了数据", reasons[0]["text"])
        self.assertFalse(any("分析：思考" in str(e.get("text") or "") for e in evs))

    def test_final_json_events_win_and_compact(self):
        log = "\n".join([
            '[event] {"kind":"reason","text":"分析：思考"}',
            json.dumps({
                "ok": True,
                "answer": "建议关注沪深300ETF。",
                "events": [
                    {"kind": "reason", "text": "分析：思考"},
                    {"kind": "reason", "text": "用户问帮我选一只基金，先看宽基ETF。"},
                    {"kind": "reason", "text": "用户问帮我选一只基金，先看宽基ETF。再比规模。"},
                    {"kind": "op", "text": "查询基金 510300.SH"},
                ],
            }, ensure_ascii=False),
        ])
        parsed = _extract_payload_from_log(log)
        self.assertEqual(parsed["answer"], "建议关注沪深300ETF。")
        reasons = [e for e in parsed["events"] if e.get("kind") == "reason"]
        self.assertEqual(len(reasons), 1)
        self.assertIn("再比规模", reasons[0]["text"])

    def test_compact_keeps_interleaved_reason_and_op(self):
        evs = _compact_activity_events([
            {"kind": "reason", "text": "先看宽基再比规模与净值。"},
            {"kind": "op", "text": "查询行情 510300.SH"},
            {"kind": "reason", "text": "行情确认后再看基金净值走势。"},
        ])
        self.assertEqual(len(evs), 3)

    def test_compact_keeps_only_latest_draft_progress(self):
        evs = _compact_activity_events([
            {"kind": "tool", "text": "查询行情 510300.SH"},
            {"kind": "answer_draft_progress", "text": "", "chars": 40},
            {"kind": "answer_draft_progress", "text": "", "chars": 900},
            {"kind": "answer_reset", "text": "", "reason": "humanize"},
            {"kind": "answer_draft_progress", "text": "", "chars": 1200},
        ])
        progress = [e for e in evs if e.get("kind") == "answer_draft_progress"]
        self.assertEqual([e["chars"] for e in progress], [1200])
        self.assertEqual(
            [e["kind"] for e in evs],
            ["tool", "answer_reset", "answer_draft_progress"],
        )


if __name__ == "__main__":
    unittest.main()
