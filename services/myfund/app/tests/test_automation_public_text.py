"""Automation policy loading and reader-facing fallback regressions."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app import agent_prompts
from app.automation_orchestrator_finalizer import (
    _emergency_report,
    _existing_child_evidence,
    force_finalize,
)
from app.automation_parent_supplement import render_supplement_section
from app.automation_public_text import (
    business_text,
    prepare_public_artifact_text,
    public_artifact_has_body,
    strip_leading_process_preamble,
)
from app.orchestration_core import UsageAccumulator

LEAK_RE = re.compile(
    r"主代理|子代理|子\s*Agent|编排|轮次|第\s*\d+\s*轮|工具调用|工具名|"
    r"预算|tokens?|evidence|checkpoint|\bgaps?\b|tool_evidence_empty|"
    r"result\.json|受信磁盘|确定性校验|最终化原因|待核验|ERR_\d+",
    re.IGNORECASE,
)


class AutomationPolicyTests(unittest.TestCase):
    def test_all_parent_stages_prepend_full_editable_policy(self):
        policy = (
            (agent_prompts.SERVICE_DIR / "AGENTS.automation.md").read_text().strip()
        )
        for stage in ("plan", "verdict", "synthesis", "evaluate", "finalize", None):
            with self.subTest(stage=stage):
                self.assertTrue(
                    agent_prompts.automation_parent_prompt(stage).startswith(
                        policy + "\n\n"
                    )
                )

    def test_policy_missing_or_unreadable_fails_closed(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(agent_prompts, "SERVICE_DIR", Path(tmp)),
        ):
            for stage in ("plan", "verdict", "synthesis"):
                with (
                    self.subTest(stage=stage),
                    self.assertRaisesRegex(
                        agent_prompts.AgentsConstraintsError, "AGENTS.automation.md"
                    ),
                ):
                    agent_prompts.automation_parent_prompt(stage)
            with self.assertRaises(agent_prompts.AgentsConstraintsError):
                agent_prompts.resolve_system_prompt(
                    "summarize", mode="automation_notification"
                )
            (Path(tmp) / "AGENTS.automation.md").mkdir()
            with self.assertRaises(agent_prompts.AgentsConstraintsError):
                agent_prompts.automation_parent_prompt("synthesis")

    def test_notification_and_final_distill_policy_leave_chat_unchanged(self):
        policy = agent_prompts.load_automation_constraints()
        self.assertEqual(
            agent_prompts.resolve_system_prompt("summarize"),
            agent_prompts.SUMMARIZE_SYSTEM_PROMPT,
        )
        self.assertEqual(
            agent_prompts.resolve_system_prompt(
                "summarize", mode="automation_notification"
            ),
            policy + "\n\n" + agent_prompts.SUMMARIZE_SYSTEM_PROMPT,
        )
        self.assertTrue(
            agent_prompts.resolve_system_prompt(
                "distill", mode="automation_finalization"
            ).startswith(policy + "\n\n")
        )
        self.assertIn("## 四、正文纯净性（硬约束）", policy)
        self.assertIn(
            "I have everything needed. Writing the report now.",
            policy,
        )
        for prompt in (
            agent_prompts.EXECUTOR_SYSTEM_PROMPT,
            agent_prompts.DISTILL_SYSTEM_PROMPT,
            agent_prompts.AUTOMATION_PARENT_SYNTHESIS_PROMPT,
        ):
            with self.subTest(prompt=prompt[:40]):
                self.assertIn(agent_prompts.PUBLIC_ARTIFACT_PURITY_RULE, prompt)


class AutomationPublicTextTests(unittest.TestCase):
    def setUp(self):
        self.fact = {
            "fact": "黄金最新成交价",
            "subject": "黄金",
            "metric": "最新成交价",
            "value": 810.5,
            "unit": "元/克",
            "source": "腾讯行情",
            "as_of": "2026-09-10 15:00",
            "scope": "最新成交价，不含手续费",
        }

    def test_supplement_keeps_source_value_time_and_scope_without_mechanisms(self):
        section = render_supplement_section([self.fact], [])
        self.assertTrue(section.startswith("## 补充核实数据"))
        for value in ("810.5", "元/克", "腾讯行情", "2026-09-10 15:00", "不含手续费"):
            self.assertIn(value, section)
        self.assertNotRegex(section, LEAK_RE)
        poisoned = {
            **self.fact,
            "scope": "最新成交价；主代理工具调用 token evidence 编排轮次。",
        }
        section = render_supplement_section([poisoned], [])
        self.assertIn("810.5", section)
        self.assertIn("最新成交价", section)
        self.assertNotRegex(section, LEAK_RE)

    def test_unverified_material_does_not_expose_tools_or_diagnostics(self):
        section = render_supplement_section(
            [],
            [
                {
                    "tool": "read_run_file",
                    "source": "朝阳永续",
                    "preview": "主代理通过 X 取得材料 tool_evidence_empty",
                },
                {"tool": "web_quote", "source": "腾讯行情"},
                {"tool": "secret_tool", "failed": True},
            ],
        )
        self.assertIn("朝阳永续", section)
        self.assertIn("腾讯行情", section)
        self.assertIn("暂不能据此作出判断", section)
        self.assertNotRegex(section, LEAK_RE)

    def test_emergency_formats_hide_diagnostics_and_gap_ids(self):
        gaps = [
            {
                "gap_id": "gap_42",
                "dimension": "产品价差",
                "description": "tool_evidence_empty：子 Agent 预算 token 用尽，ERR_401",
            },
            {"gap_id": "gap_43", "description": "checkpoint result.json evidence"},
        ]
        results = [
            {"status": "partial", "facts": [self.fact], "summary": "主代理补充核验。"}
        ]
        original = json.dumps(gaps, ensure_ascii=False)
        for kind in ("report", "table", "structured", "rule_output"):
            with self.subTest(kind=kind):
                report = _emergency_report(
                    results,
                    gaps,
                    [],
                    reason="token budget exhausted ERR_401",
                    required_dimensions=["产品价差"],
                    output_contract={"artifact_type": kind},
                )
                self.assertIn("产品价差", report)
                self.assertIn("810.5", report)
                self.assertIn("腾讯行情", report)
                self.assertIn("2026-09-10 15:00", report)
                self.assertNotRegex(report, LEAK_RE)
                if kind == "structured":
                    self.assertIn("待补事项", json.loads(report))
        self.assertEqual(json.dumps(gaps, ensure_ascii=False), original)

    def test_business_clauses_survive_diagnostic_filter(self):
        text = "现价810.5元。主代理调用 web_quote，tool_evidence_empty。报价日期2026-09-10。"
        result = business_text(text)
        self.assertIn("810.5元", result)
        self.assertIn("2026-09-10", result)
        self.assertNotRegex(result, LEAK_RE)

    def test_zero_observations_are_preserved(self):
        section = render_supplement_section([{**self.fact, "value": 0}], [])
        self.assertIn("：0 元/克", section)

    def test_recovered_material_keeps_business_fields_and_leaves_audit_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            child = Path(tmp) / "children/round_1/child_01"
            child.mkdir(parents=True)
            payload = {
                "facts": [self.fact],
                "diagnostic": {"tool_evidence_empty": True},
                "errors": ["子代理 token checkpoint ERR_401"],
                "summary": "主代理工具调用失败。腾讯行情报价尚待确认。",
            }
            path = child / "result.json"
            path.write_text(json.dumps(payload, ensure_ascii=False))
            report = "\n".join(_existing_child_evidence(tmp))
            self.assertIn("腾讯行情", report)
            self.assertIn("810.5", report)
            self.assertIn("2026-09-10 15:00", report)
            self.assertNotRegex(report, LEAK_RE)
            self.assertEqual(json.loads(path.read_text()), payload)

    def test_generated_mechanism_leak_falls_back_before_publication(self):
        async def exercise():
            for leak in (
                "主代理补充核验",
                "子 Agent 编排轮次",
                "预算 token evidence",
                "tool_evidence_empty",
            ):
                calls = []

                async def invoke(_prompt, calls=calls, leak=leak, **kwargs):
                    calls.append(kwargs)
                    if kwargs.get("role") == "distill":
                        return {
                            "ok": True,
                            "answer": "# 行情分析\n\n部分数据当日未能取得，暂不能确认价格方向。",
                        }
                    return {
                        "ok": True,
                        "answer": f"# 行情分析\n\n当前价格尚不能确认。{leak}。",
                    }

                result = await force_finalize(
                    usable_results=[],
                    unresolved_gaps=[],
                    conflicts=[],
                    invoke=invoke,
                    user_id=1,
                    context={},
                    deadline_monotonic=time.monotonic() + 10,
                    usage=UsageAccumulator(),
                    reason="internal_reason",
                )
                self.assertEqual(result["method"], "distill")
                self.assertNotRegex(result["report"], LEAK_RE)
                self.assertEqual(calls[-1]["mode"], "automation_finalization")

        asyncio.run(exercise())

    def test_generated_structured_diagnostic_keys_are_rejected(self):
        async def invoke(_prompt, **_kwargs):
            return {
                "ok": True,
                "answer": '{"结论":"尚不确定", "tool_evidence_empty": true}',
            }

        result = asyncio.run(
            force_finalize(
                usable_results=[],
                unresolved_gaps=[],
                conflicts=[],
                invoke=invoke,
                user_id=1,
                context={},
                deadline_monotonic=time.monotonic() + 10,
                usage=UsageAccumulator(),
                reason="internal_reason",
                output_contract={"artifact_type": "structured"},
            )
        )
        self.assertEqual(result["method"], "emergency")
        self.assertIn("结论", json.loads(result["report"]))
        self.assertNotRegex(result["report"], LEAK_RE)

    def test_notification_warning_and_failure_do_not_echo_diagnostics(self):
        from app.automation_runner import _notify_run_result

        for status in ("success", "failed"):
            with (
                self.subTest(status=status),
                patch("app.notify.send_notification") as send,
                patch("app.automation_runner._read_output_content", return_value=""),
            ):
                _notify_run_result(
                    {"id": 1, "user_id": 1, "name": "行情分析"},
                    status,
                    1,
                    None,
                    None,
                    "tool_evidence_empty：子代理预算 token 用尽",
                    warning="checkpoint result.json evidence",
                )
                body = send.call_args.args[2]["body"]
                self.assertTrue(body)
                self.assertNotRegex(body, LEAK_RE)

    def test_summary_rejects_model_leak_and_fallback_keeps_business_data(self):
        from app.automation_runner import _summarize_for_push

        text = "黄金现价810.5元/克，暂不能确认产品买卖价差；报价日期2026-09-10。"
        for response in (
            {"ok": True, "answer": "主代理通过工具调用取得 evidence。"},
            {"ok": False, "error": "tool_evidence_empty"},
        ):
            with (
                self.subTest(response=response),
                patch(
                    "app.automation_runner.invoke_agent", return_value=response
                ) as invoke,
            ):
                summary = _summarize_for_push(text + "主代理预算 token 用尽。")
                self.assertNotRegex(summary, LEAK_RE)
                self.assertIn("810.5", summary)
                self.assertEqual(
                    invoke.call_args.kwargs["mode"], "automation_notification"
                )


class ProcessPreambleStripTests(unittest.TestCase):
    def test_strips_english_process_preamble(self):
        raw = (
            "I have everything needed. Writing the report now.\n\n"
            "---\n\n"
            "# 黄金六因子信号简报（2026-09-11）\n\n"
            "**核心结论：进场信号仍有效。**\n"
        )
        cleaned = strip_leading_process_preamble(raw)
        self.assertTrue(cleaned.startswith("# 黄金六因子信号简报"))
        self.assertNotIn("I have everything needed", cleaned)
        self.assertNotIn("Writing the report now", cleaned)
        self.assertIn("**核心结论：进场信号仍有效。**", cleaned)
        self.assertEqual(cleaned, prepare_public_artifact_text(raw))

    def test_strips_chinese_process_preamble(self):
        raw = (
            "材料齐了，现在写报告。\n\n"
            "好的，开始输出产物。\n\n"
            "# 黄金趋势动量分析\n\n"
            "趋势信号支持持有，溢价偏高不宜追高。\n"
        )
        cleaned = strip_leading_process_preamble(raw)
        self.assertTrue(cleaned.startswith("# 黄金趋势动量分析"))
        self.assertNotIn("材料齐了", cleaned)
        self.assertNotIn("好的，开始", cleaned)
        self.assertIn("趋势信号支持持有", cleaned)

    def test_keeps_leading_markdown_heading(self):
        raw = "# 黄金趋势动量分析\n\n趋势信号支持持有。"
        self.assertEqual(strip_leading_process_preamble(raw), raw)
        self.assertTrue(public_artifact_has_body(raw))

    def test_does_not_strip_english_body_sentence(self):
        raw = (
            "# 黄金配置观察\n\n"
            "The market remains constructive. I have historically treated "
            "gold as a hedge, and today's ETF flows still support a hold."
        )
        cleaned = strip_leading_process_preamble(raw)
        self.assertEqual(cleaned, raw)
        self.assertIn("I have historically treated", cleaned)
        self.assertTrue(cleaned.startswith("# 黄金配置观察"))

    def test_empty_after_strip_is_unqualified(self):
        raw = "Let me write the final report."
        self.assertEqual(strip_leading_process_preamble(raw), "")
        self.assertEqual(prepare_public_artifact_text(raw), "")
        self.assertFalse(public_artifact_has_body(raw))

    def test_force_finalize_strips_run942_english_preamble(self):
        async def invoke(_prompt, **_kwargs):
            return {
                "ok": True,
                "answer": (
                    "I have everything needed. Writing the report now.\n\n"
                    "---\n\n"
                    "# 黄金六因子信号简报（2026-09-11）\n\n"
                    "**核心结论：进场信号仍有效。**\n"
                ),
            }

        result = asyncio.run(
            force_finalize(
                usable_results=[],
                unresolved_gaps=[],
                conflicts=[],
                invoke=invoke,
                user_id=1,
                context={},
                deadline_monotonic=time.monotonic() + 10,
                usage=UsageAccumulator(),
                reason="accepted",
                original_task_goal="黄金趋势动量分析",
            )
        )
        self.assertEqual(result["method"], "harness_llm")
        self.assertTrue(result["report"].startswith("# 黄金六因子信号简报"))
        self.assertNotIn("I have everything needed", result["report"])
        self.assertNotIn("Writing the report now", result["report"])
        self.assertTrue(result["report"].strip())

    def test_force_finalize_empty_preamble_falls_back_without_empty_report(self):
        async def invoke(_prompt, **kwargs):
            if kwargs.get("role") == "distill":
                return {
                    "ok": True,
                    "answer": ("I have sufficient material. Let me write the report."),
                }
            return {
                "ok": True,
                "answer": "I have everything needed. Writing the report now.",
            }

        result = asyncio.run(
            force_finalize(
                usable_results=[],
                unresolved_gaps=[],
                conflicts=[],
                invoke=invoke,
                user_id=1,
                context={},
                deadline_monotonic=time.monotonic() + 10,
                usage=UsageAccumulator(),
                reason="internal_reason",
                original_task_goal="黄金趋势动量分析",
            )
        )
        self.assertEqual(result["method"], "emergency")
        self.assertTrue(result["report"].strip())
        self.assertNotIn("I have everything needed", result["report"])
        self.assertNotIn("Let me write the report", result["report"])
        self.assertTrue(
            result["report"].lstrip().startswith("#")
            or "尚不确定" in result["report"]
            or "关于" in result["report"]
        )
