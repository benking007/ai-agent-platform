"""Phase B specialist dispatch runtime, safety, budget, fan-out, and trace tests."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import config
from app.agent_harness import AgentExecutionMode, AgentRunIdentity, AgentSurface
from app.agent_runtime import (
    AgentEvent,
    AgentResult,
    _run_handler,
    _trace_tool_call,
    default_tool_allowlist,
)
from app.agent_tools import TOOL_REGISTRY, bind_tool_context_args
from app.automation_policy import AUTOMATION_TOOL_GROUPS
from app.chat_trace import ChatTraceWriter, load_chat_trace
from app.orchestration_core import TokenBudget
from app.subagent_dispatch import (
    bind_subagent_dispatch_state,
    dispatch_subagents,
    readonly_subagent_tools,
    specialist_dispatch_prompt,
)
from app.subagent_registry import resolve_subagent_tools, suggest_subagents


def _groups(*enabled: str) -> dict[str, bool]:
    selected = set(enabled)
    return {name: name in selected for name in AUTOMATION_TOOL_GROUPS}


def _config(
    name: str = "quote_specialist",
    *,
    enabled: bool = True,
    description: str = "读取指定标的行情并核验日期与价格口径，仅用于结构化行情复核。",
    tools: tuple[str, ...] = ("quote_a_realtime",),
    timeout: float = 2.0,
    input_quota: int = 2_000,
    output_quota: int = 1_000,
    model_alias: str | None = None,
) -> dict:
    groups = _groups()
    for group, members in AUTOMATION_TOOL_GROUPS.items():
        if any(tool in members for tool in tools):
            groups[group] = True
    return {
        "name": name,
        "display_name": f"{name} 专员",
        "description": description,
        "enabled": enabled,
        "agent_type": "executor",
        "model_alias": model_alias,
        "constraint_file": None,
        "prompt_override": "只返回已核验结论。",
        "tool_whitelist": list(tools),
        "tool_groups_override": groups,
        "readonly": True,
        "max_react_steps": 4,
        "token_quota": {
            "input_tokens": input_quota,
            "output_tokens": output_quota,
        },
        "timeout_seconds": timeout,
        "audit_level": "strict",
        "fallback_policy": {"on_source_failure": "mark_gap"},
        "params_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    }


def _answer(*, dimension: str = "specialist_task") -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "status": "success",
            "coverage": {
                "required_dimensions": [dimension],
                "covered_dimensions": [dimension],
                "missing_dimensions": [],
            },
            "claims": [
                {
                    "dimension": dimension,
                    "kind": "research_finding",
                    "statement": "行情日期与价格口径已核验",
                    "as_of": "2026-09-07",
                    "confidence": "high",
                }
            ],
            "gaps": [],
            "summary": "行情核验完成，可供主代理成稿。",
        },
        ensure_ascii=False,
    )


class SpecialistDispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_dir.cleanup)
        self.root_patch = patch.object(
            config, "ARTIFACTS_ROOT", Path(self.temporary_dir.name)
        )
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.identity = AgentRunIdentity.create(
            run_id="chat-specialist-test",
            trace_id="trace-chat-specialist-test",
            surface=AgentSurface.CHAT,
            mode=AgentExecutionMode.SINGLE,
            role="invest",
            backend="flash",
        )

    def _context(self, **extra) -> dict:
        return {
            "_agent_role": "invest",
            "_agent_run": self.identity.as_dict(),
            "_automation_config": {
                "tool_groups": {name: True for name in AUTOMATION_TOOL_GROUPS}
            },
            "_dispatch_user_prompt": "请核验贵州茅台行情",
            "_final_deadline_monotonic": time.monotonic() + 5,
            **extra,
        }

    def test_tool_registration_is_readonly_and_main_only(self) -> None:
        spec = TOOL_REGISTRY["dispatch_subagent"]
        self.assertEqual(spec.access, "read")
        self.assertIn("dispatch_subagent", default_tool_allowlist("invest"))
        self.assertNotIn("dispatch_subagent", default_tool_allowlist("executor"))
        self.assertEqual(spec.schema["parameters"]["required"], ["name", "params"])
        model_args = bind_tool_context_args(
            "dispatch_subagent",
            {"name": "x", "params": {}, "_dispatch_context": "forged"},
            self._context(),
        )
        self.assertIsInstance(model_args["_dispatch_context"], dict)

    async def test_named_hit_disabled_and_params_schema_rejection(self) -> None:
        configs = {
            "quote_specialist": _config(),
            "disabled_specialist": _config("disabled_specialist", enabled=False),
        }
        calls: list[tuple[str, str]] = []

        async def fake_run(backend, prompt, **_kwargs):
            calls.append((backend, prompt))
            return AgentResult(
                answer=_answer(),
                usage={"input_tokens": 20, "output_tokens": 10},
                tool_calls=["quote_a_realtime"],
            )

        context = self._context()
        bind_subagent_dispatch_state(context, usage_target={}, run_single=fake_run)
        stage_context = dict(context)
        stage_context["_dispatch_user_prompt"] = "本阶段核验贵州茅台最新行情"
        stage_context["_dispatch_parent_backend"] = "pro"
        with patch(
            "app.subagent_dispatch.get_subagent",
            side_effect=lambda name, **_kwargs: configs.get(name),
        ):
            hit = await dispatch_subagents(
                "quote_specialist",
                {"symbol": "600519.SH"},
                parent_context=stage_context,
            )
            disabled = await dispatch_subagents(
                "disabled_specialist",
                {"symbol": "600519.SH"},
                parent_context=context,
            )
            invalid = await dispatch_subagents(
                "quote_specialist", {"symbol": 600519}, parent_context=context
            )
            missing = await dispatch_subagents(
                "missing_specialist",
                {"symbol": "600519.SH"},
                parent_context=context,
            )
        self.assertEqual(hit["status"], "success")
        self.assertEqual(calls[0][0], "pro")
        self.assertIn("本阶段核验贵州茅台最新行情", calls[0][1])
        self.assertEqual(disabled["status"], "failed")
        self.assertEqual(disabled["gaps"][0]["code"], "not_enabled")
        self.assertEqual(invalid["gaps"][0]["code"], "invalid_params")
        self.assertEqual(missing["gaps"][0]["code"], "not_found")

    async def test_tool_intersection_and_runtime_second_boundary(self) -> None:
        config_value = _config(tools=("quote_a_realtime", "news"))
        resolved = resolve_subagent_tools(
            config_value,
            global_groups={
                **{name: True for name in AUTOMATION_TOOL_GROUPS},
                "research_news": False,
            },
        )
        self.assertIn("quote_a_realtime", resolved)
        self.assertNotIn("news", resolved)
        self.assertEqual(
            readonly_subagent_tools(
                ["quote_a_realtime", "memory_save", "ask_user", "dispatch_subagent"]
            ),
            ["quote_a_realtime"],
        )
        text, _icon = await _run_handler(
            "memory_save",
            {"what": "test", "detail": "must-not-run"},
            ["memory_save"],
            {
                "_readonly_tool_boundary": True,
                "_specialist_allowed_tools": ["memory_save"],
            },
        )
        self.assertIn("readonly specialist boundary", text)

    async def test_quota_timeout_and_dual_source_degrade_to_partial(self) -> None:
        quota_config = _config(input_quota=50, output_quota=50)

        async def over_quota(_backend, _prompt, **_kwargs):
            return AgentResult(
                answer=_answer(),
                usage={"input_tokens": 51, "output_tokens": 10},
                tool_calls=["quote_a_realtime"],
            )

        quota_context = self._context()
        bind_subagent_dispatch_state(
            quota_context,
            budget=TokenBudget(
                1_000, 1_000, final_input_reserve=0, final_output_reserve=0
            ),
            usage_target={},
            run_single=over_quota,
        )
        with patch("app.subagent_dispatch.get_subagent", return_value=quota_config):
            quota = await dispatch_subagents(
                quota_config["name"],
                {"symbol": "600519.SH"},
                parent_context=quota_context,
            )
        self.assertEqual(quota["status"], "partial")
        self.assertIn("token_quota_exceeded", {item["code"] for item in quota["gaps"]})

        timeout_config = _config("slow_specialist", timeout=0.01)

        async def slow(_backend, _prompt, **_kwargs):
            await asyncio.sleep(1)
            return AgentResult(answer=_answer(), tool_calls=["quote_a_realtime"])

        timeout_context = self._context()
        bind_subagent_dispatch_state(timeout_context, usage_target={}, run_single=slow)
        with patch("app.subagent_dispatch.get_subagent", return_value=timeout_config):
            timed_out = await dispatch_subagents(
                timeout_config["name"],
                {"symbol": "600519.SH"},
                parent_context=timeout_context,
            )
        self.assertEqual(timed_out["status"], "partial")
        self.assertRegex(timed_out["summary"], "timeout|超时")

        news_config = _config(
            "news_sentinel",
            description="核验指定标的当日新闻，并用内部源与公开网页双源回证。",
            tools=("news", "web_search"),
        )

        async def single_source(_backend, _prompt, **_kwargs):
            return AgentResult(
                answer=_answer(),
                usage={"input_tokens": 20, "output_tokens": 10},
                tool_calls=["news"],
            )

        news_context = self._context()
        bind_subagent_dispatch_state(
            news_context, usage_target={}, run_single=single_source
        )
        with patch("app.subagent_dispatch.get_subagent", return_value=news_config):
            degraded = await dispatch_subagents(
                "news_sentinel", {"symbol": "600519.SH"}, parent_context=news_context
            )
        self.assertEqual(degraded["status"], "partial")
        self.assertIn(
            "dual_source_incomplete", {item["code"] for item in degraded["gaps"]}
        )

    async def test_parallel_fanout_queues_above_three_and_aggregates(self) -> None:
        active = 0
        peak = 0
        lock = asyncio.Lock()

        async def fake_run(_backend, _prompt, **_kwargs):
            nonlocal active, peak
            async with lock:
                active += 1
                peak = max(peak, active)
            await asyncio.sleep(0.03)
            async with lock:
                active -= 1
            return AgentResult(
                answer=_answer(),
                usage={"input_tokens": 20, "output_tokens": 10},
                tool_calls=["quote_a_realtime"],
            )

        context = self._context(_dispatch_concurrency_limit=3)
        state = bind_subagent_dispatch_state(
            context,
            budget=TokenBudget(
                20_000, 10_000, final_input_reserve=0, final_output_reserve=0
            ),
            usage_target={},
            run_single=fake_run,
        )
        names = [f"quote_specialist_{index}" for index in range(5)]
        configs = {name: _config(name) for name in names}
        with patch(
            "app.subagent_dispatch.get_subagent",
            side_effect=lambda name, **_kwargs: configs.get(name),
        ):
            result = await dispatch_subagents(
                names,
                [{"symbol": f"60051{index}.SH"} for index in range(5)],
                parent_context=context,
            )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["fanout"]["queued"], 2)
        self.assertEqual(peak, 3)
        self.assertEqual(len(result["results"]), 5)
        snapshot = state.snapshot()
        self.assertEqual(snapshot["terminal_counts"]["success"], 5)
        self.assertEqual(len(snapshot["subagent_runs"]), 5)
        workspace = Path(snapshot["subagent_runs"][0]["source_ref"]).parents[1]
        self.assertTrue((workspace / "manifest.json").is_file())

    async def test_trace_keeps_root_and_child_span_with_tool_io_and_tokens(
        self,
    ) -> None:
        writer = ChatTraceWriter(
            user_id=0,
            job_id=self.identity.run_id,
            trace_id=self.identity.trace_id,
        )

        async def traced_run(_backend, _prompt, **kwargs):
            child_context = kwargs["context"]
            _trace_tool_call(
                child_context,
                name="quote_a_realtime",
                arguments={"symbol": "600519.SH"},
                output="行情原始响应",
                duration_ms=3,
                status="completed",
            )
            kwargs["on_event"](AgentEvent(kind="thinking", text="核验行情来源与时点"))
            return AgentResult(
                answer=_answer(),
                usage={"input_tokens": 33, "output_tokens": 11},
                tool_calls=["quote_a_realtime"],
            )

        context = self._context(
            _trace_writer=writer,
            _trace_tool_call=writer.record_tool_call,
        )
        bind_subagent_dispatch_state(context, usage_target={}, run_single=traced_run)
        with patch("app.subagent_dispatch.get_subagent", return_value=_config()):
            result = await dispatch_subagents(
                "quote_specialist", {"symbol": "600519.SH"}, parent_context=context
            )
        trace = load_chat_trace(self.identity.trace_id)
        self.assertIsNotNone(trace)
        assert trace is not None
        self.assertTrue(
            all(item["trace_id"] == self.identity.trace_id for item in trace["events"])
        )
        self.assertTrue(result["span_trace_id"])
        span_events = [
            item
            for item in trace["events"]
            if item.get("span_trace_id") == result["span_trace_id"]
        ]
        self.assertTrue(
            any(item.get("kind") == "subagent_started" for item in span_events)
        )
        self.assertTrue(any(item.get("kind") == "thinking" for item in span_events))
        terminal = next(
            item for item in span_events if item.get("kind") == "subagent_terminal"
        )
        self.assertEqual(terminal["token"]["input_tokens"], 33)
        self.assertTrue(
            any(
                item.get("event_type") == "tool_call"
                and item.get("span_trace_id") == result["span_trace_id"]
                for item in trace["events"]
            )
        )

    async def test_specialist_lifecycle_is_forwarded_to_chat_event_callback(
        self,
    ) -> None:
        observed: list[dict] = []

        async def fake_run(_backend, _prompt, **_kwargs):
            return AgentResult(
                answer=_answer(),
                usage={"input_tokens": 20, "output_tokens": 10},
                tool_calls=["quote_a_realtime"],
            )

        context = self._context(_specialist_event_callback=observed.append)
        bind_subagent_dispatch_state(context, usage_target={}, run_single=fake_run)
        with patch("app.subagent_dispatch.get_subagent", return_value=_config()):
            result = await dispatch_subagents(
                "quote_specialist", {"symbol": "600519.SH"}, parent_context=context
            )

        self.assertEqual(result["status"], "success")
        self.assertEqual(
            [item["kind"] for item in observed],
            ["subagent_queued", "subagent_started", "subagent_terminal"],
        )
        self.assertEqual(len({item["dispatch_id"] for item in observed}), 1)
        self.assertEqual(observed[-1]["status"], "success")

    async def test_description_candidates_are_advisory_and_enabled_only(self) -> None:
        rows = [
            _config(
                "news_sentinel",
                description="采集并核验指定标的当日新闻快讯与公告，执行双源回证。",
                tools=("news", "web_search"),
            ),
            _config(
                "data_fetcher",
                description="批量拉取多个标的历史行情与财务数据。",
            ),
        ]
        with patch("app.subagent_registry.get_enabled_subagents", return_value=rows):
            candidates = suggest_subagents("核验贵州茅台今天的新闻和公告", top_k=2)
            prompt = specialist_dispatch_prompt("核验贵州茅台今天的新闻和公告")
        self.assertEqual(candidates[0]["name"], "news_sentinel")
        self.assertIn("候选列表只提供建议", prompt)
        self.assertIn("简单任务", prompt)


if __name__ == "__main__":
    unittest.main()
