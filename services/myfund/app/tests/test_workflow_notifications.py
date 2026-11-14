"""Notification summary contract, including timeout and complete-sentence fallback."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app.workflow_notifications import (
    FALLBACK_SUMMARY,
    NOTIFICATION_DISCLAIMER,
    append_notification_footer,
    prompt_notification_body,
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
        no_byok = patch("app.user_llm.resolve_user_model", return_value=None)
        no_byok.start()
        self.addCleanup(no_byok.stop)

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

    def test_zero_balance_skips_llm(self):
        with (
            patch("app.points.get_balance", return_value=0),
            patch(
                "app.workflow_notifications.chat_completion",
                new_callable=AsyncMock,
            ) as llm,
        ):
            result = summarize_notification("市场上涨。风险仍在。", user_id=7, run_id=9)
        self.assertEqual(result, "市场上涨。风险仍在。")
        llm.assert_not_called()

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


class PromptNotificationTests(unittest.TestCase):
    def test_short_llm_answer_is_used_verbatim_after_plain_text_formatting(self):
        self.assertEqual(
            prompt_notification_body("**现价**1300元，条件满足。"),
            "现价1300元，条件满足。",
        )
        self.assertEqual(prompt_notification_body("未核实"), "未核实")

    def test_long_answer_retains_complete_sentences_or_uses_ellipsis(self):
        sentence = "当前读数为1300元。"
        self.assertEqual(prompt_notification_body(sentence * 50), sentence * 4)
        self.assertEqual(prompt_notification_body("长" * 300), "长" * 199 + "…")
        self.assertEqual(prompt_notification_body("长" * 200), "长" * 200)

    def test_missing_prompt_output_never_sends_raw_content(self):
        from app.workflow.nodes.notify import send_outcomes

        with patch("app.notify.send_notification") as send:
            outcomes = send_outcomes(
                [{"id": "n", "channel": "feishu", "input_types": ["prompt"]}],
                user_id=7,
                task={"id": 42},
                content="原始材料，不能当作成稿发送。",
                run_id=9,
                analysis_content=None,
            )
        send.assert_not_called()
        self.assertEqual(outcomes[0].status, "failed")
        self.assertIn("提示词未产出有效正文", outcomes[0].reason)

    def test_direct_watch_notification_keeps_summary_path(self):
        from app.workflow.nodes.notify import send_outcomes

        with (
            patch("app.notify.send_notification", return_value={"ok": True}) as send,
            patch(
                "app.workflow_notifications.summarize_notification",
                return_value="原有摘要。",
            ) as summary,
        ):
            outcomes = send_outcomes(
                [{"id": "n", "channel": "email", "input_types": ["watch"]}],
                user_id=7,
                task={"id": 42, "name": "价格提醒"},
                content="直连哨兵材料。",
                run_id=9,
            )
        summary.assert_called_once_with("直连哨兵材料。", user_id=7, run_id=9, bot_id=None)
        self.assertEqual(outcomes[0].status, "ok")
        payload = send.call_args.args[2]
        self.assertEqual(payload["title"], "价格提醒")
        self.assertTrue(payload["body"].startswith("原有摘要。"))
        self.assertIn("不构成投资建议", payload["body"])


class NotificationFooterTests(unittest.TestCase):
    def test_appends_disclaimer_as_of_and_gaps_once(self):
        body = append_notification_footer(
            "摘要。", as_of="2026-09-22", gaps=["日线缺失"]
        )
        self.assertTrue(body.startswith("摘要。"))
        self.assertIn(NOTIFICATION_DISCLAIMER, body)
        self.assertIn("数据时间：2026-09-22", body)
        self.assertIn("缺失：日线缺失", body)
        self.assertEqual(
            append_notification_footer(body, as_of="2026-09-22", gaps=["日线缺失"]),
            body,
        )

    def test_empty_body_is_footer_only(self):
        self.assertEqual(append_notification_footer(""), NOTIFICATION_DISCLAIMER)
        self.assertEqual(append_notification_footer("   "), NOTIFICATION_DISCLAIMER)
