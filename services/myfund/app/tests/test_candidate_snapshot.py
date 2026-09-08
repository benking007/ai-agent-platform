"""CandidateSnapshot frozen-schema and JSON codec tests."""

from __future__ import annotations

import json
import unittest

from pydantic import ValidationError

from app.candidate_snapshot import (
    CandidateSnapshot,
    deserialize_candidate_snapshot,
    serialize_candidate_snapshot,
)


def _snapshot(**changes):
    value = {
        "schema_version": 1,
        "snapshot_id": "snapshot-1",
        "run_id": "run-1",
        "stage": 1,
        "kind": "screen_then_analyze",
        "as_of": "2026-09-08",
        "universe": {"mode": "screening", "filters": {"market": "A"}},
        "conditions_ast": [{"field_id": "rsi", "op": "lt", "value": 30}],
        "candidates": [
            {
                "subject_key": "600519.SH",
                "subject_type": "asset",
                "name": "贵州茅台",
                "score": 92.5,
                "evidence": {"rsi": 27.1},
            }
        ],
        "coverage": {
            "scanned": 5000,
            "matched": 12,
            "truncated": 2,
            "per_predicate": [{"field_id": "rsi", "matched": 12}],
        },
        "created_at": "2026-09-08T09:30:00+08:00",
    }
    value.update(changes)
    return value


class CandidateSnapshotTests(unittest.TestCase):
    def test_json_round_trip_preserves_frozen_schema(self):
        snapshot = CandidateSnapshot.model_validate(_snapshot())
        encoded = serialize_candidate_snapshot(snapshot)
        decoded = deserialize_candidate_snapshot(encoded.encode("utf-8"))

        self.assertEqual(decoded, snapshot)
        self.assertEqual(json.loads(encoded), snapshot.model_dump(mode="json"))
        self.assertEqual(decoded.candidates[0].subject_key, "600519.SH")

    def test_empty_candidates_require_an_explicit_reason(self):
        with self.assertRaisesRegex(ValidationError, "empty_reason"):
            CandidateSnapshot.model_validate(_snapshot(candidates=[]))

        snapshot = CandidateSnapshot.model_validate(
            _snapshot(candidates=[], empty_reason="没有标的满足全部谓词")
        )
        self.assertEqual(snapshot.candidates, [])
        self.assertEqual(snapshot.empty_reason, "没有标的满足全部谓词")

    def test_iso_fields_and_fixed_versions_are_validated(self):
        for changes in (
            {"schema_version": 2},
            {"schema_version": True},
            {"stage": 2},
            {"stage": True},
            {"as_of": "2026/09/08"},
            {"created_at": "2026-09-08"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                CandidateSnapshot.model_validate(_snapshot(**changes))


if __name__ == "__main__":
    unittest.main()
