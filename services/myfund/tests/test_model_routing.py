# -*- coding: utf-8 -*-
"""模型分层：agent_prompts 解析 + chat.py 透传 / 校验。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_PROPOSAL_ENABLED", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

sys.path.insert(0, str(ROOT))

from app.agent_prompts import (  # noqa: E402
    INVEST_SYSTEM_PROMPT,
    load_fin_data_index,
    load_hard_rules,
    resolve_ask_model,
    resolve_system_prompt,
)
from app.chat import (  # noqa: E402
    _extract_model_from_log,
    _extract_payload_from_log,
    normalize_chat_model,
    resolve_effective_model,
)
from myfund_legacy.main import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def _resolve(requested: str, prompt: str) -> dict:
    return resolve_ask_model(requested, prompt)


def _resolve_prompt(role: str | None = None, persona: str | None = None) -> dict:
    return {"hard": load_hard_rules(), "prompt": resolve_system_prompt(role, persona)}


class AskModelResolveTest(unittest.TestCase):
    def test_behavior_rules_come_from_hard_rules_only(self):
        hard_rules = load_hard_rules()
        runtime_prompt = resolve_system_prompt("invest")

        for marker in (
            "R1｜自选范围解析",
            "R3｜持仓不等于自选",
            "R4｜扫描筛选范围",
            "R7｜决策类问题给条件化方案",
        ):
            self.assertIn(marker, hard_rules)
            self.assertIn(marker, runtime_prompt)
            self.assertNotIn(marker, INVEST_SYSTEM_PROMPT)
        for retired_marker in ("R7｜不支持时坦白", "R8｜给出替代问法"):
            self.assertNotIn(retired_marker, hard_rules)
            self.assertNotIn(retired_marker, runtime_prompt)

    def test_hard_rules_require_conditional_action_and_ban_internal_jargon(self):
        hard_rules = load_hard_rules()
        runtime_prompt = resolve_system_prompt("invest")

        for marker in (
            "条件化的可执行方案",
            "不得以「未掌握投资期限/资金用途/风险承受度」为由只给分析框架",
            "不得用免责声明替代动作输出",
        ):
            self.assertIn(marker, hard_rules)
            self.assertIn(marker, runtime_prompt)

        self.assertIn("对外表达禁令", hard_rules)
        self.assertIn("禁止在正文出现以下内部机制词汇", hard_rules)
        for jargon in ("策略组合快照", "注入范围", "记忆里记有"):
            self.assertIn(jargon, hard_rules)

        for marker in (
            "小标题必须说人话",
            "禁止自造抽象名词当标题",
            "定价锚",
            "内部对冲",
        ):
            self.assertIn(marker, hard_rules)
            self.assertIn(marker, runtime_prompt)

    def test_hard_rules_missing_or_empty_degrades_to_empty(self):
        with tempfile.TemporaryDirectory(prefix="hard-rules-missing-") as temp_dir:
            service_dir = Path(temp_dir)
            with patch("app.agent_prompts.SERVICE_DIR", service_dir):
                self.assertEqual(load_hard_rules(), "")
                (service_dir / "HARD_RULES.md").write_text("\n", encoding="utf-8")
                self.assertEqual(load_hard_rules(), "")

    def test_hard_rules_are_prefixed_and_hot_reloaded(self):
        with tempfile.TemporaryDirectory(prefix="hard-rules-reload-") as temp_dir:
            service_dir = Path(temp_dir)
            (service_dir / "AGENTS.invest.md").write_text(
                "测试投资角色约束", encoding="utf-8"
            )
            rules_path = service_dir / "HARD_RULES.md"
            rules_path.write_text("# 第一版规则", encoding="utf-8")

            with patch("app.agent_prompts.SERVICE_DIR", service_dir):
                first = resolve_system_prompt("invest", "测试人设")
                self.assertTrue(first.startswith("# 第一版规则\n\n"))

                rules_path.write_text("# 第二版规则", encoding="utf-8")
                second = resolve_system_prompt("invest", "测试人设")

            self.assertTrue(second.startswith("# 第二版规则\n\n"))
            self.assertNotIn("# 第一版规则", second)

    def test_hard_rules_and_persona_scope(self):
        invest = _resolve_prompt("invest", "测试人设")
        self.assertIn("全局硬约束", invest["hard"])
        self.assertIn("全局硬约束", invest["prompt"])
        self.assertIn("测试人设", invest["prompt"])
        self.assertLess(
            invest["prompt"].index("全局硬约束"),
            invest["prompt"].index("测试人设"),
        )

        creator = _resolve_prompt("creator", "测试人设")
        self.assertIn("全局硬约束", creator["prompt"])
        self.assertNotIn("测试人设", creator["prompt"])
        self.assertNotIn(load_fin_data_index(), creator["prompt"])
        self.assertIn("TaskDraft", creator["prompt"])

        summarize = _resolve_prompt("summarize", "测试人设")
        self.assertNotIn("全局硬约束", summarize["prompt"])
        self.assertNotIn("测试人设", summarize["prompt"])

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

    def test_auto_plain_uses_configured_default(self):
        r = _resolve("auto", "分析下600519")
        self.assertEqual(r["alias"], "flash")
        self.assertEqual(r["backend"], "deepseek-v4-flash")
        self.assertFalse(r["hasVision"])

    def test_auto_image_marker_stays_on_default_model(self):
        r = _resolve("auto", "[图片附件：/root/x.png] 这是什么")
        self.assertFalse(r["hasVision"])
        self.assertEqual(r["alias"], "flash")
        self.assertNotEqual(r["alias"], "vision")
        self.assertNotEqual(r["backend"], "deepseek-v4-flash-vision-exp")

    def test_auto_markdown_image_stays_on_default_model(self):
        r = _resolve("auto", "看这张图 ![]（chart.webp）")
        self.assertEqual(r["alias"], "flash")

    def test_history_png_filename_does_not_select_vision(self):
        from app.model_routing import prompt_has_vision_marker, resolve_model_route

        text = "看看这张图 附件：bot.png"
        self.assertFalse(prompt_has_vision_marker(text))
        self.assertTrue(prompt_has_vision_marker("[图片附件：/tmp/bot.png]"))
        plain = resolve_model_route("auto", has_vision=False, prompt=text)
        self.assertEqual(plain.key, "flash")
        self.assertFalse(plain.upgraded_for_vision)
        self.assertNotEqual(plain.key, "vision")
        # 真有本轮图片也走默认对话模型，不升独立 vision key。
        with_image = resolve_model_route("auto", has_vision=True, prompt=text)
        self.assertEqual(with_image.key, "flash")
        self.assertTrue(with_image.has_vision)
        self.assertFalse(with_image.upgraded_for_vision)

    def test_explicit_flash_not_overridden_by_image(self):
        r = _resolve("flash", "[图片附件：/tmp/a.jpg] 描述一下")
        self.assertEqual(r["alias"], "flash")
        self.assertEqual(r["backend"], "deepseek-v4-flash")

    def test_chat_and_prompt_policy_share_explicit_model_semantics(self):
        marker = "[图片附件：/tmp/a.jpg] 描述一下"
        self.assertEqual(resolve_effective_model("pro", marker), "pro")
        self.assertEqual(resolve_effective_model("auto", marker), "flash")
        self.assertEqual(_resolve("pro", marker)["alias"], "pro")
        self.assertEqual(_resolve("auto", marker)["alias"], "flash")

    def test_resolve_only_pro(self):
        payload = _resolve("pro", "分析下600519")
        self.assertEqual(payload["alias"], "pro")
        self.assertEqual(payload["backend"], "deepseek-v4-pro")
        self.assertEqual(payload["thinkingLevel"], "high")

    def test_resolve_only_auto_stays_on_flash_with_or_without_image_marker(self):
        marked = _resolve("auto", "[图片附件：/root/x.png] 这是什么")
        self.assertEqual(marked["alias"], "flash")
        self.assertEqual(marked["backend"], "deepseek-v4-flash")
        plain = _resolve("auto", "分析下600519")
        self.assertEqual(plain["alias"], "flash")
        self.assertEqual(plain["backend"], "deepseek-v4-flash")


class ChatModelPassthroughTest(unittest.TestCase):
    def test_normalize(self):
        # 内建别名小写归一；自定义模型保留原大小写透传（model 表 key 可含大写）
        self.assertEqual(normalize_chat_model("pro"), "pro")
        self.assertEqual(normalize_chat_model("FLASH"), "flash")
        self.assertEqual(normalize_chat_model(None), "auto")
        self.assertEqual(normalize_chat_model(""), "auto")
        self.assertEqual(normalize_chat_model("vision"), "vision")
        self.assertEqual(normalize_chat_model("nope"), "nope")
        self.assertEqual(normalize_chat_model("glm-5.3-flash"), "glm-5.3-flash")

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

    def test_unknown_model_rejected(self):
        # 自定义模型（含 vision）允许透传；不存在的模型返回 400
        res = self.client.post(
            "/api/chat",
            headers=self.headers,
            json={"message": "分析下600519", "model": "不存在的模型"},
        )
        self.assertEqual(res.status_code, 400, res.text)

    def test_custom_model_passthrough(self):
        # 自定义 model 值（model 表 key）不再被 Literal 422 拒绝；存在性校验 mock 通过
        captured = {}

        def fake_run(message, symbols=None, session_key=None, model="auto", **_kw):
            captured["model"] = model
            return {
                "job_id": "20260901-fake-job-model",
                "slug": "slug",
                "log_path": "/tmp/fake.log",
                "model": model,
            }

        with (
            patch("app.chat.start_chat_job", side_effect=fake_run),
            patch("app.llm._load_model", return_value={"key": "flash1"}),
        ):
            custom = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "分析下600519", "model": "flash1"},
            )
            self.assertEqual(custom.status_code, 202, custom.text)
            self.assertEqual(custom.json()["model"], "flash1")
            self.assertEqual(captured["model"], "flash1")

    def test_default_auto_and_explicit_pro(self):
        captured = {}

        def fake_run(message, symbols=None, session_key=None, model="auto", **_kw):
            captured["model"] = model
            captured["message"] = message
            return {
                # 同一测试会提交 auto 与 pro 两个任务；模拟生产端的唯一 job_id。
                "job_id": f"20260826-fake-job-model-{model}",
                "slug": "slug",
                "log_path": "/tmp/fake.log",
                "model": model,
            }

        with patch("app.chat.start_chat_job", side_effect=fake_run):
            auto = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "分析下600519"},
            )
            self.assertEqual(auto.status_code, 202, auto.text)
            self.assertEqual(auto.json()["model"], "flash")
            self.assertEqual(captured["model"], "flash")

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
