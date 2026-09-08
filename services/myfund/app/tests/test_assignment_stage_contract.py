"""D1 assignment stage-contract compatibility and projection tests."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from pydantic import ValidationError

from app.assignment_contract import AssignmentStageContract
from app.automation_orchestrator_contracts import _normalize_assignment
from app.chat_orchestration_planning import _normalize_chat_plan


STAGE_FIELDS = {
    "stage": 2,
    "depends_on": "snapshot-1",
    "subject_type": "asset",
    "subject_scope": "candidate_ref",
    "analysis_topk": 5,
    "candidate_snapshot_ref": "runs/run-1/candidate_snapshot.json",
    "group_keys": ["沪深300", "中证500"],
}


class AssignmentStageContractTests(unittest.TestCase):
    def test_legacy_assignment_normalization_is_byte_compatible(self):
        normalized = _normalize_assignment(
            {
                "objective": "旧任务",
                "required_dimensions": ["price"],
                "target_gap_ids": ["initial:price"],
                "suggested_tools": [],
            },
            1,
            1,
        )

        self.assertEqual(
            json.dumps(normalized, ensure_ascii=False, separators=(",", ":")),
            '{"subtask_id":"r01_t01","objective":"旧任务",'
            '"required_dimensions":["price"],"dimension_contracts":'
            '[{"id":"dim:683b531f41ec88a2","question":"price","tier":"core"}],'
            '"target_gap_ids":["initial:price"],"suggested_tools":[],'
            '"scope_hash":"sha256:61140a824af3918bc769bfe4151b6b5b'
            'cc9f13ec1160c9f6f9089802c3b643d8"}',
        )
        contract = AssignmentStageContract.model_validate({})
        self.assertTrue(all(value is None for value in contract.model_dump().values()))

    def test_automation_and_chat_normalizers_preserve_stage_fields(self):
        automation = _normalize_assignment(
            {
                "objective": "分析冻结候选",
                "required_dimensions": ["估值"],
                **STAGE_FIELDS,
            },
            1,
            1,
        )
        for key, value in STAGE_FIELDS.items():
            self.assertEqual(automation[key], value)

        raw = json.dumps(
            {
                "schema_version": 1,
                "tasks": [
                    {
                        "public_label": "候选分析",
                        "objective": "分析冻结候选",
                        "required_dimensions": ["估值"],
                        **STAGE_FIELDS,
                    }
                ],
            },
            ensure_ascii=False,
        )
        chat = _normalize_chat_plan(
            raw,
            SimpleNamespace(child={"input_tokens": 10, "output_tokens": 10}),
            {},
            goal_dimensions=["估值"],
        )["tasks"][0]
        for key, value in STAGE_FIELDS.items():
            self.assertEqual(chat[key], value)

    def test_invalid_stage_fields_are_rejected(self):
        invalid_values = (
            {"stage": 3},
            {"stage": True},
            {"subject_type": "fund"},
            {"subject_scope": "symbols"},
            {"analysis_topk": 0},
            {"group_keys": [""]},
        )
        for value in invalid_values:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                AssignmentStageContract.model_validate(value)

        with self.assertRaises(ValidationError):
            _normalize_assignment(
                {"objective": "非法阶段", "required_dimensions": ["估值"], "stage": 3},
                1,
                1,
            )

    def test_stage_scope_participates_in_hash_only_when_present(self):
        common = {"objective": "分析冻结候选", "required_dimensions": ["估值"]}
        first = _normalize_assignment({**common, "stage": 1}, 1, 1)
        second = _normalize_assignment({**common, "stage": 2}, 1, 1)

        self.assertNotEqual(first["scope_hash"], second["scope_hash"])


if __name__ == "__main__":
    unittest.main()
