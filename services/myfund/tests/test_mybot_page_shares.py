"""Bot Page snapshots, owner management and public-token privacy on both engines."""
from __future__ import annotations

import concurrent.futures
import json
import sqlite3
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app import config, mybot_page_shares
from app.auth import get_current_user
from app.db import get_conn, init_db, table_columns
from app.mybot import router as bot_router
from app.mybot_delete import delete_owned_bot
from app.mybot_library import save_bot_text, store_upload
from app.uploads import resolve_upload_path


class MybotPageShareTests(unittest.TestCase):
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
                ("page_owner_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.foreign_uid = int(conn.execute(
                "INSERT INTO user(username,password_hash) VALUES (?, 'unused')",
                ("page_other_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.bot = self._bot(conn, self.uid)
            self.other_bot = self._bot(conn, self.uid)
            self.foreign_bot = self._bot(conn, self.foreign_uid)
        self.app = FastAPI()
        self.app.include_router(mybot_page_shares.router)
        self.app.include_router(bot_router)

        def current_user(x_user: int | None = Header(default=None)):
            if x_user is None:
                raise HTTPException(status_code=401, detail="unauthorized")
            return {"id": x_user}

        self.app.dependency_overrides[get_current_user] = current_user
        self.client = TestClient(self.app)
        self.headers = {"X-User": str(self.uid)}
        self.path = f"/api/mybots/{self.bot}/page-shares"

    def tearDown(self):
        self.client.close()
        self.settings.stop()
        self.files.cleanup()

    @staticmethod
    def _bot(conn, uid):
        return int(conn.execute(
            "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'page bot', '')", (uid,),
        ).lastrowid)

    def _page(self, body="# Report\n\nOriginal text.", bot=None, uid=None):
        return save_bot_text(uid or self.uid, bot or self.bot, title="Report.md", body=body)

    def _create(self, page, bot=None, headers=None):
        response = self.client.post(
            f"/api/mybots/{bot or self.bot}/page-shares",
            headers=self.headers if headers is None else headers,
            json={"library_item_id": page["id"]},
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        return response.json()

    def _public(self, share):
        return self.client.get(f"/api/mybot-shares/{share['token']}")

    def test_full_page_not_preview_is_shared_without_public_owner_metadata(self):
        body = "# Report\n\n" + ("Long body with a table | value |\n" * 500) + "\nEND-OF-FULL-PAGE"
        share = self._create(self._page(body))
        self.assertEqual(share["status"], "active")
        self.assertEqual(share["share_path"], "/share/" + share["token"])
        self.assertRegex(share["token"], r"^[A-Za-z0-9_-]{43}$")
        self.assertNotIn("markdown", share)
        public = self._public(share)
        self.assertEqual(public.status_code, 200, public.text)
        self.assertEqual(set(public.json()), {"title", "markdown", "created_at"})
        self.assertEqual(public.json()["markdown"], body)
        self.assertIn("END-OF-FULL-PAGE", public.json()["markdown"])
        self.assertIn("no-store", public.headers["cache-control"])
        self.assertIn("noindex", public.headers["x-robots-tag"])

    def test_immutable_snapshot_survives_source_changes_and_source_removal(self):
        page = self._page("# Original\n\nSnapshot body")
        share = self._create(page)
        with get_conn() as conn:
            row = conn.execute("SELECT storage_key FROM library_item WHERE id=?", (page["id"],)).fetchone()
        path = resolve_upload_path(row["storage_key"], self.uid)
        path.write_text("# Changed\n\nShould not be shared", encoding="utf-8")
        self.assertEqual(self._public(share).json()["markdown"], "# Original\n\nSnapshot body")
        path.unlink()
        with get_conn() as conn:
            conn.execute("DELETE FROM library_item WHERE id=?", (page["id"],))
        self.assertEqual(self._public(share).json()["markdown"], "# Original\n\nSnapshot body")

    def test_revoke_is_idempotent_and_old_token_is_not_reopened_by_new_share(self):
        page = self._page()
        share = self._create(page)
        target = f"{self.path}/{share['id']}/revoke"
        first = self.client.post(target, headers=self.headers)
        second = self.client.post(target, headers=self.headers)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.json()["revoked_at"], first.json()["revoked_at"])
        self.assertEqual(first.json()["status"], "revoked")
        unavailable = self._public(share)
        self.assertEqual(unavailable.status_code, 404)
        self.assertIn("no-store", unavailable.headers["cache-control"])
        fresh = self._create(page)
        self.assertNotEqual(fresh["token"], share["token"])
        self.assertEqual(self._public(fresh).status_code, 200)
        self.assertEqual(self._public(share).status_code, 404)

    def test_historical_orphan_snapshot_hides_exact_platform_wrapper_without_rewrite(self):
        page = self._page()
        share = self._create(page)
        raw = "本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。\n\n公司现金流承压。"
        with get_conn() as conn:
            conn.execute("UPDATE mybot_page_share SET markdown=? WHERE id=?", (raw, share["id"]))
            conn.execute("DELETE FROM library_item WHERE id=?", (page["id"],))
        self.assertEqual(self._public(share).json()["markdown"], "公司现金流承压。")
        with get_conn() as conn:
            saved = conn.execute("SELECT markdown FROM mybot_page_share WHERE id=?", (share["id"],)).fetchone()
        self.assertEqual(saved["markdown"], raw)

    def test_unknown_origin_without_platform_signature_is_not_rewritten(self):
        page = self._page()
        share = self._create(page)
        raw = "# 导入文档\n\n本次数据缺口记录用于系统排障。"
        with get_conn() as conn:
            conn.execute("UPDATE mybot_page_share SET markdown=? WHERE id=?", (raw, share["id"]))
            conn.execute("DELETE FROM library_item WHERE id=?", (page["id"],))
        self.assertEqual(self._public(share).json()["markdown"], raw)

    def test_delete_removes_link_and_management_entry_but_not_source(self):
        page = self._page()
        share = self._create(page)
        deleted = self.client.delete(f"{self.path}/{share['id']}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(deleted.json(), {"ok": True})
        self.assertEqual(self._public(share).status_code, 404)
        self.assertEqual(self.client.get(self.path, headers=self.headers).json(), {"items": []})
        with get_conn() as conn:
            self.assertIsNotNone(conn.execute("SELECT id FROM library_item WHERE id=?", (page["id"],)).fetchone())

    def test_owner_and_bot_boundaries_are_enforced_for_all_management_operations(self):
        page = self._page()
        share = self._create(page)
        other_page = self._page(bot=self.other_bot)
        response = self.client.post(self.path, headers=self.headers, json={"library_item_id": other_page["id"]})
        self.assertEqual(response.status_code, 404)
        for headers, bot in (({"X-User": str(self.foreign_uid)}, self.bot), (self.headers, self.other_bot)):
            path = f"/api/mybots/{bot}/page-shares"
            self.assertEqual(self.client.post(path, headers=headers, json={"library_item_id": page["id"]}).status_code, 404)
            self.assertEqual(self.client.post(f"{path}/{share['id']}/revoke", headers=headers).status_code, 404)
            self.assertEqual(self.client.delete(f"{path}/{share['id']}", headers=headers).status_code, 404)
        self.assertEqual(self.client.get(self.path, headers={"X-User": str(self.foreign_uid)}).status_code, 404)
        self.assertEqual(self.client.get(self.path).status_code, 401)
        self.assertEqual(self._public(share).status_code, 200)

    def test_list_is_bot_scoped_and_only_returns_metadata_newest_first(self):
        first = self._create(self._page())
        second = self._create(self._page("# Another body"))
        self._create(self._page(bot=self.other_bot), bot=self.other_bot)
        response = self.client.get(self.path, headers=self.headers)
        self.assertIn("no-store", response.headers["cache-control"])
        items = response.json()["items"]
        self.assertEqual([row["id"] for row in items], [second["id"], first["id"]])
        self.assertNotIn("markdown", json.dumps(items))
        self.assertNotIn("user_id", json.dumps(items))

    def test_uploaded_markdown_and_text_files_are_supported(self):
        for filename, content_type in (("uploaded.md", "text/markdown"), ("uploaded.txt", "text/plain")):
            with self.subTest(filename=filename):
                page = store_upload(self.uid, self.bot, filename, content_type, b"uploaded full body")
                share = self._create(page)
                self.assertEqual(self._public(share).json()["markdown"], "uploaded full body")

    def test_unsupported_missing_empty_and_oversized_pages_fail_without_partial_share(self):
        unsupported = store_upload(self.uid, self.bot, "data.csv", "text/csv", b"a,b\n1,2")
        self.assertEqual(self.client.post(self.path, headers=self.headers, json={"library_item_id": unsupported["id"]}).status_code, 415)
        page = self._page()
        with get_conn() as conn:
            row = conn.execute("SELECT storage_key FROM library_item WHERE id=?", (page["id"],)).fetchone()
        path = resolve_upload_path(row["storage_key"], self.uid)
        path.write_bytes(b" ")
        self.assertEqual(self.client.post(self.path, headers=self.headers, json={"library_item_id": page["id"]}).status_code, 400)
        path.write_bytes(b"x" * (mybot_page_shares.MAX_PAGE_SHARE_BYTES + 1))
        self.assertEqual(self.client.post(self.path, headers=self.headers, json={"library_item_id": page["id"]}).status_code, 413)
        path.write_bytes(b"\xff\x00")
        self.assertEqual(self.client.post(self.path, headers=self.headers, json={"library_item_id": page["id"]}).status_code, 415)
        path.unlink()
        self.assertEqual(self.client.post(self.path, headers=self.headers, json={"library_item_id": page["id"]}).status_code, 404)
        self.assertEqual(self.client.get(self.path, headers=self.headers).json()["items"], [])

    def test_client_cannot_supply_snapshot_content_or_a_file_path(self):
        page = self._page()
        response = self.client.post(self.path, headers=self.headers, json={
            "library_item_id": page["id"], "markdown": "forged snapshot", "path": "/etc/passwd",
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get(self.path, headers=self.headers).json()["items"], [])

    def test_invalid_tokens_are_noncacheable_not_found(self):
        for token in ("missing", "a" * 43, "a" * 42):
            response = self.client.get("/api/mybot-shares/" + token)
            self.assertEqual(response.status_code, 404)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertIn("noindex", response.headers["x-robots-tag"])

    def test_deleting_bot_removes_its_shares_but_preserves_other_bot_links(self):
        share = self._create(self._page())
        kept = self._create(self._page(bot=self.other_bot), bot=self.other_bot)
        removed = self.client.delete(f"/api/mybots/{self.bot}", headers=self.headers)
        self.assertEqual(removed.status_code, 204, removed.text)
        self.assertEqual(self._public(share).status_code, 404)
        self.assertEqual(self._public(kept).status_code, 200)
        with get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM mybot_page_share WHERE bot_id=?", (self.bot,)).fetchone()["n"]
        self.assertEqual(count, 0)

    def test_create_racing_bot_deletion_cannot_leave_a_public_orphan(self):
        page = self._page()
        entered = threading.Event()
        release = threading.Event()
        original = mybot_page_shares._page_snapshot

        def paused(*args):
            entered.set()
            if not release.wait(timeout=5):
                raise AssertionError("release timed out")
            return original(*args)

        with patch.object(mybot_page_shares, "_page_snapshot", side_effect=paused):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                create = pool.submit(mybot_page_shares.create_page_share, self.bot, mybot_page_shares.PageShareIn(library_item_id=page["id"]), {"id": self.uid})
                self.assertTrue(entered.wait(timeout=5))
                delete = pool.submit(delete_owned_bot, self.uid, self.bot)
                release.set()
                share = json.loads(create.result(timeout=8).body)
                delete.result(timeout=8)
        self.assertEqual(self._public(share).status_code, 404)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM mybot_page_share WHERE bot_id=?", (self.bot,)).fetchone()["n"], 0)


class MybotPageShareSchemaTests(unittest.TestCase):
    def test_old_database_schema_upgrade_is_idempotent(self):
        conn = sqlite3.connect(":memory:")
        try:
            mybot_page_shares.ensure_mybot_page_share_schema(conn)
            mybot_page_shares.ensure_mybot_page_share_schema(conn)
            self.assertTrue({"user_id", "bot_id", "library_item_id", "token", "markdown", "revoked_at"}.issubset(table_columns(conn, "mybot_page_share")))
        finally:
            conn.close()
