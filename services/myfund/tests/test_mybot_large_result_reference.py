"""Real UTF-8 archive references, exact locators and bounded recovery pages."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from app import config
from app.db import get_conn
from app.mybot_tool_results import _result_locator, prepare_mybot_tool_result
from app.run_workspace import RunWorkspaceError, read_mybot_run_file


class LargeResultReferenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mybot-large-reference-")
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(self.directory / "test.db"),
            ARTIFACTS_ROOT=self.directory / "artifacts", MYBOT_TOOL_RESULT_MAX_CHARS=32000,
            MYBOT_CHILD_RESULT_MAX_CHARS=8000, MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS=2000)
        settings.start()
        self.addCleanup(settings.stop)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,execution_owner TEXT,execution_lease_until TEXT);
CREATE TABLE skill_bot_policy(user_id INTEGER,bot_id INTEGER,tools_json TEXT);
CREATE TABLE skill_audit(id TEXT,user_id INTEGER,bot_id INTEGER,skill_id TEXT,version_id TEXT,action TEXT,detail TEXT,created_at TEXT);
INSERT INTO mybot VALUES(10,1,1);
INSERT INTO mybot_run VALUES(100,1,10,'running',NULL,NULL);
""")
        self.context = {"surface": "mybot_local", "user_id": 1, "bot_id": 10, "run_id": 100}

    def archive(self, text, *, compact=None):
        shown = prepare_mybot_tool_result(text if compact is None else compact,
            raw_result_text=text, name="fin_data_query", context=self.context)
        self.entry = self.context["_mybot_tool_result_files"][-1]
        return shown

    def read(self, **kwargs):
        return read_mybot_run_file(self.context["_run_workspace"], self.entry["path"],
            user_id=1, bot_id=10, run_id=100, **kwargs)

    def test_large_json_preview_is_a_labeled_fragment_and_raw_remains_byte_exact(self):
        raw = json.dumps({"rows": [{"code": "600570", "price": "20.00", "name": "恒生📈"}] * 100}, ensure_ascii=False)
        shown = self.archive(raw)
        self.assertTrue(shown.startswith("JSON预览片段="))
        fragment = shown.split("\n\n[结果已落盘]", 1)[0].split("=", 1)[1]
        self.assertTrue(raw.startswith(json.loads(fragment)))
        self.assertIn("不代表完整JSON或全量数据", shown)
        self.assertIn("complete=true", shown)
        self.assertIn(hashlib.sha256(raw.encode()).hexdigest(), shown)
        self.assertIn(f"size={len(raw.encode())}", shown)
        self.assertIn(f"originalChars={len(raw)}", shown)
        self.assertEqual(self.read(max_chars=200000), raw)
        path = Path(self.context["_run_workspace"]) / self.entry["path"]
        self.assertEqual(path.read_bytes(), raw.encode())

    def test_json_locator_skips_large_leading_value_and_reads_only_the_requested_field(self):
        raw = json.dumps({"history": "历史📈" * 20000,
            "valuation": {"pe_ttm": 7.5, "unit": "倍", "as_of": "2026-11-05"}}, ensure_ascii=False)
        shown = self.archive(raw)
        label, start, end = next((json.loads(label), int(start), int(end))
            for label, start, end in re.findall(r'("(?:[^"\\]|\\.)*")@(\d+):(\d+)', shown)
            if json.loads(label).startswith("$.valuation"))
        self.assertGreater(start, 60000)
        page = json.loads(self.read(offset=start, max_chars=end - start))
        self.assertEqual(json.loads(page["content"])["pe_ttm"], 7.5)
        self.assertEqual(page["end_offset"], end)
        self.assertFalse(page["complete"])
        self.assertTrue(page["source_complete"])
        self.assertEqual(page["offset_unit"], "chars")
        self.assertLess(len(page["content"]), 100)

    def test_json_array_index_contains_exact_middle_anchor_and_sample_disclaimer(self):
        rows = [{"code": f"{600000 + i}", "price": "10.00", "name": "样本"} for i in range(100)]
        raw = json.dumps({"data": rows}, ensure_ascii=False)
        shown = self.archive(raw)
        self.assertIn("抽样，非全量", shown)
        match = next((int(start), int(end)) for label, start, end in
            re.findall(r'("(?:[^"\\]|\\.)*")@(\d+):(\d+)', shown)
            if json.loads(label).startswith("$.data[50]"))
        self.assertEqual(json.loads(raw[match[0]:match[1]])["code"], "600050")

    def test_webpage_heading_locators_use_original_character_offsets(self):
        raw = "<html>" + "导语📈" * 1000 + "<h2>财务 <b>概览</b></h2>" + "财务数据" * 1000 + "</html>"
        shown = self.archive(raw)
        match = next((int(start), int(end)) for label, start, end in
            re.findall(r'("(?:[^"\\]|\\.)*")@(\d+):(\d+)', shown)
            if "财务" in json.loads(label))
        self.assertEqual(raw[match[0]:match[1]], "<h2>财务 <b>概览</b></h2>")

    def test_locator_offsets_refer_to_raw_not_business_summary(self):
        raw = json.dumps({"padding": "甲" * 5000, "valuation": {"pb": 0.8}}, ensure_ascii=False)
        compact = "业务摘要" * 600
        shown = self.archive(raw, compact=compact)
        self.assertTrue(shown.startswith(compact[:1000]))
        for label, start, end in re.findall(r'("(?:[^"\\]|\\.)*")@(\d+):(\d+)', shown):
            if json.loads(label) == "$.valuation":
                self.assertEqual(json.loads(raw[int(start):int(end)]), {"pb": 0.8})
                break
        else:
            self.fail("missing raw valuation locator")

    def test_optional_index_does_not_parse_oversized_or_deep_json(self):
        with patch("app.mybot_tool_results.json.JSONDecoder") as decoder:
            self.assertEqual(_result_locator("x" * 262145), ("", False))
            self.assertEqual(_result_locator("股" * 100000), ("", False))
            decoder.assert_not_called()
        shown = self.archive("[" * 1500 + "0" + "]" * 1500)
        self.assertIn("read_run_file", shown)
        self.assertNotIn("定位索引", shown)
        self.assertEqual(self.read(), "[" * 1500 + "0" + "]" * 1500)

    def test_paged_recovery_exposes_verified_source_hash_and_transport_cap(self):
        raw = '\\"\n\t📈' * 10000
        self.archive(raw)
        page = json.loads(self.read(offset=137, max_chars=100, response_max_chars=1300))
        self.assertLessEqual(len(json.dumps(page, ensure_ascii=False)), 1300)
        self.assertEqual(page["content"], raw[137:page["end_offset"]])
        self.assertEqual(page["next_offset"], page["end_offset"])
        self.assertEqual(page["sha256"], hashlib.sha256(raw.encode()).hexdigest())
        self.assertEqual(page["size_bytes"], len(raw.encode()))
        self.assertFalse(page["complete"])
        self.assertTrue(page["source_complete"])

    def test_existing_256_character_cap_keeps_lightweight_pages_recoverable(self):
        raw = '证据📈\\"\n\t' * 1000
        self.archive(raw)
        offset, pieces = 0, []
        while True:
            response = self.read(offset=offset, max_chars=200000, response_max_chars=256)
            self.assertLessEqual(len(response), 256)
            page = json.loads(response)
            self.assertEqual(set(page), {"path", "content", "offset", "total_chars", "next_offset"})
            self.assertEqual(page["offset"], offset)
            pieces.append(page["content"])
            if page["next_offset"] is None:
                break
            self.assertGreater(page["next_offset"], offset)
            offset = page["next_offset"]
        self.assertEqual("".join(pieces), raw)

    def test_offset_after_eof_has_consistent_empty_range(self):
        raw = "📈收益" * 1000
        self.archive(raw)
        page = json.loads(self.read(offset=len(raw) + 100, max_chars=256))
        self.assertEqual(page["offset"], len(raw))
        self.assertEqual(page["end_offset"], len(raw))
        self.assertEqual(page["content"], "")
        self.assertIsNone(page["next_offset"])
        self.assertFalse(page["complete"])

    def test_tampering_still_fails_before_recovery_metadata_is_returned(self):
        self.archive("original" * 1000)
        target = Path(self.context["_run_workspace"]) / self.entry["path"]
        target.write_text("modified", encoding="utf-8")
        with self.assertRaises(RunWorkspaceError):
            self.read(offset=2, max_chars=256)

    def test_recovery_reads_are_not_rearchived(self):
        self.archive("证据" * 10000)
        page = self.read(max_chars=4000)
        files = list((Path(self.context["_run_workspace"]) / "derived/tool_outputs").iterdir())
        self.assertEqual(prepare_mybot_tool_result(page, name="read_run_file", context=self.context), page)
        self.assertEqual(list((Path(self.context["_run_workspace"]) / "derived/tool_outputs").iterdir()), files)

    def test_small_output_cap_preserves_the_full_recovery_reference(self):
        raw = json.dumps({"escaped": '\\"\n\t📈' * 1000}, ensure_ascii=False)
        with patch.object(config, "MYBOT_TOOL_RESULT_MAX_CHARS", 512):
            shown = self.archive(raw)
        self.assertLessEqual(len(shown), 512)
        self.assertIn(self.entry["path"], shown)
        self.assertIn(self.entry["sha256"], shown)
        self.assertIn("read_run_file", shown)
        fragment = shown.split("\n\n[结果已落盘]", 1)[0]
        if fragment:
            self.assertTrue(raw.startswith(json.loads(fragment.split("=", 1)[1])))
        self.assertEqual(self.read(), raw)

    def test_invalid_json_keeps_complete_recoverable_original_without_an_index(self):
        raw = '{"data":[' + "record" * 1000
        shown = self.archive(raw)
        self.assertTrue(shown.startswith("JSON预览片段="))
        self.assertNotIn("定位索引", shown)
        self.assertEqual(self.read(), raw)

    def test_revoked_reader_keeps_full_raw_and_does_not_publish_any_archive(self):
        with get_conn() as conn:
            conn.execute("INSERT INTO skill_bot_policy VALUES(1,10,'[]')")
        raw, compact = "未经截断的完整证据📈" * 2000, "业务摘要" * 1000
        with patch("app.mybot_tool_results.bind_mybot_workspace") as bind:
            shown = prepare_mybot_tool_result(compact, raw_result_text=raw,
                name="fin_data_query", context=self.context)
        self.assertEqual(shown, raw)
        bind.assert_not_called()
        self.assertFalse((self.directory / "artifacts").exists())
        self.assertNotIn("_mybot_tool_result_files", self.context)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM skill_audit WHERE action='tool_denied' AND detail='read_run_file'").fetchone()[0], 1)

    def test_reader_authorization_error_does_not_erase_available_raw(self):
        raw = "完整证据" * 2000
        with patch("app.skill_service.authorize_tool", side_effect=RuntimeError("policy unavailable")), \
             patch("app.mybot_tool_results.bind_mybot_workspace") as bind:
            shown = prepare_mybot_tool_result("摘要" * 2000, raw_result_text=raw,
                name="fin_data_query", context=self.context)
        self.assertEqual(shown, raw)
        bind.assert_not_called()
        self.assertFalse((self.directory / "artifacts").exists())


if __name__ == "__main__":
    unittest.main()
