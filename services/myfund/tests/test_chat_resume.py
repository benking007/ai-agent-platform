"""Chat read-only trace resume: loader safety, runtime reuse, and API states."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app import config
from app.agent_runtime import AgentResult, run_agent
from app.agent_tools import TOOL_REGISTRY
from app.chat import resume_chat_job
from app.chat_trace import (
    ChatResumeError,
    ChatTraceWriter,
    load_chat_resume_state,
)


class ChatResumeTraceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_dir.cleanup)
        self.root_patch = patch.object(
            config, "ARTIFACTS_ROOT", Path(self.temporary_dir.name)
        )
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def _write_readonly_trace(self) -> dict:
        writer = ChatTraceWriter(
            user_id=7,
            job_id="job-resume-source",
            trace_id="trace-resume-source",
        )
        writer.record_start(
            {
                "run_id": "job-resume-source",
                "trace_id": "trace-resume-source",
                "surface": "chat",
                "mode": "orchestrated",
                "role": "invest",
                "backend": "flash",
            }
        )
        writer.record_tool_call(
            name="quote_a_realtime",
            arguments={"symbol": "600519.SH"},
            output='{"price": 1500}',
            duration_ms=8,
            status="completed",
            round_no=1,
        )
        writer.record_terminal(
            status="partial",
            duration_ms=20,
            error="simulated interruption",
            finish_reason="cancelled",
        )
        return load_chat_resume_state("job-resume-source", user_id=7)

    def test_loader_accepts_hash_verified_readonly_observations(self) -> None:
        state = self._write_readonly_trace()
        self.assertEqual(state["source_trace_id"], "trace-resume-source")
        self.assertEqual(state["completed_rounds"], 1)
        self.assertEqual(len(state["completed_tool_calls"]), 1)
        self.assertEqual(state["completed_tool_calls"][0]["output"], '{"price": 1500}')

    def test_loader_rejects_any_non_readonly_tool_trace(self) -> None:
        writer = ChatTraceWriter(
            user_id=7,
            job_id="job-resume-write",
            trace_id="trace-resume-write",
        )
        writer.record_start(
            {
                "run_id": "job-resume-write",
                "trace_id": "trace-resume-write",
            }
        )
        writer.record_tool_call(
            name="memory_save",
            arguments={"what": "unsafe"},
            output="saved",
            status="completed",
            round_no=1,
        )
        with self.assertRaisesRegex(ChatResumeError, "非只读"):
            load_chat_resume_state("job-resume-write", user_id=7)

    def test_loader_keeps_reused_observations_for_chained_resume(self) -> None:
        writer = ChatTraceWriter(
            user_id=7,
            job_id="job-resume-chain",
            trace_id="trace-resume-chain",
        )
        writer.record_start(
            {"run_id": "job-resume-chain", "trace_id": "trace-resume-chain"}
        )
        writer.record_tool_call(
            name="quote_a_realtime",
            arguments={"symbol": "600519.SH"},
            output="chained observation",
            status="reused",
            round_no=1,
        )
        state = load_chat_resume_state("job-resume-chain", user_id=7)
        self.assertEqual(len(state["completed_tool_calls"]), 1)
        self.assertEqual(
            state["completed_tool_calls"][0]["output"], "chained observation"
        )

    async def test_runtime_reuses_prior_observation_without_calling_handler(
        self,
    ) -> None:
        state = self._write_readonly_trace()
        responses = [
            {
                "content": "继续核验",
                "finish_reason": "tool_calls",
                "tool_calls": [
                    {
                        "id": "repeat-old-call",
                        "type": "function",
                        "function": {
                            "name": "quote_a_realtime",
                            "arguments": json.dumps({"symbol": "600519.SH"}),
                        },
                    }
                ],
                "usage": {"input_tokens": 10, "output_tokens": 2},
            },
            {
                "content": "续传完成：沿用已核验行情，补齐了剩余分析。",
                "finish_reason": "stop",
                "tool_calls": [],
                "usage": {"input_tokens": 8, "output_tokens": 4},
            },
        ]
        original_handler = TOOL_REGISTRY["quote_a_realtime"].handler
        handler = AsyncMock(return_value="must not execute")
        TOOL_REGISTRY["quote_a_realtime"].handler = handler
        self.addCleanup(
            setattr,
            TOOL_REGISTRY["quote_a_realtime"],
            "handler",
            original_handler,
        )
        with (
            patch("app.agent_runtime.chat_completion", side_effect=responses),
            patch(
                "app.agent_runtime.openai_tools",
                return_value=[
                    {
                        "type": "function",
                        "function": {
                            "name": "quote_a_realtime",
                            "description": "test",
                            "parameters": {"type": "object", "properties": {}},
                        },
                    }
                ],
            ),
            patch(
                "app.agent_runtime.register_user_data_mcp",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "app.agent_runtime.register_ifund_mcp",
                new=AsyncMock(return_value=False),
            ),
        ):
            result: AgentResult = await run_agent(
                "flash",
                "完成贵州茅台行情分析",
                role="invest",
                max_iter=2,
                tools_allowlist=["quote_a_realtime"],
                context={
                    "_resume_tool_observations": state["completed_tool_calls"],
                },
            )
        self.assertFalse(result.error)
        self.assertIn("续传完成", result.answer)
        handler.assert_not_awaited()
        self.assertIn("quote_a_realtime", result.tool_calls)


class ChatResumeApiStateTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _connection(job_status: str = "done", symbols: str = "600519.SH"):
        session = {
            "id": 12,
            "session_uuid": "6f0618c4-7921-41c5-80c1-259c38eb51f2",
            "symbols": symbols,
        }

        class Connection:
            def execute(self, _sql, _params=()):
                class Cursor:
                    @staticmethod
                    def fetchone():
                        return session

                return Cursor()

        @contextmanager
        def manager():
            yield Connection()

        job = {
            "job_id": "job-resume-api-source",
            "session_id": session["session_uuid"],
            "user_id": 7,
            "prompt": "完成原分析",
            "model": "flash",
            "mode": "orchestrated",
            "status": job_status,
        }
        return manager, job

    async def test_completed_job_is_rejected(self) -> None:
        manager, job = self._connection("done")
        with (
            patch("app.chat.get_conn", side_effect=manager),
            patch("app.chat._ensure_chat_session_columns"),
            patch("app.chat.get_chat_job", return_value=job),
            patch("app.chat.get_balance", return_value=1),
            patch("app.jobs.has_live_job", return_value=False),
            patch(
                "app.jobs.job_status",
                new=AsyncMock(return_value={"status": "done", "partial": False}),
            ),
            self.assertRaises(HTTPException) as raised,
        ):
            await resume_chat_job("job-resume-api-source", {"id": 7})
        self.assertEqual(raised.exception.status_code, 409)

    async def test_stopped_job_starts_new_trace_linked_to_source(self) -> None:
        manager, job = self._connection(
            "stopped", " aapl ,AAPL,bad symbol!,600519.sh,600519.SH"
        )
        state = {
            "source_job_id": job["job_id"],
            "source_trace_id": "trace-old",
            "completed_tool_calls": [
                {
                    "tool": "quote_a_realtime",
                    "arguments": {"symbol": "600519.SH"},
                    "output": "old observation",
                }
            ],
            "completed_rounds": 1,
        }
        started = {
            "job_id": "job-resume-api-new",
            "model": "flash",
            "trace_id": "trace-new",
            "resume": {
                "source_job_id": job["job_id"],
                "source_trace_id": "trace-old",
                "reused_tool_calls": 1,
            },
        }
        with (
            patch("app.chat.get_conn", side_effect=manager),
            patch("app.chat._ensure_chat_session_columns"),
            patch("app.chat.get_chat_job", return_value=job),
            patch("app.chat.get_balance", return_value=1),
            patch("app.chat.is_enabled_model", return_value=True),
            patch("app.chat.load_chat_resume_state", return_value=state),
            patch("app.chat.start_chat_job", return_value=started) as start,
            patch("app.chat.insert_chat_job") as insert,
            patch("app.jobs.has_live_job", return_value=False),
            patch(
                "app.jobs.job_status",
                new=AsyncMock(return_value={"status": "stopped"}),
            ),
        ):
            result = await resume_chat_job("job-resume-api-source", {"id": 7})
        self.assertEqual(result["trace_id"], "trace-new")
        self.assertEqual(result["resume"]["source_trace_id"], "trace-old")
        self.assertEqual(start.call_args.args[1], ["AAPL", "600519.SH"])
        self.assertEqual(start.call_args.kwargs["resume_state"], state)
        insert.assert_called_once()


if __name__ == "__main__":
    unittest.main()
