"""MCP stdio 桥的跨 event-loop 生命周期回归测试。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_runtime  # noqa: E402
from app import agent_tools_ifund_mcp as ifund_mcp  # noqa: E402
from app import agent_tools_user_data_mcp as user_data_mcp  # noqa: E402
from app.agent_tool_registry import TOOL_REGISTRY  # noqa: E402


class _FakeReader:
    def __init__(self) -> None:
        self._lines: asyncio.Queue[bytes] = asyncio.Queue()

    async def readline(self) -> bytes:
        return await self._lines.get()

    def feed_json(self, payload: dict[str, Any]) -> None:
        self._lines.put_nowait(
            (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        )


class _FakeStdin:
    def __init__(self, proc: "_FakeProcess") -> None:
        self._proc = proc
        self._buffer = b""

    def write(self, data: bytes) -> None:
        self._buffer += data
        while b"\n" in self._buffer:
            raw, self._buffer = self._buffer.split(b"\n", 1)
            if raw:
                self._proc.respond(json.loads(raw))

    async def drain(self) -> None:
        await asyncio.sleep(0)


class _FakeProcess:
    def __init__(
        self,
        tools: list[dict[str, Any]],
        ignored_methods: set[str] | None = None,
    ) -> None:
        self.tools = tools
        self.ignored_methods = ignored_methods or set()
        self.owner_loop = asyncio.get_running_loop()
        self.owner_thread = threading.get_ident()
        self.stdout = _FakeReader()
        self.stderr = _FakeReader()
        self.stdin = _FakeStdin(self)
        self.returncode: int | None = None
        self.terminate_calls = 0
        self.kill_calls = 0
        self.write_loops: list[asyncio.AbstractEventLoop] = []
        self.write_threads: list[int] = []

    def respond(self, request: dict[str, Any]) -> None:
        self.write_loops.append(asyncio.get_running_loop())
        self.write_threads.append(threading.get_ident())
        method = request.get("method")
        if method in self.ignored_methods:
            return
        if method == "initialize":
            result: Any = {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
            }
        elif method == "tools/list":
            result = {"tools": self.tools}
        elif method == "tools/call":
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "ok": True,
                                "owner_thread": self.owner_thread,
                            }
                        ),
                    }
                ]
            }
        else:
            result = {}
        self.stdout.feed_json(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": result,
            }
        )

    def terminate(self) -> None:
        self.terminate_calls += 1
        self.returncode = 0

    def kill(self) -> None:
        self.kill_calls += 1
        self.returncode = -9

    async def wait(self) -> int:
        while self.returncode is None:
            await asyncio.sleep(0)
        return self.returncode


@dataclass(frozen=True)
class _Bridge:
    module: Any
    register_name: str
    shutdown_name: str
    shutdown_if_owned_name: str
    rpc_name: str
    lock_name: str
    rpc_lock_name: str
    owner_name: str
    proc_name: str
    reader_name: str
    stderr_name: str
    pending_name: str
    names_name: str
    ready_name: str
    scheduled_name: str
    task_name: str
    shutdown_requested_name: str
    handshake_timeout_name: str
    call_timeout_name: str
    raw_tool_name: str
    registry_tool_name: str

    async def register(self) -> bool:
        return await getattr(self.module, self.register_name)()

    async def shutdown(self) -> None:
        await getattr(self.module, self.shutdown_name)()

    async def shutdown_if_owned(self) -> bool:
        return await getattr(self.module, self.shutdown_if_owned_name)()

    async def rpc(self) -> Any:
        return await getattr(self.module, self.rpc_name)(
            "tools/call",
            {"name": self.raw_tool_name, "arguments": {}},
        )

    def tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": self.raw_tool_name,
                "description": "fake lifecycle tool",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            }
        ]


BRIDGES = (
    _Bridge(
        module=user_data_mcp,
        register_name="register_user_data_mcp",
        shutdown_name="shutdown_user_data_mcp",
        shutdown_if_owned_name="_shutdown_user_data_mcp_if_owned",
        rpc_name="_user_data_mcp_rpc",
        lock_name="_USER_DATA_MCP_LOCK",
        rpc_lock_name="_USER_DATA_MCP_RPC_LOCK",
        owner_name="_user_data_mcp_owner_loop",
        proc_name="_user_data_mcp_proc",
        reader_name="_user_data_mcp_reader",
        stderr_name="_user_data_mcp_stderr",
        pending_name="_user_data_mcp_pending",
        names_name="_user_data_mcp_names",
        ready_name="_user_data_mcp_ready",
        scheduled_name="_user_data_mcp_scheduled",
        task_name="_user_data_mcp_task",
        shutdown_requested_name="_user_data_mcp_shutdown_requested",
        handshake_timeout_name="_USER_DATA_MCP_HANDSHAKE_TIMEOUT_SEC",
        call_timeout_name="_USER_DATA_MCP_CALL_TIMEOUT_SEC",
        raw_tool_name="watchlist_fake_lifecycle",
        registry_tool_name="watchlist_fake_lifecycle",
    ),
    _Bridge(
        module=ifund_mcp,
        register_name="register_ifund_mcp",
        shutdown_name="shutdown_ifund_mcp",
        shutdown_if_owned_name="_shutdown_ifund_mcp_if_owned",
        rpc_name="_ifund_mcp_rpc",
        lock_name="_IFUND_MCP_LOCK",
        rpc_lock_name="_IFUND_MCP_RPC_LOCK",
        owner_name="_ifund_mcp_owner_loop",
        proc_name="_ifund_mcp_proc",
        reader_name="_ifund_mcp_reader",
        stderr_name="_ifund_mcp_stderr",
        pending_name="_ifund_mcp_pending",
        names_name="_ifund_mcp_names",
        ready_name="_ifund_mcp_ready",
        scheduled_name="_ifund_mcp_scheduled",
        task_name="_ifund_mcp_task",
        shutdown_requested_name="_ifund_mcp_shutdown_requested",
        handshake_timeout_name="_IFUND_MCP_HANDSHAKE_TIMEOUT_SEC",
        call_timeout_name="_IFUND_MCP_CALL_TIMEOUT_SEC",
        raw_tool_name="fund_fake_lifecycle",
        registry_tool_name="ifund_fake_lifecycle",
    ),
)


class TestMcpLoopLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self._shutdown_all()

    def tearDown(self) -> None:
        self._shutdown_all()

    @staticmethod
    def _shutdown_all() -> None:
        asyncio.run(user_data_mcp.shutdown_user_data_mcp())
        asyncio.run(ifund_mcp.shutdown_ifund_mcp())

    def _factory(
        self,
        bridge: _Bridge,
        processes: list[_FakeProcess],
        *,
        ignored_methods: set[str] | None = None,
    ):
        async def _spawn(*_args, **_kwargs) -> _FakeProcess:
            proc = _FakeProcess(
                bridge.tools(),
                ignored_methods=ignored_methods,
            )
            processes.append(proc)
            return proc

        return _spawn

    def _assert_clean(self, bridge: _Bridge) -> None:
        module = bridge.module
        self.assertIsNone(getattr(module, bridge.owner_name))
        self.assertIsNone(getattr(module, bridge.proc_name))
        self.assertIsNone(getattr(module, bridge.reader_name))
        self.assertIsNone(getattr(module, bridge.stderr_name))
        self.assertEqual(getattr(module, bridge.pending_name), {})
        self.assertEqual(getattr(module, bridge.names_name), [])
        self.assertFalse(getattr(module, bridge.ready_name))
        self.assertFalse(getattr(module, bridge.scheduled_name))
        self.assertIsNone(getattr(module, bridge.task_name))
        self.assertFalse(getattr(module, bridge.shutdown_requested_name))
        self.assertNotIn(bridge.registry_tool_name, TOOL_REGISTRY)

    def test_unresponsive_initialize_times_out_and_cleans(self) -> None:
        for bridge in BRIDGES:
            with self.subTest(module=bridge.module.__name__):
                self._shutdown_all()
                processes: list[_FakeProcess] = []

                async def _run() -> None:
                    self.assertFalse(
                        await asyncio.wait_for(bridge.register(), timeout=0.3)
                    )
                    self.assertEqual(
                        getattr(bridge.module, bridge.pending_name),
                        {},
                    )
                    self.assertIsNone(
                        getattr(bridge.module, bridge.proc_name)
                    )
                    self.assertIsNone(
                        getattr(bridge.module, bridge.task_name)
                    )
                    await bridge.shutdown()

                with (
                    patch(
                        "asyncio.create_subprocess_exec",
                        new=self._factory(
                            bridge,
                            processes,
                            ignored_methods={"initialize"},
                        ),
                    ),
                    patch.object(
                        bridge.module,
                        bridge.handshake_timeout_name,
                        0.03,
                    ),
                ):
                    asyncio.run(_run())

                self.assertEqual(len(processes), 1)
                self.assertEqual(processes[0].returncode, 0)
                self._assert_clean(bridge)

    def test_unresponsive_tools_list_times_out_and_cleans(self) -> None:
        for bridge in BRIDGES:
            with self.subTest(module=bridge.module.__name__):
                self._shutdown_all()
                processes: list[_FakeProcess] = []

                async def _run() -> None:
                    self.assertFalse(
                        await asyncio.wait_for(bridge.register(), timeout=0.3)
                    )
                    self.assertEqual(
                        getattr(bridge.module, bridge.pending_name),
                        {},
                    )
                    self.assertIsNone(
                        getattr(bridge.module, bridge.proc_name)
                    )
                    await bridge.shutdown()

                with (
                    patch(
                        "asyncio.create_subprocess_exec",
                        new=self._factory(
                            bridge,
                            processes,
                            ignored_methods={"tools/list"},
                        ),
                    ),
                    patch.object(
                        bridge.module,
                        bridge.handshake_timeout_name,
                        0.03,
                    ),
                ):
                    asyncio.run(_run())

                self.assertEqual(len(processes), 1)
                self.assertEqual(processes[0].returncode, 0)
                self._assert_clean(bridge)

    def test_shutdown_preempts_unresponsive_initialize(self) -> None:
        for bridge in BRIDGES:
            with self.subTest(module=bridge.module.__name__):
                self._shutdown_all()
                processes: list[_FakeProcess] = []

                async def _run() -> None:
                    register_task = asyncio.create_task(bridge.register())

                    async def _wait_until_pending() -> None:
                        while not getattr(bridge.module, bridge.pending_name):
                            await asyncio.sleep(0)

                    await asyncio.wait_for(
                        _wait_until_pending(),
                        timeout=0.2,
                    )
                    await asyncio.wait_for(bridge.shutdown(), timeout=0.5)
                    self.assertFalse(
                        await asyncio.wait_for(register_task, timeout=0.2)
                    )
                    self._assert_clean(bridge)

                with patch(
                    "asyncio.create_subprocess_exec",
                    new=self._factory(
                        bridge,
                        processes,
                        ignored_methods={"initialize"},
                    ),
                ):
                    asyncio.run(_run())

                self.assertEqual(len(processes), 1)
                self.assertEqual(processes[0].returncode, 0)
                self.assertGreaterEqual(processes[0].terminate_calls, 1)
                self._assert_clean(bridge)

    def test_tools_call_timeout_is_structured_and_removes_pending(self) -> None:
        for bridge in BRIDGES:
            with self.subTest(module=bridge.module.__name__):
                self._shutdown_all()
                processes: list[_FakeProcess] = []

                async def _run() -> None:
                    self.assertTrue(await bridge.register())
                    result = await asyncio.wait_for(bridge.rpc(), timeout=0.3)
                    self.assertEqual(
                        (result.get("error") or {}).get("code"),
                        "mcp_rpc_timeout",
                    )
                    self.assertEqual(
                        (result.get("error") or {}).get("method"),
                        "tools/call",
                    )
                    self.assertEqual(
                        getattr(bridge.module, bridge.pending_name),
                        {},
                    )
                    await bridge.shutdown()

                with (
                    patch(
                        "asyncio.create_subprocess_exec",
                        new=self._factory(
                            bridge,
                            processes,
                            ignored_methods={"tools/call"},
                        ),
                    ),
                    patch.object(
                        bridge.module,
                        bridge.call_timeout_name,
                        0.03,
                    ),
                ):
                    asyncio.run(_run())

                self.assertEqual(len(processes), 1)
                self.assertEqual(processes[0].returncode, 0)
                self._assert_clean(bridge)

    def test_two_sequential_asyncio_runs_rebuild_stale_owner(self) -> None:
        for bridge in BRIDGES:
            with self.subTest(module=bridge.module.__name__):
                self._shutdown_all()
                processes: list[_FakeProcess] = []

                async def _once() -> tuple[
                    asyncio.AbstractEventLoop,
                    asyncio.Lock,
                    asyncio.Lock,
                    asyncio.Task,
                ]:
                    loop = asyncio.get_running_loop()
                    self.assertTrue(await bridge.register())
                    response = await bridge.rpc()
                    self.assertIn("content", response)
                    self.assertEqual(
                        getattr(bridge.module, bridge.names_name),
                        [bridge.registry_tool_name],
                    )
                    return (
                        loop,
                        getattr(bridge.module, bridge.lock_name),
                        getattr(bridge.module, bridge.rpc_lock_name),
                        getattr(bridge.module, bridge.reader_name),
                    )

                with patch(
                    "asyncio.create_subprocess_exec",
                    new=self._factory(bridge, processes),
                ):
                    first_loop, first_lock, first_rpc_lock, first_reader = asyncio.run(
                        _once()
                    )
                    self.assertTrue(first_loop.is_closed())
                    self.assertTrue(first_reader.done())
                    self.assertEqual(len(processes), 1)
                    self.assertEqual(processes[0].returncode, 0)
                    self.assertGreaterEqual(processes[0].terminate_calls, 1)

                    (
                        second_loop,
                        second_lock,
                        second_rpc_lock,
                        second_reader,
                    ) = asyncio.run(_once())
                    self.assertTrue(second_loop.is_closed())
                    self.assertTrue(second_reader.done())
                    self.assertIsNot(first_loop, second_loop)
                    self.assertIsNot(first_lock, second_lock)
                    self.assertIsNot(first_rpc_lock, second_rpc_lock)
                    self.assertIsNot(first_reader, second_reader)
                    self.assertEqual(len(processes), 2)
                    self.assertEqual(processes[0].returncode, 0)

                    asyncio.run(bridge.shutdown())

                self.assertEqual(processes[1].returncode, 0)
                self.assertGreaterEqual(processes[1].terminate_calls, 1)
                self._assert_clean(bridge)

    def test_running_owner_is_reused_from_run_agent_sync_thread(self) -> None:
        for bridge in BRIDGES:
            with self.subTest(module=bridge.module.__name__):
                self._shutdown_all()
                processes: list[_FakeProcess] = []
                ready = threading.Event()
                stop = threading.Event()
                owner_thread_id: list[int] = []
                owner_errors: list[BaseException] = []

                def _owner_thread() -> None:
                    async def _serve() -> None:
                        owner_thread_id.append(threading.get_ident())
                        if not await bridge.register():
                            raise AssertionError("owner registration failed")
                        ready.set()
                        await asyncio.to_thread(stop.wait)
                        await bridge.shutdown()

                    try:
                        asyncio.run(_serve())
                    except BaseException as exc:  # noqa: BLE001
                        owner_errors.append(exc)
                        ready.set()

                marker = object()

                async def _fake_run_agent(*_args, **_kwargs):
                    self.assertTrue(await bridge.register())
                    response = await bridge.rpc()
                    self.assertIn("content", response)
                    return marker

                with patch(
                    "asyncio.create_subprocess_exec",
                    new=self._factory(bridge, processes),
                ):
                    thread = threading.Thread(target=_owner_thread)
                    thread.start()
                    try:
                        self.assertTrue(ready.wait(5), "owner loop did not start")
                        self.assertEqual(owner_errors, [])
                        self.assertEqual(len(processes), 1)
                        owner_proc = processes[0]

                        with (
                            patch.object(
                                agent_runtime,
                                "run_agent",
                                new=_fake_run_agent,
                            ),
                            patch(
                                "app.llm.close_http_client",
                                new=AsyncMock(),
                            ),
                            patch(
                                "app.proxy.close_http_client",
                                new=AsyncMock(),
                            ),
                        ):
                            result = agent_runtime.run_agent_sync(
                                "fake",
                                "cross-loop",
                                tools_allowlist=[],
                            )

                        self.assertIs(result, marker)
                        self.assertEqual(len(processes), 1)
                        self.assertIsNone(owner_proc.returncode)
                        self.assertTrue(
                            getattr(bridge.module, bridge.owner_name).is_running()
                        )
                        self.assertTrue(owner_proc.write_threads)
                        self.assertEqual(
                            set(owner_proc.write_threads),
                            {owner_thread_id[0]},
                        )
                        self.assertEqual(
                            set(owner_proc.write_loops),
                            {owner_proc.owner_loop},
                        )
                    finally:
                        stop.set()
                        thread.join(5)

                self.assertFalse(thread.is_alive(), "owner loop did not stop")
                self.assertEqual(owner_errors, [])
                self.assertEqual(processes[0].returncode, 0)
                self._assert_clean(bridge)

    def test_run_agent_sync_closes_mcp_owned_by_its_temporary_loop(self) -> None:
        for bridge in BRIDGES:
            with self.subTest(module=bridge.module.__name__):
                self._shutdown_all()
                processes: list[_FakeProcess] = []
                marker = object()

                async def _fake_run_agent(*_args, **_kwargs):
                    self.assertTrue(await bridge.register())
                    response = await bridge.rpc()
                    self.assertIn("content", response)
                    return marker

                with (
                    patch(
                        "asyncio.create_subprocess_exec",
                        new=self._factory(bridge, processes),
                    ),
                    patch.object(
                        agent_runtime,
                        "run_agent",
                        new=_fake_run_agent,
                    ),
                    patch(
                        "app.llm.close_http_client",
                        new=AsyncMock(),
                    ),
                    patch(
                        "app.proxy.close_http_client",
                        new=AsyncMock(),
                    ),
                ):
                    result = agent_runtime.run_agent_sync(
                        "fake",
                        "temporary-owner",
                        tools_allowlist=[],
                    )

                self.assertIs(result, marker)
                self.assertEqual(len(processes), 1)
                self.assertEqual(processes[0].returncode, 0)
                self.assertGreaterEqual(processes[0].terminate_calls, 1)
                self._assert_clean(bridge)


if __name__ == "__main__":
    unittest.main()
