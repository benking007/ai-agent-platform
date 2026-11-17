"""MyBot role registration and the real micro-research request builder, offline."""
import unittest
from unittest.mock import AsyncMock, patch

from app import llm
from app.agent_prompts import UnknownAgentRoleError, canonicalize_role
from app.micro_research_generation import PUBLIC_TOOLS, SYSTEM_PROMPT
from app.micro_research_tools import MICRO_TOOL_SCHEMAS


class MybotMicroRoleTests(unittest.IsolatedAsyncioTestCase):
    def test_mybot_is_an_explicit_invest_alias_without_unknown_role_fallback(self):
        self.assertEqual(canonicalize_role("mybot"), "invest")
        self.assertEqual(canonicalize_role(" MyBot "), "invest")
        with self.assertRaises(UnknownAgentRoleError):
            canonicalize_role("unregistered_bot")

    async def test_micro_research_request_builds_with_mybot_role_without_network(self):
        row = {
            "key": "mybot_flash", "catalog": "mybot", "backend": "deepseek-flash",
            "provider": "deepseek", "base_url": "https://model.invalid/v1",
            "api_key": "fixture-only", "timeout_sec": 60,
            "extra_config": "{}", "thinking_level": "high",
        }
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": "创建只读行情面板"}]
        payload = {"choices": [{"message": {"content": "fixture"}, "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 80, "completion_tokens": 20}}
        tools = [*MICRO_TOOL_SCHEMAS, *PUBLIC_TOOLS]
        # Keep chat_completion/_build_body/_apply_thinking real. Mocking the
        # entire completion hid the unregistered role in earlier generator tests.
        with patch.object(llm, "_load_model", return_value=row), patch.object(
            llm, "_post_json", new=AsyncMock(return_value=payload)) as post:
            result = await llm.chat_completion("mybot_flash", messages,
                tools=tools, max_tokens=16_000, role="mybot")
        post.assert_awaited_once()
        body = post.await_args.args[1]
        expected = llm.thinking_for_role("invest", thinking_level="high", row=row)
        self.assertEqual({key: body[key] for key in expected}, expected)
        self.assertEqual(body["messages"], messages)
        self.assertEqual(body["tools"], tools)
        self.assertNotIn("response_format", body)
        self.assertEqual(body["max_tokens"], 16_000)
        self.assertEqual(result["content"], "fixture")


if __name__ == "__main__":
    unittest.main()
