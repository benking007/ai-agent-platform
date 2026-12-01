"""A quality stop keeps the two written files as a failure draft.

The files live in the worker directory before checkpoint. Session copies are
cleared only after that draft is stored. The next run loads that draft only
while this failed run is still the latest one. A later failure with no page
starts empty. restart is the only explicit empty workspace.
"""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from app import config, micro_research_store as store, micro_research_session as sessions
from app.db import get_conn
from app.micro_research_tools import MicroWorkspace
from tests.micro_p1_fixtures import HTML, MANIFEST

PROMPT = "显示600570行情"


def incident_report():
    cases = [
        {"id": "retry-group", "description": "失败场景要断言结果"},
        {"id": "slow-loading-state", "description": "初始加载要有断言"},
    ]
    gaps = [
        {"id": "retry-group", "reason": "缺少失败场景的结果断言"},
        {"id": "slow-loading-state", "reason": "缺少初始加载断言"},
    ]
    return {
        "status": "failed",
        "test": {"ok": True, "status": "passed"},
        "visual_qa": {"ok": True, "status": "passed"},
        "requirements": {"schema_version": 1, "original_request": PROMPT, "goal": "显示行情", "acceptance": cases},
        "acceptance_suite": {"schema_version": 1, "cases": cases},
        "business_acceptance": {"ok": False, "status": "unverified", "errors": [], "unverified": gaps},
    }


def session_files(run_id):
    with get_conn() as conn:
        row = conn.execute("SELECT files FROM micro_research_session WHERE run_id=?", (run_id,)).fetchone()
    return json.loads(row["files"])


class FailureDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = datetime(2026, 11, 17, 14, 46, tzinfo=timezone.utc)
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True),
                        patch.object(sessions, "utc_now", side_effect=lambda: self.now),
                        patch.object(store, "utc_now", side_effect=lambda: self.now),
                        patch("app.time_semantics.utc_now", side_effect=lambda: self.now)]
        for item in self.patches:
            item.start()
        with get_conn() as conn:
            conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY);INSERT INTO user VALUES(1);")

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def open_run(self, title="失败草稿"):
        app = store.create_app(1, title, PROMPT)
        run = store.create_run(1, app["id"])
        claim = store.claim_coding_session(1, app["id"], run["id"])
        workspace = MicroWorkspace(Path(claim["workspace"]), run_id=run["id"])
        return app, run, claim, workspace

    def fail(self, app, run, claim, report, code):
        return store.fail_run_with_billing(
            1, app["id"], run["id"], lambda: {"status": "refunded", "points": 0},
            error=code, self_test=report, worker=claim["worker"])

    def write_package(self, workspace, manifest=None):
        workspace._write("index.html", HTML)
        workspace._write("manifest.json", json.dumps(manifest if manifest is not None else MANIFEST, ensure_ascii=False))

    def test_uncheckpointed_package_survives_both_quality_stops_and_the_same_prompt_continues(self):
        app, run, claim, workspace = self.open_run()
        self.write_package(workspace)
        self.assertEqual(session_files(run["id"]), {})
        failed = self.fail(app, run, claim, incident_report(), "generation_no_progress")
        root = Path(failed["workspace"])
        self.assertEqual(failed["status"], "failed")
        self.assertTrue((root / "index.html").is_file())
        self.assertTrue((root / "manifest.json").is_file())
        self.assertIn("公开行情", (root / "index.html").read_text())
        self.assertNotIn(".index.html.draft-write", {path.name for path in root.iterdir()})
        continuation = failed["self_test"]["continuation"]
        self.assertEqual(continuation["kind"], "failure_baseline")
        self.assertIs(continuation["passed"], False)
        self.assertTrue(failed["self_test"]["test"]["ok"])
        self.assertTrue(failed["self_test"]["visual_qa"]["ok"])
        self.assertEqual([(gap["id"], gap["reason"], gap["description"]) for gap in continuation["gaps"]], [
            ("retry-group", "缺少失败场景的结果断言", "失败场景要断言结果"),
            ("slow-loading-state", "缺少初始加载断言", "初始加载要有断言"),
        ])
        self.assertEqual(session_files(run["id"]), {})
        with self.assertRaises(HTTPException):
            store.save_run(1, app["id"], run["id"])
        with self.assertRaises(HTTPException):
            store.publish_version(1, app["id"], 1)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM micro_research_candidate WHERE app_id=?",
                                          (app["id"],)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM micro_research_version WHERE app_id=?",
                                          (app["id"],)).fetchone()[0], 0)

        nxt = store.create_run(1, app["id"])
        self.assertEqual(nxt["progress"][0]["message"], "准备继续修改")
        self.assertEqual(nxt["progress"][0]["mode"], "continue")
        self.assertIs(nxt["progress"][0]["failure_baseline"], True)
        self.assertEqual(nxt["progress"][0]["gaps"][0]["id"], "retry-group")
        self.assertIn("公开行情", (Path(nxt["workspace"]) / "index.html").read_text())
        self.assertNotEqual(list(Path(nxt["workspace"]).iterdir()), [])
        store.finish_run(1, app["id"], nxt["id"], "failed", error="generation_stopped")

        # That stop kept no page. A new sentence must not revive the earlier draft.
        edited = store.create_run(1, app["id"], "另一句需求")
        self.assertEqual(edited["progress"][0]["message"], "准备生成")
        self.assertNotIn("mode", edited["progress"][0])
        self.assertEqual(list(Path(edited["workspace"]).iterdir()), [])
        self.assertEqual(store.get_app(1, app["id"])["prompt"], "另一句需求")
        store.finish_run(1, app["id"], edited["id"], "failed", error="generation_stopped")

        fresh = store.create_run(1, app["id"], PROMPT, restart=True)
        self.assertEqual(fresh["progress"][0]["message"], "准备生成")
        self.assertNotIn("mode", fresh["progress"][0])
        self.assertEqual(list(Path(fresh["workspace"]).iterdir()), [])
        store.finish_run(1, app["id"], fresh["id"], "failed", error="generation_stopped")

        again, again_run, again_claim, again_workspace = self.open_run("自测失败")
        self.write_package(again_workspace)
        self.assertEqual(session_files(again_run["id"]), {})
        stopped = self.fail(again, again_run, again_claim, incident_report(), "self_test_failed")
        self.assertEqual(stopped["self_test"]["continuation"]["kind"], "failure_baseline")
        self.assertIn("公开行情", (Path(stopped["workspace"]) / "index.html").read_text())
        self.assertEqual(session_files(again_run["id"]), {})
        with self.assertRaises(HTTPException):
            store.save_run(1, again["id"], again_run["id"])
        with self.assertRaises(HTTPException):
            store.publish_version(1, again["id"], 1)

    def test_same_prompt_starts_empty_when_only_an_older_failure_kept_a_page(self):
        app, run, claim, workspace = self.open_run("更早草稿")
        self.write_package(workspace)
        older = self.fail(app, run, claim, incident_report(), "generation_no_progress")
        self.assertEqual(older["self_test"]["continuation"]["kind"], "failure_baseline")
        with self.assertRaises(HTTPException):
            store.save_run(1, app["id"], older["id"])
        with self.assertRaises(HTTPException):
            store.publish_version(1, app["id"], 1)

        # restart clears only this run. It then fails with no editable page.
        cleared = store.create_run(1, app["id"], PROMPT, restart=True)
        self.assertEqual(cleared["progress"][0]["message"], "准备生成")
        self.assertEqual(list(Path(cleared["workspace"]).iterdir()), [])
        cleared_claim = store.claim_coding_session(1, app["id"], cleared["id"])
        latest = self.fail(app, cleared, cleared_claim, incident_report(), "generation_no_progress")
        self.assertNotIn("continuation", latest["self_test"])

        again = store.create_run(1, app["id"], PROMPT)
        self.assertEqual(again["progress"][0]["message"], "准备生成")
        self.assertNotIn("mode", again["progress"][0])
        self.assertNotIn("failure_baseline", again["progress"][0])
        self.assertEqual(list(Path(again["workspace"]).iterdir()), [])
        self.assertEqual(store.get_app(1, app["id"])["prompt"], PROMPT)

    def test_partial_or_invalid_package_does_not_invent_a_draft(self):
        app, run, claim, workspace = self.open_run("半份文件")
        workspace._write("index.html", HTML)
        failed = self.fail(app, run, claim, incident_report(), "generation_no_progress")
        root = Path(failed["workspace"])
        self.assertNotIn("continuation", failed["self_test"])
        self.assertFalse((root / "index.html").exists())
        self.assertFalse((root / "manifest.json").exists())
        self.assertTrue((Path(claim["workspace"]) / "index.html").is_file())
        self.assertFalse((Path(claim["workspace"]) / "manifest.json").exists())
        self.assertEqual(session_files(run["id"]), {})

        broken_app, broken_run, broken_claim, broken_workspace = self.open_run("坏包")
        self.write_package(broken_workspace, {"schema_version": 1})
        broken = self.fail(broken_app, broken_run, broken_claim, incident_report(), "self_test_failed")
        self.assertNotIn("continuation", broken["self_test"])
        self.assertFalse((Path(broken["workspace"]) / "index.html").exists())
        self.assertFalse((Path(broken["workspace"]) / "manifest.json").exists())

        empty_app, empty_run, empty_claim, _empty_workspace = self.open_run("空目录")
        empty = self.fail(empty_app, empty_run, empty_claim, incident_report(), "generation_no_progress")
        self.assertNotIn("continuation", empty["self_test"])
        self.assertEqual(list(Path(empty["workspace"]).iterdir()), [Path(empty["workspace"]) / ".workers"] if (Path(empty["workspace"]) / ".workers").exists() else [])
        self.assertFalse((Path(empty["workspace"]) / "index.html").exists())

    def test_draft_write_failure_keeps_the_session_copy_and_the_failed_run(self):
        app, run, claim, workspace = self.open_run("写入失败")
        self.write_package(workspace)
        store.checkpoint_coding_session(
            1, app["id"], run["id"], claim["worker"],
            state={"schema_version": 1, "messages": [{"role": "user", "content": PROMPT}], "workspace_state": {}},
            workspace=workspace)
        self.assertIn("index.html", session_files(run["id"]))
        with patch("app.micro_research_recovery.with_continuation", side_effect=ValueError("draft_unreadable")):
            failed = self.fail(app, run, claim, incident_report(), "generation_no_progress")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error"], "generation_no_progress")
        self.assertNotIn("continuation", failed["self_test"])
        self.assertIn("公开行情", session_files(run["id"])["index.html"])

        kept_app, kept_run, kept_claim, kept_workspace = self.open_run("落盘失败")
        self.write_package(kept_workspace)
        store.checkpoint_coding_session(
            1, kept_app["id"], kept_run["id"], kept_claim["worker"],
            state={"schema_version": 1, "messages": [{"role": "user", "content": PROMPT}], "workspace_state": {}},
            workspace=kept_workspace)
        with patch("app.micro_research_store._materialize_failure_package", side_effect=OSError("disk_full")):
            kept = self.fail(kept_app, kept_run, kept_claim, incident_report(), "self_test_failed")
        self.assertEqual(kept["status"], "failed")
        self.assertEqual(kept["self_test"]["continuation"]["kind"], "failure_baseline")
        self.assertIn("index.html", session_files(kept_run["id"]))
        self.assertFalse((Path(kept["workspace"]) / "index.html").exists())
