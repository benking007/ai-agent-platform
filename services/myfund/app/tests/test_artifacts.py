# -*- coding: utf-8 -*-
"""产物目录隔离 / 路径穿越 / ext 白名单 / 重名 / tree / read。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_artifacts = tempfile.mkdtemp(prefix="myfund-artifacts-")
_prev_db = os.environ.get("DB_PATH")
_prev_art = os.environ.get("MYFUND_ARTIFACTS_ROOT")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
os.environ["MYFUND_AGIM_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_ARTIFACTS_ROOT"] = _artifacts
    os.environ["MYFUND_AGIM_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_art is None:
        os.environ.pop("MYFUND_ARTIFACTS_ROOT", None)
    else:
        os.environ["MYFUND_ARTIFACTS_ROOT"] = _prev_art


from fastapi.testclient import TestClient  # noqa: E402

from app.auth import make_signed_file_qs  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


class ArtifactsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "art_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "art_owner", "password": "pass1234"},
            )
        cls.token_a = a.json()["token"]
        cls.headers_a = {"Authorization": f"Bearer {cls.token_a}"}
        cls.user_a = cls.client.get("/api/user/me", headers=cls.headers_a).json()
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "art_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"username": "art_other", "password": "pass1234"},
            )
        cls.headers_b = {"Authorization": f"Bearer {b.json()['token']}"}
        cls.user_b = cls.client.get("/api/user/me", headers=cls.headers_b).json()

    def test_write_md_and_txt(self):
        md = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "日报", "content": "# hello\n", "ext": "md"},
        )
        self.assertEqual(md.status_code, 200, md.text)
        body = md.json()
        self.assertEqual(body["ext"], "md")
        self.assertEqual(body["name"], "日报.md")
        self.assertEqual(body["path"], "日报.md")
        self.assertEqual(body["kind"], "automation")
        self.assertGreater(body["size"], 0)
        self.assertIn("created_at", body)

        txt = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "notes", "content": "plain", "ext": "txt"},
        )
        self.assertEqual(txt.status_code, 200, txt.text)
        self.assertEqual(txt.json()["name"], "notes.txt")

    def test_reject_illegal_ext(self):
        res = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "bad", "content": "x", "ext": "exe"},
        )
        self.assertEqual(res.status_code, 400, res.text)

    def test_reject_path_in_name(self):
        res = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "../etc/passwd", "content": "x", "ext": "txt"},
        )
        self.assertEqual(res.status_code, 400, res.text)
        res = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "a/b.txt", "content": "x", "ext": "txt"},
        )
        self.assertEqual(res.status_code, 400, res.text)

    def test_rename_on_collision(self):
        first = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "dup", "content": "one", "ext": "md"},
        )
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "dup", "content": "two", "ext": "md"},
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["name"], "dup (1).md")
        third = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "dup", "content": "three", "ext": "md"},
        )
        self.assertEqual(third.status_code, 200, third.text)
        self.assertTrue(third.json()["name"].startswith("dup_"))
        self.assertTrue(third.json()["name"].endswith(".md"))

    def test_tree_structure_and_isolation(self):
        self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "only_a", "content": "secret-a", "ext": "md"},
        )
        tree_a = self.client.get("/api/artifacts/tree", headers=self.headers_a)
        self.assertEqual(tree_a.status_code, 200, tree_a.text)
        payload = tree_a.json()
        self.assertEqual(payload["root"], "artifacts")
        names = [n["name"] for n in payload["children"]]
        self.assertIn("only_a.md", names)
        node = next(n for n in payload["children"] if n["name"] == "only_a.md")
        self.assertEqual(node["type"], "file")
        self.assertEqual(node["path"], "only_a.md")
        self.assertEqual(node["ext"], "md")
        self.assertEqual(node["kind"], "automation")
        self.assertIn("mtime", node)
        self.assertIn("size", node)

        nested = Path(_artifacts) / str(self.user_a["id"]) / "artifacts" / "reports"
        nested.mkdir(parents=True, exist_ok=True)
        (nested / "inner.md").write_text("# inner\n", encoding="utf-8")
        tree_a = self.client.get("/api/artifacts/tree", headers=self.headers_a).json()
        dirs = [n for n in tree_a["children"] if n["type"] == "dir"]
        self.assertTrue(dirs, tree_a)
        self.assertEqual(dirs[0]["name"], "reports")
        self.assertIsNone(dirs[0]["ext"])
        self.assertEqual(dirs[0]["kind"], "automation")
        child_names = [c["name"] for c in dirs[0]["children"]]
        self.assertIn("inner.md", child_names)

        analyses = (
            Path(_artifacts) / str(self.user_a["id"]) / "artifacts" / "analyses"
        )
        analyses.mkdir(parents=True, exist_ok=True)
        (analyses / "analysis.md").write_text("# analysis\n", encoding="utf-8")
        tree_a = self.client.get("/api/artifacts/tree", headers=self.headers_a).json()
        analysis_dir = next(
            n for n in tree_a["children"] if n["path"] == "analyses"
        )
        self.assertEqual(analysis_dir["kind"], "analysis")
        analysis_node = next(
            n for n in analysis_dir["children"] if n["name"] == "analysis.md"
        )
        self.assertEqual(analysis_node["ext"], "md")
        self.assertEqual(analysis_node["kind"], "analysis")

        tree_b = self.client.get("/api/artifacts/tree", headers=self.headers_b)
        self.assertEqual(tree_b.status_code, 200, tree_b.text)
        names_b = [n["name"] for n in tree_b.json()["children"]]
        self.assertNotIn("only_a.md", names_b)
        self.assertNotIn("reports", names_b)

    def test_read_text_and_image(self):
        self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "readme", "content": "alpha", "ext": "md"},
        )
        read = self.client.get(
            "/api/artifacts/read",
            headers=self.headers_a,
            params={"path": "readme.md"},
        )
        self.assertEqual(read.status_code, 200, read.text)
        body = read.json()
        self.assertEqual(body["content"], "alpha")
        self.assertEqual(body["ext"], "md")
        self.assertFalse(body.get("isBinary"))

        img_dir = Path(_artifacts) / str(self.user_a["id"]) / "artifacts"
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / "dot.png").write_bytes(PNG_1X1)
        img = self.client.get(
            "/api/artifacts/read",
            headers=self.headers_a,
            params={"path": "dot.png"},
        )
        self.assertEqual(img.status_code, 200, img.text)
        img_body = img.json()
        self.assertTrue(img_body.get("isBinary"))
        self.assertIsNone(img_body.get("content"))

        raw = self.client.get(
            "/api/artifacts/file",
            headers=self.headers_a,
            params={"path": "dot.png"},
        )
        self.assertEqual(raw.status_code, 200, raw.text)
        self.assertEqual(raw.content, PNG_1X1)
        self.assertIn("inline", raw.headers.get("content-disposition", ""))
        self.assertEqual(raw.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(raw.headers.get("cache-control"), "private, no-store")

        via_q = self.client.get(
            "/api/artifacts/file",
            params={
                "path": "dot.png",
                **dict(
                    item.split("=", 1)
                    for item in make_signed_file_qs(
                        self.user_a["id"], purpose="artifact"
                    ).split("&")
                ),
            },
        )
        self.assertEqual(via_q.status_code, 200, via_q.text)
        self.assertEqual(via_q.content, PNG_1X1)

    def test_html_file_is_served_with_browser_sandbox(self):
        created = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={
                "name": "generated-report",
                "content": "<script>window.parent.postMessage('stolen', '*')</script>",
                "ext": "html",
            },
        )
        self.assertEqual(created.status_code, 200, created.text)

        response = self.client.get(
            "/api/artifacts/file",
            headers=self.headers_a,
            params={"path": created.json()["path"]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("text/html", response.headers.get("content-type", ""))
        csp = response.headers.get("content-security-policy", "")
        self.assertIn("sandbox", csp)
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("allow-scripts", csp)
        self.assertEqual(response.headers.get("referrer-policy"), "no-referrer")
        self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")

    def test_file_auth_bearer_scoped_signature_and_missing(self):
        created = self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "auth-modes", "content": "protected", "ext": "txt"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        path = created.json()["path"]

        bearer = self.client.get(
            "/api/artifacts/file",
            headers=self.headers_a,
            params={"path": path},
        )
        self.assertEqual(bearer.status_code, 200, bearer.text)

        token_query = self.client.get(
            "/api/artifacts/file",
            params={"path": path, "token": self.token_a},
        )
        self.assertEqual(token_query.status_code, 401, token_query.text)

        bearer_wins = self.client.get(
            "/api/artifacts/file",
            headers={"Authorization": "Bearer invalid"},
            params={"path": path, "token": self.token_a},
        )
        self.assertEqual(bearer_wins.status_code, 401, bearer_wins.text)

        signed = self.client.get(
            "/api/artifacts/file",
            params={
                "path": path,
                **dict(
                    item.split("=", 1)
                    for item in make_signed_file_qs(
                        self.user_a["id"], purpose="artifact"
                    ).split("&")
                ),
            },
        )
        self.assertEqual(signed.status_code, 200, signed.text)

        wrong_purpose = self.client.get(
            "/api/artifacts/file",
            params={
                "path": path,
                **dict(
                    item.split("=", 1)
                    for item in make_signed_file_qs(
                        self.user_a["id"], purpose="avatar"
                    ).split("&")
                ),
            },
        )
        self.assertEqual(wrong_purpose.status_code, 401, wrong_purpose.text)
        self.assertEqual(wrong_purpose.json()["detail"], "签名用途无效")

        missing = self.client.get("/api/artifacts/file", params={"path": path})
        self.assertEqual(missing.status_code, 401, missing.text)

        invalid_query = self.client.get(
            "/api/artifacts/file", params={"path": path, "token": "invalid"}
        )
        self.assertEqual(invalid_query.status_code, 401, invalid_query.text)

    def test_reject_traversal_read(self):
        self.client.post(
            "/api/artifacts",
            headers=self.headers_a,
            json={"name": "vault", "content": "private", "ext": "txt"},
        )
        uid_a = self.user_a["id"]
        for bad in (
            "../etc/passwd",
            f"../../{uid_a}/artifacts/vault.txt",
            "/etc/passwd",
            "..",
        ):
            res = self.client.get(
                "/api/artifacts/read",
                headers=self.headers_b,
                params={"path": bad},
            )
            self.assertEqual(res.status_code, 400, (bad, res.text))

        missing = self.client.get(
            "/api/artifacts/read",
            headers=self.headers_b,
            params={"path": "vault.txt"},
        )
        self.assertEqual(missing.status_code, 404, missing.text)


class KnowledgeIngestExitGraceTests(unittest.TestCase):
    """知识摄取线程是 daemon；退出钩子必须在有界窗口内等它们收尾，且不阻塞退出。"""

    def test_exit_hook_joins_in_flight_ingest_threads(self):
        import threading
        from unittest.mock import patch

        from app import artifacts

        release = threading.Event()
        finished = threading.Event()

        def slow_ingest(*_args, **_kwargs):
            release.wait(5)
            finished.set()
            return {"status": "done"}

        with patch("app.knowledge.ingest_markdown_doc", side_effect=slow_ingest):
            # 同进程里前面的用例可能已经留下别的摄取线程；只断言本用例新起的那条。
            with artifacts._INGEST_THREADS_LOCK:
                before = set(artifacts._INGEST_THREADS)
            artifacts._trigger_knowledge_ingest(7, "a.md", Path("/nonexistent/a.md"))
            with artifacts._INGEST_THREADS_LOCK:
                spawned = [
                    thread
                    for thread in artifacts._INGEST_THREADS
                    if thread not in before and thread.is_alive()
                ]
            self.assertEqual([thread.name for thread in spawned], ["knowledge-ingest-7"])
            # 未放行时钩子只等到超时即返回，不会挂住进程退出。
            artifacts._join_ingest_threads_at_exit(timeout_sec=0.05)
            self.assertFalse(finished.is_set())
            release.set()
            artifacts._join_ingest_threads_at_exit(timeout_sec=5)
        self.assertTrue(finished.is_set())
        with artifacts._INGEST_THREADS_LOCK:
            self.assertFalse(any(thread.is_alive() for thread in spawned))
            self.assertTrue(all(thread not in artifacts._INGEST_THREADS for thread in spawned))
        # 没有本用例的在途线程时，零超时钩子必须立即返回。
        artifacts._join_ingest_threads_at_exit(timeout_sec=0)


if __name__ == "__main__":
    unittest.main()
