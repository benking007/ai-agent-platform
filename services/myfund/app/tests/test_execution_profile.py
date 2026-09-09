"""ExecutionProfileV1 resolution and non-screen compatibility regression."""

from __future__ import annotations

import json
import unittest

from pydantic import ValidationError

from app.execution_profile import ExecutionProfileV1, resolve_execution_profile
from app.orchestration_core import (
    AdaptiveResearchDecision,
    ResearchDepth,
    ResearchMode,
)


def _profile(kind: str, scope: str) -> dict:
    return {
        "execution_profile": {
            "execution_kind": kind,
            "subject_type": "asset",
            "subject_scope": scope,
            "pipeline": "screen_list",
            "requires_advice_safety": False,
            "analysis_topk": 10,
            "schema_version": 1,
        }
    }


class ExecutionProfileTests(unittest.TestCase):
    def test_contract_enums_split_subject_and_apply_defaults(self):
        for execution_kind in (
            "screen_only",
            "screen_then_analyze",
            "screen_then_aggregate",
            "market_aggregate",
            "portfolio_diagnosis",
            "single_asset_research",
        ):
            with self.subTest(execution_kind=execution_kind):
                profile = ExecutionProfileV1(
                    execution_kind=execution_kind,
                    subject_type="sector",
                    subject_scope="group",
                )
                self.assertEqual(profile.analysis_topk, 10)
                self.assertEqual(profile.schema_version, 1)

        with self.assertRaises(ValidationError):
            ExecutionProfileV1(
                execution_kind="screen_only",
                analysis_subject="legacy-mixed-field",
            )

    def test_resolution_priority_definition_revision_package(self):
        task = {
            "definition": _profile("single_asset_research", "single"),
            "_strategy_revision_definition": _profile(
                "screen_then_analyze", "topk"
            ),
        }
        package = _profile("screen_only", "universe")

        self.assertEqual(
            resolve_execution_profile(
                {"definition": task["definition"]}
            )["execution_kind"],
            "single_asset_research",
        )
        self.assertEqual(
            resolve_execution_profile(task)["execution_kind"],
            "screen_then_analyze",
        )
        self.assertEqual(
            resolve_execution_profile(task, package)["execution_kind"],
            "screen_only",
        )

        invalid_package = {"execution_profile": {"execution_kind": "invalid"}}
        self.assertEqual(
            resolve_execution_profile(task, invalid_package)["execution_kind"],
            "screen_then_analyze",
        )

    def test_non_screen_single_decision_canonical_json_is_unchanged(self):
        decision = AdaptiveResearchDecision(
            effective_mode=ResearchMode.SINGLE,
            depth=ResearchDepth.QUICK,
            asset_research=False,
            asset_types=(),
            score=0,
            reasons=(
                "threshold:0/3:single",
                "adaptive_goal:quick_or_non_asset_single",
            ),
            required_dimensions=(),
            initial_child_count=0,
            max_waves=1,
            max_followup_children=0,
        )
        actual = json.dumps(
            decision.as_dict(),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        expected = (
            '{"schema_version":1,"requested_mode":"adaptive",'
            '"effective_mode":"single","depth":"quick",'
            '"asset_research":false,"asset_types":[],"score":0,'
            '"reasons":["threshold:0/3:single",'
            '"adaptive_goal:quick_or_non_asset_single"],'
            '"required_dimensions":[],"initial_child_count":0,"max_waves":1,'
            '"max_followup_children":0,"guide_statuses":[],"target_count":0}'
        )
        self.assertEqual(actual.encode("utf-8"), expected.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
