"""AgentControlContext registry lint and shim behaviour.

The lint scans production code for underscore keys accessed on a run
context and fails when one is not registered in ``CONTROL_KEYS``.  A new
control key must be added to ``app/agent_control.py`` (ideally as a typed
field) instead of appearing as another ad-hoc string.
"""
from __future__ import annotations

import asyncio
import re
import unittest
from pathlib import Path

import app
from app.agent_control import (
    CONTROL_KEY_GROUPS,
    CONTROL_KEYS,
    AgentControlContext,
    UnknownControlKey,
)
from app.agent_harness import (
    AgentExecutionMode,
    AgentRunIdentity,
    AgentRunSpec,
    AgentSurface,
    bind_agent_run_context,
)


def _identity(**kwargs) -> AgentRunIdentity:
    return AgentRunIdentity.create(
        surface=AgentSurface.MYBOT, mode=AgentExecutionMode.SINGLE,
        role="invest", backend="flash", **kwargs,
    )

APP_DIR = Path(app.__file__).resolve().parent
_CTX = r"\b\w*(?:context|ctx)\w*"
_KEY = r"[\"'](_[a-z][a-z0-9_]*)[\"']"
_ACCESS_PATTERNS = (
    re.compile(_CTX + r"\s*(?:\[|\.get\(|\.setdefault\(|\.pop\()\s*" + _KEY),
    re.compile(_KEY + r"\s+(?:not\s+)?in\s+" + _CTX + r"\b"),
    re.compile(r"\w+\(\s*" + _CTX + r"\s*,\s*" + _KEY),
)


def _production_sources():
    for path in sorted(APP_DIR.rglob("*.py")):
        rel = path.relative_to(APP_DIR)
        if rel.parts[0] == "tests" or path.name == "agent_control.py":
            continue
        yield rel, path.read_text(encoding="utf-8")


def _accessed_keys() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for rel, text in _production_sources():
        for lineno, line in enumerate(text.splitlines(), 1):
            for pattern in _ACCESS_PATTERNS:
                for key in pattern.findall(line):
                    found.setdefault(key, []).append(f"{rel}:{lineno}")
    return found


class ControlKeyRegistryLintTests(unittest.TestCase):
    def test_every_context_underscore_key_is_registered(self):
        unregistered = {
            key: sites[:3] for key, sites in _accessed_keys().items()
            if key not in CONTROL_KEYS
        }
        self.assertEqual(
            unregistered, {},
            "register these keys in app/agent_control.py CONTROL_KEY_GROUPS",
        )

    def test_registry_has_no_dead_or_duplicate_keys(self):
        flat = [key for keys in CONTROL_KEY_GROUPS.values() for key in keys]
        self.assertEqual(len(flat), len(set(flat)), "a key belongs to one group")
        corpus = "\n".join(text for _rel, text in _production_sources())
        dead = [
            key for key in flat
            if f'"{key}"' not in corpus and f"'{key}'" not in corpus
        ]
        self.assertEqual(dead, [], "drop keys no production code uses")

    def test_lint_catches_the_access_shapes_it_claims_to(self):
        samples = {
            'ctx["_a"] = 1': "_a",
            'context.get("_b")': "_b",
            'run_context.setdefault("_c", {})': "_c",
            'ctx.pop("_d", None)': "_d",
            'if "_e" not in context:': "_e",
            '_context_number(ctx, "_f", 30.0)': "_f",
        }
        for line, key in samples.items():
            with self.subTest(line=line):
                hits = [k for p in _ACCESS_PATTERNS for k in p.findall(line)]
                self.assertIn(key, hits)
        self.assertEqual(
            [k for p in _ACCESS_PATTERNS for k in p.findall('args["_trace_id"] = 1')],
            [],
        )


class AgentControlContextTests(unittest.TestCase):
    def test_typed_fields_are_views_over_the_shared_dict(self):
        raw = {"user_id": 7, "bot_id": 9, "surface": "mybot_local"}
        control = AgentControlContext.wrap(raw)
        control.model_key = "pro"
        control.input_tokens = 128_000
        control.accept_short_final = False
        self.assertIs(control.data, raw)
        self.assertEqual(raw["_mybot_model"], "pro")
        self.assertEqual(raw["_mybot_input_tokens"], 128_000)
        self.assertIs(raw["_accept_short_final"], False)
        self.assertEqual((control.user_id, control.bot_id, control.surface), (7, 9, "mybot_local"))
        control.model_key = None
        self.assertNotIn("_mybot_model", raw)

    def test_public_keys_pass_through_and_unknown_private_keys_fail(self):
        control = AgentControlContext(user_id=1, surface="chat")
        control["task_id"] = "t1"
        self.assertEqual(control["task_id"], "t1")
        with self.assertRaises(UnknownControlKey):
            control["_not_a_control_key"] = 1
        with self.assertRaises(UnknownControlKey):
            control.get("_not_a_control_key")
        with self.assertRaises(UnknownControlKey):
            control.update_control({"_mybot_research": True, "_typo_key": 1})
        self.assertNotIn("_mybot_research", control.data)

    def test_cancellation_helpers(self):
        control = AgentControlContext()
        self.assertFalse(control.cancelled)
        control.cancel_event = asyncio.Event()
        control.request_cancel("user_stop")
        self.assertTrue(control.cancelled)
        self.assertEqual(control.cancel_reason, "user_stop")

    def test_agent_run_identity_round_trips_through_harness_binding(self):
        raw: dict = {}
        identity = _identity(run_id=5)
        bind_agent_run_context(raw, identity)
        self.assertEqual(AgentControlContext.wrap(raw).agent_run["trace_id"], identity.trace_id)


class HarnessAdapterKwargsTests(unittest.IsolatedAsyncioTestCase):
    async def test_adapter_kwargs_cannot_override_harness_fields(self):
        from app.agent_harness import execute_async_agent_run

        async def single(*_a, **_k):
            raise AssertionError("must not run")

        spec = AgentRunSpec(
            identity=_identity(),
            prompt="hi",
            adapter_kwargs={"history": []},
        )
        with self.assertRaises(ValueError):
            await execute_async_agent_run(spec, run_single=single)


if __name__ == "__main__":
    unittest.main()
