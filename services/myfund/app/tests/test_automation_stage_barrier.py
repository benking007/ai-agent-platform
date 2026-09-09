"""Automation screen execution retirement and typed terminal semantics."""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

from app.automation_config import AutomationEngineConfig
from app.automation_orchestrator import orchestrate_async
from app.execution_profile import RETIRED_EXECUTION_KINDS


class AutomationScreenRetirementTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="automation-screen-retired-")
        self.root = Path(self._tmp.name)
        for part in ("derived", "inputs", "final"):
            (self.root / part).mkdir()
        (self.root / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "run_id": "run-1",
                    "task_id": "task-1",
                    "files": {"inputs": [], "derived": [], "final": []},
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    @staticmethod
    def _config() -> AutomationEngineConfig:
        return replace(
            AutomationEngineConfig.defaults(),
            wall_timeout_sec=30,
            orchestrator_rounds=1,
            child_count=1,
            child_timeout_soft=1,
            child_timeout_hard=2,
            final_reserve_sec=0.1,
        )

    def _run(
        self,
        *,
        task: dict | None = None,
        package: dict | None = None,
        invoke: AsyncMock,
        child_runner: AsyncMock,
    ) -> dict:
        return asyncio.run(
            orchestrate_async(
                task or {"id": 1, "required_dimensions": ["metric"]},
                package or {},
                self.root,
                "旧筛选任务",
                1,
                {
                    "run_id": "run-1",
                    "task_id": "task-1",
                    "_automation_deadline_monotonic": time.monotonic() + 20,
                    "_cancel_event": threading.Event(),
                },
                config=self._config(),
                invoke=invoke,
                child_runner=child_runner,
            )
        )

    @staticmethod
    def _profile(execution_kind: str) -> dict:
        return {
            "execution_profile": {
                "execution_kind": execution_kind,
                "subject_type": "asset",
                "subject_scope": "universe",
                "pipeline": "screen_list",
                "requires_advice_safety": False,
                "analysis_topk": 10,
                "schema_version": 1,
            }
        }

    def test_all_retired_screen_kinds_fail_before_agents_or_artifacts(self) -> None:
        for execution_kind in sorted(RETIRED_EXECUTION_KINDS):
            with self.subTest(execution_kind=execution_kind):
                invoke = AsyncMock(side_effect=AssertionError("must not invoke LLM"))
                child_runner = AsyncMock(
                    side_effect=AssertionError("must not dispatch child")
                )
                out = self._run(
                    package=self._profile(execution_kind),
                    invoke=invoke,
                    child_runner=child_runner,
                )

                self.assertFalse(out["ok"])
                self.assertEqual(out["terminal_kind"], "unsupported")
                self.assertEqual(
                    out["error_code"], "execution_kind_screen_retired"
                )
                self.assertFalse(out["retryable"])
                self.assertEqual(
                    out["details"]["execution_kind"], execution_kind
                )
                self.assertEqual(out["orchestration"]["state"], "failed")
                invoke.assert_not_awaited()
                child_runner.assert_not_awaited()
                self.assertFalse((self.root / "children").exists())
                for name in (
                    "plan.json",
                    "screen_spec.json",
                    "candidate_snapshot.json",
                ):
                    self.assertFalse(
                        (self.root / "derived" / "orchestration" / name).exists()
                    )

                finalization = json.loads(
                    (
                        self.root / "derived/orchestration/finalization.json"
                    ).read_text(encoding="utf-8")
                )
                self.assertEqual(
                    finalization["method"], "execution_kind_retirement"
                )
                manifest = json.loads(
                    (self.root / "manifest.json").read_text(encoding="utf-8")
                )
                state = manifest["orchestration"]
                self.assertEqual(state["state"], "failed")
                self.assertEqual(
                    state["error_code"], "execution_kind_screen_retired"
                )
                self.assertNotIn("stage_state", state)
                self.assertNotIn("candidate_snapshot_ref", state)

    def test_retired_profile_in_task_definition_is_also_terminal(self) -> None:
        invoke = AsyncMock(side_effect=AssertionError("must not invoke LLM"))
        child_runner = AsyncMock(side_effect=AssertionError("must not dispatch child"))
        out = self._run(
            task={
                "id": 1,
                "required_dimensions": ["metric"],
                "definition": json.dumps(
                    self._profile("screen_then_analyze"), ensure_ascii=False
                ),
            },
            invoke=invoke,
            child_runner=child_runner,
        )

        self.assertEqual(out["error_code"], "execution_kind_screen_retired")
        self.assertEqual(out["details"]["execution_kind"], "screen_then_analyze")
        invoke.assert_not_awaited()
        child_runner.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
