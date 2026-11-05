"""Internal envelopes are prose inputs, never raw reader-facing contracts."""
from __future__ import annotations

import copy
import json
import sys
import unittest
from unittest.mock import patch

from app.agent_orchestrator import _child_result_contract, _report_materials, _run_report_harness
from app.agent_types import AgentResult, _empty_usage
from app.automation_public_text import prepare_public_artifact_text
from app.mybot_public_delivery import public_run_text
from app.mybot_public_response import sanitize_public_response
from app.orchestration_core import TokenBudget, UsageAccumulator, report_body_contains_internal_reference, sanitize_report_body
from app.report_contract_text import project_internal_contract_json


def contract():
    return {"schema_version": 1,
            "dimension_contracts": [{"id": "dim_us", "question": "美股走势"},
                                    {"id": "dim_gold", "question": "黄金走势"}],
            "answers": [{"dimension_id": "dim_us", "answer": '标普指数为5123.45，情景为"{中性}"。', "status": "answered"},
                        {"dimension_id": "dim_gold", "answer": "黄金样本为2026-11-05的2700.50美元。", "status": "partial"}],
            "coverage": {"covered_dimensions": ["美股走势"], "missing_dimensions": ["黄金波动区间"]},
            "summary": "美股与黄金的驱动不同，应分开判断。",
            "claims": [{"dimension": "黄金走势", "kind": "inference", "statement": "利率下降可能支持黄金。", "as_of": "2026-11-05",
                        "reasoning_chain": ["实际利率由1.8%降至1.5%。"], "would_change_if": "实际利率重回2.0%。"}],
            "gaps": []}


class ReportContractPublicationTests(unittest.TestCase):
    def test_materials_project_answers_and_coverage_without_mutating_evidence_gate(self):
        source = contract()
        facts = [{"kind": "research_finding", "statement": "价格5123.45，来源为交易所，日期2026-11-05。"}]
        gate = {"usable_results": [{"public_label": "跨市场研究", "objective": "比较两类资产",
            "coverage": source["coverage"], "answers": [{**answer, "question": question["question"]}
                for answer, question in zip(source["answers"], source["dimension_contracts"])],
            "facts": facts, "material": json.dumps(source, ensure_ascii=False, indent=4)}]}
        before = copy.deepcopy(gate)
        material = _report_materials(gate)[0]
        self.assertEqual(gate, before)
        self.assertEqual(material["facts"], facts)
        self.assertNotIn("answers", material)
        self.assertNotIn("coverage", material)
        for field in ("research_notes", "full_material"):
            self.assertIn("5123.45", material[field])
            self.assertIn("2700.50", material[field])
            self.assertIn("部分回答", material[field])
            self.assertIn("黄金波动区间", material[field])
            self.assertNotIn("dimension_id", material[field])
            self.assertNotIn("dim_us", material[field])

    def test_bare_pretty_envelope_and_ask_user_become_prose_at_public_boundary(self):
        raw = "## 跨市场结论\n" + json.dumps(contract(), ensure_ascii=False, indent=4)
        raw += '\n\n{"ask_user":{"question":"需要比较哪个时段？","choices":["一年","三年"],"allow_custom":true}}'
        table = "\n\n| 标的 | 数值 |\n| --- | --- |\n| 黄金 | 2700.50 |"
        raw += table
        shown = public_run_text(raw)
        for forbidden in ("schema_version", "dimension_contracts", "dimension_id", '"answers"', '"ask_user"', "dim_us"):
            self.assertNotIn(forbidden, shown.text)
        for business in ("5123.45", "2700.50", "2026-11-05", "1.8%", "1.5%", "2.0%", '"{中性}"', "部分回答", "黄金波动区间", "需要比较哪个时段？", "- 三年", table):
            self.assertIn(business, shown.text)
        self.assertIn("internal_contract", shown.issue_categories)
        self.assertEqual(sanitize_public_response(shown.text).text, shown.text)
        self.assertFalse(report_body_contains_internal_reference(prepare_public_artifact_text(raw)))

    def test_internal_child_json_is_still_parsed_before_public_projection(self):
        source = contract()
        source["claims"] = [{"dimension": "美股走势", "kind": "research_finding",
                             "statement": "标普指数5123.45，2026-11-05的收盘数值。"}]
        raw = json.dumps(source, ensure_ascii=False)
        # The shared sanitizer also serves _public_text before child parsing.
        self.assertEqual(json.loads(sanitize_report_body(raw)), source)
        parsed = _child_result_contract({"named_dimensions": ["美股走势", "黄金走势"],
            "dimension_contracts": source["dimension_contracts"]},
            AgentResult(answer=raw, tool_calls=["fin_data_query"]), status="partial", elapsed_ms=10)
        self.assertEqual([item["dimension_id"] for item in parsed["answers"]], ["dim_us", "dim_gold"])
        self.assertEqual([{key: item[key] for key in ("id", "question")} for item in parsed["dimension_contracts"]],
                         source["dimension_contracts"])
        self.assertEqual(parsed["facts"][0]["statement"], source["claims"][0]["statement"])
        self.assertEqual(parsed["coverage"]["covered_dimensions"], ["美股走势"])
        for status in ("success", "partial"):
            actual_envelope = {**parsed, "status": status}
            encoded = json.dumps(actual_envelope, ensure_ascii=False)
            projected = project_internal_contract_json(encoded)
            self.assertIn("5123.45", projected)
            self.assertIn("2700.50", projected)
            self.assertNotIn("dimension_id", projected)
            self.assertNotIn('"status"', projected)
            self.assertEqual(project_internal_contract_json(json.dumps(
                {**actual_envelope, "user_price": 123.45}, ensure_ascii=False)),
                json.dumps({**actual_envelope, "user_price": 123.45}, ensure_ascii=False))

    def test_legitimate_json_arrays_nested_data_and_similar_names_remain_byte_exact(self):
        values = [
            {"schema_version": 1, "price": 2700.50, "answers": ["上涨", "下跌"]},
            {"answers": [{"question": "利润增长？", "answer": "5.5%", "status": "answered"}]},
            {"answers": [{"dimension_id": "market", "answer": "5123.45", "status": "answered"}]},
            {"schema_version": 1, "dimension_contracts": "用户字段", "answers": {"A": 12.5}},
            {**contract(), "user_price": 123.45},
            {"example": contract()}, [contract()],
            {"ask_user": "业务系统字段", "price": 2700.50},
        ]
        for value in values:
            for indent in (None, 4):
                raw = json.dumps(value, ensure_ascii=False, indent=indent)
                with self.subTest(raw=raw):
                    self.assertEqual(project_internal_contract_json(raw), raw)
                    self.assertEqual(sanitize_public_response(raw).text, raw)

    def test_fenced_indented_inline_and_opaque_examples_are_not_executed_or_removed(self):
        raw = json.dumps(contract(), ensure_ascii=False)
        examples = ["```json\n" + raw + "\n```", "~~~json\n" + raw + "\n~~~",
                    "    " + raw, "接口格式示例：`" + raw + "`。",
                    "<!--library_page " + raw + "-->"]
        for text in examples:
            with self.subTest(text=text):
                self.assertEqual(project_internal_contract_json(text), text)
                self.assertEqual(sanitize_public_response(text).text, text)

    def test_multiple_bare_questions_and_nullable_optional_contract_fields_are_safe(self):
        question = '{"ask_user":{"question":"请选择研究时段。"}}'
        raw = question + "\n" + question
        self.assertEqual(project_internal_contract_json(raw), "请选择研究时段。\n请选择研究时段。")
        nullable = {"schema_version": 1, "dimension_contracts": None,
                    "answers": contract()["answers"], "claims": None}
        self.assertIn("5123.45", project_internal_contract_json(json.dumps(nullable, ensure_ascii=False)))

    def test_decoder_numeric_and_depth_limits_preserve_unknown_outer_json(self):
        nested = json.dumps(contract(), ensure_ascii=False)
        # This is legal JSON; CPython's default decoder caps integer digits.
        source = '{"price":' + "9" * 5000 + ',"example":' + nested + '}'
        self.assertEqual(project_internal_contract_json(source), source)
        depth = sys.getrecursionlimit() + 20
        source = "[" * depth + nested + "]" * depth
        self.assertEqual(project_internal_contract_json(source), source)


class ReportHarnessContractPublicationTests(unittest.IsolatedAsyncioTestCase):
    async def render(self, answer, *, error=None):
        with patch("app.agent_orchestrator.run_agent", return_value=AgentResult(
                answer=answer, finish_reason="stop", error=error)) as provider:
            result = await _run_report_harness("synthetic", "分析风险", {}, history=None,
                context={"_chat_gate_config": {"orchestration_report_max_attempts": 1}},
                role="invest", persona=None, symbols=None, max_iter=1,
                budget=TokenBudget(500_000, 100_000), usage=_empty_usage(),
                usage_ledger=UsageAccumulator(), events=[], on_event=None)
        return result, provider

    async def test_actual_writer_boundary_unwraps_contract_before_unchanged_body_validation(self):
        raw = "# 跨市场结论\n应分别判断美股与黄金的风险。\n\n" + json.dumps(contract(), ensure_ascii=False)
        (body, method, _, error), provider = await self.render(raw)
        provider.assert_awaited_once()
        self.assertEqual(method, "harness")
        self.assertIsNone(error)
        self.assertIn("5123.45", body)
        self.assertIn("2700.50", body)
        self.assertNotIn("schema_version", body)
        self.assertNotIn("dimension_id", body)

    async def test_projection_does_not_promote_failed_or_process_only_writer_to_valid_report(self):
        (body, _, _, error), _ = await self.render('{"ask_user":{"question":"需要哪个时段？"}}')
        self.assertFalse(body)
        self.assertTrue(error)
        (body, _, _, error), _ = await self.render(json.dumps(contract(), ensure_ascii=False), error="failed")
        self.assertFalse(body)
        self.assertTrue(error)


if __name__ == "__main__":
    unittest.main()
