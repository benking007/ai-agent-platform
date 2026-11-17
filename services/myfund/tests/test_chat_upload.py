# -*- coding: utf-8 -*-
"""附件上传校验 + attachments 拼接。含图仍走默认对话模型。"""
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
from myfund_legacy.main import app  # noqa: E402
from app.uploads import (  # noqa: E402
    apply_attachments,
    classify_upload,
    expand_file_attachments,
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

    def test_explicit_model_wins_and_auto_stays_on_default(self):
        img = save_bytes(PNG_1X1, "v.png", None, 1)
        marker = f"[图片附件：{Path(_uploads) / '1' / (img['id'] + '.png')}]"
        self.assertEqual(resolve_effective_model("pro", marker), "pro")
        self.assertEqual(
            resolve_effective_model(
                "auto", "看图", [{"id": img["id"], "kind": "image"}], user_id=1
            ),
            "flash",
        )
        self.assertEqual(resolve_effective_model("pro", "分析下600519"), "pro")
        self.assertEqual(
            resolve_effective_model("auto", "看看这张图 附件：bot.png"),
            "flash",
        )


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

    def test_chat_attachments_stay_on_default_model(self):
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
        self.assertEqual(res.json()["model"], "flash")
        self.assertEqual(captured["model"], "flash")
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


class FileAttachmentExpandTest(unittest.TestCase):
    """非图片附件：正文展开（仅进 LLM prompt）。"""

    def setUp(self):
        self.user_dir = Path(_uploads) / "1"
        self.user_dir.mkdir(parents=True, exist_ok=True)
        self.md = self.user_dir / ("c" * 32 + ".md")
        self.md.write_text("# 标题\n\n正文内容 ABC\n", encoding="utf-8")

    def test_expands_text_body(self):
        out = expand_file_attachments(f"[文件附件：{self.md} 名称:glossary.md]")
        self.assertIn("--- 文件内容开始 ---", out)
        self.assertIn("正文内容 ABC", out)
        self.assertIn("[文件附件：", out)

    def test_blocks_path_outside_uploads(self):
        out = expand_file_attachments("[文件附件：/etc/hostname 名称:host.txt]")
        self.assertNotIn("文件内容开始", out)
        self.assertIn("[文件附件：/etc/hostname", out)

    def test_unsupported_extension_hint(self):
        legacy = self.user_dir / ("d" * 32 + ".rar")
        legacy.write_bytes(b"Rar!\x1a\x07\x00packed")
        out = expand_file_attachments(f"[文件附件：{legacy} 名称:pack.rar]")
        self.assertIn("暂不支持自动解析", out)
        self.assertIn("md、txt、csv、tsv、json、pdf、doc、docx、xls、xlsx", out)

    def test_xlsx_expands_via_openpyxl(self):
        import openpyxl

        path = self.user_dir / ("e" * 32 + ".xlsx")
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = "持仓"
        sheet.append(["代码", "名称"])
        sheet.append(["600519", "贵州茅台"])
        workbook.save(path)
        out = expand_file_attachments(f"[文件附件：{path} 名称:holdings.xlsx]")
        self.assertIn("贵州茅台", out)
        self.assertIn("[工作表] 持仓", out)

    def test_xls_failure_degrades_gracefully(self):
        path = self.user_dir / ("a" * 32 + ".xls")
        path.write_bytes(b"not a real xls")
        out = expand_file_attachments(f"[文件附件：{path} 名称:bad.xls]")
        self.assertIn("解析失败", out)

    def test_doc_uses_antiword_and_degrades_without_binary(self):
        path = self.user_dir / ("f" * 32 + ".doc")
        path.write_bytes(b"\xd0\xcf\x11\xe0fake doc")
        with patch("app.uploads.shutil.which", return_value=None):
            missing = expand_file_attachments(f"[文件附件：{path} 名称:a.doc]")
        self.assertIn("antiword", missing)

        fake = type("Proc", (), {"returncode": 0, "stdout": "DOC 正文内容".encode("utf-8")})()
        with patch("app.uploads.shutil.which", return_value="/usr/bin/antiword"), patch(
            "app.uploads.subprocess.run", return_value=fake
        ):
            ok = expand_file_attachments(f"[文件附件：{path} 名称:a.doc]")
        self.assertIn("DOC 正文内容", ok)

        bad = type("Proc", (), {"returncode": 1, "stdout": b""})()
        with patch("app.uploads.shutil.which", return_value="/usr/bin/antiword"), patch(
            "app.uploads.subprocess.run", return_value=bad
        ):
            failed = expand_file_attachments(f"[文件附件：{path} 名称:a.doc]")
        self.assertIn("解析失败", failed)

    def test_truncates_beyond_budget(self):
        out = expand_file_attachments(
            f"[文件附件：{self.md} 名称:x.md]", max_chars=6
        )
        self.assertIn("仅展开前 6 字符", out)

    def test_leaves_plain_message_untouched(self):
        self.assertEqual(expand_file_attachments("没有附件"), "没有附件")

    def test_owner_scope_blocks_other_users_files_without_existence_oracle(self):
        victim_dir = Path(_uploads) / "7"
        victim_dir.mkdir(parents=True, exist_ok=True)
        secret = victim_dir / ("b" * 32 + ".md")
        secret.write_text("受害者私密持仓\n", encoding="utf-8")
        missing = victim_dir / ("9" * 32 + ".md")
        marker_existing = f"[文件附件：{secret} 名称:x.md]"
        marker_missing = f"[文件附件：{missing} 名称:x.md]"
        # 攻击者 user_id=42：他人目录内无论文件存在与否，响应完全一致。
        out_existing = expand_file_attachments(marker_existing, user_id=42)
        out_missing = expand_file_attachments(marker_missing, user_id=42)
        self.assertNotIn("受害者私密持仓", out_existing)
        self.assertEqual(out_existing, marker_existing)
        self.assertEqual(out_missing, marker_missing)
        # 本人目录照常展开；legacy（无 user_id）仍按上传根判定。
        self.assertIn("受害者私密持仓", expand_file_attachments(marker_existing, user_id=7))
        self.assertIn("正文内容 ABC", expand_file_attachments(f"[文件附件：{self.md}]", user_id=1))
        self.assertIn("受害者私密持仓", expand_file_attachments(marker_existing))

    def test_dedupes_repeated_markers_and_caps_file_count(self):
        marker = f"[文件附件：{self.md} 名称:x.md]"
        out = expand_file_attachments("\n".join([marker] * 3), user_id=1)
        self.assertEqual(out.count("--- 文件内容开始 ---"), 1)
        files = []
        for index in range(3):
            path = self.user_dir / (f"{index:032x}" + ".txt")
            path.write_text(f"内容{index}", encoding="utf-8")
            files.append(f"[文件附件：{path} 名称:{index}.txt]")
        out = expand_file_attachments("\n".join(files), user_id=1, max_files=2)
        self.assertEqual(out.count("--- 文件内容开始 ---"), 2)
        self.assertIn("附件数量已达上限", out)

    def test_pdf_page_cap(self):
        from app import uploads

        class _Page:
            def __init__(self, index):
                self.index = index

            def extract_text(self):
                return f"第{self.index}页正文"

        class _Reader:
            def __init__(self, _path):
                self.pages = [_Page(i) for i in range(5)]

        path = self.user_dir / ("1" * 32 + ".pdf")
        path.write_bytes(b"%PDF-1.4 fake")
        fake_pypdf = type("pypdf", (), {"PdfReader": _Reader})
        with patch.dict(sys.modules, {"pypdf": fake_pypdf}), patch.object(
            uploads, "PDF_MAX_PAGES", 2
        ):
            out = expand_file_attachments(f"[文件附件：{path} 名称:a.pdf]", user_id=1)
        self.assertIn("第0页正文", out)
        self.assertIn("第1页正文", out)
        self.assertNotIn("第2页正文", out)
        self.assertIn("仅解析前 2 页", out)


class ImageMarkerOwnerScopeTest(unittest.TestCase):
    """正文手写的图片标记只在指向本人目录时才当作附件。选模仍用默认对话模型。"""

    def setUp(self):
        self.mine = save_bytes(PNG_1X1, "mine.png", None, 1)
        self.victim = save_bytes(PNG_1X1, "avatar.png", None, 7)
        self.mine_path = str(Path(_uploads) / "1" / (self.mine["id"] + ".png"))
        self.victim_path = str(Path(_uploads) / "7" / (self.victim["id"] + ".png"))

    def test_apply_attachments_and_routing_ignore_foreign_markers(self):
        from app.uploads import message_has_image_marker, owned_image_paths

        foreign = f"请描述这张图 [图片附件：{self.victim_path}]"
        prompt, has_image = apply_attachments(foreign, [], 1)
        self.assertFalse(has_image)
        self.assertEqual(prompt, foreign)
        self.assertEqual(owned_image_paths(foreign, 1), [])
        self.assertFalse(message_has_image_marker(foreign, 1))
        self.assertTrue(message_has_image_marker(foreign))  # legacy 形状判断

        own = f"看图 [图片附件：{self.mine_path}]"
        _prompt, has_image = apply_attachments(own, [], 1)
        self.assertTrue(has_image)
        self.assertEqual(owned_image_paths(own, 1), [self.mine_path])
        self.assertEqual(resolve_effective_model("auto", own, user_id=1), "flash")
        self.assertEqual(
            resolve_effective_model("auto", "附件：bot.png", user_id=1), "flash"
        )

    def test_encode_image_part_requires_owner(self):
        from app.agent_runtime import _encode_image_part, _is_allowed_image_path

        self.assertIsNone(_encode_image_part(self.victim_path, 1))
        self.assertIsNotNone(_encode_image_part(self.victim_path, 7))
        self.assertIsNotNone(_encode_image_part(self.mine_path, 1))
        self.assertFalse(_is_allowed_image_path(Path(self.victim_path), 1))
        self.assertTrue(_is_allowed_image_path(Path(self.victim_path)))  # legacy 根目录


class FileAttachmentChatApiTest(unittest.TestCase):
    """端到端：上传 md → 发消息 → 进模型的消息里带正文。"""

    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "file_expand_tester", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "file_expand_tester", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_chat_prompt_includes_file_body(self):
        content = "# 词条\n\n久期 = duration\n".encode("utf-8")
        up = self.client.post(
            "/api/chat/upload",
            headers=self.headers,
            files={"file": ("glossary.md", io.BytesIO(content), "text/markdown")},
        )
        self.assertEqual(up.status_code, 200, up.text)
        file_id = up.json()["id"]

        captured: dict = {}

        def fake_start(*args, **kwargs):
            captured["message"] = args[0] if args else kwargs.get("message", "")
            return {"job_id": "f" * 12, "log_path": "/tmp/fake", "model": "flash"}

        with patch("app.chat.start_chat_job", side_effect=fake_start):
            res = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={
                    "message": "看看这个文件",
                    "attachments": [
                        {"id": file_id, "kind": "file", "name": "glossary.md"}
                    ],
                },
            )
        self.assertEqual(res.status_code, 202, res.text)
        self.assertIn("文件内容开始", captured["message"])
        self.assertIn("久期 = duration", captured["message"])
        self.assertIn("[文件附件：", captured["message"])


if __name__ == "__main__":
    unittest.main()
