"""Exercise real run_agent recovery; only provider/storage I/O is replaced."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import json
import time
import unittest
from unittest.mock import AsyncMock, patch

from app import config
from app.agent_runtime import run_agent
from app.agent_runtime_context import estimate_mybot_request_tokens
from app.llm import LLMError
from app.mybot_tool_clearing import CLEARED_TOOL_RESULT_PREFIX
from test_mybot_runtime_budget import _answer, _context, _runtime


QUESTION = "核验600570，保留日期、单位和来源，禁止下单。"
OLD = "OLD_PRIVATE_EVIDENCE 2026-10-30 price=731.25元;" + "a" * 32_000
SUMMARY = "已核验600570：2026-10-30价格731.25元；原文已归档，禁止下单，最新口径待核验。"


def overflow():
    return LLMError("prompt is too long: 200001 tokens > 200000 maximum", status_code=400)


def history():
    return [{"role": "assistant", "content": OLD},
            {"role": "assistant", "content": "最近的结论保持原样。"}]


def tool():
    return {"type": "function", "function": {"name": "agim_now", "description": "离线只读核验",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}}


def tool_answer():
    return {"content": "核验一次现有资料", "finish_reason": "tool_calls",
            "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            "reasoning_content": "PRIVATE_REASONING_KEEP_PROTOCOL",
            "tool_calls": [{"id": "call-evidence", "type": "function", "function": {
                "name": "agim_now", "arguments": "{}"}}]}


@contextmanager
def recovery_runtime(provider, *, tools=None, clear=False, enabled=True, system="系统安全约束"):
    """Keep admission/compaction/usage/retry real; isolate append-only storage."""
    with ExitStack() as stack:
        stack.enter_context(_runtime(provider, system=system, tools=tools))
        stack.enter_context(patch.multiple(config,
            MYBOT_CTX_OVERFLOW_RECOVERY=enabled,
            MYBOT_CTX_COMPACT=True,
            MYBOT_CTX_ADAPTIVE=False,
            MYBOT_CTX_CLEAR=clear,
            MYBOT_CTX_CLEAR_TRIGGER_TOKENS=1_000_000,
            MYBOT_CTX_COMPACT_AT_TOKENS=1_000_000,
            MYBOT_CTX_LOOKAHEAD_TOKENS=0,
            MYBOT_CTX_COMPACT_RESERVE_TOKENS=0,
            MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS=1_024,
            MYBOT_CTX_HISTORY_TOKENS=0,
            MYBOT_TOOL_RESULT_MAX_CHARS=100_000,
            MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS=100_000,
            create=True))
        summarize = stack.enter_context(patch("app.mybot_transcript_compaction.chat_completion",
            new=AsyncMock(return_value={**_answer(SUMMARY),
                "usage": {"prompt_tokens": 200, "completion_tokens": 40}})))
        archive = stack.enter_context(patch("app.mybot_transcript_store.append_run_compaction",
            return_value="offline-compaction:17"))
        yield summarize, archive


def capture(requests, messages, kwargs):
    requests.append({"messages": deepcopy(messages), "tools": deepcopy(kwargs.get("tools")),
                     "streaming": callable(kwargs.get("on_delta")),
                     "max_tokens": kwargs.get("max_tokens")})


class ContextOverflowRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_force_l2_below_watermark_and_during_cooldown_retries_smaller_once(self):
        requests = []
        context = _context()
        context["_mybot_transcript_budget_state"] = {
            "owner": [None, None, None], "execution_scope": "main", "records": [],
            "mid_last_attempt_at": time.time(), "mid_successes": 1,
            "mid_last_after_tokens": 100_000,
        }

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                raise overflow()
            return {**_answer(), "usage": {"prompt_tokens": 300, "completion_tokens": 50}}

        with recovery_runtime(provider) as (summarize, archive):
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=1)
        self.assertIsNone(result.error)
        self.assertEqual(len(requests), 2)
        summarize.assert_awaited_once()
        archive.assert_called_once()
        self.assertLess(estimate_mybot_request_tokens(requests[1]["messages"], requests[1]["tools"]),
                        estimate_mybot_request_tokens(requests[0]["messages"], requests[0]["tools"]))
        self.assertIn(OLD, json.dumps(requests[0]["messages"], ensure_ascii=False))
        self.assertNotIn(OLD, json.dumps(requests[1]["messages"], ensure_ascii=False))
        self.assertIn(SUMMARY, json.dumps(requests[1]["messages"], ensure_ascii=False))
        self.assertIn(OLD, json.dumps(archive.call_args.args[1]["source"], ensure_ascii=False))
        self.assertEqual(result.usage["input_tokens"], 500)
        self.assertEqual(result.usage["output_tokens"], 90)
        self.assertEqual(context["_mybot_context_overflow_recovery"]["status"], "recovered")
        self.assertEqual(context["_mybot_context_overflow_recovery"]["method"], "committed_l2")

    async def test_second_provider_overflow_stops_without_third_attempt(self):
        requests = []
        context = _context()

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            raise overflow()

        with recovery_runtime(provider) as (summarize, archive):
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=2)
        self.assertIsNotNone(result.error)
        self.assertEqual(len(requests), 2)
        summarize.assert_awaited_once()
        archive.assert_called_once()
        self.assertEqual(context["_mybot_context_overflow_recovery"]["status"], "retry_failed")

    async def test_no_candidate_or_fixed_system_floor_never_resends_same_request(self):
        for system in ("系统安全约束", "不能截断的系统约束" * 4_000):
            with self.subTest(large_system=len(system) > 100):
                requests = []
                context = _context()

                async def provider(_model, messages, **kwargs):
                    capture(requests, messages, kwargs)
                    raise overflow()

                with recovery_runtime(provider, system=system) as (summarize, archive):
                    result = await run_agent("mybot_flash", QUESTION, context=context, max_iter=2)
                self.assertIsNotNone(result.error)
                self.assertEqual(len(requests), 1)
                summarize.assert_not_awaited()
                archive.assert_not_called()
                self.assertEqual(context["_mybot_context_overflow_recovery"]["reason"], "fixed_floor")

    async def test_stream_overflow_has_no_same_prompt_nonstream_fallback(self):
        requests, events = [], []
        context = _context(_answer_streaming_enabled=True)

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                kwargs["on_delta"]("未完成的暂存文本")
                raise overflow()
            return _answer()

        with recovery_runtime(provider) as (summarize, _archive):
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(),
                                     max_iter=1, on_event=events.append)
        self.assertIsNone(result.error)
        self.assertEqual([request["streaming"] for request in requests], [True, False])
        summarize.assert_awaited_once()
        self.assertNotEqual(requests[0]["messages"], requests[1]["messages"])
        self.assertFalse(any(event.kind == "answer_stream_fallback" for event in events))

    async def test_recoverable_l1_shrinks_completed_result_without_rerunning_handler(self):
        requests = []
        context = _context()
        original_result = "RAW_RESULT_MUST_REMAIN_READABLE; price=731.25;" + "x" * 16_000

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                return tool_answer()
            if len(requests) == 2:
                self.assertIn(original_result, json.dumps(messages, ensure_ascii=False))
                raise overflow()
            self.assertIn(CLEARED_TOOL_RESULT_PREFIX, json.dumps(messages, ensure_ascii=False))
            self.assertIn("mybot_read_observation", json.dumps(messages, ensure_ascii=False))
            self.assertNotIn(original_result, json.dumps(messages, ensure_ascii=False))
            return _answer()

        with recovery_runtime(provider, tools=[tool()], clear=True) as (summarize, archive), \
                patch("app.agent_runtime._run_handler", new=AsyncMock(return_value=(original_result, None))) as handler:
            result = await run_agent("mybot_flash", QUESTION, context=context, max_iter=2)
        self.assertIsNone(result.error)
        self.assertEqual(len(requests), 3)
        handler.assert_awaited_once()
        summarize.assert_not_awaited()
        archive.assert_not_called()
        self.assertEqual(context["_mybot_context_overflow_recovery"]["method"], "recoverable_l1")
        self.assertLess(estimate_mybot_request_tokens(requests[2]["messages"], requests[2]["tools"]),
                        estimate_mybot_request_tokens(requests[1]["messages"], requests[1]["tools"]))

    async def test_successful_output_length_does_not_start_context_recovery(self):
        requests = []
        context = _context()

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            return {**_answer("已有可交付的完整核验结论。"), "finish_reason": "length"}

        with recovery_runtime(provider) as (summarize, archive):
            await run_agent("mybot_flash", QUESTION, context=context, max_iter=1)
        self.assertNotIn("_mybot_context_overflow_recovery", context)
        summarize.assert_not_awaited()
        archive.assert_not_called()
        self.assertTrue(requests)

    async def test_final_recovery_never_reexecutes_tool_or_reopens_tools(self):
        requests = []
        context = _context()

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                return tool_answer()
            if len(requests) == 2:
                self.assertIsNone(kwargs["tools"])
                raise overflow()
            self.assertIsNone(kwargs["tools"])
            return _answer()

        with recovery_runtime(provider, tools=[tool()]) as (summarize, _archive), \
                patch("app.agent_runtime._run_handler", new=AsyncMock(return_value=("已核验，2026-10-30。", None))) as handler:
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=1)
        self.assertIsNone(result.error)
        self.assertEqual(len(requests), 3)
        handler.assert_awaited_once()
        summarize.assert_awaited_once()
        self.assertEqual([request["tools"] is None for request in requests], [False, True, True])
        self.assertEqual(context["_mybot_context_overflow_recovery"]["status"], "recovered")

    async def test_only_latest_complete_group_cannot_be_summarized_away(self):
        requests = []
        context = _context()
        latest_result = "LATEST_COMPLETE_PROTOCOL_MUST_STAY;" + "x" * 30_000

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                return tool_answer()
            self.assertIn(latest_result, json.dumps(messages, ensure_ascii=False))
            raise overflow()

        with recovery_runtime(provider, tools=[tool()]) as (summarize, archive), \
                patch("app.agent_runtime._run_handler", new=AsyncMock(return_value=(latest_result, None))) as handler:
            result = await run_agent("mybot_flash", QUESTION, context=context, max_iter=2)
        self.assertIsNotNone(result.error)
        self.assertEqual(len(requests), 2)
        handler.assert_awaited_once()
        summarize.assert_not_awaited()
        archive.assert_not_called()
        self.assertEqual(context["_mybot_context_overflow_recovery"]["reason"], "no_committed_smaller_context")
        self.assertEqual(context["_mybot_transcript_budget_state"]["mid_last_reason"], "no_complete_candidates")

    async def test_stop_or_expired_deadline_prevents_summary_and_retry(self):
        for reason in ("stop", "deadline"):
            with self.subTest(reason=reason):
                requests = []
                event = asyncio.Event()
                context = _context(_cancel_event=event)

                async def provider(_model, messages, **kwargs):
                    capture(requests, messages, kwargs)
                    if reason == "stop":
                        event.set()
                    else:
                        context["_hard_deadline_monotonic"] = time.monotonic() - 1
                    raise overflow()

                with recovery_runtime(provider) as (summarize, archive):
                    result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=1)
                self.assertIsNotNone(result.error)
                self.assertEqual(len(requests), 1)
                summarize.assert_not_awaited()
                archive.assert_not_called()

    async def test_existing_exhausted_phase_budget_prevents_provider_or_summary(self):
        requests = []
        context = _context(_regular_token_budget={"input_tokens": 0, "output_tokens": 5_000})

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            raise overflow()

        with recovery_runtime(provider) as (summarize, archive):
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=1)
        self.assertIsNotNone(result.error)
        self.assertEqual(len(requests), 0)
        summarize.assert_not_awaited()
        archive.assert_not_called()
        self.assertEqual(result.usage["input_tokens"], 0)

    async def test_window_rejection_does_not_invent_full_output_cost_and_block_affordable_recovery(self):
        requests = []
        context = _context(_regular_token_budget={"input_tokens": 100_000, "output_tokens": 5_000})

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                raise overflow()
            return {**_answer(), "usage": {"prompt_tokens": 300, "completion_tokens": 50}}

        with recovery_runtime(provider) as (summarize, archive):
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(),
                                     max_iter=1, max_tokens=4_096)
        self.assertIsNone(result.error)
        self.assertEqual(len(requests), 2)
        summarize.assert_awaited_once()
        archive.assert_called_once()
        self.assertEqual(result.usage["input_tokens"], 500)
        self.assertEqual(result.usage["output_tokens"], 90)
        self.assertEqual(requests[0]["max_tokens"], 4_096)
        self.assertEqual(context["_mybot_context_overflow_recovery"]["status"], "recovered")

    async def test_disabled_feature_preserves_single_failed_provider_request(self):
        requests = []
        context = _context()

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            raise overflow()

        with recovery_runtime(provider, enabled=False) as (summarize, archive):
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=1)
        self.assertIsNotNone(result.error)
        self.assertEqual(len(requests), 1)
        self.assertNotIn("_mybot_context_overflow_recovery", context)
        summarize.assert_not_awaited()
        archive.assert_not_called()

    async def test_deadline_expiring_after_summary_commit_prevents_retry(self):
        requests = []
        context = _context(_hard_deadline_monotonic=time.monotonic() + 60)

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                raise overflow()
            return _answer()

        def commit(_context, _record):
            # A lease/store operation can consume the last of the same deadline
            # after the summary completed; it must not grant a fresh model turn.
            context["_hard_deadline_monotonic"] = time.monotonic() - 1
            return "offline-compaction:17"

        with recovery_runtime(provider) as (summarize, archive):
            archive.side_effect = commit
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=1)
        self.assertEqual(len(requests), 1)
        self.assertIsNotNone(result.error)
        summarize.assert_awaited_once()
        archive.assert_called_once()

    async def test_revoked_execution_lease_after_summary_commit_prevents_retry(self):
        requests, lease = [], {"active": True}
        context = _context()

        def assert_active():
            if not lease["active"]:
                raise asyncio.CancelledError("MyBot execution lease was revoked")

        async def provider(_model, messages, **kwargs):
            capture(requests, messages, kwargs)
            if len(requests) == 1:
                raise overflow()
            return _answer()

        def commit(_context, _record):
            lease["active"] = False
            return "offline-compaction:17"

        with recovery_runtime(provider) as (summarize, archive), \
                patch("app.mybot_run_lifecycle.assert_legacy_execution_active", side_effect=assert_active):
            archive.side_effect = commit
            result = await run_agent("mybot_flash", QUESTION, context=context, history=history(), max_iter=1)
        self.assertEqual(len(requests), 1)
        self.assertEqual(result.finish_reason, "cancelled")
        summarize.assert_awaited_once()
        archive.assert_called_once()


if __name__ == "__main__":
    unittest.main()
