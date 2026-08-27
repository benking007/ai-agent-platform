# -*- coding: utf-8 -*-
"""模型分层：agim_ask 解析 + chat.py 透传 / 校验。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ASK = ROOT / "scripts" / "agim_ask.mjs"
NODE = os.environ.get("MYFUND_AGIM_NODE", "node")

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_PROPOSAL_ENABLED", "1")

sys.path.insert(0, str(ROOT))

from app.chat import (  # noqa: E402
    _build_agim_command,
    _extract_model_from_log,
    _extract_payload_from_log,
    normalize_chat_model,
)
from app.main import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def _eval(script: str) -> str:
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        raise AssertionError(f"js failed: {proc.stderr or proc.stdout}")
    return proc.stdout


def _resolve(requested: str, prompt: str) -> dict:
    script = (
        f"import {{ resolveAskModel, promptHasVisionMarker }} from {json.dumps(str(ASK))};\n"
        f"const r = resolveAskModel({json.dumps(requested)}, {json.dumps(prompt)});\n"
        "r.hasVision = promptHasVisionMarker(" + json.dumps(prompt) + ");\n"
        "process.stdout.write(JSON.stringify(r));\n"
    )
    return json.loads(_eval(script))


def _cli_resolve(backend: str, prompt: str) -> dict:
    env = os.environ.copy()
    env["MYFUND_DEBUG_MODEL"] = "1"
    proc = subprocess.run(
        [
            NODE,
            str(ASK),
            "--prompt",
            prompt,
            "--json",
            "--backend",
            backend,
            "--resolve-only",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    if proc.returncode != 0:
        raise AssertionError(f"cli failed: {proc.stderr or proc.stdout}")
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    payload["_stderr"] = proc.stderr
    return payload


class AskModelResolveTest(unittest.TestCase):
    def test_pro_maps_to_deepseek_v4_pro(self):
        r = _resolve("pro", "分析下600519")
        self.assertEqual(r["alias"], "pro")
        self.assertEqual(r["backend"], "deepseek-v4-pro")
        self.assertEqual(r["thinkingLevel"], "high")
        self.assertEqual(r["variant"], "high")
        self.assertTrue(r["stepReflect"])

    def test_flash_maps_to_deepseek_v4_flash(self):
        r = _resolve("flash", "分析下600519")
        self.assertEqual(r["alias"], "flash")
        self.assertEqual(r["backend"], "deepseek-v4-flash")

    def test_vision_explicit(self):
        r = _resolve("vision", "分析下600519")
        self.assertEqual(r["alias"], "vision")
        self.assertEqual(r["backend"], "deepseek-v4-flash-vision-exp")

    def test_auto_plain_is_flash(self):
        r = _resolve("auto", "分析下600519")
        self.assertEqual(r["alias"], "flash")
        self.assertEqual(r["backend"], "deepseek-v4-flash")
        self.assertFalse(r["hasVision"])

    def test_auto_image_marker_is_vision(self):
        r = _resolve("auto", "[图片附件：/root/x.png] 这是什么")
        self.assertTrue(r["hasVision"])
        self.assertEqual(r["alias"], "vision")
        self.assertEqual(r["backend"], "deepseek-v4-flash-vision-exp")

    def test_auto_markdown_image_is_vision(self):
        r = _resolve("auto", "看这张图 ![]（chart.webp）")
        self.assertEqual(r["alias"], "vision")

    def test_explicit_flash_not_overridden_by_image(self):
        r = _resolve("flash", "[图片附件：/tmp/a.jpg] 描述一下")
        self.assertEqual(r["alias"], "flash")
        self.assertEqual(r["backend"], "deepseek-v4-flash")

    def test_cli_resolve_only_pro(self):
        payload = _cli_resolve("pro", "分析下600519")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["alias"], "pro")
        self.assertEqual(payload["backend"], "deepseek-v4-pro")
        self.assertEqual(payload["thinkingLevel"], "high")
        self.assertIn("resolved model=deepseek-v4-pro", payload["_stderr"])
        self.assertIn("thinkingLevel=high", payload["_stderr"])

    def test_cli_resolve_only_auto_vision_and_flash(self):
        vis = _cli_resolve("auto", "[图片附件：/root/x.png] 这是什么")
        self.assertEqual(vis["alias"], "vision")
        self.assertEqual(vis["backend"], "deepseek-v4-flash-vision-exp")
        plain = _cli_resolve("auto", "分析下600519")
        self.assertEqual(plain["alias"], "flash")
        self.assertEqual(plain["backend"], "deepseek-v4-flash")


class ChatModelPassthroughTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_chat_model("pro"), "pro")
        self.assertEqual(normalize_chat_model("FLASH"), "flash")
        self.assertEqual(normalize_chat_model(None), "auto")
        self.assertEqual(normalize_chat_model("vision"), "auto")
        self.assertEqual(normalize_chat_model("nope"), "auto")

    def test_build_command_includes_backend(self):
        cmd = _build_agim_command("slug-x", "分析下600519", None, model="pro")
        self.assertIn("--backend pro", cmd)
        self.assertIn("[myfund] model: pro", cmd)
        cmd_auto = _build_agim_command("slug-y", "hello", None)
        self.assertIn("--backend auto", cmd_auto)

    def test_extract_model_from_log(self):
        log = "[myfund] diagnosis queued\n[myfund] model: pro\n"
        self.assertEqual(_extract_model_from_log(log), "pro")
        parsed = _extract_payload_from_log(
            log
            + json.dumps(
                {
                    "ok": True,
                    "answer": "ok",
                    "model": "pro",
                    "backend": "deepseek-v4-pro",
                    "events": [],
                },
                ensure_ascii=False,
            )
        )
        self.assertEqual(parsed["model"], "pro")
        self.assertEqual(parsed["answer"], "ok")


class ChatApiModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.db import init_db

        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "model_tester", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "model_tester", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def test_invalid_model_422(self):
        res = self.client.post(
            "/api/chat",
            headers=self.headers,
            json={"message": "分析下600519", "model": "vision"},
        )
        self.assertEqual(res.status_code, 422, res.text)

    def test_default_auto_and_explicit_pro(self):
        captured = {}

        def fake_run(message, symbols=None, session_key=None, model="auto"):
            captured["model"] = model
            captured["message"] = message
            return {
                "job_id": "20260826-fake-job-model",
                "slug": "slug",
                "log_path": "/tmp/fake.log",
                "model": model,
            }

        with patch("app.chat.run_agim_diagnosis", side_effect=fake_run):
            auto = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "分析下600519"},
            )
            self.assertEqual(auto.status_code, 202, auto.text)
            self.assertEqual(auto.json()["model"], "auto")
            self.assertEqual(captured["model"], "auto")

            pro = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "分析下600519", "model": "pro"},
            )
            self.assertEqual(pro.status_code, 202, pro.text)
            self.assertEqual(pro.json()["model"], "pro")
            self.assertEqual(captured["model"], "pro")


if __name__ == "__main__":
    unittest.main()
