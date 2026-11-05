"""Offline result bypass: complete evidence and current-run filesystem scope."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import config
from app.db import get_conn
from app.mybot_run_lifecycle import bind_legacy_execution, reset_legacy_execution
from app.mybot_tool_results import bind_mybot_workspace, prepare_mybot_tool_result
from app.run_workspace import (
    RunWorkspaceError, RunWorkspacePathError, create_mybot_workspace,
    mybot_workspace_path, read_mybot_run_file, validate_mybot_workspace_root,
    validate_run_workspace_root,
)


class MyBotToolResultsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mybot-tool-results.")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.artifacts = self.directory / "artifacts"
        settings = patch.multiple(config, DB_ENGINE="sqlite",
                                  DB_PATH=str(self.directory / "test.db"),
                                  ARTIFACTS_ROOT=self.artifacts)
        settings.start()
        self.addCleanup(settings.stop)
        limits = patch.multiple(config, MYBOT_TOOL_RESULT_MAX_CHARS=32000,
                                MYBOT_CHILD_RESULT_MAX_CHARS=8000,
                                MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS=2000,
                                create=True)
        limits.start()
        self.addCleanup(limits.stop)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,created_at TEXT,finished_at TEXT);
CREATE TABLE skill_bot_policy(user_id INTEGER,bot_id INTEGER,tools_json TEXT);
CREATE TABLE automation_task(id INTEGER PRIMARY KEY);
INSERT INTO mybot(id,user_id) VALUES(10,1),(11,1),(20,2);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES
 (100,1,10,'running','initial','2026-11-03 00:00:00'),
 (101,1,10,'running','next','2026-11-03 00:00:01'),
 (110,1,11,'running','other bot','2026-11-03 00:00:00'),
 (200,2,20,'running','other user','2026-11-03 00:00:00');
""")
        self.context = {"surface": "mybot_local", "user_id": 1, "bot_id": 10, "run_id": 100}

    def prepare(self, text, *, name="fin_data_query", **kwargs):
        return prepare_mybot_tool_result(text, name=name, context=self.context, **kwargs)

    def entry(self):
        return self.context["_mybot_tool_result_files"][-1]

    def read(self, entry=None, **kwargs):
        return read_mybot_run_file(self.context["_run_workspace"],
                                   (entry or self.entry())["path"],
                                   user_id=1, bot_id=10, run_id=100, **kwargs)

    def outputs(self):
        return list(self.artifacts.rglob("*.txt")) if self.artifacts.exists() else []

    def test_non_mybot_surface_has_no_side_effects(self):
        for surface in (None, "chat", "automation"):
            context = dict(self.context, surface=surface)
            self.assertIsNone(bind_mybot_workspace(context))
            self.assertEqual(prepare_mybot_tool_result("x" * 40000, name="tool", context=context), "x" * 40000)
            self.assertNotIn("_run_workspace", context)
        self.assertFalse(self.artifacts.exists())

    def test_missing_run_identity_keeps_complete_raw_without_creating_files(self):
        del self.context["run_id"]
        raw = "raw evidence" * 1000
        self.assertEqual(self.prepare("compact" * 400, raw_result_text=raw), raw)
        self.assertFalse(self.artifacts.exists())

    def test_exact_threshold_remains_in_band(self):
        text = "股" * 2000
        self.assertEqual(self.prepare(text), text)
        self.assertFalse(self.artifacts.exists())

    def test_threshold_plus_one_archives_full_utf8_with_relative_pointer(self):
        text = "股" * 2001
        result = self.prepare(text)
        self.assertIn("read_run_file", result)
        self.assertIn("offset/max_chars", result)
        entry = self.entry()
        self.assertFalse(Path(entry["path"]).is_absolute())
        self.assertNotIn(str(self.artifacts), result)
        self.assertEqual(entry["size"], len(text.encode("utf-8")))
        self.assertEqual(self.read(), text)
        self.assertLess(len(result), 1600)

    def test_business_compaction_preview_preserves_precompact_raw(self):
        raw = '{"full_evidence":"' + "原始财务" * 10000 + '"}'
        compact = "业务摘要" * 600
        result = self.prepare(compact, raw_result_text=raw)
        self.assertTrue(result.startswith(compact[:1000]))
        self.assertEqual(self.entry()["chars"], len(raw))
        self.assertEqual(self.read(max_chars=200000), raw)

    def test_compact_length_decides_bypass(self):
        self.assertEqual(self.prepare("小摘要", raw_result_text="raw" * 10000), "小摘要")
        self.assertFalse(self.artifacts.exists())

    def test_general_zero_disables_cap_but_keeps_large_file_bypass(self):
        with patch.object(config, "MYBOT_TOOL_RESULT_MAX_CHARS", 0):
            result = self.prepare("x" * 33000)
        self.assertIn("read_run_file", result)
        self.assertEqual(self.read(max_chars=200000), "x" * 33000)

    def test_explicit_smaller_general_cap_applies_before_threshold(self):
        with patch.object(config, "MYBOT_TOOL_RESULT_MAX_CHARS", 512):
            result = self.prepare("x" * 900)
        self.assertIn("read_run_file", result)
        self.assertTrue(result.startswith("x"))
        self.assertLessEqual(len(result), 512)
        self.assertEqual(self.read(), "x" * 900)

    def test_recovery_read_below_general_cap_does_not_archive_again(self):
        self.prepare("evidence" * 4000)
        page = self.read(max_chars=16000)
        file_count = len(self.outputs())
        self.assertEqual(self.prepare(page, name="read_run_file"), page)
        self.assertEqual(len(self.outputs()), file_count)

    def test_all_recovery_tools_keep_pagination_under_handler_control(self):
        for name in ("read_run_file", "mybot_read_observation", "read_child_result", "research_evidence_read"):
            with self.subTest(name=name):
                text = "recovery page" * 4000
                self.assertEqual(self.prepare(text, name=name), text)
        self.assertFalse(self.artifacts.exists())

    def test_bounded_library_page_keeps_text_and_next_cursor_without_a_file_read(self):
        import json
        text = "需要核对的原文" * 700
        page = json.dumps({"ok": True, "preview": {"type": "text", "text": text,
            "offset": 20, "end_offset": 20 + len(text), "total_chars": 30000,
            "next_offset": 20 + len(text)}}, ensure_ascii=False)
        self.assertEqual(self.prepare(page, name="library_preview"), page)
        self.assertEqual(self.outputs(), [])
        with patch.object(config, "MYBOT_TOOL_RESULT_MAX_CHARS", 2000):
            self.assertIn("read_run_file", self.prepare(page, name="library_preview"))
        self.assertEqual(self.read(max_chars=200000), page)

    def test_child_30k_total_visible_budget_includes_pointer(self):
        text = "子任务分析" * 6000
        result = self.prepare(text, child=True)
        self.assertLessEqual(len(result), 8000)
        self.assertIn("read_run_file", result)
        self.assertTrue(result.startswith("子任务分析"))
        self.assertEqual(self.read(max_chars=200000), text)

    def test_child_known_tools_also_receive_bypass(self):
        for name in ("dispatch_subagent", "dispatch_to_expert", "expert_call", "call_agent", "call_agents"):
            with self.subTest(name=name):
                result = self.prepare("a" * 30000, name=name)
                self.assertLessEqual(len(result), 8000)
                self.assertEqual(self.read(max_chars=200000), "a" * 30000)

    def test_child_below_cap_but_above_threshold_uses_small_recoverable_preview(self):
        shown = self.prepare("x" * 8000, child=True)
        self.assertLess(len(shown), 2600)
        self.assertIn("read_run_file", shown)
        self.assertEqual(self.read(), "x" * 8000)

    def test_child_at_file_threshold_remains_complete_without_file(self):
        self.assertEqual(self.prepare("x" * 2000, child=True), "x" * 2000)
        self.assertFalse(self.artifacts.exists())

    def test_child_zero_disables_only_child_bypass(self):
        with patch.object(config, "MYBOT_CHILD_RESULT_MAX_CHARS", 0):
            self.assertEqual(self.prepare("x" * 30000, child=True), "x" * 30000)
        self.assertFalse(self.artifacts.exists())

    def test_bad_setting_uses_safe_default(self):
        with patch.object(config, "MYBOT_CHILD_RESULT_MAX_CHARS", "invalid"):
            result = self.prepare("x" * 30000, child=True)
        self.assertLessEqual(len(result), 8000)

    def test_io_failure_returns_full_original_not_precompact_summary(self):
        raw = "complete raw" * 4000
        with patch("app.mybot_tool_results.record_mybot_tool_output", side_effect=OSError("full disk")):
            self.assertEqual(self.prepare("compact" * 1000, raw_result_text=raw), raw)
        self.assertEqual(self.outputs(), [])

    def test_manifest_publication_failure_never_returns_dangling_pointer(self):
        bind_mybot_workspace(self.context)
        text = "evidence" * 3000
        with patch("app.run_workspace._write_json", side_effect=OSError("manifest denied")):
            result = self.prepare(text)
        self.assertEqual(result, text)
        self.assertNotIn("_mybot_tool_result_files", self.context)
        self.assertEqual(self.outputs()[0].read_text(encoding="utf-8"), text)

    def test_repeated_sequence_and_tool_does_not_overwrite(self):
        self.prepare("first" * 1000, sequence=1)
        first = self.entry()
        self.prepare("second" * 1000, sequence=1)
        second = self.entry()
        self.assertNotEqual(first["path"], second["path"])
        self.assertEqual(self.read(first), "first" * 1000)
        self.assertEqual(self.read(second), "second" * 1000)

    def test_tool_name_cannot_escape_output_directory(self):
        name = "../../../../outside/evil\n" + "x" * 5000
        result = self.prepare("a" * 30000, name=name, child=True)
        self.assertLessEqual(len(result), 8000)
        root = Path(self.context["_run_workspace"])
        self.assertEqual(self.outputs()[0].parent, root / "derived/tool_outputs")
        self.assertEqual(self.read(max_chars=200000), "a" * 30000)

    def test_namespace_is_separate_and_does_not_create_automation_tasks(self):
        root = bind_mybot_workspace(self.context)
        self.assertEqual(root, self.artifacts / "1/mybot/10/100")
        with self.assertRaises(RunWorkspacePathError):
            validate_run_workspace_root(root, user_id=1, task_id=10, run_id=100)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM automation_task").fetchone()[0], 0)

    def test_rebind_is_idempotent_and_repairs_missing_manifest(self):
        root = bind_mybot_workspace(self.context)
        (root / "manifest.json").unlink()
        self.assertEqual(bind_mybot_workspace(self.context), root)
        self.assertEqual(json.loads((root / "manifest.json").read_text())["kind"], "mybot_run")

    def test_different_run_has_distinct_owned_root(self):
        self.prepare("first" * 1000)
        first = self.entry()
        first_root = self.context["_run_workspace"]
        next_context = dict(self.context, run_id=101)
        del next_context["_run_workspace"]
        next_context.pop("_mybot_tool_result_files", None)
        prepare_mybot_tool_result("second" * 1000, name="tool", context=next_context)
        self.assertNotEqual(first_root, next_context["_run_workspace"])
        with self.assertRaises(RunWorkspacePathError):
            read_mybot_run_file(next_context["_run_workspace"], first["path"], user_id=1, bot_id=10, run_id=101)

    def test_owner_bot_run_substitution_rejected(self):
        root = bind_mybot_workspace(self.context)
        for ids in ((2, 10, 100), (1, 11, 100), (1, 10, 101)):
            with self.subTest(ids=ids), self.assertRaises(RunWorkspacePathError):
                validate_mybot_workspace_root(root, user_id=ids[0], bot_id=ids[1], run_id=ids[2])
        self.context["user_id"] = 2
        self.assertEqual(self.prepare("raw" * 1000), "raw" * 1000)
        self.assertEqual(self.outputs(), [])

    def test_reused_old_root_cannot_write_in_new_run(self):
        bind_mybot_workspace(self.context)
        self.context["run_id"] = 101
        self.assertEqual(self.prepare("x" * 5000), "x" * 5000)
        self.assertEqual(self.outputs(), [])

    def test_read_rejects_absolute_traversal_and_unregistered_files(self):
        self.prepare("x" * 5000)
        root = Path(self.context["_run_workspace"])
        (root / "unregistered.txt").write_text("private", encoding="utf-8")
        for path in (str(root / self.entry()["path"]), "../100/manifest.json", "unregistered.txt", ""):
            with self.subTest(path=path), self.assertRaises(RunWorkspacePathError):
                read_mybot_run_file(root, path, user_id=1, bot_id=10, run_id=100)

    def test_manifest_identity_tamper_is_rejected(self):
        root = bind_mybot_workspace(self.context)
        manifest = json.loads((root / "manifest.json").read_text())
        manifest["user_id"] = 2
        (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(self.prepare("x" * 5000), "x" * 5000)
        self.assertEqual(self.outputs(), [])

    def test_symlink_in_root_is_rejected(self):
        foreign = self.directory / "foreign"
        foreign.mkdir()
        user = self.artifacts / "1"
        user.mkdir(parents=True)
        (user / "mybot").symlink_to(foreign, target_is_directory=True)
        self.assertEqual(self.prepare("x" * 5000), "x" * 5000)
        self.assertEqual(list(foreign.iterdir()), [])

    def test_symlink_output_directory_and_registered_file_rejected(self):
        self.prepare("x" * 5000)
        entry = self.entry()
        target = Path(self.context["_run_workspace"]) / entry["path"]
        outside = self.directory / "outside.txt"
        outside.write_text("x" * 5000, encoding="utf-8")
        target.unlink()
        target.symlink_to(outside)
        with self.assertRaises(RunWorkspacePathError):
            self.read()
        target.unlink()
        output_dir = target.parent
        output_dir.rmdir()
        foreign = self.directory / "foreign"
        foreign.mkdir()
        output_dir.symlink_to(foreign, target_is_directory=True)
        self.assertEqual(self.prepare("y" * 5000), "y" * 5000)
        self.assertEqual(list(foreign.iterdir()), [])

    def test_raw_integrity_hash_prevents_modified_file_read(self):
        self.prepare("x" * 5000)
        path = Path(self.context["_run_workspace"]) / self.entry()["path"]
        path.write_text("modified evidence", encoding="utf-8")
        with self.assertRaises(RunWorkspaceError):
            self.read()

    def test_paging_recovers_entire_large_unicode_result(self):
        text = "收益📈\n" * 60000
        self.prepare(text)
        pieces, offset = [], 0
        while True:
            page = json.loads(self.read(max_chars=50000, offset=offset))
            self.assertEqual(page["offset"], offset)
            pieces.append(page["content"])
            offset = page["next_offset"]
            if offset is None:
                break
        self.assertEqual("".join(pieces), text)

    def test_recovery_response_cap_counts_json_escaping_without_losing_text(self):
        text = '\\"\n\t📈' * 10000
        self.prepare(text)
        pieces, offset = [], 0
        while True:
            response = self.read(max_chars=200000, offset=offset, response_max_chars=32000)
            self.assertLessEqual(len(response), 32000)
            page = json.loads(response)
            pieces.append(page["content"])
            self.assertEqual(page["offset"], offset)
            next_offset = page["next_offset"]
            if next_offset is None:
                break
            self.assertGreater(next_offset, offset)
            offset = next_offset
        self.assertEqual("".join(pieces), text)

    def test_unusable_response_cap_fails_without_returning_broken_json(self):
        self.prepare("x" * 5000)
        with self.assertRaises(RunWorkspaceError):
            self.read(response_max_chars=1)

    def test_oversized_raw_that_cannot_be_read_falls_back_without_truncation(self):
        with patch("app.run_workspace.RUN_FILE_MAX_BYTES", 4096):
            raw = "data" * 2000
            self.assertEqual(self.prepare("compact" * 400, raw_result_text=raw), raw)
        self.assertEqual(self.outputs(), [])

    def test_cancelled_run_cannot_bind_or_publish_files(self):
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='cancelled' WHERE id=100")
        with self.assertRaises(asyncio.CancelledError):
            self.prepare("x" * 5000)
        self.assertFalse(self.artifacts.exists())

    def test_revoked_legacy_execution_cannot_write(self):
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_owner='new-owner' WHERE id=100")
        token = bind_legacy_execution(100, "old-owner")
        try:
            with self.assertRaises(asyncio.CancelledError):
                self.prepare("x" * 5000)
        finally:
            reset_legacy_execution(token)
        self.assertFalse(self.artifacts.exists())

    def test_live_legacy_execution_can_archive_without_changing_state(self):
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_owner='current-owner' WHERE id=100")
            before = dict(conn.execute("SELECT * FROM mybot_run WHERE id=100").fetchone())
        token = bind_legacy_execution(100, "current-owner")
        try:
            self.prepare("x" * 5000)
        finally:
            reset_legacy_execution(token)
        self.assertEqual(self.read(), "x" * 5000)
        with get_conn() as conn:
            self.assertEqual(dict(conn.execute("SELECT * FROM mybot_run WHERE id=100").fetchone()), before)

    def test_real_v2_fence_reclaim_blocks_old_controller(self):
        from app.mybot_turn_controller import TurnController
        from app.mybot_turn_schema import turn_schema
        from app.mybot_turn_store import TurnConflict, claim_turn, ensure_turn
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 10, 100, text="initial")
        lease = claim_turn(1, 10, 100, owner="old-worker")
        controller = TurnController.from_lease(1, 10, 100, lease)
        self.context["_mybot_work_turn"] = controller
        self.prepare("first" * 1000)
        before = len(self.outputs())
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET fencing_token=fencing_token+1 WHERE run_id=100")
        with self.assertRaises(TurnConflict):
            self.prepare("stale" * 1000)
        self.assertEqual(len(self.outputs()), before)

    def test_invalid_ids_cannot_build_paths(self):
        for value in (0, -1, True, "..", "1/2", "1.0", "01", None):
            with self.subTest(value=value), self.assertRaises(RunWorkspacePathError):
                mybot_workspace_path(value, 10, 100)


if __name__ == "__main__":
    unittest.main()
