"""Report format contracts and filesystem delivery, without live LLM calls."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from unittest.mock import patch

from app import config
from app.agent_orchestrator import (
    _report_harness_prompt,
    _report_repair_prompt,
    _run_report_harness,
)
from app.agent_runtime import AgentResult, _empty_usage
from app.automation_admin import _collect_artifacts, _orchestration_detail
from app.automation_orchestrator_contracts import (
    _compile_output_contract,
    _compile_report_instructions,
)
from app.automation_prompt_context import _previous_run_from_root
from app.orchestration_core import TokenBudget, UsageAccumulator
from app.run_workspace import create_run_workspace, read_manifest, write_run_report
from app.scripts_runner import _agent_stage_context
from app.validation_contracts import report_artifact_relpath


class ReportOutputFormatTests(unittest.TestCase):
    def test_report_path_normalizes_supported_and_malformed_formats(self):
        for value in ("html", "HTML", "text/html", "独立 HTML 页面"):
            with self.subTest(value=value):
                self.assertEqual(
                    report_artifact_relpath({"format": value}), "final/report.html"
                )
        for contract in (
            None,
            {},
            {"format": "markdown"},
            {"format": "pdf"},
            {"format": None},
            {"format": 123},
            {"format": ["html"]},
            {"format": {"html": True}},
            [],
            "html",
        ):
            with self.subTest(contract=contract):
                self.assertEqual(report_artifact_relpath(contract), "final/report.md")

    def test_writer_and_repair_follow_contract(self):
        for value, expected in (
            ("html", "html"),
            ("markdown", "markdown"),
            (None, "markdown"),
        ):
            with self.subTest(value=value):
                contract = {"format": value}
                prompt = _report_harness_prompt("分析风险", {}, contract)
                envelope = json.loads(
                    prompt.split("请依据以下研究资料直接写给用户：\n", 1)[1]
                )
                self.assertEqual(envelope["output_format"], expected)
                repair = _report_repair_prompt(
                    "分析风险",
                    {},
                    "原稿",
                    missing_dimensions=["风险"],
                    output_contract=contract,
                )
                if expected == "html":
                    self.assertIn("输出 HTML", prompt)
                    self.assertIn("直接输出完整 HTML 正文", repair)
                    self.assertNotIn("直接输出完整 Markdown 正文", repair)
                else:
                    self.assertIn("直接输出完整 Markdown 正文", repair)

    def test_compiled_html_instructions_already_request_format(self):
        task = {"output_contract": {"format": "html"}}
        self.assertTrue(_compile_output_contract(task, {}, "分析风险")["customized"])
        self.assertIn(
            "输出形式：html", _compile_report_instructions(task, {}, "分析风险")
        )

    def test_harness_passes_resolved_format_to_writer(self):
        content = "<h1>风险分析</h1><p>结论：当前应保持观察，控制集中度，等待更多信息确认风险方向。</p>"
        with patch(
            "app.agent_orchestrator.run_agent",
            return_value=AgentResult(answer=content, finish_reason="stop"),
        ) as writer:
            result = asyncio.run(
                _run_report_harness(
                    "test",
                    "分析风险",
                    {},
                    history=None,
                    context={"_automation_output_contract": {"format": "html"}},
                    role="invest",
                    persona=None,
                    symbols=None,
                    max_iter=1,
                    budget=TokenBudget(500_000, 100_000),
                    usage=_empty_usage(),
                    usage_ledger=UsageAccumulator(),
                    events=[],
                    on_event=None,
                )
            )
        writer.assert_awaited_once()
        self.assertIn(
            '"output_format": "html"', writer.call_args.kwargs["system_extra"]
        )
        self.assertIn("输出 HTML", writer.call_args.kwargs["system_extra"])
        self.assertEqual(result[0], content, result)

    def test_html_workspace_writer_listing_preview_and_previous_reference(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(config, "ARTIFACTS_ROOT", tmp),
        ):
            contract = _compile_output_contract(
                {}, {"output_contract": {"format": "html"}}, "分析风险"
            )
            root = create_run_workspace(1, 2, 3, output_contract=contract)
            with patch(
                "app.automation_runner.automation_config_snapshot", return_value={}
            ):
                context = _agent_stage_context(root, 2, 3)
            self.assertEqual(context["_automation_output_contract"], contract)
            prompt = _report_harness_prompt(
                "分析风险", {}, context["_automation_output_contract"]
            )
            self.assertIn('"output_format": "html"', prompt)
            content = "<!doctype html><html><body><h1>风险分析</h1><p>结论：保持观察。</p></body></html>"
            path = write_run_report(root, content)
            self.assertEqual(path.relative_to(root).as_posix(), "final/report.html")
            self.assertEqual(path.read_text(encoding="utf-8"), content)
            self.assertFalse((root / "final/report.md").exists())
            manifest = read_manifest(root)
            self.assertEqual(manifest["final"]["path"], "final/report.html")
            artifacts = _collect_artifacts(root, manifest)
            self.assertIn("final/report.html", [item["path"] for item in artifacts])
            self.assertNotIn("final/report.md", [item["path"] for item in artifacts])
            # Exercise the canonical-path fallback even without the file bucket.
            self.assertIn(
                {
                    "path": "final/report.html",
                    "size": path.stat().st_size,
                    "source": "final_report",
                },
                _collect_artifacts(root, {"output_contract": contract}),
            )
            detail = _orchestration_detail(root)
            self.assertEqual(
                detail["report"],
                {"path": "final/report.html", "exists": True, "excerpt": content},
            )
            previous = _previous_run_from_root(root)
            self.assertEqual(previous["reference"], "run_id=3/final/report.html")
            self.assertIn("保持观察", previous["conclusion"])

    def test_legacy_manifest_keeps_markdown_even_if_task_requested_html(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(config, "ARTIFACTS_ROOT", tmp),
        ):
            # Before this change HTML tasks also produced Markdown: no new snapshot.
            root = create_run_workspace(
                1, 2, 3, task_definition={"output_contract": {"format": "html"}}
            )
            path = write_run_report(root, "# 结论\n\n保持观察。")
            self.assertEqual(path.relative_to(root).as_posix(), "final/report.md")
            detail = _orchestration_detail(root)
            self.assertTrue(detail["report"]["exists"])
            self.assertEqual(detail["report"]["path"], "final/report.md")

    def test_run_output_contract_is_immutable(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(config, "ARTIFACTS_ROOT", tmp),
        ):
            root = create_run_workspace(1, 2, 3, output_contract={"format": "html"})
            with self.assertRaises(ValueError):
                create_run_workspace(1, 2, 3, output_contract={"format": "markdown"})
            self.assertEqual(read_manifest(root)["output_contract"], {"format": "html"})
