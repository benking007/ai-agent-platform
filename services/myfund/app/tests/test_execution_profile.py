"""ExecutionProfileV1 resolution and non-screen compatibility regression."""

from __future__ import annotations

import json
import unittest

from pydantic import ValidationError

from app.execution_profile import (
    RETIRED_EXECUTION_KINDS,
    ExecutionProfileV1,
    resolve_execution_profile,
    resolve_retired_execution_kind,
)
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
            "pipeline": "aggregate",
            "requires_advice_safety": False,
            "analysis_topk": 10,
            "schema_version": 1,
        }
    }


class ExecutionProfileTests(unittest.TestCase):
    def test_contract_enums_split_subject_and_apply_defaults(self):
        for execution_kind in (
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

        for execution_kind in RETIRED_EXECUTION_KINDS:
            with self.subTest(execution_kind=execution_kind), self.assertRaises(
                ValidationError
            ):
                ExecutionProfileV1(execution_kind=execution_kind)

    def test_resolution_priority_definition_revision_package(self):
        task = {
            "definition": _profile("single_asset_research", "single"),
            "_strategy_revision_definition": _profile(
                "portfolio_diagnosis", "watchlist"
            ),
        }
        package = _profile("market_aggregate", "universe")

        self.assertEqual(
            resolve_execution_profile(
                {"definition": task["definition"]}
            )["execution_kind"],
            "single_asset_research",
        )
        self.assertEqual(
            resolve_execution_profile(task)["execution_kind"],
            "portfolio_diagnosis",
        )
        self.assertEqual(
            resolve_execution_profile(task, package)["execution_kind"],
            "market_aggregate",
        )

        invalid_package = {"execution_profile": {"execution_kind": "invalid"}}
        self.assertEqual(
            resolve_execution_profile(task, invalid_package)["execution_kind"],
            "portfolio_diagnosis",
        )

    def test_retired_kind_uses_profile_authority_without_becoming_valid(self):
        task = {
            "definition": _profile("single_asset_research", "single"),
            "_strategy_revision_definition": _profile(
                "screen_then_analyze", "topk"
            ),
        }
        self.assertEqual(resolve_execution_profile(task), {})
        self.assertEqual(
            resolve_retired_execution_kind(task), "screen_then_analyze"
        )

        active_package = _profile("market_aggregate", "universe")
        self.assertEqual(
            resolve_execution_profile(task, active_package)["execution_kind"],
            "market_aggregate",
        )
        self.assertIsNone(resolve_retired_execution_kind(task, active_package))

        retired_package = _profile("screen_only", "universe")
        self.assertEqual(resolve_execution_profile(task, retired_package), {})
        self.assertEqual(
            resolve_retired_execution_kind(task, retired_package), "screen_only"
        )
        incomplete_package = {"execution_profile": {"subject_type": "asset"}}
        self.assertEqual(
            resolve_retired_execution_kind(task, incomplete_package),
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
