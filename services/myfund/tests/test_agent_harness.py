# -*- coding: utf-8 -*-
"""Shared Agent Harness contracts for chat and automation."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from app.agent_harness import (
    AgentExecutionMode,
    AgentRunIdentity,
    AgentRunSpec,
    AgentRunStatus,
    AgentSurface,
    build_subagent_run,
    execute_async_agent_run,
    execute_sync_agent_run,
    read_agent_run_context,
    subagent_runs_from_events,
)


def _result(*, answer: str = "ok", error=None, finish_reason: str = "stop"):
    return SimpleNamespace(
        answer=answer,
        error=error,
        finish_reason=finish_reason,
    )


class AgentHarnessTests(unittest.TestCase):
    def test_identity_is_serializable_and_bound_to_context(self):
        identity = AgentRunIdentity.create(
            run_id="chat-job-1",
            session_id="session-1",
            surface=AgentSurface.CHAT,
            mode=AgentExecutionMode.SINGLE,
            role="invest",
            backend="flash",
        )
        captured = {}

        def adapter(spec, context, on_event):
            captured.update(read_agent_run_context(context) or {})
            on_event({"kind": "thinking", "text": "working"})
            return _result()

        events = []
        outcome = execute_sync_agent_run(
            AgentRunSpec(identity=identity, prompt="分析", context={}),
            invoke=adapter,
            on_event=events.append,
        )

        self.assertEqual(outcome.status, AgentRunStatus.COMPLETED)
        self.assertEqual(captured["run_id"], "chat-job-1")
        self.assertEqual(captured["session_id"], "session-1")
        self.assertEqual(events[0]["run_id"], "chat-job-1")
        self.assertEqual(events[0]["agent_surface"], "chat")

    def test_subagent_run_is_stable_and_maps_legacy_status(self):
        parent = AgentRunIdentity.create(
            run_id="automation-run-9",
            surface="automation",
            mode="orchestrated",
            role="automation_parent",
            backend="pro",
        )
        first = build_subagent_run(
            parent=parent,
            child_key="round-1-child-1",
            surface="automation",
            objective="核验估值",
            status="success",
            summary="已核验",
            role="automation_child",
            backend="flash",
        )
        second = build_subagent_run(
            parent=parent,
            child_key="round-1-child-1",
            surface="automation",
            objective="核验估值",
            status="success",
            role="automation_child",
            backend="flash",
        )

        self.assertEqual(first["run_id"], second["run_id"])
        self.assertEqual(first["parent_run_id"], "automation-run-9")
        self.assertEqual(first["status"], "completed")
        self.assertEqual(first["target"]["kind"], "same_family")
        self.assertEqual(first["brief"]["objective"], "核验估值")

    def test_event_recovery_uses_latest_child_state(self):
        records = subagent_runs_from_events(
            [
                {
                    "kind": "child_started",
                    "card_key": "child-a",
                    "child_label": "公告",
                    "objective_summary": "核验公告",
                },
                {
                    "kind": "child_complete",
                    "card_key": "child-a",
                    "child_label": "公告",
                    "objective_summary": "核验公告",
                    "status": "partial",
                    "key_findings": ["发现一", "发现二"],
                },
            ],
            parent={"run_id": "chat-1"},
            surface="chat",
            role="executor",
            backend="flash",
        )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "partial")
        self.assertIn("发现一", records[0]["summary"])

    def test_timeout_and_partial_status_are_normalized(self):
        identity = AgentRunIdentity.create(
            run_id="run-1",
            surface="chat",
            mode="single",
            role="invest",
            backend="flash",
        )
        timeout = execute_sync_agent_run(
            AgentRunSpec(identity=identity, prompt="x"),
            invoke=lambda *_args: _result(
                answer="", error="timeout", finish_reason="hard_timeout"
            ),
        )
        partial = execute_sync_agent_run(
            AgentRunSpec(identity=identity, prompt="x", context={}),
            invoke=lambda _spec, context, _event: (
                context.__setitem__("_orchestration_summary", {"partial": True})
                or _result(answer="已有部分结论")
            ),
        )

        self.assertEqual(timeout.status, AgentRunStatus.TIMEOUT)
        self.assertEqual(partial.status, AgentRunStatus.PARTIAL)


class AsyncAgentHarnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_adaptive_dispatch_binds_effective_mode_and_goal_contract(self):
        calls = []

        async def single(*_args, **_kwargs):
            calls.append("single")
            return _result(answer="single")

        async def orchestrated(*_args, **kwargs):
            calls.append("orchestrated")
            self.assertEqual(
                read_agent_run_context(kwargs["context"])["mode"], "orchestrated"
            )
            self.assertEqual(
                kwargs["context"]["_research_decision"]["depth"], "focused"
            )
            return _result(answer="research")

        identity = AgentRunIdentity.create(
            run_id="chat-adaptive-1",
            surface="chat",
            mode="adaptive",
            role="invest",
            backend="pro",
        )
        outcome = await execute_async_agent_run(
            AgentRunSpec(identity=identity, prompt="分析 600519"),
            run_single=single,
            run_orchestrated=orchestrated,
            select_mode=lambda _spec: {
                "effective_mode": "orchestrated",
                "depth": "focused",
                "required_dimensions": ["估值", "风险"],
            },
        )

        self.assertEqual(calls, ["orchestrated"])
        self.assertEqual(outcome.identity.mode.value, "orchestrated")
        self.assertEqual(outcome.as_metadata()["mode"], "orchestrated")

    async def test_adaptive_selector_accepts_execution_mode_enum(self):
        calls = []

        async def single(*_args, **_kwargs):
            calls.append("single")
            return _result()

        identity = AgentRunIdentity.create(
            surface="chat",
            mode="adaptive",
            role="invest",
            backend="flash",
        )
        outcome = await execute_async_agent_run(
            AgentRunSpec(identity=identity, prompt="查询行情"),
            run_single=single,
            select_mode=lambda _spec: AgentExecutionMode.SINGLE,
        )

        self.assertEqual(calls, ["single"])
        self.assertEqual(outcome.identity.mode, AgentExecutionMode.SINGLE)

    async def test_async_dispatch_selects_requested_adapter(self):
        calls = []

        async def single(*_args, **_kwargs):
            calls.append("single")
            return _result()

        async def deep(*_args, **kwargs):
            calls.append("deep")
            kwargs["on_event"]({"kind": "thinking", "text": "child"})
            await asyncio.sleep(0)
            return _result(answer="deep-ok")

        identity = AgentRunIdentity.create(
            run_id="chat-deep-1",
            surface="chat",
            mode="deep_research",
            role="invest",
            backend="pro",
        )
        events = []
        outcome = await execute_async_agent_run(
            AgentRunSpec(identity=identity, prompt="深度分析", timeout_sec=1),
            run_single=single,
            run_deep_research=deep,
            on_event=events.append,
        )

        self.assertEqual(calls, ["deep"])
        self.assertEqual(outcome.result.answer, "deep-ok")
        self.assertEqual(events[0]["run_id"], "chat-deep-1")


if __name__ == "__main__":
    unittest.main()
