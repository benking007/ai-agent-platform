"""CandidateSnapshot frozen-schema and JSON codec tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from app.candidate_snapshot import (
    CandidateSnapshot,
    deserialize_candidate_snapshot,
    read_snapshot,
    serialize_candidate_snapshot,
    write_snapshot,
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
            "truncated": True,
            "truncated_count": 2,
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
        self.assertIs(decoded.coverage.truncated, True)
        self.assertEqual(decoded.coverage.truncated_count, 2)
        self.assertIsNone(decoded.coverage.data_as_of)

    def test_coverage_data_as_of_is_optional_and_preserved(self):
        value = _snapshot()
        value["coverage"]["data_as_of"] = "2026-09-04"

        snapshot = CandidateSnapshot.model_validate(value)
        decoded = deserialize_candidate_snapshot(serialize_candidate_snapshot(snapshot))

        self.assertEqual(snapshot.coverage.data_as_of, "2026-09-04")
        self.assertEqual(decoded.coverage.data_as_of, "2026-09-04")

    def test_unknown_coverage_field_remains_forbidden(self):
        value = _snapshot()
        value["coverage"]["unexpected"] = "not-allowed"

        with self.assertRaises(ValidationError) as raised:
            CandidateSnapshot.model_validate(value)

        self.assertIn(
            {
                "type": "extra_forbidden",
                "loc": ("coverage", "unexpected"),
            },
            [
                {"type": item["type"], "loc": item["loc"]}
                for item in raised.exception.errors()
            ],
        )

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

    def test_legacy_integer_truncated_shape_is_rejected_without_compatibility(self):
        value = _snapshot()
        value["coverage"] = {
            "scanned": 5000,
            "matched": 12,
            "truncated": 2,
            "per_predicate": [],
        }

        with self.assertRaises(ValidationError):
            CandidateSnapshot.model_validate(value)

    def test_atomic_write_and_read_round_trip(self):
        snapshot = CandidateSnapshot.model_validate(_snapshot())
        with tempfile.TemporaryDirectory() as temporary_dir:
            with patch(
                "app.candidate_snapshot.os.replace", wraps=os.replace
            ) as replace:
                target = write_snapshot(snapshot, temporary_dir)

            self.assertEqual(
                target,
                Path(temporary_dir).resolve()
                / "derived/orchestration/candidate_snapshot.json",
            )
            replace.assert_called_once()
            temporary, replaced_target = replace.call_args.args
            self.assertNotEqual(Path(temporary), target)
            self.assertEqual(Path(replaced_target), target)
            self.assertEqual(read_snapshot(temporary_dir), snapshot)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])

    def test_read_missing_or_damaged_snapshot_returns_none(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            self.assertIsNone(read_snapshot(temporary_dir))

            target = (
                Path(temporary_dir) / "derived/orchestration/candidate_snapshot.json"
            )
            target.parent.mkdir(parents=True)
            target.write_text("not-json", encoding="utf-8")
            self.assertIsNone(read_snapshot(temporary_dir))

            target.write_text(
                json.dumps(
                    {
                        **_snapshot(),
                        "coverage": {
                            "scanned": 5000,
                            "matched": 12,
                            "truncated": 2,
                            "per_predicate": [],
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assertIsNone(read_snapshot(temporary_dir))


if __name__ == "__main__":
    unittest.main()
