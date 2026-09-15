"""Anonymous artifact pages, idempotency, owner revocation and path boundaries."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.schema_sqlite import SCHEMA
from app.share_routes import ensure_artifact_share, router


class ArtifactShareTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.addCleanup(self.conn.close)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.artifacts = self.root / "1" / "artifacts"
        self.artifacts.mkdir(parents=True)
        (self.artifacts / "报告.md").write_text(
            "# 产物标题\n\n完整分析正文。", encoding="utf-8"
        )
        for patcher in [
            patch("app.share_routes.get_conn", return_value=self.conn),
            patch("app.config.ARTIFACTS_ROOT", self.root),
            patch.dict(
                "os.environ", {"MYFUND_PUBLIC_BASE_URL": "https://myfund.work/"}
            ),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = FastAPI()
        self.app.include_router(router)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def share(self, path="报告.md"):
        return ensure_artifact_share(1, 10, 20, path)

    def test_anonymous_markdown_page_and_idempotency(self):
        url = self.share()
        self.assertRegex(url, r"^https://myfund.work/share/artifact/[A-Za-z0-9_-]{32}$")
        self.assertEqual(url, self.share("./报告.md"))
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("<h1>产物标题</h1>", response.text)
        self.assertIn("<!DOCTYPE html>", response.text)
        self.assertIn('name="viewport"', response.text)
        self.assertNotIn("<script", response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM artifact_share").fetchone()[0], 1
        )

    def test_invalid_missing_and_revoked(self):
        self.assertEqual(self.client.get("/share/artifact/missing").status_code, 404)
        url = self.share()
        token = url.rsplit("/", 1)[-1]
        close = f"/shares/artifact/{token}/close"
        self.assertIn(self.client.post(close).status_code, (401, 403))
        self.app.dependency_overrides[get_current_user] = lambda: {"id": 2}
        self.assertEqual(self.client.post(close).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.app.dependency_overrides[get_current_user] = lambda: {"id": 1}
        self.assertEqual(self.client.post(close).status_code, 200)
        self.assertEqual(self.client.post(close).status_code, 200)
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get(url).status_code, 410)
        with self.assertRaisesRegex(ValueError, "已撤销"):
            self.share()
        self.assertEqual(self.client.get(url).status_code, 410)

    def test_deleted_file_is_404(self):
        url = self.share()
        (self.artifacts / "报告.md").unlink()
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_html_unchanged_and_other_files_plain_text(self):
        for filename, content, media in [
            (
                "report.html",
                "<!doctype html><html><body><h1>产物标题</h1></body></html>",
                "text/html",
            ),
            ("report.txt", "产物标题\n<p>普通文本</p>", "text/plain"),
        ]:
            with self.subTest(filename=filename):
                (self.artifacts / filename).write_text(content, encoding="utf-8")
                response = self.client.get(self.share(filename))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, content.encode())
                self.assertIn(media, response.headers["content-type"])

    def test_traversal_and_symlink_escape_rejected(self):
        outside = self.root / "private.txt"
        outside.write_text("private")
        (self.artifacts / "escape.txt").symlink_to(outside)
        for path in ["../../private.txt", "escape.txt"]:
            with self.subTest(path=path), self.assertRaises(HTTPException):
                self.share(path)

    def test_replaced_symlink_not_read_publicly(self):
        url = self.share()
        file = self.artifacts / "报告.md"
        file.unlink()
        outside = self.root / "private.txt"
        outside.write_text("private")
        file.symlink_to(outside)
        self.assertEqual(self.client.get(url).status_code, 404)
