"""Prompt drafting API: all model, accounting and database I/O is mocked."""

import asyncio
import copy
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.automation import router
from app.automation_prompt_draft import SYSTEM_PROMPT, _enrich_item
from app.workflow.lowering import indicator_fields

CONTEXT = {
    "upstream": [
        {"type": "product", "symbol": "600519.SH", "name": "贵州茅台"},
        {
            "type": "indicator",
            "field": "last",
            "op": "between",
            "value": 1200,
            "value2": 1400,
        },
        {"type": "trigger", "intervalSec": 60, "dailyLimit": 3, "offHours": False},
    ]
}


class PromptDraftTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.dependency_overrides[get_current_user] = lambda: {"id": 7}
        self.client = self.enterContext(TestClient(self.app))
        self.llm = self.enterContext(
            patch(
                "app.automation_prompt_draft.chat_completion",
                new_callable=AsyncMock,
                return_value={
                    "content": "按材料汇报贵州茅台的当前读数，未取得的数据标注未核实。",
                    "finish_reason": "stop",
                    "usage": {
                        "input_tokens": 120,
                        "output_tokens": 35,
                        "cached_input_tokens": 20,
                    },
                },
            )
        )
        self.balance = self.enterContext(
            patch("app.points.get_balance", return_value=100)
        )
        # 跑前闸门读账户，不读 get_balance。本文件账务与库都是 mock。
        self.precheck = self.enterContext(
            patch("app.points.ensure_points_for_run")
        )
        self.resolve = self.enterContext(
            patch("app.chat.resolve_effective_model", return_value="chat-default")
        )
        self.charge = self.enterContext(
            patch("app.automation_runner.charge_llm_result")
        )
        self.conn = MagicMock()
        self.db = self.enterContext(patch("app.db.get_conn"))
        self.db.return_value.__enter__.return_value = self.conn

    def post(self, **updates):
        return self.client.post(
            "/api/automations/prompt-draft", json={"context": CONTEXT, **updates}
        )

    def material(self):
        return json.loads(self.llm.call_args.args[1][1]["content"])

    def upstream_of(self, kind):
        return [item for item in self.material()["upstream"] if item["type"] == kind]

    def test_generate_uses_chat_model_and_charges_provider_usage(self):
        response = self.post(node_id="prompt-1")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"draft": self.llm.return_value["content"]})
        self.resolve.assert_called_once()
        self.assertEqual(self.resolve.call_args.args[0], "auto")
        self.assertEqual(self.resolve.call_args.kwargs, {"user_id": 7})
        self.assertEqual(self.llm.call_args.args[0], "chat-default")
        messages = self.llm.call_args.args[1]
        for clause in (
            "未核实",
            "禁止编造",
            "≤300",
            "不要输出与监控无关的行情分析",
            "不执行监控",
            "形成分析意图",
            "中文名称",
            "不要输出字段代码或路径",
            "伦敦金现价",
        ):
            self.assertIn(clause, messages[0]["content"])
        material = self.material()
        self.assertEqual(self.upstream_of("indicator")[0]["field"], "last")
        self.assertEqual(self.upstream_of("product")[0]["symbol"], "600519.SH")
        self.assertEqual(self.upstream_of("trigger")[0]["intervalSec"], 60)
        self.assertIn("unit", self.upstream_of("indicator")[0]["indicator_definition"])
        args = self.charge.call_args.args
        self.assertEqual(args[0], 7)
        self.assertEqual(args[1]["usage"], self.llm.return_value["usage"])
        self.assertEqual(args[1]["model"], "chat-default")
        self.assertIn(messages[0]["content"], args[2])
        self.assertTrue(args[3].startswith("prompt-draft-"))
        self.db.assert_not_called()
        self.assertIn("upstream", material)

    def test_english_and_unique_billing_references(self):
        self.assertEqual(self.post(locale="en").status_code, 200)
        self.assertIn("Unverified", self.llm.call_args.args[1][0]["content"])
        first = self.charge.call_args.args[3]
        self.assertEqual(self.post().status_code, 200)
        self.assertNotEqual(first, self.charge.call_args.args[3])

    def test_requires_authentication(self):
        self.app.dependency_overrides.clear()
        response = self.post()
        self.assertEqual(response.status_code, 401)
        self.llm.assert_not_called()
        self.charge.assert_not_called()

    def test_task_is_scoped_to_current_user(self):
        self.conn.execute.return_value.fetchone.return_value = None
        self.assertEqual(self.post(task_id=42).status_code, 404)
        self.llm.assert_not_called()
        query, params = self.conn.execute.call_args.args
        self.assertIn("user_id", query)
        self.assertEqual(params, (42, 7))
        self.conn.execute.return_value.fetchone.return_value = {"id": 42, "user_id": 7}
        self.assertEqual(self.post(task_id=42).status_code, 200)

    def test_zero_balance_does_not_call_model(self):
        from app.points import InsufficientPointsError

        self.balance.return_value = 0
        self.precheck.side_effect = InsufficientPointsError(
            "预估消耗 20 点，当前余额 0 点，请充值后再试"
        )
        try:
            response = self.post()
            self.assertEqual(response.status_code, 402)
            self.assertEqual(response.json()["detail"]["code"], "insufficient_points")
            self.assertIn("预估消耗", response.json()["detail"]["message"])
            self.llm.assert_not_called()
            self.charge.assert_not_called()
        finally:
            self.precheck.side_effect = None

    def test_invalid_context_rejected_before_llm(self):
        bad_range = copy.deepcopy(CONTEXT)
        for item in bad_range["upstream"]:
            if item["type"] == "indicator":
                item["value2"] = 1000
        for context in (
            {},
            {"upstream": []},
            {"upstream": [{"type": "product"}]},
            {"upstream": [{"type": "product", "symbol": "x" * 9000}]},
            bad_range,
            {
                "upstream": [
                    {"type": "indicator", "field": "unknown", "op": "gt", "value": 1}
                ]
            },
            {
                "upstream": [
                    {
                        "type": "trigger",
                        "intervalSec": 1,
                        "dailyLimit": 3,
                        "offHours": False,
                    }
                ]
            },
            {"upstream": [{"type": "not_a_real_type", "scriptKey": "x"}]},
            {"product": CONTEXT["upstream"][0]},
        ):
            with self.subTest(context=context):
                self.assertEqual(self.post(context=context).status_code, 422)
        self.assertEqual(self.post(locale="fr").status_code, 422)
        self.llm.assert_not_called()

    def test_partial_context_is_supported(self):
        self.assertEqual(
            self.post(
                context={"upstream": [{"type": "product", "symbol": "600519.SH"}]}
            ).status_code,
            200,
        )

    def test_system_prompt_requires_chinese_indicator_names(self):
        for clause in (
            "中文名称",
            "不要输出字段代码或路径",
            "伦敦金现价",
            "金银比",
            "xau_usd",
            "XAUUSD",
        ):
            self.assertIn(clause, SYSTEM_PROMPT)

    def test_metal_indicator_enriches_chinese_label(self):
        expected = indicator_fields("metal")["xau_usd"]["label"]
        self.assertEqual(expected, "伦敦金现价")
        enriched = _enrich_item(
            {"type": "indicator", "field": "xau_usd", "op": "gt", "value": 2600}
        )
        self.assertEqual(enriched["indicator_definition"]["label"], expected)
        self.assertEqual(enriched["indicator_definition"]["unit"], "USD/oz")
        self.assertEqual(enriched["indicator_definition"]["type"], "number")

    def test_metal_indicator_payload_includes_definition_label(self):
        response = self.post(
            context={
                "upstream": [
                    {"type": "product", "symbol": "XAUUSD", "name": "伦敦金"},
                    {
                        "type": "indicator",
                        "field": "xau_usd",
                        "op": "gt",
                        "value": 2600,
                    },
                ]
            }
        )
        self.assertEqual(response.status_code, 200, response.text)
        definition = self.upstream_of("indicator")[0]["indicator_definition"]
        self.assertEqual(
            definition["label"], indicator_fields("metal")["xau_usd"]["label"]
        )
        self.assertEqual(definition["label"], "伦敦金现价")

    def test_data_script_upstream_includes_output_fields(self):
        response = self.post(
            context={
                "upstream": [{"type": "data_script", "scriptKey": "tech_snapshot"}]
            }
        )
        self.assertEqual(response.status_code, 200, response.text)
        script = self.upstream_of("data_script")[0]
        self.assertEqual(script["scriptKey"], "tech_snapshot")
        paths = {field["path"] for field in script["outputs"]}
        self.assertIn("last", paths)
        last = next(field for field in script["outputs"] if field["path"] == "last")
        self.assertEqual(last["label"], "最新价")
        self.assertEqual(last["labelEn"], "Last price")
        self.assertEqual(last["role"], "threshold")
        self.assertEqual(script.get("scriptTitle"), "技术指标快照")

    def test_model_failure_is_structured_and_does_not_leak_details(self):
        self.llm.side_effect = RuntimeError("secret upstream credentials")
        response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"]["code"], "prompt_draft_failed")
        self.assertNotIn("secret", response.text)
        self.charge.assert_not_called()

    def test_empty_and_truncated_responses_are_errors(self):
        for result, code in (
            ({"content": "  "}, "prompt_draft_empty"),
            (
                {"content": "半段正文", "finish_reason": "length"},
                "prompt_draft_incomplete",
            ),
        ):
            self.llm.return_value = result
            response = self.post()
            self.assertEqual(response.status_code, 502)
            self.assertEqual(response.json()["detail"]["code"], code)
        self.charge.assert_not_called()

    def test_timeout_cancels_llm_without_billing(self):
        cancelled = []

        async def slow(*args, **kwargs):
            try:
                await asyncio.sleep(5)
            finally:
                cancelled.append(True)

        self.llm.side_effect = slow
        with patch("app.automation_prompt_draft.PROMPT_DRAFT_TIMEOUT_SEC", 0.1):
            response = self.post()
        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()["detail"]["code"], "prompt_draft_timeout")
        self.assertTrue(cancelled)
        self.charge.assert_not_called()
