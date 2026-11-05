"""Provider-context classification only: no model, network, or database calls."""
from __future__ import annotations

import unittest

from app.llm import LLMError
from app.mybot_context_overflow import classify_context_overflow


def error(message, *, status=400, code=None, error_type=None):
    exc = LLMError(message, status_code=status)
    # Also exercises backwards compatibility while the LLM metadata is optional.
    if code is not None:
        exc.error_code = code
    if error_type is not None:
        exc.error_type = error_type
    return exc


class ContextOverflowClassificationTests(unittest.TestCase):
    def test_explicit_provider_context_codes(self):
        for status in (None, 400, 413, 422):
            for code in ("context_length_exceeded", "context_window_exceeded",
                         "max_context_length_exceeded", "maximum_context_length_exceeded"):
                with self.subTest(status=status, code=code):
                    self.assertTrue(classify_context_overflow(
                        error("invalid request", status=status, code=code)))
        self.assertTrue(classify_context_overflow(
            error("invalid request", error_type=" CONTEXT_LENGTH_EXCEEDED ")))
        self.assertTrue(classify_context_overflow(error("context_length_exceeded")))

    def test_known_provider_messages_without_specific_error_code(self):
        cases = (
            "This model's maximum context length is 8192 tokens. However, you requested "
            "10000 tokens (9000 in the messages, 1000 in the completion).",
            "This model's maximum context length is 8192 tokens. However, your messages "
            "resulted in 9000 tokens. Please reduce the length of the messages.",
            "Maximum context length exceeded. Please reduce your messages or max_tokens.",
            "context window is exceeded",
            "Input tokens exceed the model's maximum context length of 128000 tokens.",
            "The prompt is longer than the context window.",
            "prompt is too long: 200001 tokens > 200000 maximum",
            "invalid_request_error: Prompt is too long",
            "输入 token 数量超过模型最大上下文长度",
            "请求消息超出模型的上下文窗口限制",
            "模型上下文窗口长度超限，请缩短输入",
            "上下文长度过长",
        )
        for message in cases:
            for status in (400, 413, 422, None):
                with self.subTest(message=message, status=status):
                    self.assertTrue(classify_context_overflow(error(message, status=status)))

    def test_unrelated_status_never_becomes_context_recovery(self):
        for status in (True, False, 200, 401, 402, 403, 404, 408, 409, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.assertFalse(classify_context_overflow(error(
                    "prompt is too long", status=status, code="context_length_exceeded")))
        for status in ("400", 400.0, {}, []):
            with self.subTest(malformed_status=status):
                self.assertFalse(classify_context_overflow(error(
                    "prompt is too long", status=status, code="context_length_exceeded")))

    def test_output_limit_or_ordinary_finish_reason_is_not_input_overflow(self):
        cases = (
            "max_tokens must be at most 8192",
            "max_output_tokens should be greater than 0",
            "max_completion_tokens cannot exceed 4096; maximum context length is 128000",
            "Output tokens exceed the maximum context length",
            "completion tokens limit reached",
            "generated length is too long",
            "输出 token 超出上下文长度限制",
            "补全长度超过上限",
            "finish_reason=length",
            "model_context_window_exceeded",
            "The response was truncated because max_tokens was reached",
            "max_tokens is invalid",
            "invalid max_tokens parameter",
        )
        for message in cases:
            with self.subTest(message=message):
                self.assertFalse(classify_context_overflow(error(message)))
        self.assertFalse(classify_context_overflow({"finish_reason": "length"}))

    def test_local_budgets_and_rate_or_payment_limits_are_not_context_errors(self):
        cases = (
            "MyBot 输入预算已满：本轮问题仍超出单次输入上限。",
            "报告预留 token 预算不足",
            "_regular_token_budget exceeded: input_tokens",
            "_child_token_budget exceeded",
            "Input token budget exceeded",
            "Context token budget exceeded",
            "session_budget_exceeded",
            "input tokens exceed tokens per minute limit",
            "rate_limit_exceeded",
            "insufficient_quota",
            "insufficient credits: context length exceeded",
            "用户余额不足，无法调用",
            "本次生成超出用量上限，请简化要求后重试",
            "每日点数配额已用完",
        )
        for message in cases:
            for status in (None, 400):
                with self.subTest(message=message, status=status):
                    self.assertFalse(classify_context_overflow(error(message, status=status)))

    def test_ambiguous_input_validation_and_transport_failures_are_not_retried(self):
        cases = (
            "invalid_request_error",
            "request_too_large",
            "Payload Too Large",
            "Input tokens exceeded",
            "Input is too long",
            "maximum context length is 128000 tokens",
            "请求超时（60s）",
            "上游不可达: connection reset",
            "API permission denied",
            "See https://example.invalid/prompt-is-too-long",
            "Failed to fetch https://example.invalid/prompt is too long",
            "Usage help: if your prompt is too long, shorten it",
        )
        for message in cases:
            with self.subTest(message=message):
                self.assertFalse(classify_context_overflow(error(message)))
        self.assertFalse(classify_context_overflow(ValueError("context length exceeded")))
        self.assertFalse(classify_context_overflow(RuntimeError("prompt is too long")))
        self.assertFalse(classify_context_overflow(TimeoutError("context window exceeded")))


if __name__ == "__main__":
    unittest.main()
