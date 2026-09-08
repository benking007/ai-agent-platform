# -*- coding: utf-8 -*-
"""llm.py 单元测试：辅助函数、角色推断、思考策略。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DB_ENGINE", "sqlite")
os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_PROPOSAL_ENABLED", "0")

from app.llm import (  # noqa: E402
    LLMError,
    _parse_extra_config,
    _short_reason,
    infer_role_from_messages,
)


class TestShortReason(unittest.TestCase):
    """_short_reason 错误信息提取。"""

    def test_error_dict_message(self):
        payload = {"error": {"message": "rate limit exceeded", "type": "rate_limit"}}
        self.assertEqual(_short_reason(payload, "fallback"), "rate limit exceeded")

    def test_error_dict_code(self):
        payload = {"error": {"code": "model_not_found"}}
        self.assertEqual(_short_reason(payload, "fallback"), "model_not_found")

    def test_detail_key(self):
        payload = {"detail": "bad request"}
        self.assertEqual(_short_reason(payload, "fallback"), "bad request")

    def test_message_key(self):
        payload = {"message": "something went wrong"}
        self.assertEqual(_short_reason(payload, "fallback"), "something went wrong")

    def test_fallback_on_no_match(self):
        self.assertEqual(_short_reason({}, "default reason"), "default reason")
        self.assertEqual(_short_reason(None, "none payload"), "none payload")
        self.assertEqual(_short_reason("string", "raw str"), "raw str")

    def test_truncation(self):
        long = "x" * 500
        result = _short_reason({"detail": long}, "fallback")
        self.assertEqual(len(result), 300)


class TestParseExtraConfig(unittest.TestCase):
    """_parse_extra_config JSON 解析。"""

    def test_none_returns_empty(self):
        self.assertEqual(_parse_extra_config(None), {})
        self.assertEqual(_parse_extra_config(""), {})

    def test_dict_passthrough(self):
        d = {"temperature": 0.5}
        self.assertEqual(_parse_extra_config(d), {"temperature": 0.5})

    def test_valid_json_string(self):
        result = _parse_extra_config('{"max_tokens": 1024}')
        self.assertEqual(result, {"max_tokens": 1024})

    def test_invalid_json_raises(self):
        with self.assertRaises(LLMError) as ctx:
            _parse_extra_config("{bad json}")
        self.assertIn("不是合法 JSON", str(ctx.exception))

    def test_non_dict_json_raises(self):
        with self.assertRaises(LLMError) as ctx:
            _parse_extra_config("[1, 2, 3]")
        self.assertIn("必须是 JSON 对象", str(ctx.exception))

    def test_null_json_returns_empty(self):
        self.assertEqual(_parse_extra_config("null"), {})


class TestInferRoleFromMessages(unittest.TestCase):
    """infer_role_from_messages 角色推断。"""

    def test_executor_role(self):
        msgs = [{"role": "system", "content": "—— 自动化执行器（硬性约束）——"}]
        self.assertEqual(infer_role_from_messages(msgs), "executor")

    def test_invest_role(self):
        msgs = [
            {"role": "system", "content": "—— fin-data 真实数据（必须优先调用，禁止编造数字）——"}
        ]
        self.assertEqual(infer_role_from_messages(msgs), "invest")

    def test_no_match_returns_none(self):
        msgs = [{"role": "system", "content": "You are a helpful assistant."}]
        self.assertIsNone(infer_role_from_messages(msgs))

    def test_empty_messages(self):
        self.assertIsNone(infer_role_from_messages([]))

    def test_non_system_messages_ignored(self):
        msgs = [{"role": "user", "content": "—— 自动化执行器（硬性约束）——"}]
        self.assertIsNone(infer_role_from_messages(msgs))

    def test_list_content_format(self):
        msgs = [
            {
                "role": "system",
                "content": [{"text": "—— 自动化执行器（硬性约束）——"}],
            }
        ]
        self.assertEqual(infer_role_from_messages(msgs), "executor")

    def test_executor_before_invest_priority(self):
        msgs = [
            {
                "role": "system",
                "content": (
                    "—— 自动化执行器（硬性约束）——\n"
                    "—— fin-data 真实数据（必须优先调用，禁止编造数字）——"
                ),
            }
        ]
        self.assertEqual(infer_role_from_messages(msgs), "executor")


class TestLLMError(unittest.TestCase):
    """LLMError 异常。"""

    def test_str_with_status_code(self):
        err = LLMError("model not found", status_code=404)
        self.assertIn("404", str(err))
        self.assertIn("model not found", str(err))

    def test_str_without_status_code(self):
        err = LLMError("generic error")
        self.assertIn("generic error", str(err))
        self.assertNotIn("None", str(err))

    def test_reason_truncation(self):
        err = LLMError("x" * 500)
        self.assertEqual(len(err.reason), 300)


if __name__ == "__main__":
    unittest.main()
