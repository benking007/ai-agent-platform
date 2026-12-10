"""Micro research ownership, publish gates, immutable sharing and data boundaries."""
from __future__ import annotations

import concurrent.futures
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app import config, micro_research, micro_research_data as data, micro_research_store as store
from app.auth import get_current_user
from app.db import get_conn
from app.time_semantics import utc_now
from tests.micro_p1_fixtures import green_report


class MicroResearchApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.tmp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.tmp.name) / "work", create=True)]
        for item in self.patches:
            item.start()
        with get_conn() as conn:
            conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY); INSERT INTO user VALUES(1); INSERT INTO user VALUES(2); CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER); INSERT INTO mybot VALUES(10,1); INSERT INTO mybot VALUES(20,2);")
        app = FastAPI()
        app.include_router(micro_research.router)

        def user(x_user: int | None = Header(default=None)):
            if x_user is None:
                raise HTTPException(401)
            return {"id": x_user}
        app.dependency_overrides[get_current_user] = user
        self.client = TestClient(app)
        self.headers = {"X-User": "1"}
        self.app = store.create_app(1, "价格观察", "显示600570的行情", 10)
        self.path = f"/api/mybot/micro-apps/{self.app['id']}"

    def tearDown(self):
        self.client.close()
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def _green(self, text="<main>one</main>", *, permissions=("quote",)):
        run = store.create_run(1, self.app["id"])
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        report = green_report("abc")
        store.finish_run(1, self.app["id"], run["id"], "passed", self_test=report, artifact_hash="abc")
        package = {"html": text, "fingerprint": "abc", "manifest": {"schema_version": 1, "title": "价格观察", "summary": "市场观察",
                   "entry": "index.html", "layout": "adaptive", "permissions": list(permissions),
                   "owner_user_id": 1, "prompt": "private", "billing_run_id": run["id"]}}
        fake = unittest.mock.MagicMock(spec=["assert_green", "fingerprint", "read_package"])
        fake.assert_green.return_value = report
        fake.fingerprint.return_value = "abc"
        fake.read_package.return_value = package
        with patch("app.micro_research_tools.MicroWorkspace", return_value=fake):
            result = store.save_run(1, self.app["id"], run["id"])
        result = store.publish_version(1, self.app["id"], result["latest_version"])
        return result, run

    def test_generation_model_reports_byok_for_the_bot(self):
        from types import SimpleNamespace
        path = "/api/mybot/micro-apps/generation-model"
        with patch("app.mybot_models.resolve_mybot_model", return_value=SimpleNamespace(key="mybot_flash", backend="x")) as resolve:
            self.assertEqual(self.client.get(path, headers=self.headers).json(), {"byok": False, "model": ""})
        resolve.assert_called_once_with(None, user_id=1, bot_id=None)
        byok = SimpleNamespace(key="byok:1:7:sig", backend="deepseek-chat")
        with patch("app.mybot_models.resolve_mybot_model", return_value=byok) as resolve:
            body = self.client.get(path + "?bot_id=10", headers=self.headers).json()
        self.assertEqual(body, {"byok": True, "model": "deepseek-chat"})
        resolve.assert_called_once_with(None, user_id=1, bot_id=10)
        self.assertEqual(self.client.get(path).status_code, 401)

    def test_owner_only_and_no_workspace_leak(self):
        run = store.create_run(1, self.app["id"])
        result = self.client.get(self.path, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertNotIn("workspace", result.text)
        self.assertNotIn("artifact_hash", result.text)
        self.assertEqual(self.client.get(self.path).status_code, 401)
        self.assertEqual(self.client.get(self.path, headers={"X-User": "2"}).status_code, 404)
        self.assertEqual(self.client.get(f"{self.path}/runs/{run['id']}", headers={"X-User": "2"}).status_code, 404)

    def test_api_rejects_client_paths_tests_and_foreign_bot(self):
        path = "/api/mybot/micro-apps"
        self.assertEqual(self.client.post(path, headers=self.headers, json={"title": "x", "prompt": "x", "bot_id": 20}).status_code, 404)
        self.assertEqual(self.client.post(path, headers=self.headers, json={"title": "x", "prompt": "x", "workspace": "/tmp"}).status_code, 422)
        self.assertEqual(self.client.post(self.path + "/save", headers=self.headers,
                                         json={"run_id": "a" * 32, "self_test": {"status": "passed"}}).status_code, 422)

    def test_draft_cannot_run_share_or_publish(self):
        run = store.create_run(1, self.app["id"])
        self.assertEqual(self.client.get(self.path + "/runtime", headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post(self.path + "/share", headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post(self.path + "/save", headers=self.headers, json={"run_id": run["id"]}).status_code, 409)

    def test_publish_uses_server_gates_and_current_package_hash(self):
        run = store.create_run(1, self.app["id"])
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        store.finish_run(1, self.app["id"], run["id"], "passed", artifact_hash="old")
        fake = unittest.mock.MagicMock(spec=["assert_green", "fingerprint", "read_package"])
        fake.assert_green.return_value = {"fingerprint": "changed"}
        with patch("app.micro_research_tools.MicroWorkspace", return_value=fake):
            response = self.client.post(self.path + "/save", headers=self.headers, json={"run_id": run["id"]})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(store.get_app(1, self.app["id"])["latest_version"], 0)

    def test_real_workspace_requires_both_persisted_gates_and_exact_bytes(self):
        from app.micro_research_tools import MicroWorkspace
        run = store.create_run(1, self.app["id"])
        path = Path(run["workspace"])
        (path / "manifest.json").write_text(json.dumps({"schema_version": 1, "title": "价格", "summary": "行情", "entry": "index.html", "permissions": ["quote"], "layout": "adaptive"}))
        (path / "index.html").write_text("<!doctype html><html><head><title>观察</title></head><body><main>行情观察</main></body></html>")
        fingerprint = MicroWorkspace(path).fingerprint()
        report = {"status": "passed", "fingerprint": fingerprint, "test": {"ok": True, "fingerprint": fingerprint}}
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        store.finish_run(1, self.app["id"], run["id"], "passed", self_test=report, artifact_hash=fingerprint)
        with self.assertRaises(HTTPException):
            store.save_run(1, self.app["id"], run["id"])
        report["visual_qa"] = {"ok": True, "fingerprint": fingerprint}
        store.update_run(1, self.app["id"], run["id"], self_test=report)
        (path / "index.html").write_text("<!doctype html><html><head><title>观察</title></head><body>篡改</body></html>")
        with self.assertRaises(HTTPException):
            store.save_run(1, self.app["id"], run["id"])

    def test_share_tracks_latest_saved_green_without_private_metadata(self):
        first, _ = self._green("<main>one</main>")
        self.assertEqual(first["latest_version"], 1)
        share = store.create_share(1, self.app["id"])
        public_path = "/api/public/micro-apps/" + share["token"]
        public = self.client.get(public_path)
        self.assertEqual(public.status_code, 200)
        self.assertEqual(public.json()["html"], "<main>one</main>")
        self.assertIn("no-store", public.headers["cache-control"])
        for secret in ("owner_user_id", "prompt", "billing_run_id", "workspace", "usage", "limits"):
            self.assertNotIn(secret, public.text)
        second, _ = self._green("<main>two</main>")
        self.assertEqual(second["latest_version"], 2)
        self.assertEqual(self.client.get(public_path).json()["html"], "<main>two</main>")
        pending = store.create_run(1, self.app["id"])
        store.finish_run(1, self.app["id"], pending["id"], "failed", error="测试未通过")
        self.assertEqual(self.client.get(public_path).json()["html"], "<main>two</main>")

    def test_revoke_and_delete_disable_old_token(self):
        self._green()
        old = store.create_share(1, self.app["id"])["token"]
        store.revoke_share(1, self.app["id"])
        self.assertEqual(self.client.get("/api/public/micro-apps/" + old).status_code, 404)
        new = store.create_share(1, self.app["id"])["token"]
        self.assertNotEqual(old, new)
        store.delete_app(1, self.app["id"])
        self.assertEqual(self.client.get("/api/public/micro-apps/" + new).status_code, 404)
        self.assertEqual(store.list_apps(1), [])

    def test_concurrent_generation_has_single_active_run(self):
        def attempt(_):
            try:
                return store.create_run(1, self.app["id"])["id"]
            except HTTPException as exc:
                return exc.status_code
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(sum(isinstance(x, str) for x in results), 1)
        self.assertIn(409, results)
        self.assertEqual(self.client.delete(self.path, headers=self.headers).status_code, 409)

    def test_claim_once_and_expired_runs_are_recoverable(self):
        run = store.create_run(1, self.app["id"])
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        self.assertFalse(store.claim_run(1, self.app["id"], run["id"]))
        self.assertEqual(store.expired_run_contexts(), [])
        self.assertEqual(store.expired_run_contexts(utc_now() + timedelta(minutes=12)), [])
        self.assertEqual(store.expired_run_contexts(utc_now() + timedelta(seconds=run["limits"]["max_seconds"] + 121)),
                         [{"user_id": 1, "app_id": self.app["id"], "run_id": run["id"], "status": "running"}])
        store.finish_run(1, self.app["id"], run["id"], "failed", billing={"status": "refund_pending"})
        self.assertEqual(store.expired_run_contexts()[0]["status"], "failed")

    def test_billing_and_green_state_commit_or_rollback_together(self):
        run = store.create_run(1, self.app["id"])
        store.claim_run(1, self.app["id"], run["id"])
        package = {"html": "<main>one</main>", "manifest": {}, "fingerprint": "abc"}
        with get_conn() as conn:
            conn.execute("CREATE TABLE balance(amount INTEGER)")
            conn.execute("INSERT INTO balance VALUES(100)")

        def charge_then_fail():
            with get_conn() as conn:
                conn.execute("UPDATE balance SET amount=90")
            raise ValueError("fail after debit")
        with self.assertRaises(ValueError):
            store.complete_run_with_billing(1, self.app["id"], run["id"], charge_then_fail,
                                            self_test=green_report("abc"), package=package)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT amount FROM balance").fetchone()[0], 100)
        self.assertEqual(store.get_run(1, self.app["id"], run["id"])["status"], "running")

        def charge():
            with get_conn() as conn:
                conn.execute("UPDATE balance SET amount=90")
            return {"status": "charged", "points": 10}
        result = store.complete_run_with_billing(1, self.app["id"], run["id"], charge,
                                                self_test=green_report("abc"), package=package, usage={"input_tokens": 100})
        self.assertEqual(result["status"], "passed")
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT amount FROM balance").fetchone()[0], 90)
        with self.assertRaises(HTTPException):
            store.complete_run_with_billing(1, self.app["id"], run["id"], charge,
                                            self_test=green_report("abc"), package=package)

    def test_bridge_permission_and_public_private_schema_identical(self):
        self._green()
        share = store.create_share(1, self.app["id"])
        public = "/api/public/micro-apps/" + share["token"] + "/data"
        with patch.object(micro_research, "query_public_data", new=AsyncMock(return_value={"quote": {"price": 12.3}})) as query:
            body = {"method": "quote", "params": {"symbol": "600570", "market": "CN"}}
            owner = self.client.post(self.path + "/data", headers=self.headers, json=body)
            guest = self.client.post(public, json=body)
            self.assertEqual(owner.status_code, 200)
            self.assertEqual(owner.json(), guest.json())
            self.assertEqual(self.client.post(public, json={"method": "basicAnalysis", "params": {"symbol": "600570"}}).status_code, 403)
            self.assertEqual(self.client.post(public, json={"method": "holdings", "params": {}}).status_code, 422)
            self.assertEqual(query.await_count, 2)

    def test_invalid_and_locally_limited_share_opens_do_not_charge_shared_quota(self):
        self._green()
        first = store.create_share(1, self.app["id"])["token"]
        other = store.create_app(1, "其他应用", "独立分享")
        with patch.object(self, "app", other):
            self._green()
        second = store.create_share(1, other["id"])["token"]
        prefix = "/api/public/micro-apps/"
        with patch.multiple(store, PUBLIC_APP_RATE_LIMIT=2, PUBLIC_TOTAL_RATE_LIMIT=3, time=lambda: 1_800_000_000):
            with patch.object(store, "transaction_scope", side_effect=AssertionError("invalid tokens must not lock a writer")):
                for _ in range(4):
                    self.assertEqual(self.client.get(prefix + "not-a-token").status_code, 404)
                    self.assertEqual(self.client.get(prefix + "A" * 43).status_code, 404)
            self.assertEqual(self.client.get(prefix + first).status_code, 200)
            self.assertEqual(self.client.get(prefix + first).status_code, 200)
            self.assertEqual(self.client.get(prefix + first).status_code, 429)
            store.revoke_share(1, self.app["id"])
            rotated = store.create_share(1, self.app["id"])["token"]
            self.assertNotEqual(rotated, first)
            self.assertEqual(self.client.get(prefix + rotated).status_code, 429)
            self.assertEqual(self.client.get(prefix + second).status_code, 200)
            self.assertEqual(self.client.get(prefix + second).status_code, 429)
        # Global rejection cannot increment the accepted share's own count.
        # Deleting the application also releases its stable share bucket.
        store.delete_app(1, self.app["id"])
        with get_conn() as conn:
            rows = conn.execute("SELECT request_count FROM micro_research_rate ORDER BY request_count").fetchall()
        self.assertEqual([row[0] for row in rows], [1, 3])

    def test_data_checks_manifest_and_local_limit_before_shared_quota(self):
        self._green(permissions=("quote", "web_read", "mcp_read"))
        first = store.create_share(1, self.app["id"])["token"]
        other = store.create_app(1, "其他应用", "独立分享")
        with patch.object(self, "app", other):
            self._green()
        second = store.create_share(1, other["id"])["token"]
        good = {"method": "quote", "params": {"symbol": "600570"}}
        web = {"method": "web_read", "params": {"url": "https://example.com/"}}
        mcp = {"method": "mcp_read", "params": {"server": "approved", "tool": "read"}}
        disallowed = {"method": "mcp_read", "params": {"server": "approved", "tool": "write"}}
        servers = {"approved": {"url": "https://example.com/mcp", "public_data": True, "read_only_tools": ["read"]}}

        def request(token, body):
            return self.client.post(f"/api/public/micro-apps/{token}/data", json=body)

        with patch.multiple(store, PUBLIC_APP_RATE_LIMIT=2, PUBLIC_TOTAL_RATE_LIMIT=3, time=lambda: 1_800_000_000), \
                patch.dict("os.environ", {"MYBOT_MICRO_MCP_SERVERS": json.dumps(servers)}), \
                patch.object(store, "_runtime", side_effect=AssertionError("data admission must not load HTML")), \
                patch.object(micro_research, "query_public_data", new=AsyncMock(return_value={})) as query:
            for _ in range(4):
                self.assertEqual(request("A" * 43, disallowed).status_code, 404)
                self.assertEqual(request(first, {"method": "holdings"}).status_code, 422)
                self.assertEqual(request(first, {"method": "basicAnalysis", "params": good["params"]}).status_code, 403)
                self.assertEqual(request(first, {"method": "quote", "params": {"symbol": ""}}).status_code, 422)
                self.assertEqual(request(first, {"method": "web_read", "params": {"url": "http://127.0.0.1/"}}).status_code, 422)
                rejected = request(first, disallowed)
                self.assertEqual(rejected.status_code, 422)
                self.assertEqual(rejected.json()["detail"]["code"], "mcp_tool_not_approved")
                self.assertEqual(request(second, disallowed).status_code, 403)
            self.assertEqual(request(first, web).status_code, 200)
            self.assertEqual(request(first, mcp).status_code, 200)
            for _ in range(4):
                self.assertEqual(request(first, good).status_code, 429)
            self.assertEqual(request(second, good).status_code, 200)
            self.assertEqual(request(second, good).status_code, 429)
        self.assertEqual(query.await_count, 3)

    def _publish_real(self, *, instruction=None, prompt=None, marker="KEEP-MARKER", title="价格观察", edit_summary=None):
        from app.micro_research_tools import MicroWorkspace
        run = store.create_run(1, self.app["id"], prompt, instruction=instruction)
        path = Path(run["workspace"])
        manifest = {"schema_version": 1, "title": title, "summary": "市场观察", "entry": "index.html",
                    "layout": "adaptive", "permissions": ["quote"]}
        html = f"<!doctype html><html><head><title>价格观察</title></head><body><main><h1>{marker}</h1></main></body></html>"
        (path / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
        (path / "index.html").write_text(html)
        fingerprint = MicroWorkspace(path).fingerprint()
        report = green_report(fingerprint)
        self.assertTrue(store.claim_run(1, self.app["id"], run["id"]))
        if edit_summary is not None:
            store.update_run(1, self.app["id"], run["id"],
                             progress=[*run["progress"], {"stage": "edit_summary", **edit_summary}])
        store.finish_run(1, self.app["id"], run["id"], "passed", self_test=report, artifact_hash=fingerprint)
        saved = store.save_run(1, self.app["id"], run["id"])
        return store.publish_version(1, self.app["id"], saved["latest_version"])

    def test_saved_history_keeps_full_instructions_and_pages_only_saved_versions(self):
        history = self.path + "/history"
        self.assertEqual(self.client.get(history, headers=self.headers).json(),
                         {"items": [], "next_before_version": None})
        self._publish_real()
        first_edit = "将英文标题改为小写\n" + "保留其它内容。" * 500
        self._publish_real(instruction=first_edit, marker="keep-marker")
        self._publish_real(prompt="从头制作价格监控", marker="keep-marker", title="价格监控")
        self._publish_real(instruction="强调行情延迟", marker="行情有延迟", title="价格监控",
                           edit_summary={"summary": "在页面标题中标明行情有延迟", "changed_files": ["index.html"]})
        unsaved = store.create_run(1, self.app["id"], instruction="未通过的修改")
        store.finish_run(1, self.app["id"], unsaved["id"], "failed", error="测试未通过")

        self.assertEqual(self.client.get(history).status_code, 401)
        self.assertEqual(self.client.get(history, headers={"X-User": "2"}).status_code, 404)
        self.assertEqual(self.client.get(history + "?limit=51", headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get(history + "?before_version=0", headers=self.headers).status_code, 422)
        newest = self.client.get(history + "?limit=2", headers=self.headers)
        self.assertEqual(newest.status_code, 200, newest.text)
        self.assertEqual(newest.headers["cache-control"], "no-store")
        recent = newest.json()
        self.assertEqual(recent["next_before_version"], 3)
        latest, regenerated = recent["items"]
        self.assertEqual(latest, {"version": 4, "base_version": 3, "kind": "continue", "instruction": "强调行情延迟",
                                  "saved_at": latest["saved_at"], "changed_files": ["index.html"],
                                  "summary": "在页面标题中标明行情有延迟", "is_published": True})
        self.assertRegex(latest["saved_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
        self.assertEqual((regenerated["version"], regenerated["base_version"], regenerated["kind"],
                          regenerated["changed_files"]), (3, None, "regenerate", ["manifest.json"]))
        older = self.client.get(history + "?limit=2&before_version=3", headers=self.headers).json()
        self.assertIsNone(older["next_before_version"])
        continued, original = older["items"]
        self.assertEqual((continued["version"], continued["base_version"], continued["kind"], continued["instruction"],
                          continued["changed_files"], continued["summary"]),
                         (2, 1, "continue", first_edit, ["index.html"], None))
        self.assertEqual((original["version"], original["base_version"], original["kind"], original["instruction"],
                          original["changed_files"]), (1, None, "create", "显示600570的行情", ["index.html", "manifest.json"]))

        public = "/api/public/micro-apps/" + store.create_share(1, self.app["id"])["token"]
        runtime = self.client.get(public)
        self.assertEqual(runtime.status_code, 200)
        self.assertNotIn("instruction", runtime.text)
        self.assertNotIn("edit_summary", runtime.text)
        self.assertEqual(self.client.get(public + "/history").status_code, 404)

    def test_generate_carries_chat_image_attachments_into_the_model_request(self):
        from app.micro_research_generation import present_reference_images
        from app.uploads import save_bytes
        from invstbot_api.harness.microapp_builder import _reference_attachments
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        upload_dir = Path(self.tmp.name) / "uploads"
        rejected = self.client.post(self.path + "/generate", headers=self.headers, json={"prompt": "改标题", "images": ["data:image/png;base64,AA"]})
        self.assertEqual(rejected.status_code, 422)
        with patch.object(config, "UPLOAD_DIR", upload_dir, create=True):
            saved = save_bytes(png, "参考.png", "image/png", 1)
            note = save_bytes(b"not a picture", "notes.txt", "text/plain", 1)
            wrong = self.client.post(self.path + "/generate", headers=self.headers, json={"prompt": "改标题", "attachments": [{"id": note["id"], "kind": "image", "name": "notes.txt"}]})
            self.assertEqual(wrong.status_code, 400, wrong.text)
            self.assertIsNone(store.get_app(1, self.app["id"])["latest_run"])
            spawned = []

            def capture(coro, name=None):
                spawned.append(name)
                coro.close()

            with patch("app.background_tasks.spawn_background_task", side_effect=capture):
                response = self.client.post(self.path + "/generate", headers=self.headers, json={
                    "prompt": "把标题改大",
                    "attachments": [{"id": saved["id"], "kind": "file", "name": "参考.png"}],
                })
            self.assertEqual(response.status_code, 202, response.text)
            self.assertNotIn(str(upload_dir), response.text)
            run_id = response.json()["run"]["id"]
            private = store.load_run_context(1, self.app["id"], run_id)["run"]
            self.assertEqual(private["prompt"], "把标题改大")
            self.assertEqual(private["progress"][0]["attachments"], [{"id": saved["id"], "kind": "image", "name": "参考.png"}])
            stored = [{"role": "user", "content": private["prompt"]}]
            request, saw = present_reference_images(stored, 1, private["progress"])
            self.assertTrue(saw)
            self.assertIsInstance(stored[0]["content"], str)
            self.assertEqual(request[0]["content"][0]["type"], "text")
            self.assertEqual(request[0]["content"][1]["type"], "image_url")
            self.assertTrue(request[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))
            import base64
            gif = b"GIF89a\x01\x00\x01\x00"
            saved_gif = save_bytes(gif, "动图.gif", "image/gif", 1)
            checkpoint = [{"role": "user", "content": "看动图"}]
            gif_request, gif_seen = present_reference_images(
                checkpoint, 1, [{"attachments": [{"id": saved_gif["id"], "kind": "image", "name": "动图.gif"}]}])
            self.assertTrue(gif_seen)
            self.assertEqual(checkpoint[0]["content"], "看动图")
            self.assertNotIn("image_url", checkpoint[0]["content"])
            self.assertEqual(gif_request[0]["content"][1]["image_url"]["url"], "data:image/gif;base64," + base64.b64encode(gif).decode())
            skipped, refs, omitted = _reference_attachments(None, None, {"progress": private["progress"]}, "brief", False)
            self.assertEqual(refs, [])
            self.assertEqual(omitted, [{"name": "参考.png", "reason": "model_cannot_view_images"}])
            self.assertIn("当前模型看不到图片，这些参考图没有交给模型：参考.png。", skipped)
            self.assertNotIn("data:image", skipped)
        self.assertEqual(spawned, [f"micro-research:{run_id}"])

    def test_continue_edit_api_stays_on_the_same_app(self):
        denied = self.client.post(self.path + "/generate", headers=self.headers, json={"instruction": "改标题"})
        self.assertEqual(denied.status_code, 409)
        self.assertIn("保存", denied.text)
        saved = self._publish_real()
        self.assertEqual(saved["id"], self.app["id"])
        self.assertEqual(saved["latest_version"], 1)
        mixed = self.client.post(self.path + "/generate", headers=self.headers, json={"prompt": "重做", "instruction": "改标题"})
        self.assertEqual(mixed.status_code, 422)
        spawned = []

        def capture(coro, name=None):
            spawned.append(name)
            coro.close()

        with patch("app.background_tasks.spawn_background_task", side_effect=capture):
            response = self.client.post(self.path + "/generate", headers=self.headers, json={"instruction": "把标题改成韭菜数据监控台"})
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()["run"]
        self.assertEqual(body["app_id"], self.app["id"])
        self.assertEqual(body["status"], "queued")
        self.assertEqual(body["progress"][0]["mode"], "continue")
        self.assertEqual(body["progress"][0]["base_version"], 1)
        self.assertNotIn("prompt", body)
        self.assertNotIn("workspace", response.text)
        self.assertNotIn("把标题改成韭菜数据监控台", response.text)
        self.assertEqual(spawned, [f"micro-research:{body['id']}"])
        app = store.get_app(1, self.app["id"])
        self.assertEqual(app["prompt"], "显示600570的行情")
        self.assertEqual(len(store.list_apps(1)), 1)
        private = store.load_run_context(1, self.app["id"], body["id"])["run"]
        self.assertEqual(private["prompt"], "把标题改成韭菜数据监控台")
        self.assertIn("KEEP-MARKER", Path(private["workspace"]).joinpath("index.html").read_text())
        seeded = json.loads(Path(private["workspace"]).joinpath("manifest.json").read_text())
        self.assertNotIn("app_id", seeded)
        self.assertNotIn("version", seeded)

    def test_continue_edit_rejects_a_saved_package_that_cannot_be_edited(self):
        self._green("<main>not a document</main>")
        response = self.client.post(self.path + "/generate", headers=self.headers, json={"instruction": "改标题"})
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("queued", response.text)
        self.assertEqual(store.get_app(1, self.app["id"])["latest_run"]["status"], "published")

    def test_data_budget_shared_and_bounded(self):
        with patch.object(store, "time", return_value=1_800_000_000):
            for _ in range(3):
                store.consume_data_budget("same-user", limit=3)
            with self.assertRaises(HTTPException) as caught:
                store.consume_data_budget("same-user", limit=3)
        self.assertEqual(caught.exception.status_code, 429)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM micro_research_rate").fetchone()[0], 1)


class PublicDataTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_product_analysis_service_serialization_projects_nonempty_facts(self):
        import sys
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "fin_data"), *sys.path]):
            from product_analysis.service import Service
            from product_analysis.store import Store

        async def resolve(*args, **kwargs):
            return {"status": "resolved", "subject": {"id": "CN:SH:600570", "symbol": "600570", "name": "恒生电子",
                    "market": "CN", "exchange": "SH", "asset_type": "stock", "currency": "CNY"}}

        async def facts(subject, name):
            return {"status": "ok", "as_of": "2026-11-04", "metrics": [{"key": name + "_metric", "value": 12.34, "unit": "percent", "period": "2026-09-30", "as_of": "2026-11-04"}],
                    "items": [], "missing": [], "limitations": []}

        with tempfile.TemporaryDirectory() as temp:
            service = Service(Store(Path(temp) / "facts.db"), resolver=resolve, module_loader=facts)
            payload = await service.analyze("600570", market="CN", focus="fundamental")
            self.assertIn("subject", payload)
            with patch.object(data, "_proxy_get", new=AsyncMock(return_value=payload)):
                shown = await data.query_public_data("basic_analysis", {"symbol": "600570", "market": "CN"})
        self.assertEqual(shown["instrument"]["name"], "恒生电子")
        self.assertEqual(set(shown["modules"]), {"quote", "fundamentals", "valuation"})
        for module in shown["modules"].values():
            self.assertEqual(module["metrics"][0]["value"], 12.34)
            self.assertEqual(module["metrics"][0]["period"], "2026-09-30")

    async def test_real_instrument_quote_projection_keeps_price_time_and_delay(self):
        from app import instrument_detail
        asset = instrument_detail.identity(symbol="00700", type="hk", market="HK", exchange="")
        self.assertEqual(asset.output("realtime"), "hk00700")
        self.assertEqual(asset.output("ts_code"), "00700.HK")
        raw = {"rows": [{"ts_code": "00700.HK", "name": "腾讯控股", "close": "123.4",
                         "pre_close": "120", "open": "121", "high": "125", "low": "119",
                         "time": "2026-11-04 10:00:00"}]}
        reader = AsyncMock(return_value=(raw, None))
        with patch.object(instrument_detail, "read", reader):
            shown = await data.query_public_data("quote", {"symbol": "00700", "market": "HK"})
        path, params = reader.await_args.args[:2]
        self.assertEqual(path, "/api/v1/findata/hk/quote/realtime")
        self.assertEqual(params.get("symbols"), "00700.HK")
        self.assertNotEqual(path, "/api/v1/realtime/quotes")
        self.assertEqual(shown["quote"]["price"], 123.4)
        self.assertEqual(shown["quote"]["name"], "腾讯控股")
        self.assertEqual(shown["quote"]["delay_minutes"], 15)
        self.assertEqual(shown["quote"]["as_of"], "2026-11-04T10:00:00+08:00")
        self.assertNotIn("source", json.dumps(shown))

    async def test_basic_projection_has_only_public_modules_and_no_provider(self):
        payload = {"status": "partial", "instrument": {"symbol": "600570", "name": "恒生电子", "user_id": 1},
                   "modules": {"fundamentals": {"status": "ready", "metrics": [{"key": "pe", "value": 12, "source": "private-provider", "raw": {"token": "secret"}}]},
                               "ownership": {"private": "never"}}, "usage": {"token": "secret"}}
        with patch.object(data, "_proxy_get", new=AsyncMock(return_value=payload)) as proxy:
            result = await data.query_public_data("basicAnalysis", {"symbol": "600570", "market": "CN"})
        shown = json.dumps(result)
        for secret in ("provider", "secret", "user_id", "ownership", "raw"):
            self.assertNotIn(secret, shown)
        self.assertEqual(proxy.call_args.args[0], "/api/v1/composite/product-analysis")

    async def test_arbitrary_endpoint_and_identity_parameters_rejected(self):
        for params in ({"symbol": "600570", "url": "http://localhost"}, {"symbol": "../.env"}, {"symbol": "600570", "user_id": 42}, {"symbol": "600570", "market": "private"}):
            with self.assertRaises(HTTPException) as caught:
                await data.query_public_data("quote", params)
            self.assertEqual(caught.exception.status_code, 422)

    async def test_upstream_errors_do_not_leak_internal_hosts_or_tokens(self):
        with patch.object(data, "_proxy_get", new=AsyncMock(side_effect=RuntimeError("http://private-provider/?token=secret"))):
            with self.assertRaises(HTTPException) as caught:
                await data.query_public_data("basicAnalysis", {"symbol": "600570"})
        self.assertEqual(caught.exception.status_code, 502)
        self.assertNotIn("secret", caught.exception.detail)
