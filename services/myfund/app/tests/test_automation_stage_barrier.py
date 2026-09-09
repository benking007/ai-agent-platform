"""D2 automation screen-stage barrier and typed terminal semantics."""

from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from app.automation_config import AutomationEngineConfig
from app.automation_orchestrator import (
    _base_child_result,
    _register_child_file,
    _write_child_result,
    create_child_workspace,
    orchestrate_async,
)
from app.candidate_snapshot import read_snapshot
from app.screen_client import (
    ScreenConnectionError,
    ScreenHTTPError,
    SectorGroupMappingError,
    execute_screen_spec_sync,
)

_JOB181_FIXTURE_ROOT = (
    Path(__file__).resolve().parents[2] / "tests/fixtures/screen/job181"
)


def _job181_fixture(name: str) -> dict:
    return json.loads((_JOB181_FIXTURE_ROOT / name).read_text(encoding="utf-8"))


def _receipt(*, empty: bool = False, partial: bool = False) -> dict:
    results = (
        []
        if empty
        else [
            {
                "symbol": "600519.SH",
                "name": "贵州茅台",
                "score": 1.0,
                "evidence": {"rsi": 27.1},
            },
            {
                "symbol": "000001.SZ",
                "name": "平安银行",
                "score": 0.8,
                "evidence": {"rsi": 29.0},
            },
        ]
    )
    count = len(results)
    return {
        "as_of": "2026-09-08",
        "coverage": {
            "scanned": 5,
            "matched": count,
            "returned": count,
            "truncated": False,
            "truncated_count": 0,
            "per_predicate": [{"field_id": "rsi", "executed": True, "matched": count}],
        },
        "results": results,
        **({"empty_reason": "no_matches"} if empty else {}),
        **(
            {
                "partial_failures": [
                    {
                        "field_id": "turnover_rate",
                        "code": "predicate_data_unavailable",
                    }
                ]
            }
            if partial
            else {}
        ),
    }


class AutomationStageBarrierTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="automation-stage-barrier-")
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

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _config(**changes):
        return replace(
            AutomationEngineConfig.defaults(),
            wall_timeout_sec=30,
            orchestrator_rounds=1,
            child_count=1,
            child_timeout_soft=1,
            child_timeout_hard=2,
            final_reserve_sec=0.1,
            **changes,
        )

    @staticmethod
    def _package(kind: str, *, subject_type: str = "asset") -> dict:
        return {
            "execution_profile": {
                "execution_kind": kind,
                "subject_type": subject_type,
                "subject_scope": "group" if subject_type != "asset" else "topk",
                "pipeline": "screen_group"
                if subject_type != "asset"
                else "screen_list",
                "requires_advice_safety": False,
                "analysis_topk": 1,
                "schema_version": 1,
            },
            "universe": {
                "mode": "screening",
                "asset_type": "stock",
                "filters": {"market": "A"},
            },
            "conditions": {"logic": "AND", "preset": ["rsi30"]},
            "as_of": "2026-09-08",
            "limit": 2,
            "run_context": {"run_date": "2026-09-08"},
        }

    @staticmethod
    async def _forbidden_parent(*_args, **_kwargs):
        raise AssertionError("typed screen terminal must not invoke a parent agent")

    async def _successful_child(self, assignment, round_no, child_no, **kwargs):
        if assignment.get("stage") == 2:
            self.assertTrue(
                (self.root / "derived/orchestration/candidate_snapshot.json").is_file()
            )
            binding = kwargs["context"]["_automation_candidate_bindings"][
                assignment["scope_hash"]
            ]
            self.assertEqual(binding["symbols"], ["600519.SH"])
        child_root = create_child_workspace(self.root, round_no, child_no, assignment)
        evidence = child_root / "derived" / "tool_outputs" / "quote.json"
        evidence.write_text('{"data":{"value":1.0}}', encoding="utf-8")
        _register_child_file(child_root, evidence, source="test")
        result = _base_child_result(
            assignment,
            run_id="run-1",
            round_no=round_no,
            child_id=f"child_{child_no:02d}",
            status="success",
        )
        required = list(assignment["required_dimensions"])
        result["coverage"] = {
            "required_dimensions": required,
            "covered_dimensions": required,
            "missing_dimensions": [],
            "score": 1.0,
        }
        result["facts"] = [
            {
                "id": "fact_1",
                "subject": "600519.SH",
                "metric": "metric",
                "value": 1.0,
                "unit": "score",
                "as_of": "2026-09-08",
                "evidence_path": "derived/tool_outputs/quote.json",
                "evidence_locator": "/data/value",
                "source_type": "internal_data",
                "confidence": 0.9,
            }
        ]
        result["summary"] = "冻结候选研究完成"
        return _write_child_result(child_root, result)

    def _run(self, pkg: dict, *, task=None, invoke=None, child_runner=None):
        return asyncio.run(
            orchestrate_async(
                task or {"id": 1, "required_dimensions": ["metric"]},
                pkg,
                self.root,
                "从全市场筛选并分析候选",
                1,
                {
                    "run_id": "run-1",
                    "task_id": "task-1",
                    "_automation_deadline_monotonic": time.monotonic() + 20,
                    "_cancel_event": threading.Event(),
                },
                config=self._config(),
                invoke=invoke or self._forbidden_parent,
                child_runner=child_runner,
            )
        )

    @staticmethod
    async def _legacy_parent(prompt, **kwargs):
        mode = str(kwargs.get("mode") or "")
        if mode == "plan":
            return {
                "ok": True,
                "answer": json.dumps(
                    {
                        "schema_version": 1,
                        "tasks": [
                            {
                                "objective": "legacy research",
                                "required_dimensions": ["metric"],
                            }
                        ],
                    }
                ),
                "usage": {},
            }
        if mode == "verdict":
            return {
                "ok": True,
                "answer": json.dumps(
                    {"schema_version": 1, "action": "accept", "reason": "ok"}
                ),
                "usage": {},
            }
        return {"ok": True, "answer": "# 研究结果\n\n原路径完成。", "usage": {}}

    def test_task_allowlist_only_enables_matching_template(self):
        task = {
            "id": 1,
            "task_type": "W1_WATCH_TIME",
            "required_dimensions": ["metric"],
            "definition": {"template_id": "breakout_20d"},
        }
        with (
            patch.dict(
                "os.environ",
                {
                    "MYFUND_SCREEN_BARRIER_ENABLED": "1",
                    "MYFUND_SCREEN_TASK_ALLOWLIST": "breakout_20d",
                    "MYFUND_SCREEN_KIND_ALLOWLIST": "",
                },
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                return_value=_receipt(),
            ) as execute,
        ):
            out = self._run(self._package("screen_only"), task=task)

        self.assertTrue(out["ok"])
        self.assertEqual(out["orchestration"]["state"], "screen_only_completed")
        execute.assert_called_once()

    def test_job181_fixture_replays_barrier_without_llm_or_children(self):
        template = _job181_fixture("template.json")
        expected_spec = _job181_fixture("expected_screen_spec.json")
        receipt = _job181_fixture("expected_receipt.json")
        expected = _job181_fixture("expected_result.json")
        package = {
            key: template[key]
            for key in (
                "execution_profile",
                "universe",
                "conditions",
                "sort",
                "limit",
                "as_of",
                "run_context",
            )
        }
        calls = {"parent": 0, "child": 0}
        captured_specs: list[dict] = []

        def mock_c2(spec, *, timeout):
            self.assertGreater(timeout, 0)

            def handler(request: httpx.Request) -> httpx.Response:
                self.assertEqual(request.url.path, "/api/v1/screen/execute")
                captured_specs.append(json.loads(request.content))
                return httpx.Response(200, request=request, json=receipt)

            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                decoded = execute_screen_spec_sync(
                    spec,
                    timeout=timeout,
                    client=client,
                )
            self.assertEqual(decoded, receipt)
            return decoded

        async def forbidden_parent(*_args, **_kwargs):
            calls["parent"] += 1
            raise AssertionError("job181 screen_only must not invoke an LLM")

        async def forbidden_child(*_args, **_kwargs):
            calls["child"] += 1
            raise AssertionError("job181 screen_only must not dispatch a child")

        with (
            patch.dict(
                "os.environ",
                {
                    "MYFUND_SCREEN_BARRIER_ENABLED": "1",
                    "MYFUND_SCREEN_TASK_ALLOWLIST": template["template_id"],
                    "MYFUND_SCREEN_KIND_ALLOWLIST": "screen_only",
                },
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=mock_c2,
            ) as execute,
        ):
            out = self._run(
                package,
                task=template["task"],
                invoke=forbidden_parent,
                child_runner=forbidden_child,
            )

        self.assertTrue(out["ok"])
        self.assertEqual(captured_specs, [expected_spec])
        execute.assert_called_once()
        self.assertEqual(out["model"], expected["model"])
        self.assertEqual(out["orchestration"]["state"], expected["orchestration_state"])
        self.assertEqual(
            [item["subject_key"] for item in out["orchestration"]["top_candidates"]],
            expected["candidate_symbols"],
        )
        self.assertTrue(set(expected["excluded_symbols"]).isdisjoint(out["answer"]))

        snapshot = read_snapshot(self.root)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.as_of, expected["snapshot_as_of"])
        self.assertEqual(
            snapshot.coverage.data_as_of,
            receipt["coverage"]["data_as_of"],
        )
        self.assertEqual(
            [candidate.subject_key for candidate in snapshot.candidates],
            expected["candidate_symbols"],
        )
        self.assertEqual(
            snapshot.candidates[0].evidence,
            receipt["results"][0]["evidence"],
        )
        frozen_spec = json.loads(
            (self.root / "derived/orchestration/screen_spec.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(frozen_spec["as_of"], expected["requested_as_of"])
        self.assertEqual(frozen_spec, expected_spec)

        finalization = json.loads(
            (self.root / "derived/orchestration/finalization.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(finalization["method"], expected["finalization_method"])
        executed_child_count = len(out["orchestration"]["subagent_runs"])
        self.assertEqual(executed_child_count, expected["child_count"])
        self.assertEqual(calls, {"parent": 0, "child": 0})
        self.assertEqual(out["llm_round_ms"], [])
        self.assertFalse((self.root / "children").exists())

    def test_task_allowlist_miss_preserves_legacy_golden_path(self):
        task = {
            "id": 1,
            "task_type": "W1_WATCH_TIME",
            "required_dimensions": ["metric"],
            "definition": {"template_id": "other_template"},
        }
        with (
            patch.dict(
                "os.environ",
                {
                    "MYFUND_SCREEN_BARRIER_ENABLED": "1",
                    "MYFUND_SCREEN_TASK_ALLOWLIST": "breakout_20d",
                    "MYFUND_SCREEN_KIND_ALLOWLIST": "",
                },
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=AssertionError("allowlist miss must not screen"),
            ),
        ):
            out = self._run(
                self._package("screen_only"),
                task=task,
                invoke=self._legacy_parent,
                child_runner=self._successful_child,
            )

        self.assertTrue(out["ok"])
        plan = json.loads(
            (self.root / "derived/orchestration/plan.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("stage", plan)
        self.assertFalse(
            (self.root / "derived/orchestration/candidate_snapshot.json").exists()
        )

    def test_kind_allowlist_filters_screen_then_analyze_to_legacy_path(self):
        task = {
            "id": 1,
            "task_type": "W1_WATCH_TIME",
            "required_dimensions": ["metric"],
            "definition": {"template_id": "breakout_20d"},
        }
        with (
            patch.dict(
                "os.environ",
                {
                    "MYFUND_SCREEN_BARRIER_ENABLED": "1",
                    "MYFUND_SCREEN_TASK_ALLOWLIST": "",
                    "MYFUND_SCREEN_KIND_ALLOWLIST": "screen_only",
                },
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=AssertionError("kind allowlist miss must not screen"),
            ),
        ):
            out = self._run(
                self._package("screen_then_analyze"),
                task=task,
                invoke=self._legacy_parent,
                child_runner=self._successful_child,
            )

        self.assertTrue(out["ok"])
        plan = json.loads(
            (self.root / "derived/orchestration/plan.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("stage", plan)
        self.assertFalse(
            (self.root / "derived/orchestration/candidate_snapshot.json").exists()
        )

    def test_flag_off_preserves_legacy_planner_and_assignment_shape(self):
        calls: list[str] = []

        async def parent(prompt, **kwargs):
            calls.append(str(kwargs.get("mode") or ""))
            if "规划阶段" in prompt:
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {
                            "schema_version": 1,
                            "tasks": [
                                {
                                    "objective": "legacy research",
                                    "required_dimensions": ["metric"],
                                }
                            ],
                        }
                    ),
                    "usage": {},
                }
            if "评估阶段" in prompt:
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {"schema_version": 1, "action": "accept", "reason": "ok"}
                    ),
                    "usage": {},
                }
            return {"ok": True, "answer": "# 研究结果\n\n旧并发路径完成。", "usage": {}}

        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=False,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=AssertionError("flag off must not screen"),
            ),
        ):
            out = self._run(
                self._package("screen_then_analyze"),
                invoke=parent,
                child_runner=self._successful_child,
            )

        self.assertTrue(out["ok"])
        self.assertEqual(calls[0], "plan")
        plan = json.loads(
            (self.root / "derived/orchestration/plan.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("stage", plan)
        self.assertNotIn("stage", plan["tasks"][0])
        self.assertFalse(
            (self.root / "derived/orchestration/candidate_snapshot.json").exists()
        )

    def test_flag_on_non_screen_kind_still_uses_legacy_path(self):
        calls: list[str] = []

        async def parent(prompt, **kwargs):
            calls.append(str(kwargs.get("mode") or ""))
            if "规划阶段" in prompt:
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {
                            "schema_version": 1,
                            "tasks": [
                                {
                                    "objective": "legacy non-screen research",
                                    "required_dimensions": ["metric"],
                                }
                            ],
                        }
                    ),
                    "usage": {},
                }
            if "评估阶段" in prompt:
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {"schema_version": 1, "action": "accept", "reason": "ok"}
                    ),
                    "usage": {},
                }
            return {"ok": True, "answer": "# 研究结果\n\n非筛选原路径。", "usage": {}}

        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=AssertionError("non-screen kind must not screen"),
            ),
        ):
            out = self._run(
                self._package("single_asset_research"),
                invoke=parent,
                child_runner=self._successful_child,
            )

        self.assertTrue(out["ok"])
        self.assertEqual(calls[0], "plan")
        plan = json.loads(
            (self.root / "derived/orchestration/plan.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("stage", plan)
        self.assertNotIn("stage", plan["tasks"][0])
        self.assertFalse(
            (self.root / "derived/orchestration/candidate_snapshot.json").exists()
        )

    def test_screen_only_freezes_snapshot_and_renders_without_agents(self):
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                return_value=_receipt(),
            ) as execute,
        ):
            out = self._run(self._package("screen_only"))

        self.assertTrue(out["ok"])
        self.assertEqual(out["final_action"], "accept")
        self.assertIn("600519.SH", out["answer"])
        self.assertEqual(
            out["answer"],
            "# 条件筛选结果\n\n"
            "以下名单来自已冻结的确定性筛选快照。\n\n"
            "## 筛选阶段回执\n\n"
            "- 数据日期：2026-09-08\n"
            "- 候选数量：2\n"
            "- 扫描/命中：5/2\n"
            "- 截断：否（0）\n"
            "- 冻结快照：`automation:run-1:"
            "derived/orchestration/candidate_snapshot.json`\n\n"
            "## 冻结候选名单\n\n"
            "| 排名 | 代码 | 名称 | 得分 |\n"
            "|---:|---|---|---:|\n"
            "| 1 | 600519.SH | 贵州茅台 | 1 |\n"
            "| 2 | 000001.SZ | 平安银行 | 0.8 |",
        )
        self.assertFalse((self.root / "children").exists())
        snapshot = read_snapshot(self.root)
        self.assertIsNotNone(snapshot)
        self.assertEqual(len(snapshot.candidates), 2)
        self.assertIsNone(snapshot.coverage.data_as_of)
        execute.assert_called_once()

    def test_declared_sort_orders_mock_receipt_and_labels_candidate_rows(self):
        pkg = self._package("screen_only")
        pkg["conditions"] = [
            {
                "field_id": "volume_ratio",
                "op": "gt",
                "window": "5d",
                "unit": "ratio",
                "value": 1.5,
                "missing": "drop",
            }
        ]
        task = {
            "id": 1,
            "required_dimensions": ["metric"],
            "definition": {
                "sort": {"field_id": "volume_ratio", "direction": "desc"},
                "labels": ["次日开盘关注"],
            },
        }
        receipt = _receipt()
        receipt["results"] = [
            {
                "symbol": "600519.SH",
                "name": "低倍量候选",
                "score": 0.8,
                "evidence": {"volume_ratio": 1.8},
            },
            {
                "symbol": "301206.SZ",
                "name": "三元生物",
                "score": 1.0,
                "evidence": {"volume_ratio": 2.6},
            },
        ]
        captured_specs = []

        def mock_executor(spec, *, timeout):
            self.assertGreater(timeout, 0)
            captured_specs.append(spec)
            field_id = spec.sort.field_id
            reverse = spec.sort.direction == "desc"
            return {
                **receipt,
                "results": sorted(
                    receipt["results"],
                    key=lambda item: item["evidence"][field_id],
                    reverse=reverse,
                ),
            }

        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=mock_executor,
            ),
        ):
            out = self._run(pkg, task=task)

        self.assertTrue(out["ok"])
        self.assertEqual(captured_specs[0].sort.field_id, "volume_ratio")
        self.assertEqual(captured_specs[0].sort.direction, "desc")
        snapshot = read_snapshot(self.root)
        self.assertIsNotNone(snapshot)
        self.assertEqual(
            [candidate.subject_key for candidate in snapshot.candidates],
            ["301206.SZ", "600519.SH"],
        )
        self.assertLess(
            out["answer"].index("301206.SZ"), out["answer"].index("600519.SH")
        )
        self.assertIn("| 排名 | 代码 | 名称 | 得分 | 标签 |", out["answer"])
        self.assertEqual(out["answer"].count("次日开盘关注"), 2)
        table_lines = [
            line for line in out["answer"].splitlines() if line.startswith("|")
        ]
        parsed_rows = [
            [cell.strip() for cell in line.strip("|").split("|")]
            for line in table_lines
        ]
        header, _separator, *candidate_rows = parsed_rows
        self.assertTrue(candidate_rows)
        self.assertTrue(all(len(row) == len(header) for row in candidate_rows))
        self.assertEqual(
            candidate_rows[0],
            ["1", "301206.SZ", "三元生物", "1", "次日开盘关注"],
        )

    def test_freezing_same_snapshot_is_idempotent_within_one_run(self):
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                return_value=_receipt(),
            ),
        ):
            first = self._run(self._package("screen_only"))
            snapshot_file = self.root / "derived/orchestration/candidate_snapshot.json"
            first_bytes = snapshot_file.read_bytes()
            first_snapshot = read_snapshot(self.root)
            second = self._run(self._package("screen_only"))

        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertIsNotNone(first_snapshot)
        self.assertEqual(snapshot_file.read_bytes(), first_bytes)
        self.assertEqual(
            second["orchestration"]["snapshot_id"], first_snapshot.snapshot_id
        )

    def test_partial_screen_receipt_is_disclosed_and_marked_partial(self):
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                return_value=_receipt(partial=True),
            ),
        ):
            out = self._run(self._package("screen_only"))

        self.assertTrue(out["ok"])
        self.assertEqual(out["final_action"], "finalize_partial")
        self.assertIn("predicate_data_unavailable", out["answer"])
        self.assertIn("部分失败", out["warning"])

    def test_analyze_dispatches_only_normalized_stage_two_after_freeze(self):
        parent_modes: list[str] = []

        async def parent(prompt, **kwargs):
            mode = str(kwargs.get("mode") or "")
            parent_modes.append(mode)
            if mode == "verdict":
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {"schema_version": 1, "action": "accept", "reason": "ok"}
                    ),
                    "usage": {},
                }
            if mode == "synthesis":
                return {
                    "ok": True,
                    "answer": "# 候选分析\n\n冻结候选的研究结论。",
                    "usage": {},
                }
            raise AssertionError("screen stage must skip the legacy planner")

        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                return_value=_receipt(),
            ),
        ):
            out = self._run(
                self._package("screen_then_analyze"),
                invoke=parent,
                child_runner=self._successful_child,
            )

        self.assertTrue(out["ok"])
        self.assertNotIn("plan", parent_modes)
        plan = json.loads(
            (self.root / "derived/orchestration/plan.json").read_text(encoding="utf-8")
        )
        assignment = plan["tasks"][0]
        self.assertEqual(plan["stage"], 2)
        self.assertEqual(assignment["stage"], 2)
        self.assertEqual(assignment["depends_on"], plan["depends_on"])
        self.assertEqual(
            assignment["candidate_snapshot_ref"], plan["candidate_snapshot_ref"]
        )
        self.assertEqual(assignment["subject_scope"], "candidate_ref")
        self.assertEqual(assignment["analysis_topk"], 1)
        self.assertNotIn("symbols", assignment)
        self.assertIn("## 筛选阶段回执", out["answer"])

    def test_empty_candidates_are_typed_terminal_without_stage_two(self):
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                return_value=_receipt(empty=True),
            ),
        ):
            out = self._run(self._package("screen_then_analyze"))

        self.assertTrue(out["ok"])
        self.assertEqual(out["terminal_kind"], "screen_empty")
        self.assertEqual(out["empty_reason"], "no_matches")
        self.assertIn("no_matches", out["answer"])
        self.assertFalse((self.root / "children").exists())

    def test_network_failure_is_typed_and_never_enters_generic_research(self):
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=ScreenConnectionError(
                    "offline", url="http://fin-data/screen", retryable=True
                ),
            ),
        ):
            out = self._run(self._package("screen_then_analyze"))

        self.assertFalse(out["ok"])
        self.assertEqual(out["terminal_kind"], "screen_unavailable")
        self.assertEqual(out["error_code"], "screen_connection_failed")
        self.assertTrue(out["retryable"])
        self.assertFalse((self.root / "children").exists())

    def test_c2_all_unsupported_preserves_typed_payload(self):
        payload = {
            "error": "all_predicates_unsupported",
            "empty_reason": "all_predicates_unsupported",
            "coverage": {
                "per_predicate": [
                    {"field_id": "rsi", "executed": False, "reason": "unavailable"}
                ]
            },
        }
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                side_effect=ScreenHTTPError(
                    "rejected",
                    url="http://fin-data/screen",
                    status_code=422,
                    payload=payload,
                    response_text=json.dumps(payload),
                ),
            ),
        ):
            out = self._run(self._package("screen_then_analyze"))

        self.assertFalse(out["ok"])
        self.assertEqual(out["terminal_kind"], "unsupported")
        self.assertEqual(out["error_code"], "all_predicates_unsupported")
        self.assertEqual(out["details"]["payload"]["coverage"], payload["coverage"])
        self.assertFalse((self.root / "children").exists())

    def test_compile_failure_does_not_call_screen_or_agents(self):
        pkg = self._package("screen_then_analyze")
        pkg["conditions"] = {"logic": "AND", "custom": "未知自由文本条件"}
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch("app.automation_orchestrator.execute_screen_spec_sync") as execute,
        ):
            out = self._run(pkg)

        self.assertFalse(out["ok"])
        self.assertEqual(out["terminal_kind"], "unsupported")
        self.assertEqual(out["error_code"], "screen_spec_compile_rejected")
        self.assertTrue(out["details"]["unsupported_clauses"])
        execute.assert_not_called()

    def test_sector_mapping_failure_is_typed_unsupported(self):
        with (
            patch(
                "app.automation_orchestrator.screen_barrier_enabled",
                return_value=True,
            ),
            patch(
                "app.automation_orchestrator.execute_screen_spec_sync",
                return_value=_receipt(),
            ),
            patch(
                "app.automation_orchestrator.resolve_sector_groups",
                side_effect=SectorGroupMappingError(
                    "missing mapping", missing_symbols=["000001.SZ"]
                ),
            ),
        ):
            out = self._run(
                self._package("screen_then_aggregate", subject_type="sector")
            )

        self.assertFalse(out["ok"])
        self.assertEqual(out["terminal_kind"], "unsupported")
        self.assertEqual(out["error_code"], "sector_group_binding_unavailable")
        self.assertEqual(out["details"]["missing_symbols"], ["000001.SZ"])
        self.assertFalse((self.root / "children").exists())


if __name__ == "__main__":
    unittest.main()
