# -*- coding: utf-8 -*-
"""附件上传校验 + attachments 拼接 + 含图强制 vision。"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_uploads = tempfile.mkdtemp(prefix="myfund-uploads-")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_UPLOAD_DIR"] = _uploads
os.environ["MYFUND_UPLOAD_MAX_BYTES"] = str(64 * 1024)
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_PROPOSAL_ENABLED", "1")

from fastapi.testclient import TestClient  # noqa: E402

from app.chat import resolve_effective_model  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.uploads import (  # noqa: E402
    apply_attachments,
    classify_upload,
    resolve_upload_path,
    save_bytes,
)

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


class UploadHelperTest(unittest.TestCase):
    def test_classify_image_and_file(self):
        self.assertEqual(classify_upload("a.PNG", None), ("image", "png"))
        self.assertEqual(classify_upload("note.pdf", "application/pdf"), ("file", "pdf"))
        self.assertEqual(classify_upload("x", "image/webp"), ("image", "webp"))

    def test_reject_illegal_type(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            classify_upload("malware.exe", "application/octet-stream")
        self.assertEqual(ctx.exception.status_code, 400)

    def test_reject_spoofed_image_magic(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            save_bytes(b"not-a-png", "shot.png", "image/png", 1)
        self.assertEqual(ctx.exception.status_code, 400)

    def test_reject_oversized(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            save_bytes(b"x" * (64 * 1024 + 1), "big.png", "image/png", 1)
        self.assertEqual(ctx.exception.status_code, 413)

    def test_save_and_resolve_uuid_only(self):
        meta = save_bytes(PNG_1X1, "shot.png", "image/png", 1)
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["ext"], "png")
        self.assertEqual(meta["path"], f"1/{meta['id']}.png")
        self.assertTrue(Path(_uploads, meta["path"]).is_file())
        resolved = resolve_upload_path(meta["id"], 1)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.resolve(), Path(_uploads, meta["path"]).resolve())
        self.assertIsNone(resolve_upload_path(meta["id"], 2))
        self.assertIsNone(resolve_upload_path("../etc/passwd", 1))
        self.assertIsNone(resolve_upload_path(meta["id"] + "/../x", 1))
        self.assertIsNone(resolve_upload_path("not-a-uuid", 1))

    def test_apply_attachments_markers(self):
        img = save_bytes(PNG_1X1, "a.png", None, 1)
        doc = save_bytes(b"hello", "readme.txt", "text/plain", 1)
        prompt, has_image = apply_attachments(
            "图上有什么",
            [
                {"id": img["id"], "kind": "image", "name": "a.png"},
                {"id": doc["id"], "kind": "file", "name": "readme.txt"},
            ],
            1,
        )
        self.assertTrue(has_image)
        self.assertIn("[图片附件：", prompt)
        self.assertIn(img["id"] + ".png", prompt)
        self.assertIn(str(Path(_uploads)).replace("\\", "/"), prompt.replace("\\", "/"))
        self.assertNotIn("/.agim/media/", prompt.replace("\\", "/"))
        self.assertIn("[文件附件：", prompt)
        self.assertIn("名称:readme.txt", prompt)
        self.assertTrue(prompt.startswith("图上有什么"))

    def test_explicit_model_wins_and_auto_upgrades_to_vision(self):
        img = save_bytes(PNG_1X1, "v.png", None, 1)
        marker = f"[图片附件：{Path(_uploads) / '1' / (img['id'] + '.png')}]"
        self.assertEqual(resolve_effective_model("pro", marker), "pro")
        self.assertEqual(
            resolve_effective_model(
                "auto", "看图", [{"id": img["id"], "kind": "image"}], user_id=1
            ),
            "vision",
        )
        self.assertEqual(resolve_effective_model("pro", "分析下600519"), "pro")


class UploadApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "upload_tester", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "upload_tester", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_upload_png_and_get(self):
        res = self.client.post(
            "/api/chat/upload",
            headers=self.headers,
            files={"file": ("shot.png", io.BytesIO(PNG_1X1), "image/png")},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["id"])
        self.assertEqual(body["ext"], "png")
        got = self.client.get(f"/api/chat/uploads/{body['id']}", headers=self.headers)
        self.assertEqual(got.status_code, 200, got.text)
        self.assertEqual(got.content[:8], b"\x89PNG\r\n\x1a\n")

    def test_upload_isolated_between_users(self):
        register = self.client.post(
            "/api/auth/register",
            json={"username": "upload_other", "password": "pass1234"},
        )
        self.assertEqual(register.status_code, 201, register.text)
        other_headers = {"Authorization": f"Bearer {register.json()['token']}"}
        upload = self.client.post(
            "/api/chat/upload",
            headers=other_headers,
            files={"file": ("other.png", io.BytesIO(PNG_1X1), "image/png")},
        )
        self.assertEqual(upload.status_code, 200, upload.text)
        file_id = upload.json()["id"]

        denied = self.client.get(f"/api/chat/uploads/{file_id}", headers=self.headers)
        self.assertEqual(denied.status_code, 404, denied.text)
        allowed = self.client.get(f"/api/chat/uploads/{file_id}", headers=other_headers)
        self.assertEqual(allowed.status_code, 200, allowed.text)

    def test_upload_rejects_exe_and_oversize(self):
        bad = self.client.post(
            "/api/chat/upload",
            headers=self.headers,
            files={"file": ("x.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
        )
        self.assertEqual(bad.status_code, 400, bad.text)
        huge = self.client.post(
            "/api/chat/upload",
            headers=self.headers,
            files={"file": ("big.png", io.BytesIO(b"x" * (64 * 1024 + 8)), "image/png")},
        )
        self.assertEqual(huge.status_code, 413, huge.text)

    def test_upload_requires_auth(self):
        res = self.client.post(
            "/api/chat/upload",
            files={"file": ("shot.png", io.BytesIO(PNG_1X1), "image/png")},
        )
        self.assertEqual(res.status_code, 401)

    def test_chat_attachments_force_vision(self):
        up = self.client.post(
            "/api/chat/upload",
            headers=self.headers,
            files={"file": ("ui.png", io.BytesIO(PNG_1X1), "image/png")},
        )
        self.assertEqual(up.status_code, 200, up.text)
        file_id = up.json()["id"]
        captured = {}

        def fake_run(message, symbols=None, session_key=None, model="auto", **_kw):
            captured["model"] = model
            captured["message"] = message
            return {
                "job_id": "20260826-fake-job-vision",
                "slug": "slug",
                "log_path": "/tmp/fake-vision.log",
                "model": model,
            }

        with patch("app.chat.start_chat_job", side_effect=fake_run):
            res = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={
                    "message": "图上有什么",
                    "model": "auto",
                    "attachments": [{"id": file_id, "kind": "image", "name": "ui.png"}],
                },
            )
        self.assertEqual(res.status_code, 202, res.text)
        self.assertEqual(res.json()["model"], "vision")
        self.assertEqual(captured["model"], "vision")
        self.assertIn("[图片附件：", captured["message"])
        self.assertIn(file_id + ".png", captured["message"])
        self.assertIn("myfund-uploads", captured["message"])

    def test_missing_attachment_id_400(self):
        with patch("app.chat.start_chat_job") as mocked:
            res = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={
                    "message": "看图",
                    "attachments": [
                        {"id": "0" * 32, "kind": "image", "name": "gone.png"}
                    ],
                },
            )
        self.assertEqual(res.status_code, 400, res.text)
        mocked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
