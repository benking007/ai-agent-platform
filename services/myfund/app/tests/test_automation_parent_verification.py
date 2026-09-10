"""Run 936 verbatim evidence replay and conservative rejection contracts."""

import asyncio
import hashlib
import json
import tempfile
import time
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.agent_runtime import _run_handler, run_agent
from app.automation_orchestrator import _invoke
from app.automation_orchestrator_evidence import _parse_as_of
from app.automation_parent_supplement import supplement_parent
from app.automation_parent_verification import (
    evidence_path_set,
    exact_value_equal,
    locator_value,
    observed_evidence,
    parse_fact_time,
    rejection_detail,
)
from app.orchestration_core import UsageAccumulator
from app.run_workspace import create_run_workspace


class ParentVerificationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(
            (
                Path(__file__).parent / "fixtures/parent_supplement_run_936.json"
            ).read_text()
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        artifacts = patch("app.config.ARTIFACTS_ROOT", Path(tmp.name))
        artifacts.start()
        self.addCleanup(artifacts.stop)
        self.root = create_run_workspace(15, "76", "936")
        for name, entry in self.fixture["files"].items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(entry["content"])
            self.assertEqual(
                hashlib.sha256(path.read_bytes()).hexdigest(), entry["sha256"]
            )
        self.now = datetime.fromisoformat(self.fixture["evaluation_time"])
        self.evidence = evidence_path_set(self.root, self.fixture["evidence"])
        self.dimensions = set(self.fixture["original_diagnostic"]["dimensions"])

    def detail(self, fact, **changes):
        args = {
            "root": self.root,
            "evidence": self.evidence,
            "dimensions": self.dimensions,
            "config": {},
            "now": self.now,
        }
        args.update(changes)
        return rejection_detail(fact, 0, **args)

    def supplement(self, facts, *, entries=None, conflicts=(), now=None):
        async def invoke_agent(*args, **kwargs):
            observation = kwargs["context"]["_parent_supplement_observation"]
            observation["evidence"] = (
                entries if entries is not None else self.fixture["evidence"]
            )
            return {
                "answer": json.dumps(
                    {"facts": facts, "fact_candidates": self.fixture["fact_candidates"]}
                )
            }

        with patch("app.automation_parent_supplement.datetime") as clock:
            clock.now.return_value = now or self.now
            return asyncio.run(
                supplement_parent(
                    invoke=lambda: None,
                    invoke_agent=invoke_agent,
                    context={"_run_workspace": str(self.root)},
                    tools=["read_run_file"],
                    gaps=self.fixture["gaps"],
                    conflicts=conflicts,
                    goal="run 936 replay",
                    deadline=time.monotonic() + 60,
                    budget=None,
                    usage=UsageAccumulator(),
                    user_id=15,
                )
            )

    def test_run_936_original_rejections_and_verbatim_replay(self):
        facts = self.fixture["facts"]
        self.assertEqual(len(facts), 10)
        self.assertTrue(all(f["evidence_path"] in self.evidence for f in facts))
        self.assertTrue(all(f["dimension"] in self.dimensions for f in facts))
        self.assertTrue(all(_parse_as_of(f["as_of"]) is None for f in facts))
        self.assertEqual(sum(parse_fact_time(f["as_of"]) is not None for f in facts), 8)
        result = self.supplement(facts)
        diagnostic = result["diagnostic"]
        self.assertEqual(diagnostic["verified_fact_count"], 4)
        self.assertEqual(diagnostic["rejected_fact_count"], 6)
        self.assertEqual(
            diagnostic["rejected_reason_counts"],
            {"value_mismatch": 6, "as_of_unparsable": 2},
        )
        self.assertEqual(
            [d["index"] for d in diagnostic["rejected_details"]], [1, 3, 5, 7, 8, 9]
        )
        self.assertTrue(
            all(0 <= d["age_days"] < 1 for d in diagnostic["rejected_details"][:4])
        )
        self.assertEqual(result["resolved_dimensions"], [])
        self.assertEqual(result["errors"], [])
        self.assertIsNone(result["skip_reason"])
        for fact in result["facts"]:
            self.assertIsNone(self.detail(fact))
        print(
            f"run936 replay: proposed=10, verified_fact_count={len(result['facts'])}, rejected=6, reasons={diagnostic['rejected_reason_counts']}, resolved_dimensions=[]"
        )

    def test_run_936_runtime_reads_reused_files_and_verifies_original_candidates(self):
        calls = []

        async def completion(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {
                    "content": "",
                    "finish_reason": "tool_calls",
                    "usage": {"input_tokens": 100, "output_tokens": 100},
                    "tool_calls": [
                        {
                            "id": str(i),
                            "type": "function",
                            "function": {
                                "name": "read_run_file",
                                "arguments": json.dumps({"path": name}),
                            },
                        }
                        for i, name in enumerate(self.fixture["files"])
                    ],
                }
            return {
                "content": json.dumps({"facts": self.fixture["facts"]}),
                "finish_reason": "stop",
                "tool_calls": None,
                "usage": {"input_tokens": 100, "output_tokens": 100},
            }

        async def invoke(prompt, **kwargs):
            result = await run_agent(
                "flash",
                prompt,
                role=kwargs["role"],
                mode=kwargs["mode"],
                max_iter=kwargs["max_iter"],
                max_tokens=4096,
                tools_allowlist=kwargs["tools_allowlist"],
                context=kwargs["context"],
            )
            return {
                "ok": not result.error,
                "answer": result.answer,
                "error": result.error,
                "usage": result.usage,
                "tool_names": result.tool_calls,
            }

        with (
            patch("app.agent_runtime.chat_completion", side_effect=completion),
            patch(
                "app.agent_runtime._run_handler", new=AsyncMock(wraps=_run_handler)
            ) as handler,
            patch("app.points.get_balance", return_value=100),
            patch("app.automation_parent_supplement.datetime") as clock,
        ):
            clock.now.return_value = self.now
            result = asyncio.run(
                supplement_parent(
                    invoke=invoke,
                    invoke_agent=_invoke,
                    context={"_run_workspace": str(self.root)},
                    tools=["read_run_file"],
                    gaps=self.fixture["gaps"],
                    conflicts=[],
                    goal="run 936 replay",
                    deadline=time.monotonic() + 60,
                    budget=None,
                    usage=UsageAccumulator(),
                    user_id=15,
                    run_files=[{"path": name} for name in self.fixture["files"]],
                )
            )
        self.assertEqual(handler.await_count, 4)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["diagnostic"]["verified_fact_count"], 4)
        reused = [e for e in result["evidence"] if e.get("reused_from")]
        self.assertEqual({e["path"] for e in reused}, set(self.fixture["files"]))
        self.assertEqual(
            result["diagnostic"]["rejected_reason_counts"],
            {"value_mismatch": 6, "as_of_unparsable": 2},
        )
        self.assertEqual(result["errors"], [])
        print(
            "run936 runtime replay: read_run_file=4, reused_paths=4, verified_fact_count=4, rejected=6"
        )

    def test_every_rejection_reason_has_bounded_details_and_quantities(self):
        base = self.fixture["facts"][0]
        mutations = [
            ("dimension_not_in_blocking", {"dimension": "D 定价因子"}),
            ("missing_required_field", {"unit": None}),
            (
                "evidence_path_not_in_evidence_set",
                {"evidence_path": "inputs/unobserved.json"},
            ),
            ("locator_not_found", {"evidence_locator": "/missing"}),
            ("value_mismatch", {"value": "999"}),
            ("as_of_unparsable", {"as_of": "yesterday"}),
            ("stale_beyond_freshness", {"as_of": "2026-08-01T00:00:00Z"}),
            ("as_of_in_future", {"as_of": "2026-10-01T00:00:00Z"}),
            (
                "evidence_file_unavailable",
                {"evidence_path": self.fixture["evidence"][-1]["path"]},
            ),
        ]
        facts = [{**base, **changes} for _, changes in mutations]
        result = self.supplement(facts)
        details = result["diagnostic"]["rejected_details"]
        self.assertEqual(len(details), len(facts))
        self.assertEqual([d["reason_code"] for d in details], [c for c, _ in mutations])
        self.assertEqual(details[4]["actual_value"], 4390.4)
        self.assertEqual(details[4]["expected_value"], "999")
        self.assertGreater(details[6]["age_days"], details[6]["freshness_days"])
        self.assertIn("unit", details[1]["missing_fields"])
        self.assertEqual(
            Counter(d["reason_code"] for d in details),
            result["diagnostic"]["rejected_reason_counts"],
        )
        oversized = {
            **base,
            "value": "bad" * 10000,
            "evidence_locator": "/" + "x" * 10000,
        }
        result = self.supplement([oversized] * 50 + [None])
        self.assertEqual(len(result["diagnostic"]["rejected_details"]), 32)
        self.assertEqual(result["diagnostic"]["rejected_details_omitted"], 19)
        self.assertEqual(
            result["diagnostic"]["rejected_reason_counts"]["fact_limit_exceeded"], 19
        )
        self.assertTrue(
            all(
                len(json.dumps(d, ensure_ascii=False)) < 2400
                for d in result["diagnostic"]["rejected_details"]
            )
        )
        self.assertEqual(self.detail(None)["reason_code"], "missing_required_field")

    def test_reused_evidence_still_rejects_wrong_value_failed_reads_and_escape(self):
        base = self.fixture["facts"][0]
        reused_path = base["evidence_path"]
        entry = {
            "path": "derived/reader.json",
            "tool": "read_run_file",
            "failed": False,
            "reused_path": reused_path,
        }
        self.assertNotIn(reused_path, evidence_path_set(self.root, [entry]))
        result = self.supplement([base, {**base, "value": "0.001"}], entries=[entry])
        self.assertEqual(len(result["facts"]), 1)
        self.assertEqual(
            result["diagnostic"]["rejected_reason_counts"], {"value_mismatch": 1}
        )
        for change in (
            {"failed": True},
            {"tool": "news"},
            {"reused_path": "../outside.json"},
        ):
            entries = observed_evidence(self.root, [{**entry, **change}])
            self.assertNotIn(reused_path, evidence_path_set(self.root, entries))
        outside = self.root.parent / "outside.json"
        outside.write_text('{"price":4390.4}')
        (self.root / "inputs/link.json").symlink_to(outside)
        entries = observed_evidence(
            self.root, [{**entry, "reused_path": "inputs/link.json"}]
        )
        self.assertEqual(len(entries), 1)
        self.assertEqual(
            self.detail({**base, "evidence_path": "inputs/link.json"})["reason_code"],
            "evidence_path_not_in_evidence_set",
        )

    def test_locator_syntax_and_exact_numeric_encoding_only(self):
        path = self.root / "inputs/locator.json"
        path.write_text(json.dumps({"items": [{"last": 9.083}], "a/b": {"~": 0}}))
        for locator in (
            "/items/0/last",
            "$.items[0].last",
            "items[0].last",
            "items.0.last",
        ):
            self.assertEqual(locator_value(path, locator), (True, 9.083), locator)
        self.assertEqual(locator_value(path, "/a~1b/~0"), (True, 0))
        for locator in (
            "$.items[*].last",
            "items[-1].last",
            "$.items[99].last",
            "price trailing",
        ):
            self.assertEqual(locator_value(path, locator), (False, None))
        self.assertTrue(exact_value_equal(9.083, "9.083"))
        self.assertTrue(exact_value_equal("9.0830", 9.083))
        for actual, expected in (
            (9.083, "9.084"),
            (9.083, "9.083元"),
            (9.083, "9083"),
            (9.083, "9.083/8.0"),
            (1, True),
            (float("nan"), "NaN"),
            (float("inf"), "Infinity"),
        ):
            self.assertFalse(exact_value_equal(actual, expected))

    def test_unix_time_timezone_freshness_and_conflict_boundaries(self):
        expected = datetime(2026, 9, 10, 13, 11, 24, tzinfo=timezone.utc)
        for value in (
            1789045884,
            "1789045884",
            "1789045884000",
            "2026-09-10T21:11:24+08:00",
        ):
            self.assertEqual(parse_fact_time(value), expected)
        for value in ("1789045884/1789045888", "NaN", "2026-13-30", "0000-Q1"):
            self.assertIsNone(parse_fact_time(value))
        base = self.fixture["facts"][0]
        self.assertEqual(
            self.detail(base, config={"freshness_days": 0})["reason_code"],
            "stale_beyond_freshness",
        )
        stale = self.supplement(
            self.fixture["facts"], now=datetime(2026, 10, 10, tzinfo=timezone.utc)
        )
        self.assertEqual(stale["facts"], [])
        self.assertEqual(
            stale["diagnostic"]["rejected_reason_counts"]["stale_beyond_freshness"], 8
        )
        result = self.supplement(
            [{**base, "coverage_complete": True}],
            conflicts=[{"dimension": base["dimension"]}],
        )
        self.assertEqual(len(result["facts"]), 1)
        self.assertEqual(result["resolved_dimensions"], [])


if __name__ == "__main__":
    unittest.main()
