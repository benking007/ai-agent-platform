"""Explicit library_save diagnostics are private, owner-bound and run-scoped."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from app import config
from app.agent_tools import invoke_tool
from app.db import get_conn, init_db
from app.mybot_library import bind_library_diagnostics, reset_library_diagnostics
from app.uploads import resolve_upload_path


class MybotLibraryDiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.files = tempfile.TemporaryDirectory()
        self.settings = patch.object(config, "UPLOAD_DIR", Path(self.files.name))
        self.settings.start()
        with get_conn() as conn:
            self.uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?, 'unused')",
                ("library_diagnostic_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.bot = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'Page bot', '')", (self.uid,),
            ).lastrowid)
        self.run_id = 123

    def tearDown(self):
        self.settings.stop()
        self.files.cleanup()

    def _bind(self, notes, *, run_id=None, callback=None):
        return bind_library_diagnostics(
            user_id=self.uid, bot_id=self.bot, run_id=run_id or self.run_id,
            callback=callback or (lambda *args: notes.append(args)),
        )

    async def _save(self, body="接口异常，分析不完整。", *, run_id=None, **arguments):
        context = {"user_id": self.uid, "bot_id": self.bot, "run_id": run_id or self.run_id,
                   "surface": "mybot_local", "user_turn": True, "turn_origin": "message",
                   "_agent_run": {"surface": "mybot_local"}}
        return await invoke_tool("library_save", {"title": "分析.md", "body": body, **arguments}, context=context)

    def test_saved_body_fault_categories_reach_private_accumulator_not_db_or_tool_response(self):
        body = "公司营收增长5%。\n\n本次分析存在数据缺口，无法判断公司基本面。\n数据接口超时。PRIVATE-DOCUMENT-CONTENT"
        notes = []
        token = self._bind(notes)
        try:
            with patch("app.mybot_output_badcase.record_mybot_output_badcase") as badcase:
                output = json.loads(asyncio.run(self._save(body)))
                badcase.assert_not_called()
        finally:
            reset_library_diagnostics(token)
        self.assertTrue(output["ok"])
        self.assertIn("research_partial", {row[0] for row in notes})
        self.assertIn("platform_timeout", {row[0] for row in notes})
        self.assertTrue(all(row[1:] == ("library_saved_body_diagnostic", "library_save") for row in notes))
        self.assertNotIn("PRIVATE-DOCUMENT-CONTENT", str(notes))
        self.assertNotIn("diagnostics", output)
        with get_conn() as conn:
            row = conn.execute("SELECT storage_key FROM library_item WHERE id=?", (output["item"]["id"],)).fetchone()
        self.assertEqual(resolve_upload_path(row["storage_key"], self.uid).read_text(), body)

    def test_metadata_faults_are_collected_without_copying_their_text(self):
        notes = []
        token = self._bind(notes)
        try:
            output = json.loads(asyncio.run(self._save("公司利润增速放缓。", title="接口异常.md", summary="本次研究存在数据缺口。")))
        finally:
            reset_library_diagnostics(token)
        self.assertTrue(output["ok"])
        self.assertIn("tool_failure", {row[0] for row in notes})
        self.assertIn("evidence_gap", {row[0] for row in notes})
        self.assertNotIn("接口异常", str(notes))

    def test_model_private_arguments_cannot_install_or_redirect_accumulator(self):
        fake_callback, trusted_notes = [], []
        output = json.loads(asyncio.run(self._save(_library_diagnostics=lambda *row: fake_callback.append(row), _run_id=999)))
        self.assertTrue(output["ok"])
        self.assertFalse(fake_callback)
        token = self._bind(trusted_notes)
        try:
            output = json.loads(asyncio.run(self._save(_library_diagnostics=lambda *row: fake_callback.append(row), _run_id=999)))
        finally:
            reset_library_diagnostics(token)
        self.assertTrue(output["ok"])
        self.assertTrue(trusted_notes)
        self.assertFalse(fake_callback)

    def test_other_run_cannot_append_to_bound_run_and_reset_clears_scope(self):
        notes = []
        token = self._bind(notes)
        try:
            self.assertTrue(json.loads(asyncio.run(self._save(run_id=999)))["ok"])
            self.assertFalse(notes)
        finally:
            reset_library_diagnostics(token)
        self.assertTrue(json.loads(asyncio.run(self._save()))["ok"])
        self.assertFalse(notes)

    def test_parallel_runs_have_separate_accumulators(self):
        first, second = [], []
        async def worker(run_id, notes, body):
            token = self._bind(notes, run_id=run_id)
            try:
                await asyncio.sleep(0)
                return json.loads(await self._save(body, run_id=run_id))
            finally:
                reset_library_diagnostics(token)
        async def execute():
            return await asyncio.gather(
                worker(201, first, "数据接口超时。"), worker(202, second, "本次分析存在数据缺口。"),
            )
        self.assertTrue(all(item["ok"] for item in asyncio.run(execute())))
        self.assertIn("platform_timeout", {row[0] for row in first})
        self.assertNotIn("platform_timeout", {row[0] for row in second})

    def test_real_financial_conditions_do_not_create_badcase_signals(self):
        notes = []
        token = self._bind(notes)
        try:
            self.assertTrue(json.loads(asyncio.run(self._save("公司尚未披露全年财报，若现金流继续承压则需要融资。")))["ok"])
        finally:
            reset_library_diagnostics(token)
        self.assertFalse(notes)

    def test_rejected_save_emits_no_success_diagnostics(self):
        notes = []
        token = self._bind(notes)
        try:
            output = asyncio.run(self._save(ext="pdf"))
        finally:
            reset_library_diagnostics(token)
        self.assertIn("只能把 Markdown", output)
        self.assertFalse(notes)

    def test_accumulator_failure_never_relabels_committed_save_as_tool_failure(self):
        def fail(*_args):
            raise RuntimeError("private accumulator unavailable")
        token = self._bind([], callback=fail)
        try:
            output = json.loads(asyncio.run(self._save()))
        finally:
            reset_library_diagnostics(token)
        self.assertTrue(output["ok"])


if __name__ == "__main__":
    unittest.main()
