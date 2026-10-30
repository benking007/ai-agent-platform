# -*- coding: utf-8 -*-
"""上下文两级管理：80K 压缩（非删减）+ 1M 硬上限兜底。"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_runtime as runtime_facade  # noqa: E402
from app import agent_runtime_context as context_implementation  # noqa: E402
from app.agent_runtime import (  # noqa: E402
    COMPRESS_CHAR_LIMIT,
    COMPRESS_SUMMARY_NOTE,
    CONTEXT_CHAR_LIMIT,
    TOOL_PREVIEW_CHARS,
    WORKFLOW_COUNTDOWN_FORCE,
    WORKFLOW_COUNTDOWN_PACE,
    _accepts_short_final,
    _automation_context_limits,
    _finalization_timeout,
    _is_plan_like_content,
    _is_retryable_workflow_llm_error,
    _manage_context,
    _messages_chars,
    _expert_surface,
    _has_usable_partial_material,
    _invest_partial_enabled,
    _tool_timeout_policy_enabled,
    _workflow_countdown_instruction,
    _workflow_llm_retry_remaining,
    compress_consumed_tool_results,
    run_agent,
)
from app.llm import LLMError


def _usage(prompt: int = 10, completion: int = 4) -> dict:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "input_tokens": prompt,
        "output_tokens": completion,
    }


def _tool_resp(
    name: str, args: str = "{}", content: str = "先查数据", call_id: str = "call_1"
):
    return {
        "content": content,
        "reasoning_content": f"reasoning-{call_id}",
        "usage": _usage(),
        "finish_reason": "tool_calls",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
        ],
        "model": "fake",
        "key": "pro",
    }


def _answer_resp(text: str = "终答"):
    return {
        "content": text,
        "usage": _usage(8, 3),
        "finish_reason": "stop",
        "tool_calls": None,
        "model": "fake",
        "key": "pro",
    }


def _assistant_tools(call_id: str, name: str, args: dict) -> dict:
    return {
        "role": "assistant",
        "content": None,
        "reasoning_content": f"reasoning-{call_id}",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
        ],
    }


def _tool_msg(call_id: str, content: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def _base_messages() -> list[dict]:
    return [
        {"role": "system", "content": "system-prompt"},
        {"role": "user", "content": "请分析自选"},
    ]


def _append_pair(
    messages: list, call_id: str, name: str, args: dict, result: str
) -> None:
    messages.append(_assistant_tools(call_id, name, args))
    messages.append(_tool_msg(call_id, result))


def _countdown_texts(messages: list) -> list[str]:
    texts = []
    for message in messages:
        if message.get("role") != "system":
            continue
        content = str(message.get("content") or "")
        if content.startswith("当前第 ") and "轮，剩余 " in content:
            texts.append(content)
    return texts


def _assert_legal_tool_sequence(test: unittest.TestCase, messages: list) -> None:
    expecting = False
    for i, msg in enumerate(messages):
        role = msg.get("role")
        if role == "assistant" and msg.get("tool_calls"):
            expecting = True
            continue
        if role == "tool":
            test.assertTrue(
                expecting,
                f"孤立 role=tool @ {i}: {str(msg.get('content') or '')[:80]}",
            )
            continue
        expecting = False


def _summaries(messages: list) -> list[dict]:
    out = []
    for msg in messages:
        if msg.get("tool_calls"):
            continue
        content = str(msg.get("content") or "")
        if "上下文压缩" in content:
            out.append(msg)
    return out


class TestContextExtractionCompatibility(unittest.IsolatedAsyncioTestCase):
    def test_facade_reexports_all_extracted_symbols(self):
        names = (
            "COMPRESS_CHAR_LIMIT",
            "COMPRESS_SUMMARY_NOTE",
            "COMPRESS_SUMMARY_PREFIX",
            "CONTEXT_CHAR_LIMIT",
            "CONTEXT_INPUT_LIMIT",
            "HISTORY_CHAR_BUDGET",
            "HISTORY_CHAR_LIMIT",
            "HISTORY_ITEM_CHAR_LIMIT",
            "INPUT_CHAR_BUDGET",
            "OUTPUT_CHAR_RESERVE",
            "RESTORED_ASSISTANT_PREFIX",
            "SYSTEM_CHAR_BUDGET",
            "TOOL_ARGS_CHAR_LIMIT",
            "TOOL_PREVIEW_CHARS",
            "_apply_budget_caps",
            "_build_compress_summary",
            "_clip_history_content",
            "_compact_series_json",
            "_COMPRESS_HEADER_RE",
            "_compress_pair_at",
            "compress_consumed_tool_results",
            "_drop_first_orphan_tool",
            "_drop_orphan_tools",
            "_format_tool_args_short",
            "_HISTORY_TRUNCATE_NOTE",
            "_is_compress_summary",
            "_is_tool_call_assistant",
            "_iter_tool_pairs",
            "_manage_context",
            "_message_chars",
            "_messages_chars",
            "_normalize_tool_params",
            "_NUM_LINE_RE",
            "_oldest_compress_summary_index",
            "_oldest_tool_pair",
            "_pair_summary_lines",
            "_parse_arguments",
            "_parse_compress_summary",
            "_prepare_history",
            "_preview",
            "_shrink_pair_tool_content",
            "_summarize_tool_line",
            "_trim_old_tool_pairs",
        )

        for name in names:
            self.assertIs(
                getattr(runtime_facade, name),
                getattr(context_implementation, name),
                name,
            )

    def test_direct_module_preserves_baseline_outputs_and_pair_order(self):
        series = json.dumps(
            {
                "symbol": "X",
                "items": [
                    {"trade_date": "20260907", "open": 1, "close": 2, "vol": 3},
                    {"trade_date": "20260908", "high": 4, "low": 2, "pct_chg": 1.25},
                ],
            },
            ensure_ascii=False,
        )
        self.assertEqual(
            context_implementation._compact_series_json(series),
            (
                '{"symbol": "X", "items_compact": '
                "[20260907 open=1 close=2 vol=3 | "
                "20260908 high=4 low=2 pct_chg=1.25]}"
            ),
        )
        self.assertIsNone(
            context_implementation._compact_series_json('{"items": [1]}')
        )

        messages = _base_messages()
        _append_pair(
            messages,
            "old",
            "watchlist_funds",
            {"b": 1, "a": 2},
            "OLD-" + ("9" * 900),
        )
        _append_pair(messages, "latest", "latest_tool", {"z": 3}, "LATEST")
        context_implementation._manage_context(
            messages,
            compress_limit=600,
            hard_limit=900,
        )

        self.assertEqual(
            [message["role"] for message in messages[-2:]],
            ["assistant", "tool"],
        )
        self.assertEqual(messages[-2]["tool_calls"][0]["id"], "latest")
        self.assertEqual(messages[-1]["tool_call_id"], "latest")
        self.assertEqual(messages[-1]["content"], "LATEST")
        summary = next(
            str(message.get("content") or "")
            for message in messages
            if context_implementation._is_compress_summary(message)
        )
        self.assertIn('watchlist_funds({"a": 2, "b": 1})', summary)
        _assert_legal_tool_sequence(self, messages)

    async def test_run_agent_honors_legacy_facade_context_patches(self):
        history = [{"role": "user", "content": "ignored-original-history"}]
        prepared = [{"role": "user", "content": "patched-history"}]
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append([dict(message) for message in messages])
            return _answer_resp("## 结论\npatched-compatible")

        with (
            patch.object(
                runtime_facade,
                "_prepare_history",
                return_value=prepared,
            ) as prepare_history,
            patch.object(runtime_facade, "_manage_context") as manage_context,
            patch.object(
                runtime_facade,
                "chat_completion",
                side_effect=fake_chat,
            ),
        ):
            result = await runtime_facade.run_agent(
                "flash",
                "current",
                role="executor",
                history=history,
                tools_allowlist=[],
            )

        self.assertEqual(result.answer, "## 结论\npatched-compatible")
        prepare_history.assert_called_once_with(history, thinking_with_tools=False)
        manage_context.assert_called_once()
        self.assertEqual(
            [message.get("content") for message in captured[0][1:]],
            ["patched-history", "current"],
        )


class TestContextConstants(unittest.TestCase):
    def test_limits_and_summary_note(self):
        self.assertEqual(CONTEXT_CHAR_LIMIT, 1_000_000)
        self.assertEqual(COMPRESS_CHAR_LIMIT, 80_000)
        self.assertLess(COMPRESS_CHAR_LIMIT, CONTEXT_CHAR_LIMIT)
        self.assertIn("上下文压缩", COMPRESS_SUMMARY_NOTE)
        self.assertIn("{n}", COMPRESS_SUMMARY_NOTE)
        self.assertIn("{m}", COMPRESS_SUMMARY_NOTE)
        self.assertEqual(TOOL_PREVIEW_CHARS, 400)

    def test_automation_snapshot_controls_compress_threshold(self):
        compress, hard = _automation_context_limits(
            {
                "_automation_config": {
                    "compress_threshold_chars": 80_000,
                    "context_input_budget_chars": 300_000,
                    "context_output_reserve_chars": 64_000,
                    "context_hard_limit_chars": 1_000_000,
                }
            }
        )
        self.assertEqual(compress, 80_000)
        self.assertEqual(hard, 300_000)

    def test_workflow_snapshot_returns_tight_limits(self):
        compress, hard = _automation_context_limits(
            {
                "_automation_config": {
                    "compress_threshold_chars": 30_000,
                    "context_hard_limit_chars": 400_000,
                    "context_output_reserve_chars": 64_000,
                    "context_input_budget_chars": 336_000,
                }
            }
        )
        self.assertEqual(compress, 30_000)
        self.assertEqual(hard, 336_000)


class TestCompressConsumedToolResults(unittest.TestCase):
    def test_archives_old_pairs_keeps_failures_and_is_idempotent(self):
        messages = _base_messages()
        _append_pair(
            messages,
            "c0",
            "old_fail",
            {},
            "工具执行失败：timeout",
        )
        _append_pair(
            messages,
            "c1",
            "old_ok",
            {},
            "OK-RESULT-1-" + ("X" * 300),
        )
        _append_pair(
            messages,
            "c_err",
            "old_error",
            {},
            "上游返回错误码 500",
        )
        for index in range(6):
            _append_pair(
                messages,
                f"keep{index}",
                f"keep_tool_{index}",
                {},
                f"KEEP-{index}-" + ("Y" * 80),
            )
        compress_consumed_tool_results(messages, keep_pairs=6)
        tools = [msg for msg in messages if msg.get("role") == "tool"]
        self.assertEqual(tools[0]["content"], "工具执行失败：timeout")
        self.assertEqual(tools[0]["tool_call_id"], "c0")
        archived = tools[1]["content"]
        self.assertTrue(archived.startswith("〔工具 old_ok 结果已归档："))
        self.assertIn("OK-RESULT-1-", archived)
        self.assertEqual(tools[1]["tool_call_id"], "c1")
        self.assertEqual(tools[2]["content"], "上游返回错误码 500")
        self.assertTrue(tools[3]["content"].startswith("KEEP-0-"))
        self.assertTrue(tools[-1]["content"].startswith("KEEP-5-"))
        assistants = [
            msg
            for msg in messages
            if msg.get("role") == "assistant" and msg.get("tool_calls")
        ]
        self.assertEqual(len(assistants), 9)
        snapshot = copy.deepcopy(messages)
        compress_consumed_tool_results(messages, keep_pairs=6)
        self.assertEqual(messages, snapshot)


class TestManageContextDirect(unittest.TestCase):
    def test_small_context_untouched(self):
        messages = _base_messages()
        _append_pair(messages, "c1", "watchlist_funds", {"user_id": 1}, "小结果A")
        _append_pair(messages, "c2", "ifund_detail", {"code": "588000"}, "小结果B")
        before = copy.deepcopy(messages)
        self.assertLess(_messages_chars(messages), COMPRESS_CHAR_LIMIT)
        _manage_context(messages)
        self.assertEqual(messages, before)
        self.assertEqual(_summaries(messages), [])
        _assert_legal_tool_sequence(self, messages)

    def test_compress_over_240k_keeps_trace_and_no_orphan(self):
        messages = _base_messages()
        blob = "WATCH-DATA-" + ("W" * 80_000)
        detail = "DETAIL-DATA-" + ("D" * 80_000)
        latest = "LATEST-KEEP-" + ("L" * 1_000)
        _append_pair(messages, "c1", "watchlist_funds", {"user_id": 15}, blob)
        _append_pair(messages, "c2", "ifund_detail", {"code": "588000"}, detail)
        _append_pair(
            messages, "c3", "fund_nav", {"code": "588000"}, "NAV-" + ("N" * 80_000)
        )
        _append_pair(messages, "c4", "latest_only_tool", {"round": "last"}, latest)
        self.assertGreater(_messages_chars(messages), COMPRESS_CHAR_LIMIT)

        _manage_context(messages)

        self.assertLessEqual(_messages_chars(messages), COMPRESS_CHAR_LIMIT)
        summaries = _summaries(messages)
        self.assertGreaterEqual(len(summaries), 1)
        self.assertTrue(all(summary.get("role") == "user" for summary in summaries))
        joined = "\n".join(str(s.get("content") or "") for s in summaries)
        self.assertIn("上下文压缩", joined)
        self.assertIn("watchlist_funds", joined)
        self.assertIn("user_id", joined)
        self.assertIn("WATCH-DATA-", joined)

        tool_contents = [
            str(m.get("content") or "") for m in messages if m.get("role") == "tool"
        ]
        retained = joined + "\n" + json.dumps(messages, ensure_ascii=False)
        self.assertIn("ifund_detail", retained)
        self.assertIn("588000", retained)
        self.assertTrue(any("LATEST-KEEP-" in c for c in tool_contents))
        self.assertFalse(
            any(c.startswith("WATCH-DATA-") and len(c) > 10_000 for c in tool_contents)
        )
        _assert_legal_tool_sequence(self, messages)
        roles = [m.get("role") for m in messages]
        self.assertEqual(roles[0], "system")
        self.assertEqual(roles[1], "user")

    def test_compress_stops_at_threshold(self):
        messages = _base_messages()
        chunk = "CHUNK-" + ("C" * 80_000)
        for i in range(5):
            _append_pair(
                messages,
                f"p{i}",
                "fund_basic",
                {"code": f"00{i}"},
                f"{chunk}-{i}",
            )
        _append_pair(messages, "latest", "latest_only_tool", {"x": 1}, "LATEST-OK")
        self.assertGreater(_messages_chars(messages), COMPRESS_CHAR_LIMIT)

        _manage_context(messages)

        self.assertLessEqual(_messages_chars(messages), COMPRESS_CHAR_LIMIT)
        self.assertGreater(_messages_chars(messages), 0)
        tool_contents = [
            str(m.get("content") or "") for m in messages if m.get("role") == "tool"
        ]
        self.assertIn("LATEST-OK", tool_contents)
        _assert_legal_tool_sequence(self, messages)

    def test_latest_round_never_compressed(self):
        messages = _base_messages()
        _append_pair(
            messages,
            "old",
            "watchlist_list",
            {"user_id": 1},
            "OLD-" + ("O" * 250_000),
        )
        latest_body = "UNIQUE-LATEST-RESULT-MARKER"
        _append_pair(
            messages,
            "new",
            "latest_only_tool",
            {"keep": True},
            latest_body,
        )
        _manage_context(messages)
        tool_contents = [
            str(m.get("content") or "") for m in messages if m.get("role") == "tool"
        ]
        self.assertIn(latest_body, tool_contents)
        assistants = [
            m for m in messages if m.get("role") == "assistant" and m.get("tool_calls")
        ]
        self.assertEqual(len(assistants), 1)
        name = assistants[0]["tool_calls"][0]["function"]["name"]
        self.assertEqual(name, "latest_only_tool")
        _assert_legal_tool_sequence(self, messages)

    def test_compression_drops_old_protocol_round_but_preserves_latest_reasoning(self):
        messages = _base_messages()
        old = _assistant_tools("old", "watchlist_list", {"user_id": 1})
        old["reasoning_content"] = "OLD-REASON-" + ("R" * 1_000)
        messages.extend([old, _tool_msg("old", "OLD-" + ("O" * 90_000))])
        latest = _assistant_tools("new", "latest_only_tool", {"keep": True})
        latest["reasoning_content"] = "LATEST-REASONING-EXACT"
        messages.extend([latest, _tool_msg("new", "LATEST-RESULT")])

        _manage_context(messages)

        protocol_messages = [
            message
            for message in messages
            if message.get("role") == "assistant" and message.get("tool_calls")
        ]
        self.assertEqual(len(protocol_messages), 1)
        self.assertEqual(
            protocol_messages[0].get("reasoning_content"),
            "LATEST-REASONING-EXACT",
        )
        self.assertNotIn("OLD-REASON-", json.dumps(messages, ensure_ascii=False))
        self.assertTrue(
            all(message.get("role") != "assistant" for message in _summaries(messages))
        )
        _assert_legal_tool_sequence(self, messages)

    def test_hard_limit_when_latest_exceeds_1m(self):
        messages = _base_messages()
        _append_pair(
            messages,
            "old",
            "watchlist_funds",
            {"user_id": 9},
            "OLD-TRACE-" + ("O" * 20_000),
        )
        latest = "LATEST-HUGE-" + ("H" * 1_050_000)
        _append_pair(messages, "new", "latest_only_tool", {"huge": 1}, latest)
        self.assertGreater(_messages_chars(messages), CONTEXT_CHAR_LIMIT)

        _manage_context(messages)

        _assert_legal_tool_sequence(self, messages)
        tool_contents = [
            str(m.get("content") or "") for m in messages if m.get("role") == "tool"
        ]
        self.assertTrue(any(c.startswith("LATEST-HUGE-") for c in tool_contents))
        self.assertEqual(sum(1 for m in messages if m.get("role") == "tool"), 1)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")

    def test_hard_limit_custom_drops_old_pair_keeps_legal(self):
        messages = _base_messages()
        _append_pair(
            messages, "a", "watchlist_funds", {"user_id": 1}, "AAA-" + ("A" * 400)
        )
        _append_pair(messages, "b", "latest_only_tool", {"z": 1}, "BBB-KEEP")
        self.assertGreater(_messages_chars(messages), 200)

        latest_only = messages[:2] + messages[-2:]
        hard_cap = _messages_chars(latest_only)
        _manage_context(messages, compress_limit=200, hard_limit=hard_cap)

        _assert_legal_tool_sequence(self, messages)
        tool_contents = [
            str(m.get("content") or "") for m in messages if m.get("role") == "tool"
        ]
        self.assertTrue(any(c.startswith("BBB-") for c in tool_contents))
        self.assertFalse(
            any(c.startswith("AAA-") and len(c) > 50 for c in tool_contents)
        )
        self.assertLessEqual(_messages_chars(messages), hard_cap)

    def test_user_and_system_never_removed(self):
        messages = [
            {"role": "system", "content": "SYS-KEEP"},
            {"role": "user", "content": "USER-KEEP-" + ("U" * 100)},
        ]
        _append_pair(
            messages, "c1", "fund_portfolio", {"code": "1"}, "P-" + ("P" * 250_000)
        )
        _append_pair(messages, "c2", "latest_only_tool", {}, "keep-latest")
        _manage_context(messages)
        self.assertEqual(messages[0]["content"], "SYS-KEEP")
        self.assertTrue(str(messages[1]["content"]).startswith("USER-KEEP-"))
        _assert_legal_tool_sequence(self, messages)

    def test_single_round_over_240k_shrinks_content_keeps_tool_calls(self):
        messages = _base_messages()
        huge = "SOLO-ROUND-" + ("H" * 250_000)
        _append_pair(messages, "only", "watchlist_funds", {"user_id": 1}, huge)
        self.assertGreater(_messages_chars(messages), COMPRESS_CHAR_LIMIT)
        _manage_context(messages)
        self.assertLessEqual(_messages_chars(messages), COMPRESS_CHAR_LIMIT)
        assistants = [
            m for m in messages if m.get("role") == "assistant" and m.get("tool_calls")
        ]
        self.assertEqual(len(assistants), 1)
        self.assertEqual(
            assistants[0]["tool_calls"][0]["function"]["name"], "watchlist_funds"
        )
        tools = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tools), 1)
        body = str(tools[0].get("content") or "")
        self.assertTrue(body.startswith("SOLO-ROUND-"))
        self.assertLess(len(body), 20_000)
        _assert_legal_tool_sequence(self, messages)


class TestManageContextInRunAgent(unittest.IsolatedAsyncioTestCase):
    async def _run(self, queue, handler, **kwargs):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append([dict(m) for m in messages])
            if not queue:
                self.fail("chat_completion 调用次数超过预期")
            return queue.pop(0)

        defaults = {
            "role": "executor",
            "max_iter": 12,
        }
        defaults.update(kwargs)
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent("pro", "分析自选基金", **defaults)
        return result, captured

    async def test_run_agent_compresses_old_keeps_latest_and_dedup(self):
        big = "Z" * 130_000
        queue = [
            _tool_resp("watchlist_funds", '{"user_id":1}', "r1", "c1"),
            _tool_resp("ifund_detail", '{"code":"588000"}', "r2", "c2"),
            _answer_resp("分析完成。"),
        ]

        async def handler(name, arguments, allowlist, context=None):
            return f"{name}-RESULT-" + big, "📋"

        result, captured = await self._run(
            queue,
            handler,
            tools_allowlist=["watchlist_funds", "ifund_detail"],
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "分析完成。")
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(len(captured), 3)

        last = captured[2]
        _assert_legal_tool_sequence(self, last)
        summaries = _summaries(last)
        self.assertGreaterEqual(len(summaries), 1)
        text = summaries[0]["content"]
        self.assertIn("上下文压缩", text)
        self.assertIn("watchlist_funds", text)
        self.assertIn("user_id", text)
        tool_contents = [
            str(m.get("content") or "") for m in last if m.get("role") == "tool"
        ]
        self.assertTrue(
            any(c.startswith("ifund_detail-RESULT-") for c in tool_contents)
        )
        self.assertFalse(
            any(
                c.startswith("watchlist_funds-RESULT-") and len(c) > 10_000
                for c in tool_contents
            )
        )

    async def test_thinking_long_tool_chain_survives_compression(self):
        tool_rounds = 12
        queue = [
            _tool_resp("agim_now", f'{{"round":{i}}}', f"round-{i}", f"call-{i}")
            for i in range(tool_rounds)
        ]
        final_answer = "## 结论\n已完成十二轮长工具链数据核验，可以据此形成最终分析。"
        queue.append(_answer_resp(final_answer))
        captured = []

        async def fake_chat(_backend_key, messages, **kwargs):
            self.assertTrue(kwargs.get("tools"))
            snapshot = [dict(message) for message in messages]
            captured.append(snapshot)
            for message in snapshot:
                if message.get("role") == "assistant":
                    self.assertIn("reasoning_content", message)
            return queue.pop(0)

        async def handler(*_args, **_kwargs):
            return "LONG-TOOL-DATA-" + ("D" * 9_000), "🕐"

        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "执行 12 轮工具查询",
                role="invest",
                max_iter=tool_rounds + 1,
                tools_allowlist=["agim_now"],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, final_answer)
        self.assertEqual(result.tool_calls, ["agim_now"] * tool_rounds)
        self.assertTrue(any(_summaries(messages) for messages in captured))
        self.assertTrue(
            all(
                summary.get("role") == "user"
                for messages in captured
                for summary in _summaries(messages)
            )
        )

    async def test_workflow_mode_omits_reasoning_content(self):
        queue = [
            _tool_resp("agim_now", "{}", "r1", "c1"),
            _answer_resp("分析完成。"),
        ]

        async def handler(*_args, **_kwargs):
            return "tool-ok", "🕐"

        result, captured = await self._run(
            queue,
            handler,
            role="executor",
            mode="workflow",
            tools_allowlist=["agim_now"],
            max_iter=3,
        )
        self.assertIsNone(result.error)
        self.assertGreaterEqual(len(captured), 2)
        assistants = [
            message
            for message in captured[1]
            if message.get("role") == "assistant"
        ]
        self.assertTrue(assistants)
        for message in assistants:
            self.assertNotIn("reasoning_content", message)

    async def test_invest_and_default_keep_reasoning_content(self):
        async def handler(*_args, **_kwargs):
            return "tool-ok", "🕐"

        for kwargs in ({"role": "invest"}, {"role": "executor"}):
            with self.subTest(**kwargs):
                queue = [
                    _tool_resp("agim_now", "{}", "r1", "c1"),
                    _answer_resp("分析完成。"),
                ]
                result, captured = await self._run(
                    queue,
                    handler,
                    tools_allowlist=["agim_now"],
                    max_iter=3,
                    **kwargs,
                )
                self.assertIsNone(result.error)
                self.assertGreaterEqual(len(captured), 2)
                assistants = [
                    message
                    for message in captured[1]
                    if message.get("role") == "assistant"
                ]
                self.assertTrue(assistants)
                for message in assistants:
                    self.assertIn("reasoning_content", message)


class TestWorkflowRuntimeGuards(unittest.TestCase):
    def test_tool_timeout_policy_skips_workflow_runtime(self):
        self.assertTrue(_tool_timeout_policy_enabled({"_tool_timeout_sec": 1}))
        self.assertFalse(
            _tool_timeout_policy_enabled(
                {"_tool_timeout_sec": 1, "_workflow_runtime": True}
            )
        )

    def test_mybot_local_accepts_short_final(self):
        self.assertTrue(_accepts_short_final({"surface": "mybot_local"}))
        self.assertTrue(_accepts_short_final({"_accept_short_final": True}))
        self.assertFalse(_accepts_short_final({"surface": "expert"}))
        self.assertFalse(_accepts_short_final({}))

    def test_expert_surface_enables_invest_partial_without_chat_gate(self):
        self.assertTrue(_expert_surface({"surface": "expert"}))
        self.assertTrue(_invest_partial_enabled({"surface": "expert"}))
        self.assertFalse(
            _invest_partial_enabled({"surface": "expert", "_workflow_runtime": True})
        )
        self.assertFalse(_invest_partial_enabled({"surface": "chat"}))
        self.assertTrue(
            _has_usable_partial_material(tool_names=["quote_daily"], events=[], texts=[])
        )
        self.assertFalse(
            _has_usable_partial_material(tool_names=[], events=[], texts=["", None])
        )


class TestWorkflowFinalizationGuards(unittest.IsolatedAsyncioTestCase):
    async def _run(self, queue, handler, **kwargs):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append([dict(m) for m in messages])
            if not queue:
                self.fail("chat_completion 调用次数超过预期")
            return queue.pop(0)

        defaults = {
            "role": "executor",
            "max_iter": 12,
        }
        defaults.update(kwargs)
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=handler),
            # This tests finalization, not the owned-Bot/skill DB policy. The
            # mybot_local case intentionally has no persisted Bot fixture.
            patch("app.skill_service.filter_tools", side_effect=lambda _uid, _bid, names: names),
        ):
            result = await run_agent("pro", "分析自选基金", **defaults)
        return result, captured

    async def test_workflow_final_instruction_is_used_in_finalization(self):
        instruction = (
            "输出格式：markdown。必须输出完整 Markdown 文档。"
            "立即停止一切工具调用，直接输出完整结论文档；不得写计划。"
        )
        queue = [
            _tool_resp("agim_now", "{}", "已取数", "call_wf"),
            _answer_resp("# 结论\n市场温和上涨。"),
        ]

        async def handler(*_args, **_kwargs):
            return "ok", None

        result, captured = await self._run(
            queue,
            handler,
            role="executor",
            mode="workflow",
            max_iter=1,
            tools_allowlist=["agim_now"],
            context={
                "_tool_timeout_sec": 120.0,
                "_workflow_runtime": True,
                "_workflow_final_instruction": instruction,
                "_workflow_wrapup_window_sec": 300,
            },
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "# 结论\n市场温和上涨。")
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[1][-2]["role"], "system")
        self.assertEqual(captured[1][-1]["role"], "user")
        self.assertEqual(captured[1][-2]["content"], instruction)
        self.assertEqual(captured[1][-1]["content"], instruction)

    async def test_workflow_finalization_adopts_plan_like_content(self):
        plan_like = "接下来我将继续查询更多数据，待补充完整材料后再输出报告。"
        self.assertTrue(_is_plan_like_content(plan_like))
        queue = [
            _tool_resp("agim_now", "{}", "已取数", "call_plan"),
            _answer_resp(plan_like),
        ]

        async def handler(*_args, **_kwargs):
            return "ok", None

        result, _captured = await self._run(
            queue,
            handler,
            role="executor",
            mode="workflow",
            max_iter=1,
            tools_allowlist=["agim_now"],
            context={
                "_tool_timeout_sec": 120.0,
                "_workflow_runtime": True,
                "_workflow_final_instruction": (
                    "输出格式：markdown。立即停止一切工具调用，直接输出完整结论文档。"
                ),
            },
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, plan_like)
        self.assertEqual(result.finish_reason, "stop")

    async def test_workflow_wall_deadline_enters_finalization(self):
        instruction = "立即停止取数并输出完整结论文档。"
        queue = [_answer_resp("# 结论\n独立收尾窗口成稿。")]
        timeouts = []
        original_await = runtime_facade._await_registered

        async def capture_await(awaitable, *, timeout, context):
            timeouts.append(timeout)
            return await original_await(awaitable, timeout=timeout, context=context)

        async def handler(*_args, **_kwargs):
            self.fail("wall deadline 后不应再执行工具")

        with patch("app.agent_runtime._await_registered", side_effect=capture_await):
            result, captured = await self._run(
                queue,
                handler,
                role="executor",
                mode="workflow",
                max_iter=4,
                tools_allowlist=["agim_now"],
                context={
                    "_tool_timeout_sec": 120.0,
                    "_workflow_runtime": True,
                    "_workflow_final_instruction": instruction,
                    "_workflow_wrapup_window_sec": 300,
                    "_hard_deadline_monotonic": time.monotonic() - 1,
                },
            )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "# 结论\n独立收尾窗口成稿。")
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][-2]["content"], instruction)
        self.assertEqual(captured[0][-1]["content"], instruction)
        self.assertEqual(timeouts, [300.0])

    async def test_non_workflow_wall_deadline_still_uses_invest_fallback(self):
        queue = [_answer_resp("不应走到 LLM 收尾")]

        async def handler(*_args, **_kwargs):
            self.fail("wall deadline 后不应再执行工具")

        result, captured = await self._run(
            queue,
            handler,
            role="executor",
            max_iter=4,
            tools_allowlist=["agim_now"],
            context={
                "_tool_timeout_sec": 120.0,
                "_hard_deadline_monotonic": time.monotonic() - 1,
            },
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.finish_reason, "wall_timeout_partial")
        self.assertIn("## 本次请求目标", result.answer)
        self.assertEqual(captured, [])

    async def test_workflow_max_iter_tool_only_enters_finalization(self):
        instruction = (
            "输出格式：markdown。必须输出完整 Markdown 文档。"
            "立即停止一切工具调用，直接输出完整结论文档；不得写计划。"
        )
        queue = [
            _tool_resp("agim_now", "{}", "", "call_empty"),
            _answer_resp("# 结论\n纯工具轮后收尾成稿。"),
        ]
        timeouts = []
        original_await = runtime_facade._await_registered

        async def capture_await(awaitable, *, timeout, context):
            timeouts.append(timeout)
            return await original_await(awaitable, timeout=timeout, context=context)

        async def handler(*_args, **_kwargs):
            return "ok", None

        with patch("app.agent_runtime._await_registered", side_effect=capture_await):
            result, captured = await self._run(
                queue,
                handler,
                role="executor",
                mode="workflow",
                max_iter=1,
                tools_allowlist=["agim_now"],
                context={
                    "_tool_timeout_sec": 120.0,
                    "_workflow_runtime": True,
                    "_workflow_final_instruction": instruction,
                    "_workflow_wrapup_window_sec": 300,
                },
            )
        self.assertIsNone(result.error)
        self.assertTrue(result.answer)
        self.assertEqual(result.answer, "# 结论\n纯工具轮后收尾成稿。")
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[1][-2]["role"], "system")
        self.assertEqual(captured[1][-1]["role"], "user")
        self.assertEqual(captured[1][-2]["content"], instruction)
        self.assertEqual(captured[1][-1]["content"], instruction)
        self.assertEqual(timeouts[-1], 300.0)

    async def test_non_workflow_max_iter_tool_only_skips_finalization(self):
        queue = [
            _tool_resp("agim_now", "{}", "", "call_empty"),
            _answer_resp("不应走到 LLM 收尾"),
        ]

        async def handler(*_args, **_kwargs):
            return "ok", None

        result, captured = await self._run(
            queue,
            handler,
            role="executor",
            max_iter=1,
            tools_allowlist=["agim_now"],
        )
        self.assertEqual(result.finish_reason, "max_iter")
        self.assertEqual(result.error, "轮次耗尽且未产出有效报告")
        self.assertEqual(result.answer, "")
        self.assertEqual(len(captured), 1)

    async def test_mybot_local_surface_accepts_short_quote_answer(self):
        short = "现价 1680。"
        self.assertTrue(_is_plan_like_content(short))
        queue = [_answer_resp(short)]

        async def handler(*_args, **_kwargs):
            return "ok", None

        result, captured = await self._run(
            queue,
            handler,
            role="invest",
            max_iter=2,
            tools_allowlist=["quote_a_realtime"],
            context={"surface": "mybot_local", "_accept_short_final": True},
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, short)
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(len(captured), 1)

    async def test_expert_surface_max_iter_tool_only_returns_partial(self):
        queue = [
            _tool_resp("agim_now", "{}", "", "call_expert"),
            _answer_resp("# 部分结论\n根据已取数据，估值偏高，建议观望。"),
        ]

        async def handler(*_args, **_kwargs):
            return '{"ok":true,"pe":18.2,"name":"贵州茅台"}', None

        result, captured = await self._run(
            queue,
            handler,
            role="invest",
            max_iter=1,
            tools_allowlist=["agim_now"],
            context={"surface": "expert"},
        )
        self.assertTrue(result.answer, result.error)
        self.assertNotEqual(result.answer, "")
        self.assertIsNone(result.error)
        self.assertIn(result.finish_reason, {"max_iter_partial", "stop"})
        self.assertGreaterEqual(len(captured), 1)
        self.assertIn("agim_now", result.tool_calls)


class TestWorkflowWrapupTimeout(unittest.TestCase):
    def test_finalization_timeout_uses_independent_wrapup_window(self):
        expired = {"_hard_deadline_monotonic": time.monotonic() - 5}
        self.assertEqual(
            _finalization_timeout(expired, 90.0, "executor"),
            0.0,
        )
        workflow = {
            **expired,
            "_workflow_runtime": True,
            "_workflow_wrapup_window_sec": 300,
        }
        self.assertEqual(_finalization_timeout(workflow, 90.0, "executor"), 300.0)
        self.assertEqual(
            _finalization_timeout(
                {"_workflow_runtime": True},
                90.0,
                "executor",
            ),
            300.0,
        )


class TestWorkflowRoundCountdown(unittest.TestCase):
    def test_helper_decrements_then_forces_write(self):
        for index in range(6):
            text = _workflow_countdown_instruction("workflow", None, index, 6)
            remaining = 5 - index
            self.assertIsNotNone(text)
            self.assertIn(f"当前第 {index + 1}/6 轮，剩余 {remaining} 轮。", text)
            if remaining <= 4:
                self.assertTrue(text.endswith(WORKFLOW_COUNTDOWN_FORCE))
                self.assertNotIn(WORKFLOW_COUNTDOWN_PACE, text)
            else:
                self.assertTrue(text.endswith(WORKFLOW_COUNTDOWN_PACE))
                self.assertNotIn(WORKFLOW_COUNTDOWN_FORCE, text)

    def test_helper_accepts_workflow_runtime_flag(self):
        text = _workflow_countdown_instruction(
            "invest", {"_workflow_runtime": True}, 0, 8
        )
        self.assertIsNotNone(text)
        self.assertIn("当前第 1/8 轮，剩余 7 轮。", text)
        self.assertTrue(text.endswith(WORKFLOW_COUNTDOWN_PACE))

    def test_helper_skips_non_workflow_tracks(self):
        for mode in (None, "invest", "automation_child", "chat"):
            self.assertIsNone(_workflow_countdown_instruction(mode, {}, 0, 8))
            self.assertIsNone(_workflow_countdown_instruction(mode, None, 2, 24))

    def test_helper_skips_single_round_repair_path(self):
        self.assertIsNone(
            _workflow_countdown_instruction(
                "workflow", {"_workflow_runtime": True}, 0, 1
            )
        )


class TestWorkflowRoundCountdownInRunAgent(unittest.IsolatedAsyncioTestCase):
    async def _run(self, queue, handler, **kwargs):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append([dict(m) for m in messages])
            if not queue:
                self.fail("chat_completion 调用次数超过预期")
            return queue.pop(0)

        defaults = {
            "role": "executor",
            "max_iter": 12,
        }
        defaults.update(kwargs)
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent("pro", "分析自选基金", **defaults)
        return result, captured

    async def test_workflow_countdown_decrements_and_forces_late_rounds(self):
        instruction = "立即停止一切工具调用，直接输出完整结论文档。"
        queue = [
            _tool_resp("agim_now", f'{{"round":{i}}}', f"r{i}", f"call_{i}")
            for i in range(6)
        ]
        queue.append(_answer_resp("# 结论\n倒计时后收尾成稿。"))

        async def handler(name, arguments, allowlist, context=None):
            return f"ok-{arguments}", None

        result, captured = await self._run(
            queue,
            handler,
            role="executor",
            mode="workflow",
            max_iter=6,
            tools_allowlist=["agim_now"],
            context={
                "_tool_timeout_sec": 120.0,
                "_workflow_runtime": True,
                "_workflow_final_instruction": instruction,
                "_workflow_wrapup_window_sec": 300,
            },
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "# 结论\n倒计时后收尾成稿。")
        self.assertEqual(len(captured), 7)
        for index, messages in enumerate(captured[:6]):
            texts = _countdown_texts(messages)
            self.assertEqual(len(texts), 1, messages)
            remaining = 5 - index
            self.assertIn(f"当前第 {index + 1}/6 轮，剩余 {remaining} 轮。", texts[0])
            if remaining <= 4:
                self.assertTrue(texts[0].endswith(WORKFLOW_COUNTDOWN_FORCE))
            else:
                self.assertTrue(texts[0].endswith(WORKFLOW_COUNTDOWN_PACE))
        self.assertEqual(_countdown_texts(captured[6]), [])
        self.assertEqual(captured[6][-2]["role"], "system")
        self.assertEqual(captured[6][-1]["role"], "user")
        self.assertEqual(captured[6][-2]["content"], instruction)
        self.assertEqual(captured[6][-1]["content"], instruction)

    async def test_non_workflow_tracks_omit_countdown(self):
        async def handler(*_args, **_kwargs):
            return "ok", None

        for kwargs in ({"role": "invest"}, {"role": "executor"}):
            with self.subTest(**kwargs):
                queue = [
                    _tool_resp("agim_now", "{}", "r1", "c1"),
                    _answer_resp("分析完成。"),
                ]
                result, captured = await self._run(
                    queue,
                    handler,
                    max_iter=3,
                    tools_allowlist=["agim_now"],
                    **kwargs,
                )
                self.assertIsNone(result.error)
                self.assertGreaterEqual(len(captured), 2)
                for messages in captured:
                    self.assertEqual(_countdown_texts(messages), [])

    async def test_single_round_repair_like_path_omits_countdown(self):
        instruction = (
            "输出格式：markdown。必须输出完整 Markdown 文档。"
            "立即停止一切工具调用，直接输出完整结论文档；不得写计划。"
        )
        queue = [
            _tool_resp("agim_now", "{}", "已取数", "call_repair"),
            _answer_resp("# 结论\n修复轮语义保持。"),
        ]

        async def handler(*_args, **_kwargs):
            return "ok", None

        result, captured = await self._run(
            queue,
            handler,
            role="executor",
            mode="workflow",
            max_iter=1,
            tools_allowlist=["agim_now"],
            context={
                "_tool_timeout_sec": 120.0,
                "_workflow_runtime": True,
                "_workflow_final_instruction": instruction,
                "_workflow_wrapup_window_sec": 300,
            },
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "# 结论\n修复轮语义保持。")
        self.assertEqual(len(captured), 2)
        for messages in captured:
            self.assertEqual(_countdown_texts(messages), [])
        self.assertEqual(captured[1][-2]["content"], instruction)
        self.assertEqual(captured[1][-1]["content"], instruction)


class TestWorkflowLlmRetryPredicate(unittest.TestCase):
    def test_status_and_hint_table(self):
        self.assertTrue(
            _is_retryable_workflow_llm_error(
                LLMError("上游不可达: ReadError", status_code=502)
            )
        )
        self.assertTrue(
            _is_retryable_workflow_llm_error(LLMError("busy", status_code=503))
        )
        self.assertTrue(
            _is_retryable_workflow_llm_error(LLMError("请求超时（60s）", status_code=504))
        )
        self.assertTrue(
            _is_retryable_workflow_llm_error(LLMError("上游不可达: ReadError"))
        )
        self.assertTrue(_is_retryable_workflow_llm_error(LLMError("连接被重置")))
        self.assertFalse(
            _is_retryable_workflow_llm_error(LLMError("bad request", status_code=400))
        )
        self.assertFalse(
            _is_retryable_workflow_llm_error(LLMError("rate limited", status_code=429))
        )
        self.assertFalse(
            _is_retryable_workflow_llm_error(LLMError("internal", status_code=500))
        )
        self.assertFalse(_is_retryable_workflow_llm_error(LLMError("模型拒绝")))
        self.assertFalse(_is_retryable_workflow_llm_error(RuntimeError("502")))

    def test_retry_remaining_ignores_expired_hard_deadline_in_wrapup(self):
        now = time.monotonic()
        self.assertIsNone(
            _workflow_llm_retry_remaining(
                {
                    "_workflow_runtime": True,
                    "_workflow_wrapup_window_sec": 300,
                    "_hard_deadline_monotonic": now - 1,
                }
            )
        )
        remaining = _workflow_llm_retry_remaining(
            {
                "_workflow_runtime": True,
                "_workflow_wrapup_window_sec": 300,
                "_hard_deadline_monotonic": now - 1,
                "_final_deadline_monotonic": now + 12,
            }
        )
        self.assertIsNotNone(remaining)
        self.assertGreater(remaining, 10)
        live = _workflow_llm_retry_remaining(
            {"_hard_deadline_monotonic": now + 8}
        )
        self.assertIsNotNone(live)
        self.assertLessEqual(live, 8)


class TestWorkflowLlmRetry(unittest.IsolatedAsyncioTestCase):
    async def _run(self, fake_chat, handler, **kwargs):
        defaults = {
            "role": "executor",
            "max_iter": 12,
        }
        defaults.update(kwargs)
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=handler),
            patch(
                "app.agent_runtime._workflow_llm_retry_sleep",
                new_callable=AsyncMock,
            ) as sleeper,
        ):
            result = await run_agent("pro", "分析工行股息率", **defaults)
        return result, sleeper

    async def test_workflow_retries_502_then_succeeds(self):
        calls = {"n": 0}

        async def fake_chat(_backend_key, _messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise LLMError("上游不可达: ReadError", status_code=502)
            return _answer_resp("# 结论\n重试后终答。")

        async def handler(*_args, **_kwargs):
            self.fail("成功路径不应调用工具")

        result, sleeper = await self._run(
            fake_chat,
            handler,
            role="executor",
            mode="workflow",
            max_iter=2,
            tools_allowlist=["agim_now"],
            context={"_workflow_runtime": True},
        )
        self.assertIsNone(result.error)
        self.assertTrue(result.answer)
        self.assertEqual(result.answer, "# 结论\n重试后终答。")
        self.assertEqual(calls["n"], 2)
        sleeper.assert_awaited_once_with(1.5)
        texts = [event.text for event in result.events]
        self.assertTrue(
            any("模型服务抖动" in text and "第 1 次重试" in text for text in texts)
        )

    async def test_workflow_exhausts_retries_on_repeated_502(self):
        calls = {"n": 0}

        async def fake_chat(_backend_key, _messages, **_kwargs):
            calls["n"] += 1
            raise LLMError("上游不可达: ReadError", status_code=502)

        async def handler(*_args, **_kwargs):
            self.fail("失败路径不应调用工具")

        result, sleeper = await self._run(
            fake_chat,
            handler,
            role="executor",
            mode="workflow",
            max_iter=2,
            tools_allowlist=["agim_now"],
            context={"_workflow_runtime": True},
        )
        self.assertEqual(result.finish_reason, "error")
        self.assertIn("已重试 2 次", result.error or "")
        self.assertIn("上游不可达", result.error or "")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(
            [call.args[0] for call in sleeper.await_args_list],
            [1.5, 3.0],
        )

    async def test_workflow_does_not_retry_400(self):
        calls = {"n": 0}

        async def fake_chat(_backend_key, _messages, **_kwargs):
            calls["n"] += 1
            raise LLMError("bad request", status_code=400)

        async def handler(*_args, **_kwargs):
            self.fail("400 路径不应调用工具")

        result, sleeper = await self._run(
            fake_chat,
            handler,
            role="executor",
            mode="workflow",
            max_iter=2,
            tools_allowlist=["agim_now"],
            context={"_workflow_runtime": True},
        )
        self.assertEqual(result.finish_reason, "error")
        self.assertIn("bad request", result.error or "")
        self.assertNotIn("已重试", result.error or "")
        self.assertEqual(calls["n"], 1)
        sleeper.assert_not_awaited()

    async def test_non_workflow_does_not_retry_502(self):
        async def handler(*_args, **_kwargs):
            self.fail("非 workflow 502 不应调用工具")

        for kwargs in ({"role": "invest"}, {"role": "executor"}):
            with self.subTest(**kwargs):
                calls = {"n": 0}

                async def fake_chat(
                    _backend_key, _messages, *, _calls=calls, **_kwargs
                ):
                    _calls["n"] += 1
                    raise LLMError("上游不可达: ReadError", status_code=502)

                result, sleeper = await self._run(
                    fake_chat,
                    handler,
                    max_iter=2,
                    tools_allowlist=["agim_now"],
                    **kwargs,
                )
                self.assertEqual(result.finish_reason, "error")
                self.assertIn("上游不可达", result.error or "")
                self.assertNotIn("已重试", result.error or "")
                self.assertEqual(calls["n"], 1)
                sleeper.assert_not_awaited()

    async def test_workflow_finalization_retries_502_then_succeeds(self):
        calls = {"n": 0}

        async def fake_chat(_backend_key, _messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return _tool_resp("agim_now", "{}", "已取数", "call_retry")
            if calls["n"] == 2:
                raise LLMError("上游不可达: ReadError", status_code=502)
            return _answer_resp("# 结论\n收尾重试成功。")

        async def handler(*_args, **_kwargs):
            return "ok", None

        result, sleeper = await self._run(
            fake_chat,
            handler,
            role="executor",
            mode="workflow",
            max_iter=1,
            tools_allowlist=["agim_now"],
            context={
                "_tool_timeout_sec": 120.0,
                "_workflow_runtime": True,
                "_workflow_final_instruction": "立即停止一切工具调用，直接输出完整结论文档。",
                "_workflow_wrapup_window_sec": 300,
            },
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "# 结论\n收尾重试成功。")
        self.assertEqual(calls["n"], 3)
        sleeper.assert_awaited_once_with(1.5)
        texts = [event.text for event in result.events]
        self.assertTrue(
            any("模型服务抖动" in text and "第 1 次重试" in text for text in texts)
        )


if __name__ == "__main__":
    unittest.main()
