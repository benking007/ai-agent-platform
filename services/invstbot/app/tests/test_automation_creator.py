# -*- coding: utf-8 -*-
"""Task Creator JSON contract, deterministic fallback, and generate API."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_observability = tempfile.mkdtemp(prefix="myfund-creator-observability-")
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
_prev_observability = os.environ.get("MYFUND_OBSERVABILITY_DIR")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_OBSERVABILITY_DIR"] = _observability
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
    os.environ["MYFUND_OBSERVABILITY_DIR"] = _observability


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched
    if _prev_observability is None:
        os.environ.pop("MYFUND_OBSERVABILITY_DIR", None)
    else:
        os.environ["MYFUND_OBSERVABILITY_DIR"] = _prev_observability


from fastapi.testclient import TestClient  # noqa: E402

from app.automation_creator import (  # noqa: E402
    assemble_user_need,
    canonicalize_task_draft,
    compile_task_prompt,
    fallback_task_draft,
    fallback_task_draft_json,
    fallback_task_prompt,
    generate_task_prompt_bundle,
    invoke_creator_with_retry,
)
from app.db import init_db  # noqa: E402
from app.guides_files import guide_report_modules_for_request  # noqa: E402
from app.main import app  # noqa: E402


def _sv(value, source="user", confidence=1.0):
    return {"value": value, "source": source, "confidence": confidence}


TASK_DRAFT = {
    "schema_version": 1,
    "contract": "TaskDraft",
    "objective": _sv("判断茅台盘中是否发生值得关注的异动"),
    "scope": {
        "included": _sv(["盘中价格与成交异动"]),
        "excluded": _sv(["长期估值"]),
    },
    "universe": {
        "symbols": _sv(["600519"]),
        "semantics": _sv("仅分析该固定标的列表", "inferred", 0.95),
    },
    "schedule": {
        "type": _sv("interval"),
        "value": _sv("30m"),
        "timezone": _sv("Asia/Shanghai", "system_default", 1.0),
    },
    "dimensions": {
        "required": [
            {
                "question": "当前是否发生足以改变关注结论的盘中异动？",
                "source": "inferred",
                "confidence": 0.8,
            }
        ],
        "optional": [],
    },
    "completion_criteria": [_sv("明确异动是否发生及关键证据", "inferred", 0.8)],
    "output_contract": {
        "format": _sv("markdown", "system_default", 1.0),
        "skeleton": [],
        "template": _sv(None, None, 0.0),
    },
    "data_requirements": [_sv("盘中行情须注明时间、口径、单位与证据")],
    "parameters": [
        {
            "name": "通知渠道",
            "operator": None,
            "value": None,
            "unit": None,
            "source": None,
            "confidence": 0.0,
        }
    ],
    "thresholds": [],
    "unresolved": [
        {"field": "parameters.通知渠道", "reason": "用户未提供", "blocking": False}
    ],
    "clarification": None,
}
TASK_DRAFT_JSON = json.dumps(TASK_DRAFT, ensure_ascii=False)

REQ = {
    "name": "监测茅台异动",
    "description": "盘中异动解读",
    "task_type": "W1_WATCH_TIME",
    "symbols": ["600519"],
}


class AssembleAndExtractTests(unittest.TestCase):
    def test_assemble_covers_fields(self):
        text = assemble_user_need(REQ)
        self.assertIn("监测茅台异动", text)
        self.assertIn("盘中异动解读", text)
        self.assertIn("W1_WATCH_TIME", text)
        self.assertIn("600519", text)

        self.assertNotIn("工具目录", text)

    def test_extract_validates_and_canonicalizes_task_draft(self):
        parsed = canonicalize_task_draft(TASK_DRAFT_JSON)
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["objective"]["value"], TASK_DRAFT["objective"]["value"])
        self.assertIsNone(parsed["clarification"])

    def test_extract_malformed_marks_unresolved_instead_of_silent_pass(self):
        parsed = canonicalize_task_draft("好的，以下是任务提示词，但没有 JSON")
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertTrue(any(item["field"] == "$" for item in parsed["unresolved"]))
        self.assertEqual(parsed["clarification"]["field"], "objective")

    def test_extract_accepts_markdown_fence(self):
        parsed = canonicalize_task_draft(f"```json\n{TASK_DRAFT_JSON}\n```")

        self.assertEqual(parsed["objective"]["value"], TASK_DRAFT["objective"]["value"])

    def test_extract_accepts_prose_around_json(self):
        parsed = canonicalize_task_draft(f"以下是结果：\n{TASK_DRAFT_JSON}\n请查收。")

        self.assertEqual(parsed["objective"]["value"], TASK_DRAFT["objective"]["value"])

    def test_extract_balances_nested_braces_and_json_string_braces(self):
        draft = json.loads(TASK_DRAFT_JSON)
        draft["objective"] = _sv("核对嵌套 {口径} 与对象")
        parsed = canonicalize_task_draft(
            "prefix " + json.dumps(draft, ensure_ascii=False) + " suffix"
        )

        self.assertEqual(parsed["objective"]["value"], "核对嵌套 {口径} 与对象")

    def test_extract_missing_required_fields_become_unresolved(self):
        parsed = canonicalize_task_draft(
            json.dumps(
                {
                    "schema_version": 1,
                    "contract": "TaskDraft",
                    "objective": _sv("生成日报"),
                    "schedule": {
                        "type": _sv("daily"),
                        "value": _sv("18:00"),
                        "timezone": _sv("Asia/Shanghai", "system_default"),
                    },
                },
                ensure_ascii=False,
            )
        )
        fields = {item["field"] for item in parsed["unresolved"]}
        self.assertIn("dimensions", fields)
        self.assertIn("completion_criteria", fields)
        self.assertIsNone(parsed["clarification"])

    def test_dimension_must_be_a_report_question(self):
        draft = json.loads(TASK_DRAFT_JSON)
        draft["dimensions"]["required"] = [
            {"question": "price", "source": "user", "confidence": 1.0}
        ]
        parsed = canonicalize_task_draft(json.dumps(draft, ensure_ascii=False))

        self.assertEqual(parsed["dimensions"]["required"], [])
        self.assertTrue(
            any(
                item["field"] == "dimensions.required[0]"
                for item in parsed["unresolved"]
            )
        )

    def test_question_with_intermediate_question_mark_is_preserved(self):
        draft = json.loads(TASK_DRAFT_JSON)
        draft["dimensions"]["required"] = [
            {
                "question": "当前有哪些相关新闻？逐条给出时间、来源与要点",
                "source": "user",
                "confidence": 1.0,
            }
        ]

        parsed = canonicalize_task_draft(json.dumps(draft, ensure_ascii=False))

        self.assertEqual(len(parsed["dimensions"]["required"]), 1)

    def test_news_contract_preserves_creator_dimensions_without_fixed_cross_check(self):
        draft = json.loads(TASK_DRAFT_JSON)
        draft["objective"] = _sv("收集第一手关于金银的新闻")
        draft["universe"]["symbols"] = _sv(None, None, 0.0)
        draft["universe"]["semantics"] = _sv("贵金属新闻主题", "inferred", 0.85)
        draft["dimensions"]["required"] = [
            {
                "question": "运行日当天有哪些金银新闻？逐条给出时间、来源与要点",
                "source": "user",
                "confidence": 1.0,
            }
        ]

        parsed = canonicalize_task_draft(json.dumps(draft, ensure_ascii=False))
        questions = [item["question"] for item in parsed["dimensions"]["required"]]

        self.assertEqual(
            questions,
            ["运行日当天有哪些金银新闻？逐条给出时间、来源与要点"],
        )
        self.assertFalse(any("行情" in item for item in questions))
        criteria = "\n".join(item["value"] for item in parsed["completion_criteria"])
        requirements = "\n".join(item["value"] for item in parsed["data_requirements"])
        self.assertIn("当日无", criteria)
        self.assertIn("不得用运行日前一日", criteria)
        self.assertIn("运行日当日新闻", requirements)
        self.assertIn("时间窗", requirements)
        self.assertIn("搜索关键词", requirements)


class GenerateTaskPromptTests(unittest.TestCase):
    @patch("app.automation_runner.invoke_agent")
    def test_retry_exposes_structured_format_quality(self, mock_ask):
        mock_ask.side_effect = [
            {"ok": True, "answer": "{bad json", "error": ""},
            {"ok": True, "answer": TASK_DRAFT_JSON, "error": ""},
        ]

        result = invoke_creator_with_retry("生成任务")

        self.assertTrue(result["ok"])
        self.assertEqual(
            result["_creator_quality"],
            {
                "llm_response_count": 2,
                "format_failure_count": 1,
                "final_format_failed": False,
                "retry_attempted": True,
            },
        )

    @patch("app.automation_runner.invoke_agent")
    def test_success_task_draft_and_role(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": TASK_DRAFT_JSON, "error": ""}
        bundle = generate_task_prompt_bundle(REQ)
        self.assertEqual(bundle["task_draft"]["contract"], "TaskDraft")
        self.assertEqual(
            bundle["task_draft"]["universe"]["symbols"]["value"], ["600519"]
        )
        self.assertIn("## 执行指引", bundle["prompt"])
        self.assertIn("## 汇报指引", bundle["prompt"])
        self.assertFalse(bundle["prompt"].lstrip().startswith("{"))
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "creator")
        self.assertIsNone(mock_ask.call_args.kwargs.get("backend"))

    @patch("app.automation_runner.invoke_agent")
    def test_free_form_is_rejected_into_unresolved_contract(self, mock_ask):
        answer = "直接执行这项自由任务：" + ("保留上下文" * 100)
        mock_ask.return_value = {"ok": True, "answer": answer, "error": ""}
        bundle = generate_task_prompt_bundle(REQ)
        parsed = bundle["task_draft"]
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["objective"]["value"], REQ["description"])
        self.assertTrue(any(item["field"] == "$" for item in parsed["unresolved"]))
        self.assertNotIn(answer, bundle["prompt"])
        self.assertEqual(mock_ask.call_count, 2)

    @patch("app.automation_runner.invoke_agent")
    def test_malformed_json_is_repaired_once_before_fallback(self, mock_ask):
        mock_ask.side_effect = [
            {"ok": True, "answer": "{bad json", "error": ""},
            {"ok": True, "answer": TASK_DRAFT_JSON, "error": ""},
        ]

        bundle = generate_task_prompt_bundle(REQ)

        self.assertEqual(
            bundle["task_draft"]["objective"]["value"],
            TASK_DRAFT["objective"]["value"],
        )
        self.assertEqual(mock_ask.call_count, 2)
        self.assertIn("上一轮原始输出", mock_ask.call_args.args[0])

    @patch("app.automation_runner.invoke_agent")
    def test_malformed_json_twice_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": "{bad json", "error": ""}

        bundle = generate_task_prompt_bundle({**REQ, "task_id": 73})

        self.assertEqual(bundle["task_draft"]["objective"]["value"], REQ["description"])
        self.assertTrue(
            any(item["field"] == "$" for item in bundle["task_draft"]["unresolved"])
        )
        self.assertEqual(mock_ask.call_count, 2)
        records = [
            json.loads(line)
            for line in (Path(_observability) / "creator_quality.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        event = next(item for item in reversed(records) if item.get("task_id") == 73)
        self.assertEqual(event["format_failure_count"], 2)
        self.assertEqual(event["llm_response_count"], 2)
        self.assertTrue(event["fallback_hit"])
        self.assertGreaterEqual(event["required_question_count"], 1)

    @patch("app.automation_runner.invoke_agent")
    def test_timeout_falls_back_to_template(self, mock_ask):
        mock_ask.side_effect = RuntimeError("timeout")
        parsed = generate_task_prompt_bundle(REQ)["task_draft"]
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["universe"]["symbols"]["value"], ["600519"])
        self.assertEqual(parsed["objective"]["source"], "user")
        self.assertEqual(parsed["clarification"]["field"], "schedule")

    @patch("app.automation_runner.invoke_agent")
    def test_nonzero_exit_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "exit=2"}
        parsed = generate_task_prompt_bundle(REQ)["task_draft"]
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertTrue(parsed["completion_criteria"])

    @patch("app.automation_runner.invoke_agent")
    def test_ok_false_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "model down"}
        parsed = generate_task_prompt_bundle(REQ)["task_draft"]
        self.assertTrue(
            any(item["name"] == "通知渠道" for item in parsed["parameters"])
        )

    @patch("app.automation_runner.invoke_agent")
    def test_empty_answer_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": "   ", "error": ""}
        parsed = generate_task_prompt_bundle(REQ)["task_draft"]
        self.assertEqual(parsed["universe"]["symbols"]["value"], ["600519"])
        self.assertTrue(parsed["completion_criteria"])

    def test_fallback_never_empty(self):
        parsed = fallback_task_draft({"name": "x"})
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["objective"]["source"], "inferred")
        self.assertTrue(parsed["unresolved"])

    def test_asset_research_fallback_compiles_measurable_goal_dimensions(self):
        objective = "全面分析股票 600519 的基本面、估值和主要风险"
        parsed = fallback_task_draft(
            {
                "name": "茅台深度研究",
                "description": objective,
                "symbols": ["600519"],
            }
        )
        questions = [item["question"] for item in parsed["dimensions"]["required"]]
        guide_dimensions = [
            item["label"]
            for item in guide_report_modules_for_request("stock", objective)
        ]

        self.assertTrue(guide_dimensions)
        self.assertEqual(len(questions), len(guide_dimensions))
        self.assertTrue(
            all(
                any(label in question for question in questions)
                for label in guide_dimensions
            )
        )

    def test_gold_news_fallback_has_topic_semantics_and_specific_dimensions(self):
        objective = "收集第一手关于金银的新闻"
        parsed = fallback_task_draft(
            {
                "name": "金银新闻",
                "description": objective,
            }
        )
        questions = [item["question"] for item in parsed["dimensions"]["required"]]
        guide_dimensions = [
            item["label"]
            for item in guide_report_modules_for_request("gold", objective)
        ]

        self.assertIn("新闻主题", parsed["universe"]["semantics"]["value"])
        self.assertTrue(guide_dimensions)
        self.assertTrue(
            all(
                any(label in question for question in questions)
                for label in guide_dimensions
            )
        )
        self.assertTrue(
            all(
                item["source"] == "system_default"
                for item in parsed["dimensions"]["required"]
            )
        )
        self.assertTrue(
            all(item["confidence"] == 1.0 for item in parsed["dimensions"]["required"])
        )
        self.assertIn("当日无", parsed["completion_criteria"][0]["value"])

    def test_unknown_news_fallback_uses_topic_semantics(self):
        parsed = fallback_task_draft(
            {"name": "专题新闻", "description": "收集未登记主题的最新新闻"}
        )

        self.assertIn("新闻主题", parsed["universe"]["semantics"]["value"])
        self.assertEqual(len(parsed["dimensions"]["required"]), 1)
        self.assertIn(
            "收集未登记主题的最新新闻",
            parsed["dimensions"]["required"][0]["question"],
        )
        self.assertTrue(
            any("generic_fallback" in item["reason"] for item in parsed["unresolved"])
        )

    def test_named_company_without_code_does_not_get_asset_dimensions(self):
        parsed = fallback_task_draft(
            {
                "name": "一致预期",
                "description": "分析中际旭创机构一致预期与盈利预测",
            }
        )
        questions = "\n".join(
            item["question"] for item in parsed["dimensions"]["required"]
        )

        self.assertIn("机构一致预期", questions)
        for forbidden in ("持仓结构", "风格", "集中度", "供需", "政策", "风险", "失效"):
            self.assertNotIn(forbidden, questions)

    def test_fallback_provenance_priority_is_explicit(self):
        parsed = fallback_task_draft(
            {
                "name": "日报",
                "description": "回答用户关心的风险变化",
                "template_prompt": "只覆盖组合风险",
                "schedule_type": "daily",
                "schedule_value": "18:00",
                "timezone": "Asia/Shanghai",
            }
        )
        self.assertEqual(parsed["objective"]["source"], "user")
        self.assertEqual(parsed["data_requirements"][0]["source"], "template")
        self.assertEqual(parsed["schedule"]["timezone"]["source"], "system_default")
        self.assertEqual(parsed["output_contract"]["skeleton"], [])

    def test_markdown_prompt_custom_output_contract_overrides_loose_default(self):
        draft = fallback_task_draft(
            {
                **REQ,
                "required_dimensions": ["异动是否成立"],
                "output_contract": {
                    "format": "markdown",
                    "skeleton": ["一分钟结论", "触发卡片", "反例清单"],
                    "template": "# 盘中雷达\n> 信号：{{signal}}",
                    "style": "像基金经理晨会，简洁但不省略风险",
                },
            }
        )
        prompt = compile_task_prompt(draft)
        self.assertIn("## 执行指引", prompt)
        self.assertIn("## 汇报指引", prompt)
        self.assertIn("一分钟结论 → 触发卡片 → 反例清单", prompt)
        self.assertIn("# 盘中雷达", prompt)
        self.assertIn("像基金经理晨会，简洁但不省略风险", prompt)
        self.assertNotIn("没有固定四段骨架", prompt)

    def test_no_custom_output_uses_loose_default_without_legacy_skeleton(self):
        prompt = fallback_task_prompt(REQ)
        self.assertIn("没有固定四段骨架", prompt)
        self.assertNotIn("核心结论 → 关键依据", prompt)
        self.assertEqual(
            json.loads(fallback_task_draft_json(REQ))["output_contract"]["skeleton"],
            [],
        )

    def test_default_report_guidance_is_narrative_and_de_patterned(self):
        prompt = fallback_task_prompt(REQ)
        self.assertIn("为主线", prompt)
        self.assertIn("反模式", prompt)
        self.assertIn("child_xx", prompt)
        self.assertIn("据 X 公告/数据", prompt)
        self.assertIn("没有固定四段骨架", prompt)
        self.assertNotIn("关键结论标明", prompt)

    def test_compile_task_prompt_binds_explicit_run_context(self):
        draft = fallback_task_draft(
            {
                "name": "金银新闻",
                "description": "收集第一手关于金银的新闻",
                "schedule_type": "daily",
                "schedule_value": "18:00",
            }
        )

        prompt = compile_task_prompt(
            draft,
            run_context={
                "timezone": "Asia/Shanghai",
                "run_date": "2026-09-05",
                "window_start": "2026-09-05T00:00:00+08:00",
                "window_end": "2026-09-05T18:00:00+08:00",
            },
        )

        self.assertIn("### 本次运行上下文", prompt)
        self.assertIn("2026-09-05T00:00:00+08:00", prompt)
        self.assertIn("陈旧数据不得写成当日事实", prompt)
        self.assertNotIn("{{run_date}}", prompt)


class GenerateApiUsesCreatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "creator_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "creator_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}

    @patch("app.automation_runner.invoke_agent")
    def test_generate_api_invokes_creator_role(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": TASK_DRAFT_JSON, "error": ""}
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={
                "name": "监测茅台异动",
                "description": "盘中异动",
                "task_type": "W1_WATCH_TIME",
                "symbols": ["600519"],
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertIn("## 执行指引", body["prompt"])
        self.assertIn("## 汇报指引", body["prompt"])
        self.assertEqual(body["task_draft"]["contract"], "TaskDraft")
        self.assertEqual(body["task_draft"]["universe"]["symbols"]["value"], ["600519"])
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "creator")
        listed = self.client.get("/api/automations", headers=self.headers).json()
        self.assertFalse(any(r.get("name") == "监测茅台异动" for r in listed))

    @patch("app.automation_runner.invoke_agent")
    def test_generate_api_never_500_on_failure(self, mock_ask):
        mock_ask.side_effect = RuntimeError("boom")
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={"name": "永不500", "task_type": "W6_SCHEDULED_REPORT"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertIn("## 执行指引", body["prompt"])
        self.assertTrue(body["task_draft"]["completion_criteria"])

    def test_generate_zero_balance_is_402(self):
        from app.db import get_conn
        from app.tests import set_points_balance

        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?",
                ("creator_owner",),
            ).fetchone()
        user_id = int(row["id"])
        set_points_balance(user_id, 0)
        try:
            res = self.client.post(
                "/api/automations/generate",
                headers=self.headers,
                json={"name": "零余额", "task_type": "W6_SCHEDULED_REPORT"},
            )
            self.assertEqual(res.status_code, 402, res.text)
            body = res.json()
            self.assertEqual(body["code"], "insufficient_points")
            self.assertIn("预估消耗", str(body["detail"]))
            self.assertIn("当前余额 0", str(body["detail"]))
        finally:
            set_points_balance(user_id, 10000)

    @patch("app.automation_runner.invoke_agent")
    def test_generate_api_accepts_arbitrary_task_type(self, mock_ask):
        custom = json.loads(TASK_DRAFT_JSON)
        custom["objective"] = _sv("每周汇总我关心的开源项目变化")
        mock_ask.return_value = {
            "ok": True,
            "answer": json.dumps(custom, ensure_ascii=False),
            "error": "",
        }
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={"name": "开源周报", "task_type": "CUSTOM_GITHUB_DIGEST"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertIn("每周汇总我关心的开源项目变化", body["prompt"])
        self.assertEqual(
            body["task_draft"]["objective"]["value"],
            "每周汇总我关心的开源项目变化",
        )


if __name__ == "__main__":
    unittest.main()


def test_create_no_longer_calls_generate(monkeypatch):
    """create 不再同步 generate；无 prompt 也直接落库 building。"""
    from unittest.mock import MagicMock, patch
    import sys

    sys.path.insert(0, ".")
    from app.automation import AutomationCreate

    fake_user = {"id": 9999}

    import app.automation as auto_mod

    with (
        patch.object(auto_mod, "Depends", lambda x: fake_user),
        patch.object(
            auto_mod,
            "insert_automation",
            MagicMock(return_value={"id": 1, "status": "building"}),
        ),
        patch("app.build_service.submit_build") as mock_submit,
        patch("app.automation_creator.generate_task_prompt") as mock_gen,
    ):
        body = AutomationCreate(
            name="兜底测试",
            description="无 prompt 创建",
            task_type="W3_CONDITION",
            schedule_type="interval",
            schedule_value="30m",
            prompt="",
        )
        result = auto_mod.create_automation(body, fake_user)
        mock_gen.assert_not_called()
        mock_submit.assert_called_once_with(1)
        assert result["id"] == 1
