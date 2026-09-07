"""Chat trace JSONL, raw tool I/O, lookup, and harness correlation tests."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.agent_harness import (
    AgentExecutionMode,
    AgentHarnessResult,
    AgentRunIdentity,
    AgentRunSpec,
    AgentSurface,
    execute_async_agent_run,
)
from app.agent_runtime import AgentEvent, AgentResult, _trace_tool_call
from app.auth import get_current_user
from app.automation_config import AutomationEngineConfig
from app.chat import _run_chat_agent_job
from app.chat_gate_config import ChatGateConfig
from app.chat_trace import (
    ChatTraceWriter,
    load_chat_trace,
    resolve_chat_trace_file,
)
from app.subagent_admin import router as subagent_admin_router


class ChatRunTraceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_dir.cleanup)
        self.root_patch = patch.object(
            config, "ARTIFACTS_ROOT", Path(self.temporary_dir.name)
        )
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    async def test_harness_trace_id_and_tool_io_persist_end_to_end(self) -> None:
        writer = ChatTraceWriter(
            user_id=42,
            job_id="job-trace-integration",
            trace_id="trace-integration-001",
            session_id="session-001",
        )
        identity = AgentRunIdentity.create(
            run_id="job-trace-integration",
            trace_id="trace-integration-001",
            surface=AgentSurface.CHAT,
            mode=AgentExecutionMode.SINGLE,
            role="invest",
            backend="flash",
            session_id="session-001",
        )
        writer.record_start(identity.as_dict(), effective_mode="single")

        async def fake_run(_backend: str, _prompt: str, **kwargs):
            context = kwargs["context"]
            _trace_tool_call(
                context,
                name="quote_a_realtime",
                arguments={"symbol": "600519.SH", "api_key": "must-hide"},
                output="原始响应" * 3000,
                duration_ms=12,
                status="completed",
            )
            event = AgentEvent(kind="thinking", text="核对行情与口径")
            kwargs["on_event"](event)
            return AgentResult(
                answer="核验完成",
                events=[event],
                usage={"input_tokens": 10, "output_tokens": 5},
                tool_calls=["quote_a_realtime"],
                finish_reason="stop",
            )

        observed: list[dict] = []

        def on_event(event) -> None:
            payload = event.as_dict()
            observed.append(payload)
            writer.record_event(payload)

        harness = await execute_async_agent_run(
            AgentRunSpec(
                identity=identity,
                prompt="查询并核验贵州茅台行情",
                context={"_trace_tool_call": writer.record_tool_call},
            ),
            run_single=fake_run,
            on_event=on_event,
        )
        self.assertEqual(harness.result.trace_id, identity.trace_id)
        self.assertEqual(observed[0]["trace_id"], identity.trace_id)
        writer.record_terminal(
            status="completed",
            duration_ms=20,
            usage=harness.result.usage,
            answer=harness.result.answer,
            finish_reason=harness.result.finish_reason,
            tool_calls=harness.result.tool_calls,
        )

        trace = load_chat_trace(identity.trace_id)
        self.assertIsNotNone(trace)
        assert trace is not None
        self.assertEqual(trace["job_id"], identity.run_id)
        self.assertEqual(trace["user_id"], 42)
        event_types = [event["event_type"] for event in trace["events"]]
        self.assertEqual(
            event_types,
            ["run_started", "tool_call", "agent_event", "run_terminal"],
        )
        tool_event = trace["events"][1]
        self.assertEqual(tool_event["tool"], "quote_a_realtime")
        self.assertIn("truncated", tool_event["output"])
        self.assertNotIn("must-hide", tool_event["input"])
        self.assertEqual(len(tool_event["output_hash"]), 64)
        output_file = resolve_chat_trace_file(identity.run_id, tool_event["output_ref"])
        self.assertIsNotNone(output_file)
        assert output_file is not None
        self.assertGreater(output_file.stat().st_size, len(tool_event["output"]))
        terminal = trace["events"][-1]
        self.assertEqual(terminal["token"]["input_tokens"], 10)

        api = FastAPI()
        api.include_router(subagent_admin_router)
        api.dependency_overrides[get_current_user] = lambda: {
            "id": 1,
            "role": "admin",
        }
        with TestClient(api) as client:
            queried = client.get(f"/api/admin/subagents/traces/{identity.trace_id}")
            self.assertEqual(queried.status_code, 200, queried.text)
            self.assertEqual(queried.json()["total"], 4)
            raw = client.get(
                "/api/admin/subagents/traces/"
                f"{identity.trace_id}/files/{tool_event['output_ref']}"
            )
            self.assertEqual(raw.status_code, 200, raw.text)
            self.assertGreater(len(raw.content), len(tool_event["output"]))

    async def test_trace_write_failure_never_blocks_harness(self) -> None:
        writer = ChatTraceWriter(
            user_id=9,
            job_id="job-trace-failure",
            trace_id="trace-failure-001",
        )
        identity = AgentRunIdentity.create(
            run_id="job-trace-failure",
            trace_id="trace-failure-001",
            surface=AgentSurface.CHAT,
            mode=AgentExecutionMode.SINGLE,
            role="invest",
            backend="flash",
        )

        async def fake_run(_backend: str, _prompt: str, **_kwargs):
            await asyncio.sleep(0)
            return AgentResult(answer="仍然成功")

        with patch.object(Path, "open", side_effect=OSError("disk full")):
            writer.record_start(identity.as_dict())
        result = await execute_async_agent_run(
            AgentRunSpec(identity=identity, prompt="测试"), run_single=fake_run
        )
        self.assertEqual(result.result.answer, "仍然成功")
        self.assertEqual(result.result.trace_id, identity.trace_id)

    async def test_chat_job_writes_trace_id_events_and_terminal(self) -> None:
        log_path = Path(self.temporary_dir.name) / "job-log.txt"
        handle = SimpleNamespace(
            job_id="job-chat-orchestrated-trace",
            log_path=log_path,
            events=[],
        )

        async def fake_execute(spec, **kwargs):
            kwargs["on_event"](AgentEvent(kind="thinking", text="编排中"))
            result = AgentResult(
                answer="编排完成",
                usage={"input_tokens": 30, "output_tokens": 8},
                finish_reason="stop",
            )
            result.trace_id = spec.identity.trace_id
            return AgentHarnessResult(
                identity=spec.identity,
                result=result,
                context=spec.context,
            )

        with (
            patch("app.chat.execute_async_agent_run", side_effect=fake_execute),
            patch("app.chat.publish_job_progress"),
        ):
            outcome = await _run_chat_agent_job(
                handle,
                message="编排核验样例",
                symbols=["600519.SH"],
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                mode="orchestrated",
                gate_config=ChatGateConfig.defaults(),
                automation_config=AutomationEngineConfig.defaults().to_dict(),
                session_key="myfund-session-trace",
                trace_id="trace-chat-orchestrated-001",
            )

        self.assertEqual(outcome.payload["trace_id"], "trace-chat-orchestrated-001")
        self.assertEqual(
            outcome.payload["agent_run"]["trace_id"],
            "trace-chat-orchestrated-001",
        )
        trace = load_chat_trace("job-chat-orchestrated-trace")
        self.assertIsNotNone(trace)
        assert trace is not None
        self.assertEqual(trace["events"][0]["event_type"], "run_started")
        self.assertEqual(trace["events"][-1]["event_type"], "run_terminal")
        self.assertTrue(
            any(event["event_type"] == "agent_event" for event in trace["events"])
        )


if __name__ == "__main__":
    unittest.main()
