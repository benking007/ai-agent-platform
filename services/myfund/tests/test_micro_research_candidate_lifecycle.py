"""Private candidate/draft/publication boundaries with isolated SQLite storage."""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app import config, micro_research as api, micro_research_store as store
from app.auth import get_current_user
from app.db import get_conn
from app.micro_research_tools import MicroWorkspace
from tests.micro_p1_fixtures import green_report


class CandidateLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True)]
        for item in self.patches:
            item.start()
        with get_conn() as conn:
            conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY);INSERT INTO user VALUES(1);INSERT INTO user VALUES(2);")
        self.app = store.create_app(1, "观察", "显示600570行情")
        self.path = f"/api/mybot/micro-apps/{self.app['id']}"
        app = FastAPI()
        app.include_router(api.router)

        def owner(x_user: int | None = Header(default=None)):
            if x_user is None:
                raise HTTPException(401)
            return {"id": x_user}
        app.dependency_overrides[get_current_user] = owner
        self.client = TestClient(app)
        self.headers = {"X-User": "1"}

    def tearDown(self):
        self.client.close()
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def candidate(self, title="one", *, permissions=("quote",), run=None):
        run = run or store.create_run(1, self.app["id"])
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        workspace = MicroWorkspace(Path(run["workspace"]), run_id=run["id"])
        manifest = {"schema_version": 1, "title": title, "summary": title, "entry": "index.html",
                    "layout": "adaptive", "permissions": list(permissions)}
        # Follow-up workspaces are already populated from the selected source.
        for name, content in {"manifest.json": json.dumps(manifest),
                              "index.html": f"<!doctype html><html><head><title>{title}</title></head><body><main><h1>{title}</h1></main></body></html>"}.items():
            Path(run["workspace"], name).write_text(content)
        package = workspace.read_package()
        report = green_report(package["fingerprint"])
        store.complete_run_with_billing(1, self.app["id"], run["id"], lambda: {"status": "charged", "points": 5},
                                        self_test=report, package=package, usage={"input_tokens": 100})
        return run, package, report

    def test_candidate_survives_workspace_loss_and_save_is_private(self):
        run, package, _report = self.candidate()
        shutil.rmtree(run["workspace"])
        preview = self.client.get(f"{self.path}/runs/{run['id']}/runtime", headers=self.headers)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["html"], package["html"])
        self.assertEqual(preview.json()["source"], "candidate")
        self.assertNotIn("workspace", preview.text)
        self.assertEqual(self.client.get(f"{self.path}/runs/{run['id']}/runtime", headers={"X-User": "2"}).status_code, 404)
        self.assertEqual(self.client.post(self.path + "/share", headers=self.headers).status_code, 409)
        saved = self.client.post(self.path + "/save", headers=self.headers, json={"run_id": run["id"]}).json()
        self.assertEqual((saved["latest_version"], saved["published_version"], saved["latest_run"]["status"]), (1, 0, "saved"))
        self.assertEqual(self.client.get(self.path + "/runtime", headers=self.headers).json()["html"], package["html"])
        self.assertEqual(self.client.post(self.path + "/share", headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post(self.path + "/publish", headers=self.headers, json={"version": 1}).status_code, 200)
        self.assertEqual(self.client.post(self.path + "/share", headers=self.headers).status_code, 200)

    def test_public_pointer_and_permissions_only_move_on_explicit_publish_or_rollback(self):
        one, package_one, _ = self.candidate("one", permissions=("quote",))
        store.save_run(1, self.app["id"], one["id"])
        store.publish_version(1, self.app["id"], 1)
        token = store.create_share(1, self.app["id"])["token"]
        public = "/api/public/micro-apps/" + token
        two, package_two, _ = self.candidate("two", permissions=("basic_analysis",))
        self.assertEqual(self.client.get(public).json()["html"], package_one["html"])
        store.save_run(1, self.app["id"], two["id"])
        self.assertEqual(self.client.get(public).json()["version"], 1)
        self.assertEqual(self.client.get(self.path + "/versions/2/runtime", headers=self.headers).json()["html"], package_two["html"])
        body = {"method": "quote", "params": {"symbol": "600570"}}
        with patch.object(api, "query_public_data", new=AsyncMock(return_value={"quote": {"price": 1}})):
            self.assertEqual(self.client.post(public + "/data", json=body).status_code, 200)
            self.assertEqual(self.client.post(self.path + "/data", headers=self.headers, json=body).status_code, 403)
            self.assertEqual(self.client.post(self.path + "/versions/1/data", headers=self.headers, json=body).status_code, 200)
            self.assertEqual(self.client.post(self.path + "/publish", headers=self.headers, json={"version": 2}).status_code, 200)
            self.assertEqual(self.client.post(public + "/data", json=body).status_code, 403)
            self.assertEqual(self.client.post(self.path + "/rollback", headers=self.headers, json={"version": 1}).status_code, 200)
            self.assertEqual(self.client.post(public + "/data", json=body).status_code, 200)
        self.assertEqual(store.get_app(1, self.app["id"])["latest_version"], 2)
        three, _, _ = self.candidate("three")
        self.assertEqual(store.save_run(1, self.app["id"], three["id"])["latest_version"], 3)
        self.assertEqual(self.client.get(public).json()["version"], 1)
        history = store.list_version_history(1, self.app["id"])["items"]
        self.assertEqual([row["version"] for row in history if row["is_published"]], [1])

    def test_candidate_continue_inherits_requirements_and_discard_releases_it(self):
        base, package, report = self.candidate()
        continuation = store.create_run(1, self.app["id"], instruction="修改标题", base_run_id=base["id"])
        metadata = continuation["progress"][0]
        self.assertEqual(metadata["base_run_id"], base["id"])
        self.assertEqual(metadata["requirements"], report["requirements"])
        self.assertEqual(metadata["base_acceptance"], report["acceptance_suite"])
        self.assertEqual(Path(continuation["workspace"], "index.html").read_text(), package["html"])
        self.assertEqual(store.get_candidate_runtime(1, self.app["id"], base["id"])["html"], package["html"])
        store.finish_run(1, self.app["id"], continuation["id"], "failed")
        discarded = self.client.post(f"{self.path}/runs/{base['id']}/discard", headers=self.headers)
        self.assertEqual(discarded.json()["run"]["status"], "discarded")
        self.assertEqual(discarded.json()["run"]["billing"]["points"], 5)
        self.assertEqual(self.client.get(f"{self.path}/runs/{base['id']}/runtime", headers=self.headers).status_code, 409)
        with self.assertRaises(HTTPException):
            store.create_run(1, self.app["id"], instruction="继续修改", base_run_id=base["id"])
        self.assertEqual(store.create_run(1, self.app["id"])["status"], "queued")

    def test_new_run_cannot_bypass_business_gate_or_publish_regressed_acceptance(self):
        run = store.create_run(1, self.app["id"])
        store.claim_run(1, self.app["id"], run["id"])
        charge = Mock()
        package = {"html": "<main>one</main>", "manifest": {}, "fingerprint": "fingerprint"}
        with self.assertRaises(ValueError):
            store.complete_run_with_billing(1, self.app["id"], run["id"], charge, self_test={}, package=package)
        charge.assert_not_called()
        store.finish_run(1, self.app["id"], run["id"], "failed")
        base, _package, report = self.candidate()
        store.save_run(1, self.app["id"], base["id"])
        corrupted = copy.deepcopy(report)
        corrupted["business_acceptance"]["ok"] = False
        with get_conn() as conn:
            conn.execute("UPDATE micro_research_run SET self_test=? WHERE id=?", (json.dumps(corrupted), base["id"]))
        self.assertEqual(self.client.post(self.path + "/publish", headers=self.headers, json={"version": 1}).status_code, 409)
        self.assertEqual(store.get_app(1, self.app["id"])["published_version"], 0)

    def test_stop_api_fences_worker_writes_and_does_not_refund_completed_candidate(self):
        run = store.create_run(1, self.app["id"])
        store.claim_run(1, self.app["id"], run["id"])
        self.assertTrue(store.run_is_active(1, self.app["id"], run["id"]))
        self.assertFalse(store.run_is_active(2, self.app["id"], run["id"]))
        with patch("app.micro_research_billing.refund_generation", return_value={"status": "refunded", "points": 0}) as refund:
            foreign = self.client.post(f"{self.path}/runs/{run['id']}/stop", headers={"X-User": "2"})
            self.assertEqual(foreign.status_code, 404)
            refund.assert_not_called()
            stopped = self.client.post(f"{self.path}/runs/{run['id']}/stop", headers=self.headers)
            self.assertEqual(stopped.json()["run"]["status"], "stopped")
            refund.assert_called_once_with(1, run["id"])
        with self.assertRaises(HTTPException):
            store.update_run(1, self.app["id"], run["id"], usage={"input_tokens": 999})
        self.assertFalse(store.run_is_active(1, self.app["id"], run["id"]))
        no_refund = Mock()
        result = store.fail_run_with_billing(1, self.app["id"], run["id"], no_refund, error="generation_failed", usage={"input_tokens": 999})
        self.assertEqual((result["status"], result["error"], result["usage"]), ("stopped", "generation_stopped", {}))
        no_refund.assert_not_called()
        passed, _, _ = self.candidate()
        result = store.stop_run(1, self.app["id"], passed["id"], no_refund)
        self.assertEqual((result["status"], result["billing"]["points"]), ("passed", 5))
        no_refund.assert_not_called()

    def test_stop_persists_refund_pending_when_ledger_unavailable(self):
        run = store.create_run(1, self.app["id"])
        with patch("app.micro_research_billing.refund_generation", side_effect=RuntimeError("ledger down")):
            response = self.client.post(f"{self.path}/runs/{run['id']}/stop", headers=self.headers)
        self.assertEqual(response.json()["run"]["status"], "stopped")
        self.assertEqual(store.expired_run_contexts()[0]["status"], "stopped")
        repaired = store.fail_run_with_billing(1, self.app["id"], run["id"], lambda: {"status": "refunded"},
                                               error="generation_interrupted", only_if_expired=True)
        self.assertEqual((repaired["status"], repaired["billing"]["status"]), ("stopped", "refunded"))
        self.assertEqual(store.expired_run_contexts(), [])

    def test_old_app_migration_preserves_previous_public_version_once(self):
        with get_conn() as conn:
            conn.execute("DROP TABLE micro_research_app")
            conn.execute("CREATE TABLE micro_research_app(id TEXT PRIMARY KEY,latest_version INTEGER)")
            conn.execute("INSERT INTO micro_research_app VALUES('old',3)")
        store._ensure()
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT published_version FROM micro_research_app").fetchone()[0], 3)
            conn.execute("UPDATE micro_research_app SET latest_version=4")
        store._ensure()
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT published_version FROM micro_research_app").fetchone()[0], 3)

    def test_migration_retries_backfill_after_committed_alter_without_publishing_new_drafts(self):
        with get_conn() as conn:
            conn.execute("DROP TABLE micro_research_app")
            conn.execute("CREATE TABLE micro_research_app(id TEXT PRIMARY KEY,latest_version INTEGER)")
            conn.execute("INSERT INTO micro_research_app VALUES('old',3)")
        with get_conn() as conn:
            class InterruptedMigration:
                def execute(self, sql, params=()):
                    if sql.startswith("UPDATE micro_research_app SET published_version=latest_version"):
                        raise RuntimeError("crash after committed DDL")
                    return conn.execute(sql, params)
            with self.assertRaises(RuntimeError):
                store.ensure_micro_research_schema(InterruptedMigration())
            self.assertEqual(conn.execute("SELECT published_version FROM micro_research_app").fetchone()[0], -1)
            conn.execute("INSERT INTO micro_research_app(id,latest_version,published_version) VALUES('new-draft',9,0)")
        store._ensure()
        with get_conn() as conn:
            values = {row["id"]: row["published_version"] for row in conn.execute("SELECT * FROM micro_research_app")}
        self.assertEqual(values, {"old": 3, "new-draft": 0})

    def test_candidates_share_storage_budget_and_failed_followup_keeps_previous_candidate(self):
        base, package, report = self.candidate()
        with get_conn() as conn:
            current = store._release_bytes_used(conn, self.app["id"])
        self.assertGreater(current, len(package["html"].encode()))
        pending = store.create_run(1, self.app["id"])
        store.claim_run(1, self.app["id"], pending["id"])
        charge = Mock()
        with patch.object(store, "MAX_APP_RELEASE_BYTES", current + 1):
            with self.assertRaises(store.ReleaseStorageFull):
                store.complete_run_with_billing(1, self.app["id"], pending["id"], charge, self_test=report, package=package)
        charge.assert_not_called()
        store.finish_run(1, self.app["id"], pending["id"], "failed")
        self.assertEqual(store.get_app(1, self.app["id"])["candidate_run"]["id"], base["id"])
        # Saving moves the same candidate bytes, rather than counting them twice.
        with patch.object(store, "MAX_APP_RELEASE_BYTES", current + 256):
            self.assertEqual(store.save_run(1, self.app["id"], base["id"])["latest_version"], 1)
