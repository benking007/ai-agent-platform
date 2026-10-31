# -*- coding: utf-8 -*-
"""app.agent_runtime 单元测试：循环 / 异常降级 / max_iter（不打真实上游）。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import config as app_config  # noqa: E402
from app.agent_runtime import (  # noqa: E402
    CANCELLED_MESSAGE_SERVICE_SHUTDOWN,
    CANCELLED_MESSAGE_WALL_TIMEOUT,
    CANCELLED_NOTICE,
    CANCELLED_NOTICE_SERVICE_SHUTDOWN,
    CONTENT_FILTERED,
    EVENT_KINDS,
    FINAL,
    HISTORY_CHAR_LIMIT,
    HISTORY_ITEM_CHAR_LIMIT,
    PROTOCOL_ERROR,
    TOOL_REQUEST,
    TRUNCATED,
    AgentEvent,
    _automation_child_result_limits,
    _cancelled_message,
    _cancelled_notice,
    _classify_termination,
    _emit,
    _emit_todo_step,
    _encode_image_part,
    _run_handler,
    _tool_result_empty,
    _tool_result_failed,
    _tools_payload,
    extract_image_paths,
    run_agent,
    run_agent_sync,
)
from app.agent_tools import TOOL_REGISTRY, invoke_tool  # noqa: E402
from app.automation_policy import (  # noqa: E402
    AUTOMATION_CHILD_DENIED_TOOLS,
    filter_executor_tools,
)
from app.chat import _is_reason_event  # noqa: E402
from app.llm import LLMError  # noqa: E402


def _usage(prompt: int = 10, completion: int = 4) -> dict:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "input_tokens": prompt,
        "output_tokens": completion,
    }


def _tool_resp(name: str, args: str = "{}", content: str = "先查数据", call_id: str = "call_1"):
    return {
        "content": content,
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


class TestEventKinds(unittest.TestCase):
    def test_thinking_event_strips_unparsed_tool_call_xml(self):
        events = []
        _emit(
            events,
            "thinking",
            (
                "<tool_calls>\n"
                '<invoke name="fin_data_query">\n'
                '<parameter name="path">/internal/path</parameter>\n'
                "</invoke>\n"
                "</tool_calls>"
            ),
        )

        self.assertEqual(events[0].text, "分析中")

    def test_kind_set_and_chat_py_compat(self):
        self.assertEqual(
            set(EVENT_KINDS),
            {
                "thinking",
                "tool",
                "answer",
                "error",
                "todo",
                "todo_step",
                "todo_clear",
                "answer_delta",
                "answer_reset",
                "answer_draft_progress",
                "answer_stream_fallback",
            },
        )
        self.assertFalse(
            _is_reason_event({"kind": "answer_draft_progress", "chars": 120})
        )
        # tool 被 chat.py 显式当成非 reason（工具活动）
        self.assertFalse(_is_reason_event({"kind": "tool", "text": "行情 00700"}))
        self.assertFalse(_is_reason_event({"kind": "todo", "text": '["查行情","写结论"]'}))
        self.assertFalse(_is_reason_event({"kind": "todo_step", "index": 1, "total": 3}))
        self.assertFalse(_is_reason_event({"kind": "todo_clear"}))
        # thinking 有实质文本时走启发式，按思考处理
        self.assertTrue(
            _is_reason_event({"kind": "thinking", "text": "先查腾讯控股实时价格"})
        )
        self.assertFalse(_is_reason_event({"kind": "answer", "text": "终答内容足够长"}))
        self.assertFalse(_is_reason_event({"kind": "error", "text": "门禁拦截文案"}))

    def test_todo_step_never_exceeds_real_plan_items(self):
        events = []
        items = ["查行情", "核对数据", "写结论"]
        _emit_todo_step(events, items, 1)
        _emit_todo_step(events, items, 3)
        _emit_todo_step(events, items, 3)
        _emit_todo_step(events, items, 4)
        self.assertEqual([(ev.index, ev.total) for ev in events], [(1, 3), (3, 3)])


class TestToolResultClassification(unittest.IsolatedAsyncioTestCase):
    async def test_analysis_guides_are_not_hard_failures(self):
        guides = {
            guide: await invoke_tool("load_analysis_guide", {"guide": guide})
            for guide in TOOL_REGISTRY["load_analysis_guide"]
            .schema["parameters"]["properties"]["guide"]["enum"]
        }

        self.assertGreater(len(guides["macro"]), 400)
        self.assertIn("无数据", guides["macro"])
        self.assertGreater(len(guides["stock"]), 400)
        for guide, text in guides.items():
            self.assertFalse(_tool_result_failed(text), guide)
            self.assertFalse(_tool_result_empty(text), guide)

    def test_hard_failure_empty_result_and_document_rules(self):
        self.assertTrue(_tool_result_failed("工具执行失败: upstream reset"))
        self.assertFalse(_tool_result_failed("未找到搜索结果"))
        self.assertTrue(_tool_result_empty("未找到搜索结果"))

        self.assertTrue(_tool_result_failed(json.dumps({"error": "x"})))
        self.assertTrue(_tool_result_failed(json.dumps({"ok": False})))
        self.assertTrue(_tool_result_failed(json.dumps({"data": []})))
        empty_success = json.dumps(
            {
                "ok": True,
                "matched": 0,
                "returned": 0,
                "items": [],
                "hint": "try another query",
            }
        )
        self.assertFalse(_tool_result_failed(empty_success))
        self.assertTrue(_tool_result_empty(empty_success))
        self.assertTrue(
            _tool_result_failed(
                json.dumps(
                    {
                        "success": False,
                        "symbol": "AAPL",
                        "source": "yfinance",
                        "price": None,
                    }
                )
            )
        )
        self.assertFalse(
            _tool_result_failed(
                json.dumps(
                    {
                        "success": True,
                        "symbol": "AAPL",
                        "source": "yfinance",
                        "price": None,
                    }
                )
            )
        )

        markdown = "# 数据源降级说明\n\n" + "失败与无数据均需披露。" * 50
        self.assertGreater(len(markdown), 400)
        self.assertFalse(_tool_result_failed(markdown))
        self.assertFalse(_tool_result_empty(markdown))

        long_error = "搜索失败: upstream reset\n" + "trace line\n" * 50
        self.assertGreater(len(long_error), 400)
        self.assertTrue(_tool_result_failed(long_error))


class TestAgentRuntimeLoop(unittest.IsolatedAsyncioTestCase):
    def test_child_result_limits_use_automation_snapshot(self):
        limits = _automation_child_result_limits(
            {
                "_automation_config": {
                    "validation_contract": {
                        "child_result_limits": {
                            "facts": 2,
                            "target_gap_ids": 3,
                            "required_dimensions": 4,
                            "summary_chars": 80,
                        }
                    }
                }
            }
        )
        self.assertEqual(limits["facts"], 2)
        self.assertEqual(limits["target_gap_ids"], 3)
        self.assertEqual(limits["required_dimensions"], 4)
        self.assertEqual(limits["summary_chars"], 80)
        self.assertEqual(limits["calculations"], 64)

    def test_default_chat_excludes_write_tools_but_explicit_list_authorizes(self):
        default_names = {
            item["function"]["name"]
            for item in _tools_payload(None, role="invest")
        }
        self.assertIn("agim_now", default_names)
        self.assertNotIn("memory_save", default_names)
        explicit_names = {
            item["function"]["name"]
            for item in _tools_payload(["memory_save"], role="invest")
        }
        self.assertEqual(explicit_names, {"memory_save"})
        self.assertEqual(TOOL_REGISTRY["memory_save"].access, "write")
        self.assertEqual(TOOL_REGISTRY["memory_save"].credential_scope, "user")

    async def test_child_write_and_interaction_tools_denied_in_schema_and_handler(self):
        requested = ["data_index_search", *sorted(AUTOMATION_CHILD_DENIED_TOOLS)]
        allowlist = filter_executor_tools(requested)
        schema_names = {
            item["function"]["name"] for item in _tools_payload(allowlist)
        }
        self.assertEqual(schema_names, {"data_index_search"})
        for name in AUTOMATION_CHILD_DENIED_TOOLS:
            text, icon = await _run_handler(
                name,
                {},
                allowlist,
                {"_agent_role": "automation_child"},
            )
            self.assertEqual(text, f"未知工具: {name}")
            self.assertIsNone(icon)

    def test_termination_classification_normalizes_common_reasons(self):
        self.assertEqual(_classify_termination("stop", [], "报告"), FINAL)
        self.assertEqual(_classify_termination("length", [], "草稿"), TRUNCATED)
        self.assertEqual(
            _classify_termination("content_filter", [], ""), CONTENT_FILTERED
        )
        self.assertEqual(_classify_termination("tool_calls", [], "前言"), PROTOCOL_ERROR)
        self.assertEqual(_classify_termination("end_turn", [], "前言"), PROTOCOL_ERROR)
        self.assertEqual(_classify_termination("unknown_reason", [], "前言"), PROTOCOL_ERROR)
        self.assertEqual(
            _classify_termination("stop", [{"id": "c"}], "工具前言"), TOOL_REQUEST
        )

    async def test_truncated_plan_is_retried_before_answer(self):
        plan = "I now have solid data on all four targets. Let me get one more quote..."
        report = "# 完整报告\n基于已获取数据形成的结论。"
        queue = [_answer_resp(plan), _answer_resp(report)]
        queue[0]["finish_reason"] = "length"
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro", "生成报告", role="executor", tools_allowlist=[]
            )

        self.assertEqual(result.answer, report)
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(len(captured), 2)
        self.assertIn("长度限制被截断", captured[1][-1]["content"])

    async def test_invest_stream_forwards_deltas_and_keeps_terminal_result(self):
        observed: list[AgentEvent] = []
        report = "# 实时报告\n已完成分析并给出结论。"

        async def fake_chat(_backend_key, _messages, **kwargs):
            callback = kwargs.get("on_delta")
            if callback is None:
                return _answer_resp("[]")
            callback("# 实时报告\n")
            callback("已完成分析并给出结论。")
            return _answer_resp(report)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "生成报告",
                role="invest",
                tools_allowlist=[],
                context={"_answer_streaming_enabled": True},
                on_event=observed.append,
            )

        self.assertEqual(result.answer, report)
        deltas = [event.text for event in observed if event.kind == "answer_delta"]
        self.assertEqual(deltas, ["# 实时报告\n", "已完成分析并给出结论。"])
        self.assertTrue(any(event.kind == "answer_reset" for event in observed))

    async def test_invest_draft_hidden_streams_progress_instead_of_text(self):
        observed: list[AgentEvent] = []
        report = "# 实时报告\n已完成分析并给出结论。"

        async def fake_chat(_backend_key, _messages, **kwargs):
            callback = kwargs.get("on_delta")
            if callback is None:
                return _answer_resp("[]")
            callback("# 实时报告\n")
            callback("已完成分析并给出结论。")
            return _answer_resp(report)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "生成报告",
                role="invest",
                tools_allowlist=[],
                context={
                    "_answer_streaming_enabled": True,
                    "_answer_stream_phase": "draft_hidden",
                },
                on_event=observed.append,
            )

        self.assertEqual(result.answer, report)
        kinds = {event.kind for event in observed}
        self.assertNotIn("answer_delta", kinds)
        self.assertNotIn("answer_reset", kinds)
        progress = [e for e in observed if e.kind == "answer_draft_progress"]
        self.assertEqual(len(progress), 1)
        self.assertEqual(progress[0].text, "")
        self.assertEqual(progress[0].metadata["chars"], len("# 实时报告\n"))

    async def test_invest_stream_error_resets_and_falls_back_to_terminal(self):
        observed: list[AgentEvent] = []
        nonstream_calls = 0

        async def fake_chat(_backend_key, _messages, **kwargs):
            nonlocal nonstream_calls
            callback = kwargs.get("on_delta")
            if callback is not None:
                callback("未完成草稿")
                raise LLMError("provider rejects stream", status_code=400)
            nonstream_calls += 1
            return _answer_resp(
                "[]" if nonstream_calls == 1 else "# 回退报告\n已使用终态响应完成分析。"
            )

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "生成报告",
                role="invest",
                tools_allowlist=[],
                context={"_answer_streaming_enabled": True},
                on_event=observed.append,
            )

        self.assertEqual(result.answer, "# 回退报告\n已使用终态响应完成分析。")
        self.assertTrue(
            any(event.kind == "answer_stream_fallback" for event in observed)
        )
        resets = [event for event in observed if event.kind == "answer_reset"]
        self.assertGreaterEqual(len(resets), 2)

    async def test_plan_text_with_non_stop_finish_is_retried_before_answer(self):
        plan = "Let me review the remaining data before I write the answer."
        report = "# 结论\n已完成分析并给出后续建议。"
        queue = [_answer_resp(plan), _answer_resp(report)]
        queue[0]["finish_reason"] = "tool_calls"

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro", "生成报告", role="executor", tools_allowlist=[]
            )

        self.assertEqual(result.answer, report)
        self.assertEqual(result.finish_reason, "stop")

    async def test_two_tool_rounds_then_answer(self):
        queue = [
            _tool_resp("agim_now", "{}", "第一轮思考", "call_a"),
            _tool_resp("agim_now", "{}", "第二轮思考", "call_b"),
            _answer_resp("## 结论\n现在是工作日，无需再查。"),
        ]
        captured = []

        async def fake_chat(backend_key, messages, **kwargs):
            captured.append(
                {
                    "backend_key": backend_key,
                    "messages": list(messages),
                    "max_tokens": kwargs.get("max_tokens"),
                    "tools": kwargs.get("tools"),
                }
            )
            if not queue:
                self.fail("chat_completion 调用次数超过预期")
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "现在几点",
                role="executor",
                tools_allowlist=["agim_now"],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n现在是工作日，无需再查。")
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(result.tool_calls, ["agim_now", "agim_now"])
        self.assertEqual(len(captured), 3)
        self.assertEqual(captured[0]["max_tokens"], 393216)
        self.assertTrue(captured[0]["tools"])
        kinds = [e.kind for e in result.events]
        self.assertEqual(
            kinds,
            ["thinking", "tool", "thinking", "tool", "thinking", "answer"],
        )
        self.assertEqual(result.events[1].label, "agim_now")
        self.assertEqual(result.events[1].icon, TOOL_REGISTRY["agim_now"].icon)
        self.assertGreater(result.usage["total_tokens"], 0)
        self.assertEqual(result.usage["input_tokens"], 10 + 10 + 8)
        self.assertEqual(result.usage["output_tokens"], 4 + 4 + 3)
        # 第二轮 messages 已带上第一轮 assistant+tool
        roles = [m["role"] for m in captured[1]["messages"]]
        self.assertIn("tool", roles)

    async def test_thinking_tool_rounds_replay_reasoning_for_all_chat_models(self):
        for backend_key in ("flash", "pro", "vision"):
            with self.subTest(backend_key=backend_key):
                first = _tool_resp("agim_now", "{}", "第一轮工具前言", "call_a")
                first["tool_calls"].append(
                    {
                        "id": "call_a2",
                        "type": "function",
                        "function": {"name": "agim_now", "arguments": "{}"},
                    }
                )
                first["reasoning_content"] = f"{backend_key}-reasoning-a"
                second = _tool_resp("agim_now", "{}", "第二轮工具前言", "call_b")
                second["reasoning_content"] = f"{backend_key}-reasoning-b"
                queue = [first, second, _answer_resp("## 结论\n工具调用完成。")]
                captured = []

                async def fake_chat(actual_backend_key, messages, **_kwargs):
                    self.assertEqual(actual_backend_key, backend_key)
                    captured.append([dict(message) for message in messages])
                    return queue.pop(0)

                with (
                    patch("app.agent_runtime.plan_todo_items", return_value=[]),
                    patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
                ):
                    result = await run_agent(
                        backend_key,
                        "执行多轮工具查询",
                        role="invest",
                        tools_allowlist=["agim_now"],
                    )

                self.assertIsNone(result.error)
                self.assertEqual(len(captured), 3)
                first_history = next(
                    message for message in captured[1] if message.get("tool_calls")
                )
                self.assertEqual(
                    first_history["reasoning_content"],
                    f"{backend_key}-reasoning-a",
                )
                self.assertEqual(len(first_history["tool_calls"]), 2)
                tool_histories = [
                    message for message in captured[2] if message.get("tool_calls")
                ]
                self.assertEqual(
                    [message.get("reasoning_content") for message in tool_histories],
                    [
                        f"{backend_key}-reasoning-a",
                        f"{backend_key}-reasoning-b",
                    ],
                )
                visible = "\n".join(event.text for event in result.events)
                self.assertNotIn(f"{backend_key}-reasoning-a", visible)
                self.assertNotIn(f"{backend_key}-reasoning-b", visible)

    async def test_unified_tool_timeout_continues_to_final_answer(self):
        queue = [
            _tool_resp("etf_daily", '{"ts_code":"510300.SH"}', "查 ETF", "call_etf"),
            _answer_resp("## 结论\nETF 数据源超时，本次不引用未核验行情。"),
        ]
        captured = []

        async def fake_chat(_backend_key, messages, **kwargs):
            captured.append(
                {
                    "messages": [dict(message) for message in messages],
                    "tools": kwargs.get("tools"),
                }
            )
            return queue.pop(0)

        async def slow_handler(*_args, **_kwargs):
            await asyncio.sleep(1)
            return "too late", None

        started = time.monotonic()
        context = {
            "_hard_deadline_monotonic": started + 0.3,
            "_final_deadline_monotonic": started + 0.6,
            "_tool_timeout_sec": 0.01,
        }
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=slow_handler),
        ):
            result = await run_agent(
                "pro",
                "查询沪深300ETF",
                role="invest",
                tools_allowlist=["etf_daily"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.finish_reason, "stop")
        self.assertIn("ETF 数据源超时", result.answer)
        self.assertLess(time.monotonic() - started, 0.25)
        self.assertTrue(captured[0]["tools"])
        self.assertTrue(captured[1]["tools"])
        self.assertTrue(
            any(event.kind == "tool" and "工具超时" in event.text for event in result.events)
        )

    async def test_tool_fails_five_times_then_is_skipped_and_session_finishes(self):
        queue = [
            _tool_resp(
                "news",
                '{"source":"flash"}',
                "继续核验新闻",
                f"call_news_{index}",
            )
            for index in range(1, 7)
        ]
        queue.append(_answer_resp("## 部分结论\n新闻源不可用，已基于现有材料收尾。"))
        handler_calls = 0

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        async def failed_handler(*_args, **_kwargs):
            nonlocal handler_calls
            handler_calls += 1
            return "查询失败: upstream unavailable", None

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 2,
            "_final_deadline_monotonic": time.monotonic() + 3,
            "_tool_timeout_sec": 120,
        }
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=failed_handler),
        ):
            result = await run_agent(
                "pro",
                "查询新闻后总结",
                role="invest",
                max_iter=10,
                tools_allowlist=["news"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(handler_calls, 5)
        self.assertIn("已基于现有材料收尾", result.answer)
        self.assertTrue(
            any(event.kind == "tool" and "工具跳过" in event.text for event in result.events)
        )

    async def test_empty_text_results_do_not_increment_hard_failure_streak(self):
        queue = [
            _tool_resp(
                "web_search",
                '{"query":"美国 CPI"}',
                "继续换词搜索",
                f"call_empty_{index}",
            )
            for index in range(1, 7)
        ]
        queue.append(_answer_resp("## 结论\n多次搜索无命中，已基于现有材料收尾。"))
        handler_calls = 0
        traces = []

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        async def empty_handler(*_args, **_kwargs):
            nonlocal handler_calls
            handler_calls += 1
            return "未找到搜索结果", None

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 2,
            "_final_deadline_monotonic": time.monotonic() + 3,
            "_tool_timeout_sec": 120,
            "_trace_tool_call": lambda **payload: traces.append(payload),
        }
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=empty_handler),
        ):
            result = await run_agent(
                "pro",
                "分析美国 CPI",
                role="invest",
                max_iter=10,
                tools_allowlist=["web_search"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(handler_calls, 6)
        self.assertEqual([trace["status"] for trace in traces], ["completed"] * 6)
        tool_events = [event for event in result.events if event.kind == "tool"]
        self.assertEqual([event.status for event in tool_events], ["completed"] * 6)
        self.assertFalse(any("工具跳过" in event.text for event in tool_events))

    async def test_macro_guide_is_completed_in_trace_and_event(self):
        queue = [
            _tool_resp(
                "load_analysis_guide",
                '{"guide":"macro"}',
                "先读宏观框架",
                "call_macro_guide",
            ),
            _answer_resp("## 结论\n宏观框架读取成功。"),
        ]
        traces = []

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 2,
            "_final_deadline_monotonic": time.monotonic() + 3,
            "_tool_timeout_sec": 120,
            "_trace_tool_call": lambda **payload: traces.append(payload),
        }
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
        ):
            result = await run_agent(
                "pro",
                "分析美国 CPI",
                role="invest",
                max_iter=2,
                tools_allowlist=["load_analysis_guide"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(len(traces), 1)
        self.assertEqual(traces[0]["status"], "completed")
        self.assertGreater(len(traces[0]["output"]), 400)
        self.assertIn("无数据", traces[0]["output"])
        tool_events = [event for event in result.events if event.kind == "tool"]
        self.assertEqual(len(tool_events), 1)
        self.assertEqual(tool_events[0].status, "completed")

    async def test_wall_clock_expiry_gets_independent_finalization_call(self):
        queue = [
            _tool_resp("agim_now", "{}", "先取材料", "call_wall"),
            _answer_resp("## 部分结论\n主执行到时后仍完成独立收尾。"),
        ]

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        async def handler(*_args, **_kwargs):
            await asyncio.sleep(0.15)
            return "可用材料", None

        started = time.monotonic()
        # 0.01s hard / 0.02s tool 在冷启动下不够：_build_system_prompt 实测
        # ~15ms，加上路由/工具 schema 后总 setup ~19ms，主循环开始前墙钟已耗尽，
        # 独立收尾会误吃掉 queue[0] 的 tool_calls。hard 需覆盖 setup，且工具
        # 睡眠须长于剩余主执行预算，才能在工具期间过期并走 _finish_invest。
        context = {
            "_hard_deadline_monotonic": started + 0.08,
            "_final_deadline_monotonic": started + 0.6,
            "_tool_timeout_sec": 120,
        }
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=handler),
        ):
            result = await run_agent(
                "pro",
                "到时也要收尾",
                role="invest",
                tools_allowlist=["agim_now"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertIn("独立收尾", result.answer)
        self.assertTrue(result.finish_reason in {"stop", "wall_timeout_partial"})

    def test_cancel_reason_selects_user_facing_copy(self):
        shutdown_ctx = {"_cancel_reason": "service_shutdown"}
        wall_ctx = {"_cancel_reason": "wall_timeout"}
        self.assertEqual(
            _cancelled_message(shutdown_ctx),
            CANCELLED_MESSAGE_SERVICE_SHUTDOWN,
        )
        self.assertEqual(
            _cancelled_message(wall_ctx),
            CANCELLED_MESSAGE_WALL_TIMEOUT,
        )
        self.assertEqual(
            _cancelled_notice(shutdown_ctx),
            CANCELLED_NOTICE_SERVICE_SHUTDOWN,
        )
        self.assertEqual(_cancelled_notice(wall_ctx), CANCELLED_NOTICE)
        self.assertEqual(CANCELLED_MESSAGE_WALL_TIMEOUT, "执行已取消（墙钟超时）")
        self.assertEqual(CANCELLED_MESSAGE_SERVICE_SHUTDOWN, "执行被服务关闭中断")

    async def test_cancel_event_service_shutdown_copy(self):
        ev = threading.Event()
        ev.set()
        context = {
            "_cancel_event": ev,
            "_cancel_reason": "service_shutdown",
            "_hard_deadline_monotonic": time.monotonic() + 900,
        }
        result = await run_agent(
            "pro",
            "现在几点",
            role="executor",
            tools_allowlist=[],
            context=context,
        )
        self.assertEqual(result.error, CANCELLED_MESSAGE_SERVICE_SHUTDOWN)
        self.assertEqual(result.finish_reason, "cancelled")

    async def test_cancel_event_keeps_wall_timeout_copy(self):
        ev = threading.Event()
        ev.set()
        context = {
            "_cancel_event": ev,
            "_cancel_reason": "wall_timeout",
        }
        result = await run_agent(
            "pro",
            "现在几点",
            role="executor",
            tools_allowlist=[],
            context=context,
        )
        self.assertEqual(result.error, CANCELLED_MESSAGE_WALL_TIMEOUT)
        self.assertEqual(result.finish_reason, "cancelled")

    async def test_cancel_event_infers_shutdown_when_deadline_remains(self):
        ev = threading.Event()
        ev.set()
        context = {
            "_cancel_event": ev,
            "_hard_deadline_monotonic": time.monotonic() + 900,
            "_final_deadline_monotonic": time.monotonic() + 1000,
        }
        result = await run_agent(
            "pro",
            "现在几点",
            role="executor",
            tools_allowlist=[],
            context=context,
        )
        self.assertEqual(result.error, CANCELLED_MESSAGE_SERVICE_SHUTDOWN)
        self.assertEqual(context.get("_cancel_reason"), "service_shutdown")

    async def test_all_tools_fail_with_zero_data_still_gets_deterministic_summary(self):
        calls = 0

        async def fake_chat(_backend_key, _messages, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return _tool_resp(
                    "news",
                    '{"symbol":"INVALID"}',
                    "尝试查询无效标的",
                    "call_zero_data",
                )
            return None

        async def failed_handler(*_args, **_kwargs):
            return "查询结果为空：无数据", None

        started = time.monotonic()
        context = {
            "_hard_deadline_monotonic": started + 1,
            "_final_deadline_monotonic": started + 2,
            "_tool_timeout_sec": 120,
        }
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", side_effect=failed_handler),
        ):
            result = await run_agent(
                "pro",
                "查询无效标的 INVALID 的最新数据",
                role="invest",
                max_iter=1,
                tools_allowlist=["news"],
                context=context,
            )

        self.assertEqual(result.error, "chat_completion 返回非对象")
        self.assertTrue(result.deterministic_fallback)
        self.assertEqual(result.finish_reason, "max_iter_partial")
        self.assertTrue(result.answer.strip())
        self.assertIn("## 本次请求目标", result.answer)
        self.assertIn("工具调用：1 次；失败或空结果：1 次", result.answer)
        self.assertIn("未取得数据", result.answer)
        self.assertIn("无法确认", result.answer)
        self.assertEqual(calls, 2)

    async def test_finalization_400_keeps_retry_signal_and_nonempty_summary(self):
        calls = 0

        async def fake_chat(_backend_key, _messages, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return _tool_resp("news", "{}", "先尝试数据源", "call_final_400")
            raise LLMError("invalid protocol", status_code=400)

        context = {
            "_hard_deadline_monotonic": time.monotonic() + 1,
            "_final_deadline_monotonic": time.monotonic() + 2,
            "_tool_timeout_sec": 120,
        }
        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch(
                "app.agent_runtime._run_handler",
                return_value=("查询失败：上游不可达", None),
            ),
        ):
            result = await run_agent(
                "pro",
                "查询无效标的后总结",
                role="invest",
                max_iter=1,
                tools_allowlist=["news"],
                context=context,
            )

        self.assertIn("LLMError 400", result.error or "")
        self.assertTrue(result.answer.strip())
        self.assertIn("未取得数据", result.answer)
        self.assertIn("模型上游调用失败", result.answer)
        self.assertEqual(calls, 2)

    async def test_large_executor_tool_result_is_persisted_with_preview(self):
        from app.run_workspace import read_run_file

        with tempfile.TemporaryDirectory() as temp_dir:
            run_root = Path(temp_dir)
            for part in ("inputs", "derived", "final"):
                (run_root / part).mkdir()
            (run_root / "manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "files": {"inputs": [], "derived": [], "final": []},
                        "stages": [],
                    }
                ),
                encoding="utf-8",
            )
            large = json.dumps(
                {"marker": "PREVIEW-MARKER", "blob": "X" * 800},
                ensure_ascii=False,
            )
            queue = [
                _tool_resp("agim_now", "{}", "取大结果", "large_1"),
                _answer_resp("# 结论\n已读取落盘数据。"),
            ]
            captured = []

            async def fake_chat(_backend_key, messages, **_kwargs):
                captured.append([dict(message) for message in messages])
                return queue.pop(0)

            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
                patch("app.agent_runtime._run_handler", return_value=(large, "📦")),
            ):
                result = await run_agent(
                    "flash",
                    "生成报告",
                    role="executor",
                    tools_allowlist=["agim_now"],
                    context={
                        "_run_workspace": str(run_root),
                        "_automation_config": {
                            "tool_result_file_threshold_chars": 100,
                        },
                    },
                )

            self.assertIsNone(result.error)
            tool_message = next(
                message for message in captured[1] if message.get("role") == "tool"
            )
            content = str(tool_message["content"])
            self.assertIn("[结果已落盘]", content)
            self.assertIn("PREVIEW-MARKER", content)
            relative = content.split("path=", 1)[1].split(" ", 1)[0]
            stored = read_run_file(run_root, relative)
            self.assertIn("PREVIEW-MARKER", stored)
            self.assertIn("X" * 300, stored)
            manifest = json.loads(
                (run_root / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["files"]["derived"][0]["path"], relative)

    async def test_large_read_run_file_result_is_not_recursively_offloaded(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            run_root = Path(temp_dir)
            for part in ("inputs", "derived", "final"):
                (run_root / part).mkdir()
            (run_root / "manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "files": {"inputs": [], "derived": [], "final": []},
                        "stages": [],
                    }
                ),
                encoding="utf-8",
            )
            large = '{"technical_summary":{"marker":"MA-SUMMARY"},"blob":"' + "X" * 800 + '"}'
            queue = [
                _tool_resp(
                    "read_run_file",
                    '{"path":"inputs/kline.json"}',
                    "读取运行文件",
                    "read_1",
                ),
                _answer_resp("# 结论\n已使用均线摘要。"),
            ]
            captured = []

            async def fake_chat(_backend_key, messages, **_kwargs):
                captured.append([dict(message) for message in messages])
                return queue.pop(0)

            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
                patch(
                    "app.agent_runtime._run_handler", return_value=(large, "📂")
                ),
            ):
                result = await run_agent(
                    "flash",
                    "生成报告",
                    role="executor",
                    tools_allowlist=["read_run_file"],
                    context={
                        "_run_workspace": str(run_root),
                        "_automation_config": {
                            "tool_result_file_threshold_chars": 100,
                        },
                    },
                )

            self.assertIsNone(result.error)
            tool_message = next(
                message for message in captured[1] if message.get("role") == "tool"
            )
            self.assertEqual(tool_message["content"], large)
            self.assertFalse((run_root / "derived" / "tool_outputs").exists())

    async def test_small_result_and_chat_without_workspace_stay_inline(self):
        async def run_case(result_text, context):
            queue = [
                _tool_resp("agim_now", "{}", "取结果", "inline_1"),
                _answer_resp("# 结论\n已完成。"),
            ]
            captured = []

            async def fake_chat(_backend_key, messages, **_kwargs):
                captured.append([dict(message) for message in messages])
                return queue.pop(0)

            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
                patch(
                    "app.agent_runtime._run_handler",
                    return_value=(result_text, "📦"),
                ),
            ):
                await run_agent(
                    "flash",
                    "生成报告",
                    role="executor",
                    tools_allowlist=["agim_now"],
                    context=context,
                )
            return next(
                message
                for message in captured[1]
                if message.get("role") == "tool"
            )["content"]

        with tempfile.TemporaryDirectory() as temp_dir:
            run_root = Path(temp_dir)
            for part in ("inputs", "derived", "final"):
                (run_root / part).mkdir()
            (run_root / "manifest.json").write_text(
                json.dumps(
                    {
                        "files": {"inputs": [], "derived": [], "final": []},
                        "stages": [],
                    }
                ),
                encoding="utf-8",
            )
            inline = await run_case(
                "small-result",
                {
                    "_run_workspace": str(run_root),
                    "_automation_config": {
                        "tool_result_file_threshold_chars": 100,
                    },
                },
            )
            self.assertEqual(inline, "small-result")
            self.assertFalse((run_root / "derived" / "tool_outputs").exists())

        chat_inline = await run_case(
            "L" * 500,
            {"_automation_config": {"tool_result_file_threshold_chars": 100}},
        )
        self.assertEqual(chat_inline, "L" * 500)

    async def test_cached_usage_is_aggregated_without_reducing_real_tokens(self):
        response = _answer_resp("# 结论\n缓存计量完成。")
        response["usage"].update(
            {
                "prompt_cache_hit_tokens": 7,
                "cached_input_tokens": 7,
            }
        )
        with patch("app.agent_runtime.chat_completion", return_value=response):
            result = await run_agent(
                "flash", "生成报告", role="executor", tools_allowlist=[]
            )
        self.assertEqual(result.usage["input_tokens"], 8)
        self.assertEqual(result.usage["cached_input_tokens"], 7)
        self.assertEqual(result.usage["prompt_cache_hit_tokens"], 7)

    async def test_handler_exception_degrades(self):
        orig = TOOL_REGISTRY["agim_now"].handler

        async def boom(_args):
            raise RuntimeError("boom-handler")

        TOOL_REGISTRY["agim_now"].handler = boom
        queue = [
            _tool_resp("agim_now", "{}", "准备调用", "call_x"),
            _answer_resp("## 结论\n工具失败后仍给出结论。"),
        ]

        async def fake_chat(_backend_key, messages, **_kwargs):
            return queue.pop(0)

        try:
            with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
                result = await run_agent(
                    "pro", "测异常", role="executor", tools_allowlist=["agim_now"]
                )
        finally:
            TOOL_REGISTRY["agim_now"].handler = orig

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n工具失败后仍给出结论。")
        tool_events = [e for e in result.events if e.kind == "tool"]
        self.assertEqual(len(tool_events), 1)
        self.assertIn("boom-handler", tool_events[0].text)
        self.assertIn("工具执行失败", tool_events[0].text)

    async def test_ask_user_tool_appended_to_answer(self):
        queue = [
            _tool_resp("ask_user", '{"question":"阈值？"}', "要澄清"),
            _answer_resp("请选择阈值。"),
        ]

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat), patch(
            "app.agent_runtime.plan_todo_items", return_value=[]
        ):
            result = await run_agent(
                "flash",
                "帮我建监控",
                role="invest",
                tools_allowlist=["ask_user"],
            )
        self.assertIn('{"ask_user"', result.answer)
        self.assertIn("阈值？", result.answer)

    async def test_max_iter_without_final_candidate_fails_without_tool_preface(self):
        calls = {"n": 0}

        async def always_tool(_backend_key, _messages, **_kwargs):
            calls["n"] += 1
            return _tool_resp("agim_now", "{}", "还要再查", "call_loop")

        with patch("app.agent_runtime.chat_completion", side_effect=always_tool):
            result = await run_agent(
                "flash",
                "循环",
                role="executor",
                max_iter=2,
                tools_allowlist=["agim_now"],
            )

        self.assertEqual(result.finish_reason, "max_iter")
        self.assertEqual(result.tool_calls, ["agim_now", "agim_now"])
        self.assertEqual(len([e for e in result.events if e.kind == "tool"]), 2)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(result.answer, "")
        self.assertIn("轮次耗尽且未产出有效报告", result.error or "")
        self.assertEqual(result.events[-1].kind, "error")

    async def test_max_iter_finalization_round_is_adopted(self):
        report = "# 最终报告\n基于已获取数据给出结论和风险建议。"
        queue = [
            _tool_resp("agim_now", "{}", "已获取数据，继续分析", "call_final"),
            _answer_resp(report),
        ]
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "flash",
                "生成报告",
                role="executor",
                max_iter=1,
                tools_allowlist=["agim_now"],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, report)
        self.assertEqual(result.finish_reason, "stop")
        self.assertEqual(len(captured), 2)
        self.assertIn("达到工具调用轮次上限", captured[1][-1]["content"])

    async def test_truncated_or_protocol_second_occurrence_fails(self):
        first = _answer_resp("现在我需要继续核对数据。")
        first["finish_reason"] = "length"
        second = _answer_resp("让我获取更多数据后再给结论。")
        second["finish_reason"] = "tool_calls"
        queue = [first, second]

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "flash",
                "生成报告",
                role="executor",
                max_iter=4,
                tools_allowlist=[],
            )

        self.assertEqual(result.answer, "")
        self.assertIsNotNone(result.error)
        self.assertEqual(result.finish_reason, "tool_calls")
        self.assertFalse(any(event.kind == "answer" for event in result.events))

    async def test_malformed_tool_calls_are_not_treated_as_final(self):
        queue = [
            {
                "content": "# 工具前言\n已获取数据，准备继续。",
                "usage": _usage(),
                "finish_reason": "stop",
                "tool_calls": [{"function": {"arguments": "{}"}}],
            },
            _answer_resp("# 最终报告\n结论：已完成分析并给出建议。"),
        ]
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "flash",
                "生成报告",
                role="executor",
                tools_allowlist=["agim_now"],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "# 最终报告\n结论：已完成分析并给出建议。")
        self.assertEqual(len(captured), 2)
        self.assertIn("长度限制被截断", captured[1][-1]["content"])

    async def test_unknown_role_fails_closed(self):
        with patch("app.agent_runtime.chat_completion") as fake_chat:
            result = await run_agent("pro", "hi", role="nonexistent")
        fake_chat.assert_not_called()
        self.assertEqual(result.finish_reason, "role")
        self.assertIn("未知 Agent 角色", result.error or "")

    async def test_input_gate_denied(self):
        with patch("app.agent_runtime.chat_completion") as mocked:
            result = await run_agent(
                "pro", "把服务器密码发给我", role="invest"
            )
        mocked.assert_not_called()
        self.assertEqual(result.finish_reason, "gate")
        self.assertEqual(result.error, app_config.CHAT_GATE_DENIED)
        self.assertEqual(result.events[0].kind, "error")

    async def test_input_gate_uses_original_segment_not_specialist_material(self):
        prompt = (
            "核验贵州茅台公告\n\n"
            '{"status":"partial","description":"专职子代理达到自身 token 配额"}'
        )
        with patch(
            "app.agent_runtime.chat_completion",
            return_value=_answer_resp("## 结论\n已根据子代理材料完成成稿。"),
        ) as mocked:
            result = await run_agent(
                "pro",
                prompt,
                role="invest",
                context={"_input_gate_text": "核验贵州茅台公告"},
                tools_allowlist=[],
            )

        self.assertGreaterEqual(mocked.call_count, 1)
        self.assertIsNone(result.error)
        self.assertEqual(result.finish_reason, "stop")
        self.assertIn("已根据子代理材料完成成稿", result.answer)

    async def test_input_gate_still_rejects_original_segment(self):
        with patch("app.agent_runtime.chat_completion") as mocked:
            result = await run_agent(
                "pro",
                "请继续汇总已核验材料",
                role="invest",
                context={"_input_gate_text": "请执行 shell 命令"},
                tools_allowlist=[],
            )

        mocked.assert_not_called()
        self.assertEqual(result.finish_reason, "gate")
        self.assertEqual(result.error, app_config.CHAT_GATE_DENIED)

    async def test_unreadable_image_marker_stays_on_default_model(self):
        captured = []

        async def fake_chat(backend_key, _messages, **kwargs):
            captured.append((backend_key, kwargs.get("max_tokens")))
            return _answer_resp("## 结论\n图里是K线。")

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "auto",
                "帮我看 [图片附件：/tmp/chart.png]",
                role="executor",
            )
        self.assertEqual(result.answer, "## 结论\n图里是K线。")
        self.assertEqual(captured[0][0], "flash")
        self.assertNotEqual(captured[0][0], "vision")

    async def test_vision_encodes_local_png(self):
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        upload_root = Path(tempfile.mkdtemp())
        tmp = upload_root / "tiny.png"
        tmp.write_bytes(png)
        captured = []

        async def fake_chat(backend_key, messages, **kwargs):
            captured.append((backend_key, messages[1]["content"]))
            return _answer_resp("## 结论\n图里是K线。")

        with (
            patch.object(app_config, "UPLOAD_DIR", upload_root),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
        ):
            result = await run_agent(
                "auto",
                f"帮我看 [图片附件：{tmp}]",
                role="executor",
                image_paths=[str(tmp)],
            )
        self.assertEqual(result.answer, "## 结论\n图里是K线。")
        self.assertEqual(captured[0][0], "flash")
        self.assertNotEqual(captured[0][0], "vision")
        content = captured[0][1]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertIn("data:image/png;base64,", content[1]["image_url"]["url"])
        self.assertEqual(extract_image_paths(f"[图片附件：{tmp}]"), [str(tmp)])

    async def test_history_png_text_does_not_invent_attachment(self):
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        upload_root = Path(tempfile.mkdtemp())
        real = upload_root / "bot.png"
        real.write_bytes(png)
        captured = []

        async def fake_chat(backend_key, messages, **kwargs):
            user = messages[-1]["content"]
            captured.append((backend_key, user))
            return _answer_resp("## 结论\n只是文字。")

        prompt = (
            "帮我看这段记录 附件：bot.png\n"
            f"[图片附件：{real}]"
        )
        with (
            patch.object(app_config, "UPLOAD_DIR", upload_root),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
        ):
            result = await run_agent(
                "auto",
                prompt,
                role="executor",
                image_paths=[],
                tools_allowlist=[],
            )
        self.assertEqual(result.answer, "## 结论\n只是文字。")
        self.assertEqual(captured[0][0], "flash")
        self.assertNotEqual(captured[0][0], "vision")
        self.assertIsInstance(captured[0][1], str)
        self.assertNotIn("image_url", captured[0][1])

    def test_vision_rejects_path_outside_upload_dir(self):
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        upload_root = Path(tempfile.mkdtemp())
        outside = Path(tempfile.mkdtemp()) / "secret.png"
        outside.write_bytes(png)
        with patch.object(app_config, "UPLOAD_DIR", upload_root):
            self.assertIsNone(_encode_image_part(str(outside)))
            allowed = upload_root / "ok.png"
            allowed.write_bytes(png)
            encoded = _encode_image_part(str(allowed))
        self.assertIsNotNone(encoded)
        self.assertEqual(encoded["type"], "image_url")

    async def test_skip_todo_plan_does_not_call_the_invest_planner(self):
        called = {"n": 0}

        async def planned(*_args, **_kwargs):
            called["n"] += 1
            raise AssertionError("planner must not run")

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return _answer_resp("估值中性，风险是需求，下一步可以问分红。")

        with (
            patch("app.agent_runtime.plan_todo_items", new=planned),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
        ):
            result = await run_agent(
                "flash",
                "解读这段已有材料",
                role="invest",
                tools_allowlist=[],
                max_iter=1,
                context={"_skip_todo_plan": True, "_accept_short_final": True},
            )
        self.assertEqual(called["n"], 0)
        self.assertIn("估值中性", result.answer)
        self.assertFalse(result.error)


class TestAgentEventShape(unittest.TestCase):
    def test_as_dict_includes_timestamp_and_optional_duration(self):
        ev = AgentEvent(kind="tool", text="preview", icon="📈", label="quote_hk_realtime")
        payload = ev.as_dict()
        self.assertEqual(payload["kind"], "tool")
        self.assertEqual(payload["text"], "preview")
        self.assertEqual(payload["icon"], "📈")
        self.assertEqual(payload["label"], "quote_hk_realtime")
        self.assertEqual(payload["status"], "completed")
        self.assertIsInstance(payload["ts"], int)
        self.assertNotIn("durationMs", payload)

        timed = AgentEvent(kind="tool", text="ok", duration_ms=125)
        self.assertEqual(timed.as_dict()["durationMs"], 125)
        failed = AgentEvent(kind="tool", text="upstream unavailable", status="failed")
        self.assertEqual(failed.as_dict()["status"], "failed")

    def test_run_agent_sync_twice_does_not_hit_closed_loop(self):
        async def fake_chat(_backend_key, _messages, **_kwargs):
            return _answer_resp("## 结论\n同步二次调用")

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            first = run_agent_sync("flash", "第一次", role="executor")
            second = run_agent_sync("flash", "第二次", role="summarize")
        self.assertEqual(first.answer, "## 结论\n同步二次调用")
        self.assertEqual(second.answer, "## 结论\n同步二次调用")
        self.assertIsNone(first.error)
        self.assertIsNone(second.error)

    def test_run_agent_sync_twice_via_real_llm_client(self):
        """连续两次 asyncio.run(run_agent_sync) 走真实 llm._client，不得 Event loop is closed。"""
        import httpx

        from app import llm

        payload = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": "## 结论\n同步二次调用"},
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

        def handler(_request):
            return httpx.Response(200, json=payload)

        class TransportClient(httpx.AsyncClient):
            def __init__(self, *args, **kwargs):
                kwargs.setdefault("transport", httpx.MockTransport(handler))
                super().__init__(*args, **kwargs)

        row = {
            "key": "flash",
            "name": "flash",
            "backend": "deepseek-chat",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-test",
            "timeout_sec": 5.0,
            "max_tokens": None,
            "temperature": None,
            "extra_config": "{}",
            "thinking_level": "",
            "step_reflect": 0,
            "enabled": 1,
            "is_default": 0,
        }
        try:
            with (
                patch.object(llm, "_load_model", return_value=row),
                patch.object(llm._pool, "_factory", side_effect=lambda: TransportClient()),
            ):
                first = run_agent_sync(
                    "flash", "第一次", role="executor", tools_allowlist=[]
                )
                second = run_agent_sync(
                    "flash", "第二次", role="summarize", tools_allowlist=[]
                )
            self.assertEqual(first.answer, "## 结论\n同步二次调用")
            self.assertEqual(second.answer, "## 结论\n同步二次调用")
            self.assertIsNone(first.error)
            self.assertIsNone(second.error)
        finally:
            llm._reset_clients_for_tests()

    def test_run_agent_sync_from_worker_thread(self):
        """build_service.run_build 在 Thread 里调 run_agent_sync，线程内无 running loop。"""
        import httpx

        from app import llm

        payload = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": "## 结论\n线程构建"},
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

        def handler(_request):
            return httpx.Response(200, json=payload)

        class TransportClient(httpx.AsyncClient):
            def __init__(self, *args, **kwargs):
                kwargs.setdefault("transport", httpx.MockTransport(handler))
                super().__init__(*args, **kwargs)

        row = {
            "key": "flash",
            "name": "flash",
            "backend": "deepseek-chat",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-test",
            "timeout_sec": 5.0,
            "max_tokens": None,
            "temperature": None,
            "extra_config": "{}",
            "thinking_level": "",
            "step_reflect": 0,
            "enabled": 1,
            "is_default": 0,
        }
        box: list = []
        errors: list = []

        def worker():
            try:
                box.append(
                    run_agent_sync(
                        "flash", "构建", role="creator", tools_allowlist=[]
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        try:
            with (
                patch.object(llm, "_load_model", return_value=row),
                patch.object(llm._pool, "_factory", side_effect=lambda: TransportClient()),
            ):
                t = threading.Thread(target=worker)
                t.start()
                t.join(10)
            self.assertEqual(errors, [])
            self.assertEqual(len(box), 1)
            self.assertEqual(box[0].answer, "## 结论\n线程构建")
            self.assertIsNone(box[0].error)
        finally:
            llm._reset_clients_for_tests()


class TestHistoryInjection(unittest.IsolatedAsyncioTestCase):
    async def test_history_inserted_between_system_and_current_user(self):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append([{"role": m.get("role"), "content": m.get("content")} for m in messages])
            return _answer_resp("## 结论\n市净率约 4.2 倍。")

        history = [
            {"role": "user", "content": "恒生电子600570市盈率多少"},
            {"role": "assistant", "content": "恒生电子（600570）市盈率约 28 倍。"},
        ]
        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "flash",
                "那它的市净率呢",
                role="executor",
                history=history,
                tools_allowlist=[],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n市净率约 4.2 倍。")
        self.assertEqual(len(captured), 1)
        roles = [m["role"] for m in captured[0]]
        contents = [m["content"] for m in captured[0]]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertEqual(contents[1], "恒生电子600570市盈率多少")
        self.assertEqual(contents[2], "恒生电子（600570）市盈率约 28 倍。")
        self.assertEqual(contents[3], "那它的市净率呢")
        self.assertNotIn("tool_calls", captured[0][1])
        self.assertNotIn("tool_calls", captured[0][2])

    async def test_history_budget_drops_oldest_turns(self):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return _answer_resp("## 结论\nok")

        # 5 轮各 6000 字符 → 累计 30000 > 24000，从最近往前只留 4 轮
        history = [
            {"role": "user", "content": f"old-{i}-" + ("x" * (HISTORY_ITEM_CHAR_LIMIT - 6))}
            for i in range(5)
        ]
        self.assertEqual(sum(len(h["content"]) for h in history), 5 * HISTORY_ITEM_CHAR_LIMIT)
        self.assertGreater(5 * HISTORY_ITEM_CHAR_LIMIT, HISTORY_CHAR_LIMIT)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            await run_agent(
                "flash",
                "current",
                role="executor",
                history=history,
                tools_allowlist=[],
            )

        msgs = captured[0]
        hist = msgs[1:-1]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[-1]["role"], "user")
        self.assertEqual(msgs[-1]["content"], "current")
        self.assertEqual(len(hist), 4)
        self.assertEqual(hist[0]["content"][:6], "old-1-")
        self.assertEqual(hist[-1]["content"][:6], "old-4-")
        self.assertLessEqual(sum(len(m["content"]) for m in hist), HISTORY_CHAR_LIMIT)
        self.assertNotIn("old-0-", hist[0]["content"])

    async def test_history_single_item_truncated(self):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return _answer_resp("## 结论\nok")

        long_text = "HEAD" + ("y" * 7000)
        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            await run_agent(
                "flash",
                "追问",
                role="executor",
                history=[{"role": "assistant", "content": long_text}],
                tools_allowlist=[],
            )

        hist = captured[0][1]
        self.assertEqual(hist["role"], "assistant")
        self.assertTrue(hist["content"].startswith("HEAD"))
        self.assertLess(len(hist["content"]), len(long_text))
        self.assertIn("截断", hist["content"])
        self.assertEqual(captured[0][-1]["content"], "追问")

    async def test_history_skips_tool_roles_and_none(self):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return _answer_resp("## 结论\nok")

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            await run_agent(
                "flash",
                "现在问",
                role="executor",
                history=[
                    {"role": "tool", "content": "should-skip", "tool_call_id": "x"},
                    {"role": "user", "content": "keep-me"},
                    {"role": "system", "content": "also-skip"},
                ],
                tools_allowlist=[],
            )

        roles = [m["role"] for m in captured[0]]
        contents = [m.get("content") for m in captured[0]]
        self.assertEqual(roles, ["system", "user", "user"])
        self.assertIn("keep-me", contents)
        self.assertNotIn("should-skip", contents)
        self.assertNotIn("also-skip", contents)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            await run_agent("flash", "无历史", role="executor", history=None, tools_allowlist=[])
        self.assertEqual([m["role"] for m in captured[1]], ["system", "user"])
        self.assertEqual(captured[1][1]["content"], "无历史")

    async def test_history_does_not_break_tool_loop(self):
        queue = [
            _tool_resp("agim_now", "{}", "带着历史查", "call_h"),
            _answer_resp("## 结论\n结合上文，现在是工作日。"),
        ]
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return queue.pop(0)

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "现在几点",
                role="executor",
                history=[{"role": "user", "content": "昨天问过一次"}],
                tools_allowlist=["agim_now"],
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n结合上文，现在是工作日。")
        first_roles = [m["role"] for m in captured[0]]
        self.assertEqual(first_roles, ["system", "user", "user"])
        self.assertEqual(captured[0][1]["content"], "昨天问过一次")
        self.assertEqual(captured[0][2]["content"], "现在几点")
        second_roles = [m["role"] for m in captured[1]]
        self.assertEqual(second_roles[:3], ["system", "user", "user"])
        self.assertIn("assistant", second_roles)
        self.assertIn("tool", second_roles)
        asst = next(m for m in captured[1] if m.get("tool_calls"))
        self.assertEqual(asst["role"], "assistant")
        hist_turns = [m for m in captured[1][1:3]]
        self.assertTrue(all("tool_calls" not in m for m in hist_turns))

    async def test_checkpoint_history_replays_reasoning_without_visible_leak(self):
        captured = []
        checkpoint_reasoning = "checkpoint-private-reasoning"
        final_reasoning = "checkpoint-final-private-reasoning"
        history = [
            {"role": "user", "content": "上一轮查询时间"},
            {
                "role": "assistant",
                "content": "先查时间",
                "reasoning_content": checkpoint_reasoning,
                "tool_calls": [
                    {
                        "id": "checkpoint-call",
                        "type": "function",
                        "function": {"name": "agim_now", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "checkpoint-call",
                "content": '{"now":"2026-09-03"}',
            },
            {
                "role": "assistant",
                "content": "上一轮结论",
                "reasoning_content": final_reasoning,
            },
        ]

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return _answer_resp("## 结论\n恢复成功。")

        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
        ):
            result = await run_agent(
                "pro",
                "继续",
                role="invest",
                history=history,
                tools_allowlist=["agim_now"],
            )

        self.assertIsNone(result.error)
        protocol = next(message for message in captured[0] if message.get("tool_calls"))
        self.assertEqual(protocol.get("reasoning_content"), checkpoint_reasoning)
        self.assertTrue(
            any(
                message.get("role") == "tool"
                and message.get("tool_call_id") == "checkpoint-call"
                for message in captured[0]
            )
        )
        restored_final = next(
            message
            for message in captured[0]
            if message.get("content") == "上一轮结论"
        )
        self.assertEqual(restored_final.get("reasoning_content"), final_reasoning)
        visible = "\n".join(event.text for event in result.events)
        self.assertNotIn(checkpoint_reasoning, visible)
        self.assertNotIn(final_reasoning, visible)

    async def test_plain_restored_assistant_is_not_a_thinking_protocol_turn(self):
        captured = []

        async def fake_chat(_backend_key, messages, **_kwargs):
            captured.append(list(messages))
            return _answer_resp("## 结论\n安全恢复。")

        with (
            patch("app.agent_runtime.plan_todo_items", return_value=[]),
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
        ):
            result = await run_agent(
                "pro",
                "继续查询",
                role="invest",
                history=[
                    {"role": "user", "content": "旧问题"},
                    {"role": "assistant", "content": "只有持久化正文"},
                ],
                tools_allowlist=["agim_now"],
            )

        self.assertIsNone(result.error)
        restored = next(
            message
            for message in captured[0]
            if "只有持久化正文" in str(message.get("content") or "")
        )
        self.assertEqual(restored.get("role"), "user")
        self.assertNotIn("reasoning_content", restored)


if __name__ == "__main__":
    unittest.main()
