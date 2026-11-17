"""Golden contract for the three harness entry points: chat, research, routine.

Each scenario drives a real product entry point with only the model
boundary stubbed and records what crosses the harness: the adapter chosen,
the identity bound to the run, the keyword arguments the runtime receives,
the control keys present in the run context, and how events are tagged.
Trace ids and wall-clock values are normalised so the snapshot is stable.

Regenerate after an intentional contract change with
``UPDATE_HARNESS_GOLDEN=1 ./run_tests.sh tests.test_harness_golden`` and
review the JSON diff like any other API change.
"""
from __future__ import annotations

import json
import os
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentEvent, AgentResult
from app.chat_gate_config import ChatGateConfig
from app.tests import patch_mybot_local_billing

GOLDEN_DIR = Path(__file__).parent / "golden" / "harness"
UPDATE = os.environ.get("UPDATE_HARNESS_GOLDEN") == "1"


def _identity_view(agent_run: dict, *, run_id) -> dict:
    view = {
        key: agent_run.get(key)
        for key in ("surface", "mode", "role", "backend", "parent_run_id", "session_id")
    }
    view["run_id"] = "<run_id>" if str(agent_run.get("run_id")) == str(run_id) else agent_run.get("run_id")
    view["trace_id"] = "<trace_id>" if agent_run.get("trace_id") else None
    return view


def _event_view(event: AgentEvent, agent_run: dict) -> dict:
    meta = dict(event.metadata or {})
    for key, placeholder in (("trace_id", "<trace_id>"), ("run_id", "<run_id>")):
        if key in meta and str(meta[key]) == str(agent_run.get(key)):
            meta[key] = placeholder
    return {"kind": event.kind, "metadata": dict(sorted(meta.items()))}


def _control_keys(context: dict) -> list[str]:
    return sorted(key for key in context if key.startswith("_"))


class HarnessGoldenTests(unittest.IsolatedAsyncioTestCase):
    maxDiff = None

    def _assert_golden(self, name: str, observed: dict) -> None:
        path = GOLDEN_DIR / f"{name}.json"
        rendered = json.dumps(observed, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if UPDATE or not path.exists():
            if not UPDATE:
                self.fail(f"missing golden {path}; run with UPDATE_HARNESS_GOLDEN=1")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rendered, encoding="utf-8")
        self.assertEqual(json.loads(rendered), json.loads(path.read_text(encoding="utf-8")))

    def _local_turn_patches(self, stack: ExitStack, *, research: bool) -> None:
        for target in (
            "app.mybot_local._mybot_local_system_base",
            "app.mybot_messaging.messaging_runtime_hint",
            "app.mybot_mentions.load_turn_mention_hint",
            "app.mybot_memo.memo_injection_text",
            "app.skill_service.runtime_hint",
            "app.mybot_work_agreement.runtime_agreement",
        ):
            stack.enter_context(patch(target, return_value=""))
        stack.enter_context(patch("app.mybot_local.bot_chat_tool_allowlist", return_value=["quote_a_realtime"]))
        stack.enter_context(patch("app.skill_service.filter_tools", side_effect=lambda _u, _b, names: names))
        stack.enter_context(patch(
            "app.mybot_models.resolve_mybot_model",
            return_value=SimpleNamespace(key="mybot_pro", thinking_level="max"),
        ))
        stack.enter_context(patch("app.mybot_session.render_transcript_messages_for_prompt", return_value=[]))
        if not research:
            stack.enter_context(patch(
                "app.mybot_research.classify_research_intent",
                return_value=SimpleNamespace(requires_research=False),
            ))
        stack.enter_context(patch_mybot_local_billing())
        stack.enter_context(patch(
            "app.chat_gate_config.get_chat_gate_config",
            return_value=ChatGateConfig.defaults(),
        ))
        stack.enter_context(patch("app.answer_humanizer.humanize_chat_answer", new=AsyncMock(
            side_effect=AssertionError("humanizer disabled by default gate"),
        )))
        stack.enter_context(patch("app.mybot_local.research_enabled_for_bot", return_value=research))
        stack.enter_context(patch("app.mybot_local._persist_research_result", return_value=True))

    async def _run_local_turn(self, text: str = "茅台怎么样") -> list:
        from app.mybot_local import _execute_light_chat

        delivered: list = []
        answer = await _execute_light_chat(
            user_id=1, bot_id=2, run_id=3, text=text, symbols=["600519"],
            persona="", bot_name="盯盘", on_event=delivered.append,
        )
        return [str(answer), [event.kind for event in delivered]]

    async def test_chat_turn_runs_single_mode_through_harness(self):
        seen: dict = {}

        async def agent(backend, prompt, **kwargs):
            event = AgentEvent(kind="thinking", text="查行情")
            kwargs["on_event"](event)
            seen.update(
                backend=backend,
                kwargs=sorted(kwargs),
                agent_run=dict(kwargs["context"]["_agent_run"]),
                control_keys=_control_keys(kwargs["context"]),
                event=event,
            )
            return AgentResult(answer="茅台估值约 30 倍。", finish_reason="stop")

        with ExitStack() as stack:
            self._local_turn_patches(stack, research=False)
            stack.enter_context(patch("app.agent_runtime.run_agent", side_effect=agent))
            answer, kinds = await self._run_local_turn()

        self._assert_golden("chat", {
            "adapter": "run_agent",
            "backend": seen["backend"],
            "identity": _identity_view(seen["agent_run"], run_id=3),
            "adapter_kwargs": seen["kwargs"],
            "control_keys": seen["control_keys"],
            "event": _event_view(seen["event"], seen["agent_run"]),
            "delivered": {"answer": answer, "event_kinds": kinds},
        })

    async def test_research_turn_runs_orchestrated_adapter_without_reminting_trace(self):
        from app.agent_tool_registry import TOOL_REGISTRY

        seen: dict = {}

        async def orchestrated(backend, prompt, **kwargs):
            event = AgentEvent(kind="thinking", text="拆解研究问题")
            kwargs["on_event"](event)
            ctx = kwargs["context"]
            seen.update(
                kwargs=sorted(kwargs),
                agent_run=dict(ctx["_agent_run"]),
                control_keys=_control_keys(ctx),
                tools=list(ctx.get("_mybot_research_tools") or ()),
                event=event,
            )
            return AgentResult(answer="研究结论：估值偏高。", finish_reason="stop")

        harness_trace: dict = {}
        from app import agent_harness

        original_bind = agent_harness.bind_agent_run_context

        def record_bind(context, identity):
            harness_trace.setdefault("trace_id", identity.trace_id)
            return original_bind(context, identity)

        registry = {"quote_a_realtime": TOOL_REGISTRY.get("quote_a_realtime") or SimpleNamespace(access="read")}
        with ExitStack() as stack:
            self._local_turn_patches(stack, research=True)
            stack.enter_context(patch("app.agent_tool_registry.TOOL_REGISTRY", registry))
            stack.enter_context(patch("app.agent_orchestrator.run_orchestrated_chat", side_effect=orchestrated))
            stack.enter_context(patch("app.agent_harness.bind_agent_run_context", side_effect=record_bind))
            stack.enter_context(patch("app.agent_runtime.run_agent", side_effect=AssertionError("research must not run single mode")))
            answer, kinds = await self._run_local_turn("深度分析股票600519")

        self.assertEqual(seen["agent_run"]["trace_id"], harness_trace["trace_id"])
        self._assert_golden("research", {
            "adapter": "run_mybot_research -> run_orchestrated_chat",
            "identity": _identity_view(seen["agent_run"], run_id=3),
            "adapter_kwargs": seen["kwargs"],
            "control_keys": seen["control_keys"],
            "research_tools": seen["tools"],
            "event": _event_view(seen["event"], seen["agent_run"]),
            "delivered": {"answer": answer, "event_kinds": kinds},
        })

    def test_routine_run_uses_sync_harness_contract(self):
        from app.automation_runner import invoke_agent

        seen: dict = {}

        class _Result:
            answer = "早盘无异动。"
            error = None
            usage = {"input_tokens": 3, "output_tokens": 2}
            finish_reason = "stop"

        def fake_sync(backend_key, prompt, **kwargs):
            event = AgentEvent(kind="thinking", text="检查持仓")
            if kwargs.get("on_event"):
                kwargs["on_event"](event)
            seen.update(
                backend=backend_key,
                kwargs=sorted(kwargs),
                agent_run=dict(kwargs["context"]["_agent_run"]),
                control_keys=_control_keys(kwargs["context"]),
                event=event,
            )
            return _Result()

        started = time.monotonic()
        with patch("app.automation_runner.run_agent_sync", side_effect=fake_sync):
            out = invoke_agent("盯盘早报", role="executor", tools_allowlist=["quote_a_realtime"],
                               context={"task_id": "routine-1"})
        self.assertLess(time.monotonic() - started, 5)

        agent_run = seen["agent_run"]
        self.assertEqual(out["agent_run"]["trace_id"], agent_run["trace_id"])
        self._assert_golden("routine", {
            "adapter": "run_agent_sync",
            "backend": seen["backend"],
            "identity": _identity_view(agent_run, run_id=agent_run.get("run_id")),
            "adapter_kwargs": seen["kwargs"],
            "control_keys": seen["control_keys"],
            "event": _event_view(seen["event"], agent_run),
            "response": {
                "ok": out["ok"],
                "answer": out["answer"],
                "agent_run_keys": sorted(out["agent_run"]),
            },
        })


if __name__ == "__main__":
    unittest.main()
