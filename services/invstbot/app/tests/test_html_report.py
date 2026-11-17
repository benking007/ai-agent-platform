"""Unified HTML report wrapper: persist skeleton, Markdown fallback, format gates."""

from __future__ import annotations

import unittest

from app.html_report import (
    DISCLAIMER,
    is_complete_html_report,
    prepare_persisted_report,
    render_html_report,
)
from app.scripts_runner import _contract_emergency_report


class HtmlReportDocumentTests(unittest.TestCase):
    def test_wraps_html_fragment_as_complete_document(self):
        fragment = "<article><h1>市场结论</h1><p>市场温和上涨。</p></article>"
        document = render_html_report(fragment, title="工作流测试")
        self.assertTrue(is_complete_html_report(document), document[:500])
        self.assertIn("<!DOCTYPE html>", document)
        self.assertIn('lang="zh-CN"', document)
        self.assertIn("<h1>市场结论</h1>", document)
        self.assertIn("市场温和上涨。", document)
        self.assertIn(DISCLAIMER, document)
        self.assertNotIn("<script", document.lower())
        self.assertIn("@page", document)

    def test_normalizes_existing_complete_html(self):
        raw = (
            "<!doctype html><html><head><title>旧稿</title></head>"
            "<body><h1>条件监控报告</h1><p>结论：条件已触发。</p></body></html>"
        )
        document = render_html_report(raw)
        self.assertTrue(is_complete_html_report(document))
        self.assertIn("<h1>条件监控报告</h1>", document)
        self.assertIn("条件已触发", document)
        self.assertIn("<title>条件监控报告</title>", document)
        self.assertEqual(document.count("<!DOCTYPE html>"), 1)
        self.assertEqual(document.count("<body>"), 1)

    def test_wrap_is_idempotent(self):
        first = render_html_report("<p>市场温和上涨。</p>", title="重复包装")
        second = render_html_report(first, title="应被忽略")
        self.assertTrue(is_complete_html_report(second))
        self.assertEqual(second.count('class="mf-report-body"'), 1)
        self.assertIn("市场温和上涨。", second)
        self.assertNotIn("应被忽略", second)

    def test_markdown_fallback_becomes_html(self):
        markdown = (
            "# 自动化分析报告（部分结果）\n\n"
            "## 结论\n\n本次仅记录执行状态。\n\n"
            "- 缺口：模型输出契约未满足。\n"
        )
        document = render_html_report(markdown)
        self.assertTrue(is_complete_html_report(document))
        self.assertIn("<h1>", document)
        self.assertIn("部分结果", document)
        self.assertIn("<h2>", document)
        self.assertIn("<li>", document)
        self.assertNotIn("# 自动化分析报告", document)

    def test_prepare_leaves_markdown_format_unchanged(self):
        markdown = "# 市场结论\n\n市场温和上涨。"
        self.assertEqual(
            prepare_persisted_report(markdown, {"format": "markdown"}),
            markdown,
        )
        self.assertEqual(prepare_persisted_report(markdown, None), markdown)
        self.assertEqual(
            prepare_persisted_report(markdown, {"format": "pdf"}),
            markdown,
        )

    def test_prepare_wraps_html_format_and_skips_structured(self):
        fragment = "<p>市场温和上涨。</p>"
        wrapped = prepare_persisted_report(
            fragment, {"format": "html"}, title="日报"
        )
        self.assertTrue(is_complete_html_report(wrapped))
        self.assertIn("市场温和上涨。", wrapped)
        payload = '{"status":"partial"}'
        self.assertEqual(
            prepare_persisted_report(
                payload, {"artifact_type": "structured", "format": "html"}
            ),
            payload,
        )

    def test_emergency_markdown_is_html_before_html_persist(self):
        emergency = _contract_emergency_report(
            "模型输出契约未满足", {"format": "html"}
        )
        self.assertTrue(emergency.startswith("# "))
        document = prepare_persisted_report(emergency, {"format": "html"})
        self.assertTrue(is_complete_html_report(document))
        self.assertIn("部分结果", document)
        self.assertIn("模型输出契约未满足", document)
        self.assertNotIn("# 自动化分析报告", document)


if __name__ == "__main__":
    unittest.main()
