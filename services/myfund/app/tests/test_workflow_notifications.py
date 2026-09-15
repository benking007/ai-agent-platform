"""Notification summary contract, including timeout and complete-sentence fallback."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.workflow_notifications import (
    FALLBACK_SUMMARY,
    sentence_summary,
    summarize_notification,
)


class WorkflowSummaryTests(unittest.TestCase):
    def setUp(self):
        backend = patch(
            "app.automation_runner.resolve_automation_backend",
            return_value="test-default",
        )
        backend.start()
        self.addCleanup(backend.stop)

    def test_overlong_llm_keeps_whole_sentences_and_full_input(self):
        sentence = "市场温和上涨但后续仍然需要关注政策变化以及盈利兑现情况。"
        source = "# 原始成稿\n" + "原始正文。" * 1000
        with patch(
            "app.workflow_notifications.chat_completion",
            new_callable=AsyncMock,
            return_value={"content": sentence * 12 + "未完成末句"},
        ) as llm:
            result = summarize_notification(source)
        self.assertLessEqual(len(result), 200)
        self.assertGreaterEqual(result.count("。"), 2)
        self.assertEqual(result, sentence * result.count("。"))
        self.assertEqual(llm.call_args.args[0], "test-default")
        self.assertEqual(llm.call_args.args[1][1]["content"], source)

    def test_llm_error_extracts_complete_sentences(self):
        with (
            patch(
                "app.workflow_notifications.chat_completion",
                new_callable=AsyncMock,
                side_effect=RuntimeError("unavailable"),
            ),
            self.assertLogs(level="WARNING"),
        ):
            result = summarize_notification("# 报告\n市场上涨。风险仍在。末尾没有完成")
        self.assertEqual(result, "市场上涨。风险仍在。")

    def test_timeout_falls_back(self):
        async def slow(*args, **kwargs):
            await asyncio.sleep(10)

        with (
            patch("app.workflow_notifications.chat_completion", side_effect=slow),
            patch("app.workflow_notifications.SUMMARY_TIMEOUT_SEC", 0.01),
            self.assertLogs(level="WARNING"),
        ):
            self.assertEqual(
                summarize_notification("分析已经完成。后续需观察。"),
                "分析已经完成。后续需观察。",
            )

    def test_no_sentence_uses_existing_fallback(self):
        with (
            patch(
                "app.workflow_notifications.chat_completion",
                new_callable=AsyncMock,
                return_value={"content": "超长未断句" * 200},
            ),
            self.assertLogs(level="WARNING"),
        ):
            self.assertEqual(summarize_notification("没有句末标点"), FALLBACK_SUMMARY)

    def test_plain_text_removes_markdown_html_and_links(self):
        with patch(
            "app.workflow_notifications.chat_completion",
            new_callable=AsyncMock,
            return_value={
                "content": "# 摘要\n**市场上涨**。<p>关注[风险](https://bad.test)。</p>https://bad.test\n"
            },
        ):
            result = summarize_notification("原文。")
        self.assertEqual(result, "市场上涨。关注风险。")

    def test_single_oversized_sentence_not_cut(self):
        self.assertEqual(
            sentence_summary("长" * 250 + "。后续观察。未完成"), "后续观察。"
        )
        self.assertEqual(sentence_summary("长" * 250 + "。"), "")

    def test_decimals_not_used_as_sentence_boundaries(self):
        self.assertEqual(
            sentence_summary("涨幅为3.14%，仍需观察。尾部3.1"),
            "涨幅为3.14%，仍需观察。",
        )

    def test_ellipsis_is_not_a_complete_sentence(self):
        self.assertEqual(sentence_summary("市场上涨。后续风险还有..."), "市场上涨。")
        self.assertEqual(sentence_summary("后续风险还有……"), "")
